"""추천 순서 호출의 지연·토큰을 고정 질의로 재는 골격.

실행: uv run python -m scripts.measure_rerank
OPENAI_API_KEY 와 DATABASE_URL 이 있을 때만 동작한다. 없으면 측정하지 않고 끝낸다.
세션은 잰 뒤 삭제한다. 답은 제출하지 않고, 세션 생성 LLM(질의 해석·문구화)은 끈다.
질의는 scripts/rerank_queries.py. 정책 순서는 찍지 않는다.
나중에 순서를 보더라도 그 결과로 프롬프트를 고치지 않는다.
이 스크립트는 구현 통과 조건이 아니다. 첫 실측은 docs/journal/2026-12-04-rerank-measurement.md.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel
from sqlalchemy import delete

from app.api.deps import get_db_connector, get_llm_client
from app.core.config import get_settings
from app.llm.client import Usage
from app.models import QuestionSession
from app.schemas.sessions import SessionCreateRequest
from app.services import recommendation_service as svc
from app.services.session_service import create_session
from scripts.rerank_queries import QUERIES

KST = timezone(timedelta(hours=9))


class Meter:
    """순서 호출(LlmRank)과 사유 호출(LlmReasons)의 Usage 를 구분해서 모은다."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls: list[tuple[str, Usage]] = []

    async def parse(
        self, system: str, user: str, schema: type[BaseModel]
    ) -> tuple[Any, Usage]:
        output, usage = await self.inner.parse(system, user, schema)
        self.calls.append((schema.__name__, usage))
        return output, usage


def _missing_env() -> str | None:
    settings = get_settings()
    missing = [
        name
        for name, value in (
            ("DATABASE_URL", settings.database_url),
            ("OPENAI_API_KEY", settings.openai_api_key),
        )
        if not value
    ]
    if not missing:
        return None
    return ", ".join(missing)


def _format_call(usage: Usage) -> str:
    return (
        f"입력 {usage.input_tokens} / 출력 {usage.output_tokens} / 지연 {usage.latency_ms}ms"
    )


async def measure() -> None:
    missing = _missing_env()
    if missing:
        print(f"측정 안 함 ({missing} 없음). 추천 순서 실측은 측정 전.")
        return

    connect = get_db_connector()
    llm = get_llm_client()
    if llm is None:
        print("측정 안 함 (LLM 클라이언트 없음). 추천 순서 실측은 측정 전.")
        return
    meter = Meter(llm)
    today = datetime.now(KST).date()
    for query in QUERIES:
        created = await create_session(
            connect, None, SessionCreateRequest(query=query), today
        )
        meter.calls.clear()
        try:
            response = await svc.recommend(connect, meter, created.session_id)
        finally:
            async with connect() as conn:
                await conn.execute(
                    delete(QuestionSession.__table__).where(
                        QuestionSession.__table__.c.id == created.session_id
                    )
                )
        by_schema = {name: usage for name, usage in meter.calls}
        rank = by_schema.get(svc.LlmRank.__name__)
        reason = by_schema.get(svc.LlmReasons.__name__)
        print(query)
        print(f"  순서: {_format_call(rank) if rank else '호출 없음'}")
        print(f"  사유: {_format_call(reason) if reason else '호출 없음'}")
        print(f"  응답 {len(response.items)}건")


if __name__ == "__main__":
    asyncio.run(measure())
