"""질의 해석 성능 측정. 규칙만(기본) 또는 규칙+LLM(`--llm`)을 기대값과 비교한다. 기대값은 초안이다.

실행: PYTHONPATH=. uv run python scripts/measure_query_hints.py [--llm] [--repeat N]
기대값 None 은 "추출하지 않아야 함"이다. interests 는 기대 집합과 정확히 같아야 맞다.
--llm 은 .env 의 키로 질의 수 x N 번 호출한다. 지연은 해석 호출 1회의 시간이고,
세션 생성에서는 이 시간이 질문 문구화 앞에 순차로 더해진다.
"""

import argparse
import asyncio
import statistics
from typing import Any

from pydantic import BaseModel

from app.api.deps import get_llm_client
from app.llm.client import Usage
from app.schemas.candidates import EmploymentStatus as E
from app.schemas.candidates import Interest as I
from app.services.query_hints import QueryHints, extract_hints, merge_llm_hints
from app.services.query_interpretation import interpret_query

# (질의, 나이, 시도코드, 취업상태, 관심분야)
CASES: list[tuple[str, int | None, str | None, E | None, set[I]]] = [
    ("서울 사는 25살 취준생인데 월세 지원 알아보고 싶어요", 25, "11", E.UNEMPLOYED, {I.HOUSING}),
    ("부산에서 자취하는 27살 직장인, 월세 보조 받을 수 있나요", 27, "26", E.EMPLOYED, {I.HOUSING}),
    ("직장 다니다 그만두고 창업 준비 중이에요", None, None, E.FOUNDER, set()),
    ("회사 퇴사하고 쉬는 중인데 지원금 있나요", None, None, E.UNEMPLOYED, set()),
    ("20대 후반 대구 거주, 전세자금 대출이 필요해요", None, "27", None, {I.HOUSING, I.FINANCE}),
    ("스물다섯인데 취업 준비하면서 쓸 수 있는 지원 있나요", 25, None, E.UNEMPLOYED, {I.JOBS}),
    ("서른 넘은 프리랜서입니다", None, None, E.FREELANCER, set()),
    ("만 31세 경기도 성남 사는 자영업자", 31, "41", E.SELF_EMPLOYED, set()),
    ("경기 광주시에 살아요", None, "41", None, set()),
    ("광주에서 일하는 직장인", None, "12", E.EMPLOYED, set()),
    ("제주 한달살이 말고 제주에 정착하려는 청년", None, "50", None, set()),
    ("대학교 졸업하고 아직 일 구하는 중이에요", None, None, E.UNEMPLOYED, {I.JOBS}),
    ("대학생인데 학자금이랑 생활비가 부담돼요", None, None, None, {I.EDUCATION, I.WELFARE}),
    (
        "직장은 있는데 이직 준비 중, 자격증 학원비 지원받고 싶어요",
        None,
        None,
        E.EMPLOYED,
        {I.EDUCATION},
    ),  # noqa: E501
    ("농사지으려고 귀농했어요, 정착 지원금 알려줘요", None, None, E.FARMER, set()),
    ("취업이 안 돼서 막막해요", None, None, E.UNEMPLOYED, {I.JOBS}),
    ("월세가 너무 비싸서 힘들어요 서울 24세", 24, "11", None, {I.HOUSING}),
    ("인천 살고 무직인데 뭐 받을 수 있어요?", None, "28", E.UNEMPLOYED, set()),
    ("전라남도 거주 취준생 교육 훈련 받고 싶어요", None, "12", E.UNEMPLOYED, {I.EDUCATION, I.JOBS}),
    ("울산 30살 회사원 목돈 마련하고 싶어요", 30, "31", E.EMPLOYED, {I.FINANCE}),
    ("2026년에 지원받을 수 있는 거 찾아요", None, None, None, set()),
    ("나는 건강이 안 좋아서 의료비 지원 궁금해요", None, None, None, {I.WELFARE}),
    ("봉사활동이나 청년 참여 프로그램 하고 싶어요", None, None, None, {I.PARTICIPATION}),
    ("취업은 했는데 주거가 불안해요 세종 28세", 28, "36", E.EMPLOYED, {I.HOUSING}),
    ("창업 지원금이랑 사무실 임대 알아봐요 서울", None, "11", E.FOUNDER, set()),
    ("나이 29, 충남 천안, 구직 활동 중", 29, "44", E.UNEMPLOYED, {I.JOBS}),
    ("지금은 아무 일도 안 하고 쉬고 있어요", None, None, E.UNEMPLOYED, set()),
    ("부모님 집에서 나와 독립하려는 22살", 22, None, None, {I.HOUSING}),
    ("강원도 춘천에서 프리랜서로 일하는 33세", 33, "51", E.FREELANCER, set()),
    ("100세 시대 대비 자산 만들기", None, None, None, {I.FINANCE}),
]


