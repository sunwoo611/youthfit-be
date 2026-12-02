"""자연어 질의에서 지역·취업상태·나이·관심분야를 규칙 사전으로 보조 추출한다. LLM 은 쓰지 않는다.

지역은 시도 키워드와 시·군·구 이름표를 함께 본다. 하나로 정해지면 시도(와 시군구)를 채우고,
같은 이름이 둘 이상이면 후보를 남겨 역질문으로 고른다. 외국 거주는 국내 지역이 없을 때 표시한다.
"""

import re
from dataclasses import dataclass, replace
from typing import TypeVar

from app.ingest import codes, sigungu
from app.schemas.candidates import EmploymentStatus, Interest

_V = TypeVar("_V")

# "경기 광주"처럼 여러 지역이 나오면 문장에서 먼저 나온 것을 쓴다.
SIDO_KEYWORDS: dict[str, str] = {
    "서울": "11",
    "경기": "41",
    "인천": "28",
    "부산": "26",
    "대구": "27",
    "광주": "12",
    "전남": "12",
    "전라남도": "12",
    "대전": "30",
    "울산": "31",
    "세종": "36",
    "충북": "43",
    "충청북도": "43",
    "충남": "44",
    "충청남도": "44",
    "경북": "47",
    "경상북도": "47",
    "경남": "48",
    "경상남도": "48",
    "제주": "50",
    "강원": "51",
    "전북": "52",
    "전라북도": "52",
}

EMPLOYMENT_KEYWORDS: dict[str, EmploymentStatus] = {
    "취준": EmploymentStatus.UNEMPLOYED,
    "취업준비": EmploymentStatus.UNEMPLOYED,
    "취업 준비": EmploymentStatus.UNEMPLOYED,
    "구직": EmploymentStatus.UNEMPLOYED,
    "미취업": EmploymentStatus.UNEMPLOYED,
    "무직": EmploymentStatus.UNEMPLOYED,
    "백수": EmploymentStatus.UNEMPLOYED,
    "직장": EmploymentStatus.EMPLOYED,
    "재직": EmploymentStatus.EMPLOYED,
    "회사원": EmploymentStatus.EMPLOYED,
    "창업": EmploymentStatus.FOUNDER,
    "자영업": EmploymentStatus.SELF_EMPLOYED,
    "프리랜서": EmploymentStatus.FREELANCER,
    "영농": EmploymentStatus.FARMER,
    "귀농": EmploymentStatus.FARMER,
}

INTEREST_KEYWORDS: dict[Interest, tuple[str, ...]] = {
    Interest.HOUSING: ("월세", "전세", "주거", "주택", "자취", "임대"),
    Interest.JOBS: ("취업", "일자리", "구직", "채용", "인턴", "취준"),
    Interest.FINANCE: ("적금", "저축", "목돈", "자산", "대출", "금융"),
    Interest.EDUCATION: ("교육", "훈련", "자격증", "학자금", "강의"),
    Interest.WELFARE: ("복지", "건강", "문화", "생활비", "의료"),
    Interest.PARTICIPATION: ("참여", "봉사"),
}

_AGE = re.compile(r"(?:만\s*)?(?<!\d)(\d{2})\s*(?:살|세)")
# "나이 29", "나이: 29"처럼 단위 없이 쓰는 경우
_AGE_LABELED = re.compile(r"나이\s*[:은는]?\s*(?<!\d)(\d{2})(?!\d)")
# "스물다섯", "스물한 살"처럼 한글 수사. "서른 넘은"처럼 일의 자리·'살'이 없으면 나이로 보지 않는다.
_KOREAN_AGE = re.compile(
    r"(스물|스무|서른|마흔)\s*(하나|한|둘|두|셋|세|넷|네|다섯|여섯|일곱|여덟|아홉)?\s*(살|세)?"
)
_TENS = {"스물": 20, "스무": 20, "서른": 30, "마흔": 40}
_UNITS = {
    "하나": 1, "한": 1, "둘": 2, "두": 2, "셋": 3, "세": 3, "넷": 4, "네": 4,
    "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9,
}  # fmt: skip


