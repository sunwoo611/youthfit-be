"""질의 해석 성능 측정. 규칙만(기본) 또는 규칙+LLM(`--llm`)을 기대값과 비교한다.

실행: PYTHONPATH=. uv run python scripts/measure_query_hints.py \
[--llm] [--repeat N] [--set dev|holdout]
질의·기대값은 scripts/query_hint_cases.py. holdout 은 프롬프트를 고친 뒤 최종 확인에만 쓴다.
기대값 None 은 "추출하지 않아야 함"이다. interests 는 기대 집합과 정확히 같아야 맞다.
--llm 은 .env 의 키로 질의 수 x N 번 호출한다. 지연은 해석 호출 1회의 시간이고,
세션 생성에서는 이 시간이 질문 문구화 앞에 순차로 더해진다.
"""

import argparse
import asyncio
import logging
import statistics
from typing import Any

from pydantic import BaseModel

from app.api.deps import get_llm_client
from app.llm.client import Usage
from app.services.query_hints import QueryHints, extract_hints, merge_llm_hints
from app.services.query_interpretation import interpret_query
from scripts.query_hint_cases import DEV_CASES, HOLDOUT_CASES, Case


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


class DropCounter(logging.Handler):
    """서버가 근거 구절 없음으로 버린 값의 수와 메시지."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.count = 0
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if "근거 구절이 질의에 없어 버림" in message:
            self.count += 1
            self.messages.append(message)


async def main(cases: list[Case], use_llm: bool, repeat: int) -> None:
    total = len(cases)
    rule_hits = dict.fromkeys(FIELDS, 0)
    rule_miss: list[str] = []
    for case in cases:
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
    drops = DropCounter()
    interpretation_logger = logging.getLogger("app.services.query_interpretation")
    interpretation_logger.setLevel(logging.INFO)
    interpretation_logger.addHandler(drops)
    runs: list[dict[str, int]] = []
    answers: dict[str, list[QueryHints | None]] = {case[0]: [] for case in cases}
    for _ in range(repeat):
        hits = dict.fromkeys(FIELDS, 0)
        for case in cases:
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
    print(f"근거 구절이 없어 서버가 버린 값 {drops.count}개 (질의 {total * repeat}회 중)")
    for message in drops.messages:
        print(f"  - {message}")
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
    for case in cases:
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
    parser.add_argument("--set", choices=("dev", "holdout"), default="dev")
    parser.add_argument(
        "--contains",
        help="질의에 이 문자열이 포함된 케이스만 측정(원인 확인용)",
    )
    args = parser.parse_args()
    cases = DEV_CASES if args.set == "dev" else HOLDOUT_CASES
    if args.contains:
        cases = [case for case in cases if args.contains in case[0]]
        if not cases:
            raise SystemExit(f"--contains={args.contains!r} 에 맞는 질의가 없다")
    asyncio.run(main(cases, args.llm, args.repeat))
