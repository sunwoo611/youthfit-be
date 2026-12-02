"""역질문 세션. 1차 후보로 질문을 만들어 저장하고, 답을 조건에 반영해 후보를 다시 고른다.

답은 저장된 질문의 선택지와 대조한 값만 받는다. 재조회 기준일은 세션 생성일(`as_of`)이다.
생성 시 LLM 문구화는 DB 연결 밖에서 돌리고, 실패하면 템플릿 질문을 저장한다.
질의 해석(LLM)을 기다리는 동안 규칙 조건으로 문구화를 먼저 시작하고,
해석 뒤 질문이 같으면 그 결과를 재사용한다.
"""

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.database import ConnectionFactory
from app.llm.client import LlmClient
from app.models import QuestionSession
from app.schemas.candidates import AppliedConditions, CandidateResponse
from app.schemas.sessions import (
    Answer,
    AnswerRequest,
    Question,
    SessionCreateRequest,
    SessionResponse,
)
from app.services.candidate_service import (
    build_response,
    fetch_policy_rows,
    resolve_conditions,
    search_candidates,
)
from app.services.query_hints import Place, extract_hints
from app.services.query_interpretation import interpret_query
from app.services.question_engine import apply_answer, select_questions
from app.services.question_phrasing import phrase_questions

SESSIONS = QuestionSession.__table__


class SessionNotFoundError(LookupError):
    """없거나 만료된 세션."""


class InvalidAnswerError(ValueError):
    """저장된 질문·선택지와 맞지 않는 답."""


def apply_answers(
    conditions: AppliedConditions, questions: Sequence[Question], answers: Sequence[Answer]
) -> AppliedConditions:
    by_id = {question.id: question for question in questions}
    for answer in answers:
        question = by_id.get(answer.question_id)
        if question is None:
            raise InvalidAnswerError(f"없는 질문: {answer.question_id}")
        # 질문 엔진은 단일 선택 질문만 만든다.
        if len(answer.values) != 1:
            raise InvalidAnswerError(f"{answer.question_id}: 선택지를 하나만 고른다")
        value = answer.values[0]
        if value not in {option.value for option in question.options}:
            raise InvalidAnswerError(f"{answer.question_id}: 선택지에 없는 값 {value}")
        conditions = apply_answer(conditions, question.variable, value)
    return conditions


def _policy_ids(candidates: CandidateResponse) -> list[str]:
    return [item.plcy_no for item in candidates.policies.items]


async def _fetch_template_questions(
    connect: ConnectionFactory,
    conditions: AppliedConditions,
    today: date,
    place_choices: Sequence[Place] = (),
    skip_sido: bool = False,
) -> tuple[list[Question], CandidateResponse]:
    async with connect() as conn:
        # 일부 시군구 정책은 정렬상 상위 50 밖에 몰리므로 질문은 전체 후보로 고른다.
        rows = await fetch_policy_rows(conn, conditions, today, limit=None)
        questions = select_questions(
            rows, conditions, place_choices=place_choices, skip_sido=skip_sido
        )
        return questions, build_response(conditions, today, rows)


def _phrasing_key(questions: Sequence[Question]) -> list[tuple[str, str, str]]:
    """문구화 프롬프트에 들어가는 항목(id·변수·템플릿 text). 같으면 문구화 결과를 재사용한다."""
    return [(question.id, question.variable.value, question.text) for question in questions]


def _reuse_phrased(template: Sequence[Question], phrased: Sequence[Question]) -> list[Question]:
    """선택지·제거 수는 새 템플릿 값을 쓰고 text 만 문구화 결과를 가져온다."""
    return [
        question.model_copy(update={"text": done.text})
        for question, done in zip(template, phrased, strict=True)
    ]