@dataclass(frozen=True)
class Place:
    """문장에서 읽은 지역 하나. 시군구가 있으면 그 코드(시도 전체 코드 포함)를 담는다."""

    sido_code: str
    label: str
    sigungu_codes: tuple[str, ...] = ()

    def option_value(self) -> str:
        if not self.sigungu_codes:
            return self.sido_code
        return f"{self.sido_code}|{','.join(self.sigungu_codes)}"


@dataclass(frozen=True)
class QueryHints:
    age: int | None = None
    sido_code: str | None = None
    employment_status: EmploymentStatus | None = None
    interests: tuple[Interest, ...] = ()
    sigungu_codes: tuple[str, ...] = ()
    place_choices: tuple[Place, ...] = ()
    abroad: bool = False


def _first_match(text: str, table: dict[str, _V]) -> _V | None:
    hits = [(pos, value) for key, value in table.items() if (pos := text.find(key)) >= 0]
    return min(hits, key=lambda hit: hit[0])[1] if hits else None


def _extract_age(query: str) -> int | None:
    for pattern in (_AGE, _AGE_LABELED):
        if match := pattern.search(query):
            return int(match.group(1))
    for match in _KOREAN_AGE.finditer(query):
        tens, unit, suffix = match.groups()
        if unit is None and suffix is None:
            continue
        if tens == "스무" and unit is not None:  # 스무는 '스무 살'로만 쓴다
            continue
        return _TENS[tens] + (_UNITS[unit] if unit else 0)
    return None


def merge_llm_hints(rules: QueryHints, llm: QueryHints | None) -> QueryHints:
    """취업상태·관심분야는 LLM 값이 있으면 규칙을 덮어쓰고, 없으면 규칙 값을 둔다.

    규칙은 부정·과거형을 못 읽어 첫 키워드를 쓰므로(예: "직장 다니다 그만두고 창업") 문맥을
    읽은 LLM 을 앞세운다. 나이·시도는 규칙만 쓴다.
    """
    if llm is None:
        return rules
    return replace(
        rules,
        employment_status=llm.employment_status or rules.employment_status,
        interests=llm.interests or rules.interests,
    )


def _parent_city() -> dict[str, str]:
    return {
        district: city
        for city, districts in sigungu.DISTRICTS.items()
        for district in districts
    }


def _build_gazetteer() -> dict[str, tuple[Place, ...]]:
    """지명 → 그 이름을 쓰는 지역. 같은 이름이면 후보가 여러 개다."""
    bucket: dict[str, list[Place]] = {}

    def add(name: str, place: Place) -> None:
        if len(name) < 2:
            return
        items = bucket.setdefault(name, [])
        if place not in items:
            items.append(place)

    for code, name in codes.SIDO.items():
        add(name, Place(code, name))
    for alias, code in SIDO_KEYWORDS.items():
        if alias == "광주":
            continue
        add(alias, Place(code, codes.SIDO[code]))
    add("광주광역시", Place("12", codes.SIDO["12"]))
    add("광주", Place("12", codes.SIDO["12"]))

    parents = _parent_city()
    for sido, names in sigungu.SIGUNGU.items():
        sido_name = codes.SIDO[sido]
        for code, name in names.items():
            place = Place(sido, f"{sido_name} {name}", tuple(sigungu.match_codes(code)))
            add(name, place)
            if len(name) > 2 and name.endswith(("시", "군", "구")):
                stem = name[:-1]
                # 제주처럼 같은 시도의 시군구 없는 별칭과 같으면 줄기를 넣지 않는다.
                bare_same_sido = any(
                    item.sido_code == sido and not item.sigungu_codes
                    for item in bucket.get(stem, [])
                )
                if not bare_same_sido:
                    add(stem, place)
    # 일반 단어와 겹치는 구 줄기. 수지는 용인 수지로 쓰는 경우가 있어 빼지 않는다.
    omitted_gu_stems = {"동안", "동남", "서북", "상당", "수정", "청원", "소사"}
    for code, name in sigungu.DISTRICT_NAMES.items():
        city = parents[code]
        sido = city[:2]
        city_name = sigungu.SIGUNGU[sido][city]
        label = f"{codes.SIDO[sido]} {city_name} {name}"
        place = Place(sido, label, (f"{sido}000", city, code))
        add(name, place)
        if len(name) > 2 and name.endswith("구") and name[:-1] not in omitted_gu_stems:
            add(name[:-1], place)
    return {name: tuple(places) for name, places in bucket.items()}


