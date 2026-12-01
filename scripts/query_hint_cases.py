"""질의 해석 측정용 질의와 기대값.

DEV_CASES: 프롬프트·규칙을 고칠 때 보는 질의. 실패 사례를 보고 고쳐도 된다.
HOLDOUT_CASES: 고정된 검증용. 프롬프트를 고칠 때 **결과를 보지 않고**, 변경이 끝난 뒤에만 돌린다.
  여기서 나온 실패를 보고 프롬프트를 고치면 검증용이 아니게 되므로, 그러면 새 질의로 교체한다.

기대값 기준(2026-12-01 확정):
- 관심분야는 사용자가 지원받고 싶다고 **직접 말한 분야**만. 분야를 말하지 않고 구직·취업·창업
  준비 중이라고만 하면 jobs 하나. 모호한 말("지원금", "정착")에서는 추정하지 않는다.
- 창업은 jobs(창업 정책 340건 중 310건이 일자리 분류, 주거 4건). 사무실·점포는 housing 이 아니다.
- 취업상태·관심분야가 없으면 None / 빈 집합이 정답이다.
"""

# ruff: noqa: E501  (질의 한 줄에 기대값 한 줄을 두는 데이터 표)
from app.schemas.candidates import EmploymentStatus as E
from app.schemas.candidates import Interest as I

# (질의, 나이, 시도코드, 취업상태, 관심분야)
Case = tuple[str, int | None, str | None, E | None, set[I]]

DEV_CASES: list[Case] = [
    ("서울 사는 25살 취준생인데 월세 지원 알아보고 싶어요", 25, "11", E.UNEMPLOYED, {I.HOUSING}),
    ("부산에서 자취하는 27살 직장인, 월세 보조 받을 수 있나요", 27, "26", E.EMPLOYED, {I.HOUSING}),
    ("직장 다니다 그만두고 창업 준비 중이에요", None, None, E.FOUNDER, {I.JOBS}),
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
    ),
    ("농사지으려고 귀농했어요, 정착 지원금 알려줘요", None, None, E.FARMER, set()),
    ("취업이 안 돼서 막막해요", None, None, E.UNEMPLOYED, {I.JOBS}),
    ("월세가 너무 비싸서 힘들어요 서울 24세", 24, "11", None, {I.HOUSING}),
    ("인천 살고 무직인데 뭐 받을 수 있어요?", None, "28", E.UNEMPLOYED, set()),
    ("전라남도 거주 취준생 교육 훈련 받고 싶어요", None, "12", E.UNEMPLOYED, {I.EDUCATION}),
    ("울산 30살 회사원 목돈 마련하고 싶어요", 30, "31", E.EMPLOYED, {I.FINANCE}),
    ("2026년에 지원받을 수 있는 거 찾아요", None, None, None, set()),
    ("나는 건강이 안 좋아서 의료비 지원 궁금해요", None, None, None, {I.WELFARE}),
    ("봉사활동이나 청년 참여 프로그램 하고 싶어요", None, None, None, {I.PARTICIPATION}),
    ("취업은 했는데 주거가 불안해요 세종 28세", 28, "36", E.EMPLOYED, {I.HOUSING}),
    ("창업 지원금이랑 사무실 임대 알아봐요 서울", None, "11", E.FOUNDER, {I.JOBS}),
    ("나이 29, 충남 천안, 구직 활동 중", 29, "44", E.UNEMPLOYED, {I.JOBS}),
    ("지금은 아무 일도 안 하고 쉬고 있어요", None, None, E.UNEMPLOYED, set()),
    ("부모님 집에서 나와 독립하려는 22살", 22, None, None, {I.HOUSING}),
    ("강원도 춘천에서 프리랜서로 일하는 33세", 33, "51", E.FREELANCER, set()),
    ("100세 시대 대비 자산 만들기", None, None, None, {I.FINANCE}),
]

HOLDOUT_CASES: list[Case] = [
    (
        "인천 사는 28살 프리랜서 디자이너인데 건강보험료가 부담돼요",
        28,
        "28",
        E.FREELANCER,
        {I.WELFARE},
    ),
    (
        "작년에 회사 그만두고 지금은 쉬고 있어요. 다시 일 구하려고요",
        None,
        None,
        E.UNEMPLOYED,
        {I.JOBS},
    ),
    (
        "대학원 다니는 30살인데 학자금 대출 이자 줄이고 싶어요",
        30,
        None,
        None,
        {I.EDUCATION, I.FINANCE},
    ),
    ("경북 영주에서 농사 짓는 34세 청년농업인", 34, "47", E.FARMER, set()),
    ("제주에서 카페 창업하려고 준비 중인 29살", 29, "50", E.FOUNDER, {I.JOBS}),
    ("회사 다니면서 퇴근 후 자격증 따고 싶은데 지원 있나요", None, None, E.EMPLOYED, {I.EDUCATION}),
    ("울산 거주 중이고 보증금 마련이 어려워요", None, "31", None, {I.HOUSING}),
    ("부산에서 일용직으로 일하는 32살, 생활비가 빠듯해요", 32, "26", E.DAY_LABORER, {I.WELFARE}),
    (
        "강원 원주 사는데 청년 모임이나 동아리 활동 지원 받고 싶어요",
        None,
        "51",
        None,
        {I.PARTICIPATION},
    ),
    ("전북에서 계약직으로 일하는 27살 월세 지원 궁금해요", 27, "52", E.SHORT_TERM, {I.HOUSING}),
    ("요즘 너무 힘들어서 아무것도 하기 싫어요", None, None, None, set()),
    ("지원금 좀 알려주세요", None, None, None, set()),
    ("서른 살이고 대구 살아요. 무직이에요", 30, "27", E.UNEMPLOYED, set()),
    (
        "광주광역시 거주 취업준비생입니다. 면접 정장 대여 같은 거 있나요",
        None,
        "12",
        E.UNEMPLOYED,
        {I.JOBS},
    ),
    ("회사 막 입사했는데 사회초년생 목돈 모으는 상품 있나요", None, None, E.EMPLOYED, {I.FINANCE}),
    (
        "충북 청주에서 자취해요. 월세랑 생활비 지원 둘 다 궁금해요",
        None,
        "43",
        None,
        {I.HOUSING, I.WELFARE},
    ),
    ("창업했는데 매출이 없어서 대출 필요해요", None, None, E.FOUNDER, {I.FINANCE}),
    ("사업자 내고 일하는 35살 자영업자, 폐업 위기라 지원 찾아요", 35, None, E.SELF_EMPLOYED, set()),
    ("경기 수원에 사는 22살 대학생, 해외 교환학생 지원 알아봐요", 22, "41", None, {I.EDUCATION}),
    ("퇴사했는데 실업급여 말고 받을 수 있는 거 있을까요", None, None, E.UNEMPLOYED, set()),
    (
        "세종시 24살 취준생, 월세 보증금 대출 알아보는 중",
        24,
        "36",
        E.UNEMPLOYED,
        {I.HOUSING, I.FINANCE},
    ),
    (
        "지금 일하고 있지만 이직 준비 중이라 직무교육 받고 싶어요",
        None,
        None,
        E.EMPLOYED,
        {I.EDUCATION},
    ),
    ("신혼부부 전세대출 알아보고 있어요", None, None, None, {I.HOUSING, I.FINANCE}),
    ("20대 중반 서울 거주 대학생 월세 힘들어요", None, "11", None, {I.HOUSING}),
]