async def create_session(
    connect: ConnectionFactory,
    llm: LlmClient | None,
    request: SessionCreateRequest,
    today: date,
) -> SessionResponse:
    """질의 해석 ∥ (규칙 조건 후보 조회 → 문구화) → 필요하면 다시 → INSERT.

    질의 해석과 문구화가 LLM 을 두 번 순차로 부르면 느리므로, 해석을 기다리는 동안 규칙 조건으로
    질문을 만들어 문구화를 먼저 시작한다. 해석 결과가 조건을 바꾸지 않았거나 바뀌어도 문구화
    입력(id·변수·text)이 같으면 그 결과를 쓰고, 다르면 새 질문으로 다시 문구화한다(느려질 뿐 결과는
    같다). LLM 대기 중에는 DB 연결을 잡지 않는다.
    """
    region = extract_hints(request.query)
    rule_conditions = resolve_conditions(request)
    hints_task = asyncio.create_task(interpret_query(llm, request.query))
    phrase_task: asyncio.Task[list[Question]] | None = None
    try:
        rule_questions, rule_candidates = await _fetch_template_questions(
            connect, rule_conditions, today, region.place_choices, region.abroad
        )
        phrase_task = asyncio.create_task(phrase_questions(llm, request.query, rule_questions))
        conditions = resolve_conditions(request, await hints_task)
        if conditions == rule_conditions:
            candidates = rule_candidates
            questions = await phrase_task
        else:
            template_questions, candidates = await _fetch_template_questions(
                connect, conditions, today, region.place_choices, region.abroad
            )
            if _phrasing_key(template_questions) == _phrasing_key(rule_questions):
                questions = _reuse_phrased(template_questions, await phrase_task)
            else:
                phrase_task.cancel()
                questions = await phrase_questions(llm, request.query, template_questions)
    finally:
        pending = [task for task in (hints_task, phrase_task) if task is not None]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    policy_ids = _policy_ids(candidates)

    async with connect() as conn:
        created = (
            await conn.execute(
                insert(SESSIONS)
                .values(
                    as_of=today,
                    query=request.query,
                    conditions=conditions.model_dump(mode="json"),
                    questions=[question.model_dump(mode="json") for question in questions],
                    initial_policy_ids=policy_ids,
                )
                .returning(SESSIONS.c.id, SESSIONS.c.expires_at)
            )
        ).one()
    return SessionResponse(
        session_id=created.id,
        expires_at=created.expires_at,
        query=request.query,
        questions=questions,
        answers=[],
        candidates=candidates,
    )


async def load_session(conn: AsyncConnection, session_id: uuid.UUID) -> Mapping[str, Any]:
    row = (
        (
            await conn.execute(
                select(SESSIONS).where(
                    SESSIONS.c.id == session_id, SESSIONS.c.expires_at > func.now()
                )
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise SessionNotFoundError(str(session_id))
    return row


def _questions(session: Mapping[str, Any]) -> list[Question]:
    return [Question.model_validate(question) for question in session["questions"]]


def _answers(session: Mapping[str, Any]) -> list[Answer]:
    return [Answer.model_validate(answer) for answer in session["answers"] or []]


def session_conditions(session: Mapping[str, Any]) -> AppliedConditions:
    """1차 조건에 저장된 답을 반영한 조건."""
    initial = AppliedConditions.model_validate(session["conditions"])
    return apply_answers(initial, _questions(session), _answers(session))


async def get_session(conn: AsyncConnection, session_id: uuid.UUID) -> SessionResponse:
    session = await load_session(conn, session_id)
    questions = _questions(session)
    answers = _answers(session)
    conditions = session_conditions(session)
    return SessionResponse(
        session_id=session["id"],
        expires_at=session["expires_at"],
        query=session["query"],
        questions=questions,
        answers=answers,
        candidates=await search_candidates(conn, conditions, session["as_of"]),
    )


async def delete_old_sessions(conn: AsyncConnection, retention: timedelta) -> int:
    """생성 후 보관 기간이 지난 세션을 지운다. 만료(24시간)와 달리 분석 데이터까지 없앤다."""
    result = await conn.execute(
        delete(SESSIONS).where(SESSIONS.c.created_at < func.now() - retention)
    )
    return result.rowcount


async def answer_session(
    conn: AsyncConnection, session_id: uuid.UUID, request: AnswerRequest
) -> SessionResponse:
    """답은 1차 조건에 다시 반영하므로, 같은 세션에 다시 내면 이전 답을 덮어쓴다.

    후보가 바뀌므로 선정 사유 캐시를 비우고, 답변 리비전을 올려 진행 중이던 사유 생성이
    이전 답 기준 결과를 캐시에 쓰지 못하게 한다.
    """
    session = await load_session(conn, session_id)
    questions = _questions(session)
    initial = AppliedConditions.model_validate(session["conditions"])
    conditions = apply_answers(initial, questions, request.answers)
    candidates = await search_candidates(conn, conditions, session["as_of"])
    await conn.execute(
        update(SESSIONS)
        .where(SESSIONS.c.id == session_id)
        .values(
            answers=[answer.model_dump(mode="json") for answer in request.answers],
            final_policy_ids=_policy_ids(candidates),
            answers_revision=SESSIONS.c.answers_revision + 1,
            recommendations=None,
        )
    )
    return SessionResponse(
        session_id=session["id"],
        expires_at=session["expires_at"],
        query=session["query"],
        questions=questions,
        answers=request.answers,
        candidates=candidates,
    )
