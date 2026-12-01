"""세션 생성: 질의 해석과 질문 문구화를 동시에 시작하고, 필요할 때만 문구화를 다시 한다."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.database import ConnectionFactory
from app.llm.client import LlmError, Usage
from app.schemas.candidates import EmploymentStatus, Interest
from app.schemas.sessions import SessionCreateRequest
from app.services.query_interpretation import LlmInterest, LlmQueryHints
from app.services.question_phrasing import LlmPhrasedQuestion, LlmPhrasedQuestions
from app.services.session_service import create_session
from tests.test_candidates import TODAY
from tests.test_sessions import QUERY, _insert_mixed

USAGE = Usage(model="test", input_tokens=1, output_tokens=1, latency_ms=1)


def _connect(conn: AsyncConnection) -> ConnectionFactory:
    @asynccontextmanager
    async def connect() -> AsyncIterator[AsyncConnection]:
        yield conn

    return connect


class OrderedLlm:
    """해석 호출은 문구화가 시작될 때까지 기다린다. 동시에 시작하지 않으면 시간 초과로 실패한다."""

    def __init__(
        self,
        hints: LlmQueryHints | None = None,
        *,
        interpret_error: bool = False,
        wait_for_phrasing: bool = True,
    ) -> None:
        self.hints = hints or LlmQueryHints(
            employment_evidence="", employment_status=None, interests=[]
        )
        self.interpret_error = interpret_error
        self.wait_for_phrasing = wait_for_phrasing
        self.phrasing_started = asyncio.Event()
        self.phrase_calls = 0

    async def parse(self, system: str, user: str, schema: type[BaseModel]) -> tuple[Any, Usage]:
        if schema is LlmQueryHints:
            if self.wait_for_phrasing:
                await asyncio.wait_for(self.phrasing_started.wait(), timeout=2)
            if self.interpret_error:
                raise LlmError("해석 실패")
            return self.hints, USAGE
        assert schema is LlmPhrasedQuestions
        self.phrase_calls += 1
        self.phrasing_started.set()
        payload = json.loads(user)
        items = [
            LlmPhrasedQuestion(id=question["id"], text=f"다듬은 {question['variable']}?")
            for question in payload["questions"]
        ]
        return LlmPhrasedQuestions(items=items), USAGE


async def test_phrasing_starts_while_interpretation_is_pending(db_conn: AsyncConnection):
    await _insert_mixed(db_conn)
    llm = OrderedLlm()
    created = await create_session(_connect(db_conn), llm, SessionCreateRequest(query=QUERY), TODAY)
    assert llm.phrase_calls == 1
    assert created.questions
    assert all(question.text.startswith("다듬은 ") for question in created.questions)


async def test_interpretation_failure_still_uses_the_early_phrasing(db_conn: AsyncConnection):
    await _insert_mixed(db_conn)
    llm = OrderedLlm(interpret_error=True)
    created = await create_session(_connect(db_conn), llm, SessionCreateRequest(query=QUERY), TODAY)
    assert llm.phrase_calls == 1
    assert all(question.text.startswith("다듬은 ") for question in created.questions)


async def test_changed_conditions_reuse_phrasing_when_questions_match(db_conn: AsyncConnection):
    await _insert_mixed(db_conn)
    hints = LlmQueryHints(
        employment_evidence="취준생",
        employment_status=EmploymentStatus.EMPLOYED,
        interests=[],
    )
    llm = OrderedLlm(hints)
    created = await create_session(_connect(db_conn), llm, SessionCreateRequest(query=QUERY), TODAY)
    # 조건이 바뀌어도(취준생 → 재직) 문구화에 들어가는 질문이 같으면 문구화는 한 번이다.
    assert created.candidates.conditions.employment_status is EmploymentStatus.EMPLOYED
    assert created.questions
    assert llm.phrase_calls == 1
    assert all(question.text.startswith("다듬은 ") for question in created.questions)


async def test_changed_questions_are_not_stale(db_conn: AsyncConnection):
    await _insert_mixed(db_conn)
    # 관심분야를 housing 으로 바꾸면 시험용 정책(주거 분류 없음)이 모두 빠져 질문이 사라진다.
    # 규칙 조건으로 먼저 문구화한 결과가 새어 나오면 안 된다.
    hints = LlmQueryHints(
        employment_evidence="",
        employment_status=None,
        interests=[LlmInterest(interest=Interest.HOUSING, evidence="취준생")],
    )
    llm = OrderedLlm(hints)
    created = await create_session(_connect(db_conn), llm, SessionCreateRequest(query=QUERY), TODAY)
    assert created.candidates.conditions.interests == [Interest.HOUSING]
    assert created.questions == []
    assert created.candidates.policies.total == 0


async def test_no_llm_makes_no_calls_and_keeps_template(db_conn: AsyncConnection):
    await _insert_mixed(db_conn)
    created = await create_session(
        _connect(db_conn), None, SessionCreateRequest(query=QUERY), TODAY
    )
    assert created.questions
    assert not any(question.text.startswith("다듬은 ") for question in created.questions)
