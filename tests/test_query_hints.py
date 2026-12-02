import pytest

from app.schemas.candidates import CandidateRequest, EmploymentStatus, Interest
from app.services.candidate_service import resolve_conditions
from app.services.query_hints import QueryHints, extract_hints


@pytest.mark.parametrize("query", [None, "", "   "])
def test_empty_query_has_no_hints(query: str | None):
    assert extract_hints(query) == QueryHints()


def test_extracts_region_employment_age_and_interests():
    hints = extract_hints("서울 사는 25살 취준생인데 월세 지원이랑 적금 알아보고 싶어요")
    assert hints.sido_code == "11"
    assert hints.employment_status is EmploymentStatus.UNEMPLOYED
    assert hints.age == 25
    assert set(hints.interests) == {Interest.HOUSING, Interest.JOBS, Interest.FINANCE}


@pytest.mark.parametrize(
    ("query", "sido"),
    [
        ("경기 광주시에 살아요", "41"),
        ("전라남도 거주", "12"),
        ("부산", "26"),
        ("어디 사는지 안 말함", None),
    ],
)
def test_region_keyword(query: str, sido: str | None):
    assert extract_hints(query).sido_code == sido


def test_unique_district_fills_sido_and_sigungu():
    hints = extract_hints("분당에 살아요")
    assert hints.sido_code == "41"
    assert hints.place_choices == ()
    assert hints.abroad is False
    assert set(hints.sigungu_codes) == {"41000", "41130", "41135"}


def test_city_name_without_suffix_fills_parent_city():
    hints = extract_hints("만 31세 경기도 성남 사는 자영업자")
    assert hints.sido_code == "41"
    assert "41135" in hints.sigungu_codes
    assert "41131" in hints.sigungu_codes


def test_gwangju_alone_stays_ambiguous():
    hints = extract_hints("광주에서 일하는 직장인")
    assert hints.sido_code is None
    assert hints.sigungu_codes == ()
    labels = {place.label for place in hints.place_choices}
    assert "전남광주통합특별시" in labels
    assert any("광주시" in label for label in labels)


def test_gyeonggi_gwangju_is_unique():
    hints = extract_hints("경기 광주시에 살아요")
    assert hints.sido_code == "41"
    assert "41610" in hints.sigungu_codes
    assert hints.place_choices == ()


def test_gwangju_metropolitan_name_is_integrated_city():
    hints = extract_hints("광주광역시 거주")
    assert hints.sido_code == "12"
    assert hints.place_choices == ()


def test_resolve_conditions_fills_unique_district():
    conditions = resolve_conditions(CandidateRequest(query="분당구에 살아요"))
    assert conditions.sido_code == "41"
    assert "41135" in conditions.sigungu_codes
    assert {"sido_code", "sigungu_codes"} <= set(conditions.from_query)


def test_abroad_skips_domestic_region_but_foreigner_does_not():
    abroad = extract_hints("외국에 살아요")
    assert abroad.sido_code is None
    assert abroad.abroad is True
    assert abroad.place_choices == ()
    foreigner = extract_hints("외국인 유학생인데 서울에 살아요")
    assert foreigner.sido_code == "11"
    assert foreigner.abroad is False


@pytest.mark.parametrize(
    ("query", "age"),
    [("만 29세 재직자", 29), ("서른 넘은 31세", 31), ("2026년에 지원", None), ("100세", None)],
)
def test_age(query: str, age: int | None):
    assert extract_hints(query).age == age


@pytest.mark.parametrize(
    ("query", "age"),
    [
        ("스물다섯인데 취업 준비 중", 25),
        ("스물한 살 대학생", 21),
        ("스무 살이에요", 20),
        ("서른 살 직장인", 30),
        ("나이 29, 충남 천안", 29),
        ("나이: 31", 31),
        ("서른 넘은 프리랜서입니다", None),
        ("스물 정도", None),
        ("스무 명이 모이는 모임", None),
    ],
)
def test_age_korean_and_labeled(query: str, age: int | None):
    assert extract_hints(query).age == age


def test_employment_first_mention_wins():
    hints = extract_hints("직장 다니다 그만두고 창업 준비 중")
    assert hints.employment_status is EmploymentStatus.EMPLOYED


def test_place_name_inside_a_word_is_ignored():
    hints = extract_hints("회사 퇴사하고 쉬는 중")
    assert hints.sido_code is None
    assert hints.place_choices == ()


@pytest.mark.parametrize(
    ("query", "sido", "code"),
    [
        ("강남구에 살아요", "11", "11680"),
        ("해운대구 거주", "26", "26350"),
        ("청주에서 자취해요", "43", "43110"),
        ("제주시 청년", "50", "50110"),
        ("서귀포에 살아요", "50", "50130"),
        ("세종에 살아요", "36", None),
        ("인천 살아", "28", None),
        ("화성시에 살아요", "41", "41590"),
        ("일산동구", "41", "41285"),
        ("수원 영통구에 살아요", "41", "41117"),
        ("부산 중구", "26", "26110"),
        ("서울 중구", "11", "11140"),
        ("강원 고성", "51", "51820"),
        ("경남 고성군", "48", "48820"),
        ("서울특별시에 살아요", "11", None),
        ("전남에 살아요", "12", None),
    ],
)
def test_unique_place_names_across_regions(query: str, sido: str, code: str | None):
    hints = extract_hints(query)
    assert hints.sido_code == sido
    assert hints.place_choices == ()
    assert hints.abroad is False
    if code is None:
        assert hints.sigungu_codes == ()
    else:
        assert code in hints.sigungu_codes