_GAZETTEER = _build_gazetteer()
_NAMES_BY_LENGTH = tuple(sorted(_GAZETTEER, key=len, reverse=True))
# "외국인"(국내 거주 외국인)은 외국 거주가 아니다.
_ABROAD = re.compile(r"해외|국외|외국(?!인)")


def _hangul(char: str) -> bool:
    return "\uac00" <= char <= "\ud7a3"


_AFTER_PARTICLE = (
    "에서",
    "에선",
    "으로",
    "에게",
    "이랑",
    "하고",
    "에",
    "의",
    "은",
    "는",
    "이",
    "도",
    "만",
    "로",
    "쪽",
    "살",
    "거",
)
# 지명 직후 행정 접미. "서울시민"·"서울청년"처럼 이어져도 경계로 본다.
_AFTER_ADMIN = ("시", "청")
# "이천만원"·"사천명"은 수이지 지명이 아니다. "만" 조사보다 먼저 가린다.
_COUNT_AS_NUMBER = frozenset({"이천", "사천"})
_NUMBER_TAIL = ("만원", "만 원", "원", "명")


def _bounded(query: str, start: int, end: int) -> bool:
    """단어 가운데(퇴사하고 안의 사하)는 지명으로 보지 않는다."""
    if start > 0 and _hangul(query[start - 1]):
        return False
    rest = query[end:]
    if query[start:end] in _COUNT_AS_NUMBER and rest.startswith(_NUMBER_TAIL):
        return False
    if not rest or not _hangul(rest[0]):
        return True
    return rest.startswith(_AFTER_PARTICLE) or rest.startswith(_AFTER_ADMIN)


def _place_spans(query: str) -> list[tuple[Place, ...]]:
    occupied = [False] * len(query)
    found: list[tuple[int, tuple[Place, ...]]] = []
    for name in _NAMES_BY_LENGTH:
        start = 0
        while (idx := query.find(name, start)) >= 0:
            end = idx + len(name)
            if not any(occupied[idx:end]) and _bounded(query, idx, end):
                found.append((idx, _GAZETTEER[name]))
                occupied[idx:end] = [True] * (end - idx)
            start = idx + 1
    found.sort(key=lambda item: item[0])
    return [places for _, places in found]


def _dedupe(places: list[Place]) -> tuple[Place, ...]:
    seen: list[Place] = []
    for place in places:
        if place not in seen:
            seen.append(place)
    return tuple(seen)


def _resolve_region(query: str) -> tuple[Place | None, tuple[Place, ...], bool]:
    """하나로 정해지면 Place, 겹치면 후보, 국내 지명이 없고 외국 거주면 abroad."""
    abroad = _ABROAD.search(query) is not None
    spans = _place_spans(query)
    if not spans:
        return None, (), abroad
    fixed_sidos = {places[0].sido_code for places in spans if len(places) == 1}
    narrowed: list[tuple[Place, ...]] = []
    for places in spans:
        if len(fixed_sidos) == 1:
            only = next(iter(fixed_sidos))
            compatible = tuple(place for place in places if place.sido_code == only)
            if compatible:
                places = compatible
        narrowed.append(places)
    if any(len(places) != 1 for places in narrowed):
        choices = _dedupe([place for places in narrowed for place in places])
        if len(choices) == 1:
            return choices[0], (), False
        return None, choices, False
    chosen = [places[0] for places in narrowed]
    if len({place.sido_code for place in chosen}) != 1:
        return None, _dedupe(chosen), False
    specific = [place for place in chosen if place.sigungu_codes]
    if not specific:
        return chosen[0], (), False
    return min(specific, key=lambda place: (len(place.sigungu_codes), place.label)), (), False


def extract_hints(query: str | None) -> QueryHints:
    if not query or not query.strip():
        return QueryHints()
    place, choices, abroad = _resolve_region(query)
    return QueryHints(
        age=_extract_age(query),
        sido_code=place.sido_code if place else None,
        sigungu_codes=place.sigungu_codes if place else (),
        place_choices=choices,
        abroad=abroad,
        employment_status=_first_match(query, EMPLOYMENT_KEYWORDS),
        interests=tuple(
            interest
            for interest, words in INTEREST_KEYWORDS.items()
            if any(word in query for word in words)
        ),
    )
