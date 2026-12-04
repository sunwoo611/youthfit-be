import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Date, DateTime, Index, Integer, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class QuestionSession(Base):
    """역질문 세션. 1차 조건·질문·답변과 후보 ID를 남겨 재조회와 알파 테스트 분석에 쓴다."""

    __tablename__ = "sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now() + interval '24 hours'"),
        nullable=False,
    )
    # 재조회도 생성 시점 기준일로 해야 답변 전후 후보가 같은 날짜 기준으로 비교된다
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    conditions: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    questions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    answers: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    initial_policy_ids: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default="{}"
    )
    final_policy_ids: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default="{}"
    )
    # 답을 낼 때마다 1 올린다. 선정 사유는 읽은 시점의 값과 같을 때만 캐시에 쓴다.
    answers_revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # 추천 캐시. 예전 형식은 사유 목록이고, 새 형식은 {"order", "reasons"} 객체다.
    # order 는 순서 호출이 성공했을 때만 남고, 정책 카드는 매번 DB 값으로 만든다.
    # 답을 다시 내면 후보가 바뀌므로 비운다. None 은 JSON null 이 아닌 SQL NULL 로 쓴다.
    recommendations: Mapped[list[dict[str, Any]] | dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True)
    )

    __table_args__ = (Index("ix_sessions_expires_at", "expires_at"),)