def test_specific_district_does_not_include_sibling_gu():
    hints = extract_hints("수원 영통구에 살아요")
    assert "41117" in hints.sigungu_codes
    assert "41111" not in hints.sigungu_codes


@pytest.mark.parametrize(
    ("query", "labels"),
    [
        ("중구에 살아요", {"서울특별시 중구", "부산광역시 중구", "대구광역시 중구"}),
        ("고성에 살아요", {"강원특별자치도 고성군", "경상남도 고성군"}),
        ("서울이랑 부산 둘 다 알아봐", {"서울특별시", "부산광역시"}),
    ],
)
def test_ambiguous_place_names(query: str, labels: set[str]):
    hints = extract_hints(query)
    assert hints.sido_code is None
    assert hints.sigungu_codes == ()
    assert labels <= {place.label for place in hints.place_choices}


@pytest.mark.parametrize("query", ["제주에 정착하려는 청년", "제주에서 카페 창업"])
def test_jeju_alias_is_the_province_not_jeju_city(query: str):
    hints = extract_hints(query)
    assert hints.sido_code == "50"
    assert hints.sigungu_codes == ()
    assert hints.place_choices == ()


@pytest.mark.parametrize("stem", ["동안", "동남", "서북", "상당", "수정", "청원", "소사"])
def test_common_district_stems_are_not_places(stem: str):
    hints = extract_hints(stem)
    assert hints.sido_code is None
    assert hints.sigungu_codes == ()
    assert hints.place_choices == ()


def test_resting_duration_is_not_dongan_gu():
    hints = extract_hints("쉬는 동안")
    assert hints.sido_code is None
    assert hints.sigungu_codes == ()
    assert hints.place_choices == ()


def test_dongan_gu_full_name_still_matches():
    hints = extract_hints("동안구에 살아요")
    assert hints.sido_code == "41"
    assert hints.place_choices == ()
    assert "41173" in hints.sigungu_codes


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ("영통에 살아요", "41117"),
        ("일산동에 살아요", "41285"),
        ("수지에 살아요", "41465"),
    ],
)
def test_kept_district_stems(query: str, code: str):
    hints = extract_hints(query)
    assert hints.sido_code == "41"
    assert hints.place_choices == ()
    assert code in hints.sigungu_codes


@pytest.mark.parametrize(
    ("query", "sido", "code"),
    [
        ("서울시", "11", None),
        ("세종시", "36", None),
        ("서울시민", "11", None),
        ("서울청년", "11", None),
        ("수원시청", "41", "41110"),
        ("분당구청", "41", "41135"),
        ("서울에서", "11", None),
        ("서울 사는", "11", None),
        ("서울특별시", "11", None),
    ],
)
def test_admin_suffix_bounds_place_name(query: str, sido: str, code: str | None):
    hints = extract_hints(query)
    assert hints.sido_code == sido
    assert hints.place_choices == ()
    if code is None:
        assert hints.sigungu_codes == ()
    else:
        assert code in hints.sigungu_codes


@pytest.mark.parametrize(
    "query",
    [
        "이천만원",
        "이천만 원",
        "이천원",
        "이천명",
        "사천만원",
        "사천만 원",
        "사천원",
        "사천명",
    ],
)
def test_icheon_sacheon_counts_are_not_places(query: str):
    hints = extract_hints(query)
    assert hints.sido_code is None
    assert hints.sigungu_codes == ()
    assert hints.place_choices == ()


@pytest.mark.parametrize(
    ("query", "sido", "code"),
    [("이천에 살아요", "41", "41500"), ("사천시", "48", "48240")],
)
def test_icheon_and_sacheon_city_names_stay(query: str, sido: str, code: str):
    hints = extract_hints(query)
    assert hints.sido_code == sido
    assert hints.place_choices == ()
    assert code in hints.sigungu_codes


@pytest.mark.parametrize("query", ["외국에 살아요", "해외에 거주해요", "국외에서 지내고 있어요"])
def test_abroad_phrases_skip_region(query: str):
    hints = extract_hints(query)
    assert hints.abroad is True
    assert hints.sido_code is None
    assert hints.place_choices == ()


def test_explicit_sido_is_not_replaced_by_a_different_place():
    conditions = resolve_conditions(CandidateRequest(query="분당구에 살아요", sido_code="11"))
    assert conditions.sido_code == "11"
    assert conditions.sigungu_codes == []
    assert "sido_code" not in conditions.from_query
