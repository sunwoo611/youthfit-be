"""LLM 질의 해석. 폴백·병합 규칙은 단위로, 세션 조건 반영은 resolve_conditions 로 확인한다."""

from typing import Any

from pydantic import BaseModel

from app.llm.client import LlmError, Usage
from app.schemas.candidates import CandidateRequest, EmploymentStatus, Interest
from app.services.candidate_service import resolve_conditions
from app.services.query_hints import QueryHints, extract_hints, merge_llm_hints
from app.services.query_interpretation import (
    MAX_INTERESTS,
    LlmQueryHints,
    interpret_query,
)

USAGE = Usage(model="test", input_tokens=1, output_tokens=1, latency_ms=1)


class FakeLlm:
    def __init__(self, output: LlmQueryHints | None = None, *, error: bool = False) -> None:
        self.output = output
        self.error = error
        self.prompts: list[str] = []

    async def parse(self, system: str, user: str, schema: type[BaseModel]) -> tuple[Any, Usage]:
        self.prompts.append(user)
        if self.error:
            raise LlmError("LLM 호출 실패")
        assert schema is LlmQueryHints
        assert self.output is not None
        return self.output, USAGE


async def test_no_llm_or_blank_query_skips_call():
    llm = FakeLlm(LlmQueryHints(employment_status=None, interests=[]))
    assert await interpret_query(None, "서울 취준생") is None
    for query in (None, "", "   "):
        assert await interpret_query(llm, query) is None
    assert llm.prompts == []


async def test_llm_error_falls_back_to_none():
    assert await interpret_query(FakeLlm(error=True), "회사 퇴사하고 쉬는 중") is None


async def test_returns_hints_with_interest_cap_and_dedupe():
    output = LlmQueryHints(
        employment_status=EmploymentStatus.FOUNDER,
        interests=[
            Interest.HOUSING,
            Interest.HOUSING,
            Interest.JOBS,
            Interest.FINANCE,
            Interest.EDUCATION,
        ],
    )
    hints = await interpret_query(FakeLlm(output), "창업 준비 중이고 월세가 부담돼요")
    assert hints is not None
    assert hints.employment_status is EmploymentStatus.FOUNDER
    assert hints.interests == (Interest.HOUSING, Interest.JOBS, Interest.FINANCE)
    assert len(hints.interests) <= MAX_INTERESTS
    assert hints.age is None
    assert hints.sido_code is None


def test_merge_prefers_llm_for_employment_and_interests_only():
    rules = extract_hints("서울 25살 직장 다니다 그만두고 창업 준비 중, 월세랑 취업")
    assert rules.employment_status is EmploymentStatus.EMPLOYED
    llm = QueryHints(employment_status=EmploymentStatus.FOUNDER, interests=(Interest.HOUSING,))
    merged = merge_llm_hints(rules, llm)
    assert merged.employment_status is EmploymentStatus.FOUNDER
    assert merged.interests == (Interest.HOUSING,)
    assert merged.age == 25
    assert merged.sido_code == "11"


def test_merge_keeps_rule_values_where_llm_is_empty():
    rules = extract_hints("부산 취준생 월세")
    llm = QueryHints(employment_status=None, interests=())
    assert merge_llm_hints(rules, llm) == rules
    assert merge_llm_hints(rules, None) == rules


def test_resolve_conditions_uses_llm_hints_and_keeps_explicit_fields():
    llm = QueryHints(employment_status=EmploymentStatus.UNEMPLOYED, interests=(Interest.HOUSING,))
    conditions = resolve_conditions(CandidateRequest(query="회사 퇴사하고 쉬는 중"), llm)
    assert conditions.employment_status is EmploymentStatus.UNEMPLOYED
    assert conditions.interests == [Interest.HOUSING]
    assert set(conditions.from_query) == {"employment_status", "interests"}

    explicit = resolve_conditions(
        CandidateRequest(
            query="회사 퇴사하고 쉬는 중", employment_status=EmploymentStatus.EMPLOYED
        ),
        llm,
    )
    assert explicit.employment_status is EmploymentStatus.EMPLOYED
    assert "employment_status" not in explicit.from_query
