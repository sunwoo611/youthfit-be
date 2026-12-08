# AGENTS.md — YouthFit Backend

## 프로젝트

청핏(YouthFit): 자연어 한 문장 → LLM 역질문(3~5개 칩) → 청년 정책 지원금 추천(근거·공식 URL). 적금은 제외(`docs/decisions/010-policy-only-scope.md`).
이 저장소는 백엔드(FastAPI + PostgreSQL). 프론트엔드는 별도(Next.js).

## 아키텍처 요약

1. 일 1회 배치로 온통청년 API → PostgreSQL 미러링 (요청 시 외부 호출 없음)
2. 자연어 → 1차 키워드 → SQL 룰 필터로 정책 후보군(30~50)
3. 후보를 가르는 자격 변수(서버) → 역질문 JSON; `text`만 LLM 문구화(실패 시 템플릿)
4. 답변으로 후보 확정 → LLM이 DB 메타데이터 기반 선정 사유 서술, URL은 DB 값만 사용

자세한 내용: `docs/architecture.md`, `docs/decisions/`.

## 명령어

```powershell
uv sync
docker compose up -d
uv run uvicorn app.main:app --reload
uv run pytest
uv run ruff check .
```

## 작업 규칙

- 한국어로 응답한다.
- Python은 항상 `uv run`으로 실행한다.
- 기술 결정·트러블슈팅·성과는 `docs/`에 기록한다. 세부 규칙은 `.cursor/rules/youthfit-docs.mdc`.
- 비밀값은 `.env`에만 두고 커밋하지 않는다.
- LLM 출력의 URL·자격 조건은 신뢰하지 않고 DB 값과 대조한다.

## 현재 상태

2차 Build 완료: Alembic 스키마, 온통청년 일 배치 적재, 품질 리포트, 1차 룰 필터 `POST /v1/candidates`.
3차 완료: 역질문 세션(`/v1/sessions`, 기대 제거율 변수·템플릿 질문·답변 재필터, `docs/decisions/008-question-variable-selection.md`), LLM 질문 문구화(`app/services/question_phrasing.py`, 세션 생성 시 `text`만·템플릿 폴백, `docs/decisions/012-llm-question-phrasing.md`), LLM 선정 사유(`POST /v1/sessions/{id}/recommendations`, `docs/decisions/011-llm-recommendation-reason.md`, A~D 실측 `docs/journal/2026-11-13-llm-reason.md`).
적금 제거 완료(2026-11-13): `docs/decisions/010-policy-only-scope.md`.
가짜 전국 필터·시도 고정 역질문(2026-11-20): `docs/decisions/013-fake-national-and-sido-question.md`.
테스트는 키 없이 가짜 LLM으로 돈다.
프롬프트 경량화 완료(2026-11-24): 선정 사유 입력 토큰 -10.5%, 측정 `scripts/measure_reason_prompt.py`, `docs/decisions/015-reason-prompt-slimming.md`, `docs/journal/2026-11-24-prompt-slimming.md`.
광역 기관 가짜 전국 확장 완료(2026-11-28): 기관명에 시도명이 있으면 전국 zip이어도 지역 한정, `docs/decisions/016-metro-org-fake-national.md`.
가구 전용 제목 미혼 제외(2026-11-28): `docs/decisions/017-family-only-title-single-filter.md`.
LLM 질의 해석(2026-11-28): 세션 생성 시 취업상태·관심분야를 LLM이 enum으로 추출해 규칙과 병합(30건×3회 취업상태 80→100%·관심분야 83→89%, 지연 약 +1초, 낙관적 수치), 측정 `scripts/measure_query_hints.py --llm`, `docs/decisions/018-llm-query-interpretation.md`, `docs/journal/2026-11-28-query-interpretation.md`.
질의 해석 근거 구절 검증·평가 세트 분리(2026-12-01): LLM이 값마다 원문 근거 구절을 내고 서버가 검증, 개발용 30건·검증용 24건 분리(검증용 취업상태 67→100%·관심분야 75→86%), `docs/decisions/019-query-interpretation-evidence.md`, `docs/journal/2026-12-01-query-interpretation-evidence.md`.
세션 생성 지연(2026-12-01): 해석과 문구화를 동시에 시작해 같은 시간대 A/B 중앙값 3.1→1.9초(-38%), 해석 뒤 질문이 달라지면 문구화를 다시 함(31%), `docs/decisions/020-concurrent-interpretation-and-phrasing.md`. 019의 "근거 구절 때문에 느려졌다"는 해석은 020에서 정정.
취업상태 근거 탈락(2026-12-01): `"취업이 안 돼서…"`는 `unemployed`+빈 evidence로 버려지던 것을 `{status, evidence}` 묶음으로 고쳐 개발용 탈락 4→0·취업상태 97→100%, `docs/decisions/021-nested-employment-evidence.md`, `docs/journal/2026-12-01-employment-evidence-drop.md`.
지역 지명 확정(2026-12-01): 시·군·구 이름이 하나면 시도·시군구를 채우고, 광주처럼 겹치면 `place` 질문만, 외국 거주는 국내 시도 질문을 생략, `docs/decisions/022-place-name-resolution.md`.
추천 상위 순서 재배열(2026-12-04): SQL 상위 50건을 문장 관련도 순열로 다시 매김(실패 시 SQL 순서, 후보 축소 없음). 성공한 순서는 `sessions.recommendations` JSONB. 응답 필드는 그대로, `docs/decisions/023-recommendation-rerank.md`. 고정 질의 8개·답 없음·1회 실측은 순서·사유 합 중앙 7.8초(실패 0/8), `docs/journal/2026-12-04-rerank-measurement.md`.
순서 프롬프트가 지원 형태를 반영(2026-12-08): 나이·지역·취업 상태만 있으면 입력 순서 유지, 지원금·돈·현금은 분야 단어 없이도 재배열. 관심분야 필터와 SQL 정렬은 그대로. `docs/decisions/024-benefit-form-rerank.md`. 고정 질의 8개·답 없음·1회에서 상위 5건이 SQL과 다른 질의는 7/8, `docs/journal/2026-12-08-benefit-form-rerank.md`. 이 순서로 프롬프트를 고치지 않는다.
다음: FE 연동(9주차).