class Recorder:
    """호출마다 Usage 를 모으는 LlmClient 래퍼."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.usages: list[Usage] = []

    async def parse(self, system: str, user: str, schema: type[BaseModel]) -> tuple[Any, Usage]:
        output, usage = await self._inner.parse(system, user, schema)
        self.usages.append(usage)
        return output, usage


def _score(got: QueryHints, case: tuple) -> dict[str, bool]:
    _, age, sido, emp, interests = case
    return {
        "age": got.age == age,
        "sido": got.sido_code == sido,
        "employment": got.employment_status == emp,
        "interests": set(got.interests) == interests,
    }


def _describe(got: QueryHints) -> str:
    return (
        f"취업={got.employment_status.value if got.employment_status else None}"
        f" 관심={sorted(i.value for i in got.interests)}"
    )


FIELDS = ("age", "sido", "employment", "interests")


async def main(use_llm: bool, repeat: int) -> None:
    total = len(CASES)
    rule_hits = dict.fromkeys(FIELDS, 0)
    rule_miss: list[str] = []
    for case in CASES:
        got = extract_hints(case[0])
        checks = _score(got, case)
        for name, ok in checks.items():
            rule_hits[name] += ok
        if not all(checks.values()):
            bad = ", ".join(n for n, ok in checks.items() if not ok)
            rule_miss.append(f"- {case[0]}\n    규칙 틀린 항목: {bad} | {_describe(got)}")
    print(f"질의 {total}건 / 규칙만")
    for name in FIELDS:
        print(f"  {name}: {rule_hits[name]}/{total} ({rule_hits[name] / total:.0%})")
    if not use_llm:
        print(f"\n하나라도 틀린 질의 {len(rule_miss)}건")
        print("\n".join(rule_miss))
        return

    llm = get_llm_client()
    if llm is None:
        raise SystemExit("OPENAI_API_KEY 가 없어 LLM 측정을 할 수 없다")
    recorder = Recorder(llm)
    runs: list[dict[str, int]] = []
    answers: dict[str, list[QueryHints | None]] = {case[0]: [] for case in CASES}
    for _ in range(repeat):
        hits = dict.fromkeys(FIELDS, 0)
        for case in CASES:
            llm_hints = await interpret_query(recorder, case[0])
            answers[case[0]].append(llm_hints)
            merged = merge_llm_hints(extract_hints(case[0]), llm_hints)
            for name, ok in _score(merged, case).items():
                hits[name] += ok
        runs.append(hits)

    print(f"\n규칙+LLM {repeat}회 반복 (정답 수 평균 / 최소~최대)")
    for name in FIELDS:
        values = [run[name] for run in runs]
        mean = statistics.mean(values)
        print(f"  {name}: {mean:.1f}/{total} ({mean / total:.0%}) {min(values)}~{max(values)}")

    failed = sum(1 for results in answers.values() for r in results if r is None)
    print(f"\nLLM 호출 실패(규칙 폴백) {failed}/{total * repeat}")
    latencies = sorted(u.latency_ms for u in recorder.usages)
    if latencies:
        p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))]
        print(
            f"지연 ms: 평균 {statistics.mean(latencies):.0f},"
            f" 중앙 {statistics.median(latencies):.0f},"
            f" p95 {p95}, 최대 {latencies[-1]}"
        )
        print(
            f"토큰: 입력 평균 {statistics.mean(u.input_tokens for u in recorder.usages):.0f},"
            f" 출력 평균 {statistics.mean(u.output_tokens for u in recorder.usages):.0f}"
            f" (모델 {recorder.usages[0].model})"
        )

    print("\n병합 결과가 기대값과 다르거나 반복마다 답이 갈린 질의")
    for case in CASES:
        merged_all = [merge_llm_hints(extract_hints(case[0]), r) for r in answers[case[0]]]
        wrong = [m for m in merged_all if not all(_score(m, case).values())]
        distinct = {(m.employment_status, tuple(sorted(m.interests))) for m in merged_all}
        if wrong or len(distinct) > 1:
            print(f"- {case[0]}")
            print(
                f"    기대: 취업={case[3].value if case[3] else None} "
                f"관심={sorted(i.value for i in case[4])}"
            )
            for m in merged_all:
                print(f"    결과: {_describe(m)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--llm", action="store_true")
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    asyncio.run(main(args.llm, args.repeat))
