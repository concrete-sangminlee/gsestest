"""공지 본문에서 '마감' 일시를 뽑아내는 규칙 기반 추출기.

실제 게시글에서 확인한 표기들:

    2026. 11. 27.(금), 17:00 PM까지        2026년 12월 03일(목) 오전 08:59시까지
    2026.12.4(금), 17:00까지              9월 28일(월) (17:00까지)
    2026. 9. 1.(화) ~ 11. 30.(월)         나. 공모 기간: 2026. 11. 2.(월) ~ 2026. 11. 29.(일)
    Deadline: Thursday, November 5, 2026, at 6:00 p.m. (KST)
    ~ December 4, 2026 (Fri), 17:00

판정 원칙
- 마감 신호가 있는 날짜만 마감으로 봅니다: 날짜 바로 뒤 '까지/마감', 기간(A ~ B)의 끝,
  같은 줄의 '제출/신청/접수/마감/deadline' 등. '일시/발표일/통제/운영기간' 같은 행사 날짜는 제외.
- 요일이 적혀 있으면 요일로 연도를 검증합니다. 실제 공지의 '2026. 1. 4.(월)' 는 2027년의 오타였고
  (2026-01-04 는 일요일), 'November 16 (Fri)' 처럼 어느 해와도 맞지 않는 날짜는 버립니다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from gses_bot.utils import KST, normalize_ws

_KO_WEEKDAYS = "월화수목금토일"
_EN_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_EN_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}  # fmt: skip

_WD_REQ = r"\s*\(\s*(?P<wd>[월화수목금토일]|(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*)\.?\s*\)"
_WD = f"(?:{_WD_REQ})?"
_WD_EN = f"(?:,?{_WD_REQ})?"  # 'Nov 04, (Wed.)'
_PATTERNS = [
    # 2026. 11. 27.(금) / 2026.12.4(금) / 2026-10-21
    re.compile(
        r"(?<!\d)(?P<y>20\d{2})\s*[.\-/]\s*(?P<m>\d{1,2})\s*[.\-/]\s*(?P<d>\d{1,2})(?!\d)\.?" + _WD,
        re.I,
    ),
    # '26.12.2.(수) — 연도를 두 자리로 줄여 쓴 표기 (작은따옴표 필수: 버전 번호·소수 오인 방지)
    re.compile(
        r"(?<!\d)['’‘](?P<y>\d{2})\s*\.\s*(?P<m>\d{1,2})\s*\.\s*(?P<d>\d{1,2})(?!\d)\.?" + _WD,
        re.I,
    ),
    # 26.12.19(토) / 27.1.4까지 — 작은따옴표 없는 두 자리 연도는 요일이나 '까지' 가 붙은 경우만.
    # '21. 12. 28.(월)' 처럼 목록 번호가 앞에 온 날짜와 섞이지 않게 25~35 만 연도로 봅니다.
    re.compile(
        r"(?<![\w.'’‘])(?P<y>2[5-9]|3[0-5])\.\s?(?P<m>\d{1,2})\.\s?(?P<d>\d{1,2})(?!\d)\.?"
        r"(?:" + _WD_REQ + r"|(?=\s*까지))",
        re.I,
    ),
    # 2026년 12월 3일(목) / 9월 28일(월)
    re.compile(
        r"(?:(?P<y>20\d{2})\s*년\s*)?(?<!\d)(?P<m>\d{1,2})\s*월\s*(?P<d>\d{1,2})\s*일" + _WD, re.I
    ),
    # 11. 30.(월) / 10/21(수) — 연도 없는 짧은 표기는 요일이 붙은 경우만 (전화번호·학기 오인 방지)
    re.compile(r"(?<![\d.])(?P<m>\d{1,2})\s*[./]\s*(?P<d>\d{1,2})(?!\d)\s*\.?" + _WD_REQ, re.I),
    # (Thursday,) November 5(, 2026) (Fri)
    re.compile(
        r"(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s*)?"
        r"(?P<mon>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?"
        r"(?!\d)" + _WD_EN + r"(?:,?\s*(?P<y>20\d{2}))?" + _WD_EN.replace("wd", "wd2"),
        re.I,
    ),
    # (~11/30) — 제목에 자주 쓰는 마감 표기. 물결 뒤에 오는 경우만 ('~ 1/2 point', '~ 1/2선' 제외).
    re.compile(
        r"(?<=[~～])\s*(?P<m>\d{1,2})\s*[./]\s*(?P<d>\d{1,2})(?!\d)(?!\s*(?:선(?![착발정택])|지점|point|of\b))"
        + _WD,
        re.I,
    ),
    # (1/7까지), 1.18까지, 12.11/18시까지 — 요일 없는 짧은 표기는 바로 뒤가 '까지' 일 때만.
    # 점으로 쓴 것은 평점('3.5까지')과 섞이지 않게 일이 두 자리인 경우만 (gsai-18683).
    re.compile(
        # '수업일수 1/2까지', '학점의 1/2까지' 는 분수입니다 ('강의 1/7까지' 는 날짜)
        r"(?<![^강회]의)(?<![^강회]의 )(?<!일수)(?<!일수 )(?<!학점)(?<!학점 )(?<!인원)(?<!인원 )"
        r"(?<!정원)(?<!정원 )"
        r"(?<![\d./~])(?P<m>\d{1,2})(?:\s*/\s*|\.\s?(?=\d\d))(?P<d>\d{1,2})(?!\d)\.?"
        r"(?=[\s/,]*(?:(?:오전|오후)?\s*\d{1,2}(?::\d{2}|\s*시)\s*(?:[ap]m\s*)?)?까지)",
        re.I,
    ),
]

_TIME = re.compile(
    r"^[\s,(\[]*(?:at\s*)?(?P<ap1>오전|오후|am|pm|a\.m\.|p\.m\.)?\s*"
    r"(?P<h>\d{1,2})\s*(?::\s*(?P<mi>\d{2})\s*시?|시(?:\s*(?P<mi2>\d{1,2})\s*분)?)"
    r"\s*(?P<ap2>am|pm|a\.m\.|p\.m\.)?",
    re.I,
)
_UNTIL = re.compile(r"^[\s,)\]]{0,3}(?:\([^)]{0,12}\))?\s{0,2}(까지|마감|until)", re.I)
_RANGE_SEP = re.compile(r"^\s*[~～〜–-]\s*$")
# 줄이 나뉜 기간: 날짜(와 시각)로 끝나는 줄 다음에 '~ 날짜' 로 시작하는 줄
_DATE_TAIL = re.compile(r"\d{1,2}\s*[./일]\s*(?:\([^)]{1,4}\))?\s*(?:\d{1,2}:\d{2}|\d{1,2}시)?\s*$")
_RANGE_REST = re.compile(r"^\s*[~～〜∼]\s*['’‘]?\d")
# '12. 14.(월)부터 확인' — 시작일이지 마감이 아닙니다 (AI대학원 snuai-76).
# '1. 26.(화) 9시~', '12. 28.(월) ~ 채용 시까지' 처럼 끝 날짜가 없거나 읽을 수 없는 기간도 같습니다.
# 물결 뒤가 시각이면('12. 28.(월) ~17:00까지') 그날이 마감입니다.
_FROM = re.compile(
    r"^[\s,)\]]{0,3}(?:\([^)]{0,12}\))?\s{0,2}"
    r"(?:부터|이후|from\b|~(?!\s*(?:(?:오전|오후|낮|밤|저녁|새벽|am|pm)?\s*\d{1,2}\s*"
    r"(?::\s*\d{2}|시|[ap]\.?m\b)|자정|정오|midnight|noon)))",
    re.I,
)
# '임기시작일(2027. 2. 10.) 기준' — 시각 없는 기준일은 마감이 아닙니다 ('18:00 기준' 은 마감 시각)
_AS_OF = re.compile(r"^[\s,)\]]{0,3}(?:\([^)]{0,12}\))?\s{0,2}기준")
# '기존에 안내된 … 일정(12.7 ~ 12.11 17:00)을 부득이하게 연기합니다' — 더는 유효하지 않은 일정
# (AI대학원 snuai-74). 새 일정이 같은 줄에 있으면('→', '변경 후', '…까지로') 그대로 읽습니다.
_SUPERSEDED_OLD = re.compile(r"기존|당초|종전|변경\s*전")
_SUPERSEDED_VERB = re.compile(r"연기|취소|철회|변경|순연")
_SUPERSEDED_NEW = re.compile(r"→|->|변경\s*후|새\s*일정|까지로|로\s*(?:연장|변경|연기)")

# 강한 신호: 행사성 문구와 함께 있어도 마감으로 봄 / 약한 신호: 행사 줄이 아닐 때만
_STRONG_WORDS = re.compile(
    r"마감|기한|제출|신청|접수|납부|모집|deadline|due\b|submi|apply|application", re.I
)
_WEAK_WORDS = re.compile(r"기간|등록|수강|공모|조사|until|registration|period", re.I)
_EVENT_WORDS = re.compile(
    r"일\s*시|발표일|발표\s*:|통제|운영\s*기간|행사|설명회|개최|면접|콜로키|특강|강연|세미나|"
    r"date\s*and\s*time|venue|location",
    re.I,
)
# 제목이 통제·운행·공사 안내인 글의 날짜는 대부분 '운영 기간'입니다 (실제 오탐: 건물 통제 #6283,
# 지붕 공사 #6285, 셔틀 증차 #6299). 이런 글은 그 줄에 강한 마감 단어가 있을 때만 마감으로 봅니다.
_NON_DEADLINE_TITLE = re.compile(r"통제|운행|증차|공사|점검|작업|훈련|단수|정전|휴관|운휴")
# 며칠짜리 행사 글의 '기간: A ~ B' 는 행사 기간이지 마감이 아닙니다 (#6228, #6233, #6254).
_EVENT_TITLE = re.compile(
    r"행사|축제|주간|음악회|전시|페스티벌|학술대회|심포지엄|워크숍|포럼|conference|symposium|"
    r"workshop|festival",
    re.I,
)
# 환불·반환 일정표는 '이 날짜까지 취소하면 얼마를 돌려받는지' 안내라 마감 알림 대상이 아닙니다
# (#6304 '다. 환불기간 및 환불액' 아래 3개 구간). '환불 신청 …까지' 처럼 강한 단어가 있으면 유지.
_INFO_WORDS = re.compile(r"환불|반환")
# '개강 전(12. 21.까지): mySNU > … > 환불신청에서' — 메뉴 이름 속 '신청' 은 마감 신호가 아님
_MENU_PATH = re.compile(r"까지\s*[)）]\s*[:：][^>]*>.*")
_URL = re.compile(r"https?://\S+")
# 휴일·제외일 안내 (#5401 '공휴일(10.9.(수))', #5047 '10.9.(월) (공휴일) 방문제출 불가')
_EXCLUDED_DAY = re.compile(r"공휴일|휴무|개교기념일|미운영|불가|제외")
# 계약·근무·수업 기간 등은 마감이 아님 (#6341 '3. 계약기간' 아래 '2027. 2. 1. ~ 2027. 8. 31.')
_TERM_WORDS = re.compile(r"(?:계약|근무|활동|수업|연구|사업|임용|수혜|연구\s*방문)\s*기간")
_PERIOD_LABELS = {"기간", "일정", "일시", "행사기간", "운영기간", "개최기간"}
# 소제목 표시 ('가.', '1.', '①', '■'). '○ ● ㅇ -' 는 목록 글머리라 소제목으로 보지 않습니다.
_HEADING = re.compile(
    r"^\s*(?:[가나다라마바사아자차카타파하][.)]|\d{1,2}[.)]|[①-⑳]|[■□▶◆◇]\s|[Ⅰ-Ⅻ][.)\s]|\d\s+(?=[가-힣]))"
)
_GENERIC_CELLS = {
    "구분",
    "비고",
    "내용",
    "일정",
    "기간",
    "일시",
    "장소",
    "대상",
    "항목",
    "순서",
    "시간",
}
_LABEL_COLON = re.compile(r"(?<!\d)[:：]|[:：](?!\d)")  # 시각의 콜론(17:00)은 제외
# 문장 주어의 조사 ('지원서류는'). '오는 12. 3.까지' 의 '오는' 은 제외
_TOPIC_PARTICLE = re.compile(r"(?<=[가-힣])(?<![오하되])[은는]\s*[(\[]?$")
# 그것만으로는 무엇의 마감인지 알 수 없는 말 — 라벨로 쓰지 않습니다 (#6346, #6255)
_GENERIC_LABELS = {"기간", "일정", "일시", "기한"}
_PAREN_ROUND = re.compile(
    r"\(\s*(?:제?\s*(?P<n>\d)\s*차|최종|추가)\s*\)"
)  # 표의 '(1차)' 칸 (#6255)
# 두 달 넘는 '지원기간' 은 지원받는(수혜) 기간 (#6224 '2026. 11. 1. ~ 2027. 2. 28.')
_SUPPORT_TERM = re.compile(r"지원\s*기간")
SUPPORT_TERM_DAYS = 62
LABEL_MAX = 40
_ROUND = re.compile(r"제?\s*\d\s*차(?:\s*\([^)]*\))?")
_SPACED_PERIOD = re.compile(r"(?<![가-힣])기\s+간(?![가-힣])")  # '기 간' (단, '학기 간' 은 제외)
_SECTION = re.compile(r"^\s*[❍○●ㅇ]\s*\S")
_LABEL_PREFIX = re.compile(
    # 번호 바로 뒤가 숫자면 날짜입니다 ('10.15.(개교기념일)' 의 '10.' 은 목록 번호가 아님, #6235)
    r"^[\s\-–‧·•*※★☆ㅇ○●◎■□▶►>❍|]*"
    r"(?:[(（]?\d{1,2}[).）](?!\d)|[가나다라마바사아자차카타파하][.)]|[①-⑳]|[Ⅰ-Ⅻ][.)]?)?\s*"
)


@dataclass(frozen=True)
class Deadline:
    at: datetime  # KST. 시간이 없으면 23:59
    label: str
    has_time: bool

    def to_dict(self) -> dict:
        return {
            "at": self.at.isoformat(timespec="minutes"),
            "label": self.label,
            "has_time": self.has_time,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> Deadline | None:
        try:
            at = datetime.fromisoformat(raw["at"])
        except (KeyError, TypeError, ValueError):
            return None
        if at.tzinfo is None:
            at = at.replace(tzinfo=KST)
        return cls(at=at, label=str(raw.get("label") or ""), has_time=bool(raw.get("has_time")))

    def days_left(self, now: datetime) -> int:
        return (self.at.astimezone(KST).date() - now.astimezone(KST).date()).days


@dataclass
class _Hit:
    start: int
    end: int  # 날짜(+요일, +시간) 끝
    month: int
    day: int
    year: int | None
    weekday: int | None
    hour: int | None
    minute: int


def _weekday(raw: str | None) -> int | None:
    if not raw:
        return None
    raw = raw.strip().lower()
    if raw[0] in _KO_WEEKDAYS:
        return _KO_WEEKDAYS.index(raw[0])
    return _EN_WEEKDAYS.index(raw[:3]) if raw[:3] in _EN_WEEKDAYS else None


def _parse_time(text: str) -> tuple[int | None, int, int]:
    """날짜 바로 뒤의 시각 → (시, 분, 소비한 글자 수)."""
    match = _TIME.match(text)
    if not match:
        return None, 0, 0
    hour = int(match.group("h"))
    minute = int(match.group("mi") or match.group("mi2") or 0)
    meridiem = (match.group("ap1") or match.group("ap2") or "").lower().replace(".", "")
    if meridiem in {"오후", "pm"} and hour < 12:
        hour += 12
    if meridiem in {"오전", "am"} and hour == 12:
        hour = 0
    if (
        not meridiem
        and 1 <= hour <= 7
        and match.group("mi") is None
        and re.match(r"\s*(?:까지|마감)", text[match.end() :])
    ):
        hour += 12  # 마감의 '5시까지' 는 오후 5시
    if hour > 24 or minute > 59:
        return None, 0, 0
    if hour == 24:
        hour, minute = 23, 59
    return hour, minute, match.end()


def _full_year(raw: str | None) -> int | None:
    if not raw:
        return None
    year = int(raw)
    return year + 2000 if year < 100 else year


def find_dates(line: str) -> list[_Hit]:
    """줄 안의 날짜들 (시각은 읽지 않음, end = 날짜·요일의 끝). 행사 추출기와 공유합니다."""
    spans: list[tuple[int, int, re.Match[str]]] = []
    for pattern in _PATTERNS:
        for match in pattern.finditer(line):
            if any(s <= match.start() < e or match.start() <= s < match.end() for s, e, _ in spans):
                continue
            spans.append((match.start(), match.end(), match))
    hits: list[_Hit] = []
    for start, end, match in sorted(spans, key=lambda item: item[0]):
        groups = match.groupdict()
        month = _EN_MONTHS[groups["mon"][:3].lower()] if groups.get("mon") else int(groups["m"])
        day = int(groups["d"])
        if 1 <= month <= 12 and 1 <= day <= 31:
            hits.append(
                _Hit(
                    start=start,
                    end=end,
                    month=month,
                    day=day,
                    year=_full_year(groups.get("y")),
                    weekday=_weekday(groups.get("wd") or groups.get("wd2")),
                    hour=None,
                    minute=0,
                )
            )
    return hits


def weekday_index(raw: str | None) -> int | None:
    return _weekday(raw)


def resolve_year(hit: _Hit, reference: date, hint_year: int | None = None) -> date | None:
    return _resolve_year(hit, reference, hint_year)


def _find_hits(line: str) -> list[_Hit]:
    spans: list[tuple[int, int, re.Match[str]]] = []
    for pattern in _PATTERNS:
        for match in pattern.finditer(line):
            if any(s <= match.start() < e or match.start() <= s < match.end() for s, e, _ in spans):
                continue
            spans.append((match.start(), match.end(), match))
    hits: list[_Hit] = []
    for start, end, match in sorted(spans, key=lambda item: item[0]):
        groups = match.groupdict()
        month = _EN_MONTHS[groups["mon"][:3].lower()] if groups.get("mon") else int(groups["m"])
        day = int(groups["d"])
        if not (1 <= month <= 12 and 1 <= day <= 31):
            continue
        hour, minute, used = _parse_time(line[end:])
        if hour is None and (sep := re.match(r"\s*~\s*", line[end:])):
            # '12. 28.(월) ~17:00까지' — 시작 시각 없이 끝 시각만
            hour, minute, used = _parse_time(line[end + sep.end() :])
            used += sep.end() if hour is not None else 0
        elif hour is not None:
            # '10:00 ~ 16:00' 처럼 시간대가 오면 끝 시각이 마감입니다.
            rest = line[end + used :]
            sep = re.match(r"\s*[~\-–]\s*", rest)
            if sep:
                end_hour, end_minute, end_used = _parse_time(rest[sep.end() :])
                if (
                    end_hour is not None
                    and end_hour < 12 <= hour
                    and end_hour + 12 > hour
                    and not re.match(r"오전|am|0\d", rest[sep.end() :], re.I)
                ):
                    end_hour += 12  # '오후 2시 ~ 5시'
                if end_hour is not None and (end_hour, end_minute) > (hour, minute):
                    hour, minute = end_hour, end_minute
                    used += sep.end() + end_used
        hits.append(
            _Hit(
                start=start,
                end=end + used,
                month=month,
                day=day,
                year=_full_year(groups.get("y")),
                weekday=_weekday(groups.get("wd") or groups.get("wd2")),
                hour=hour,
                minute=minute,
            )
        )
    return hits


def _resolve_year(hit: _Hit, reference: date, hint_year: int | None) -> date | None:
    """요일과 기준일로 연도를 정합니다. 맞는 연도가 없으면 None."""
    if hit.year is not None:
        candidates = [hit.year, hit.year + 1, hit.year - 1]
    else:
        base = hint_year or reference.year
        candidates = [base, base + 1, base - 1]
    valid = []
    for year in candidates:
        try:
            valid.append(date(year, hit.month, hit.day))
        except ValueError:
            continue
    if not valid:
        return None
    lower, upper = reference - timedelta(days=60), reference + timedelta(days=305)
    plausible = [d for d in valid if lower <= d <= upper]
    if hit.weekday is not None:
        matching = [d for d in plausible if d.weekday() == hit.weekday]
        if matching:
            return matching[0]  # 요일이 맞는 연도 (예: '2026. 1. 4.(월)' → 2027-01-04)
        # 연도가 명시돼 있으면 요일 오타로 보고 그대로, 없으면 신뢰할 수 없으니 버림
        return valid[0] if hit.year is not None else None
    if hit.year is not None:
        return valid[0]
    # 연도 없음 + 요일 없음: 기준일 60일 전 ~ 10개월 뒤 사이에서 가장 이른 날짜
    return min(plausible) if plausible else None


def _clean_label(text: str) -> str:
    text = _URL.sub("", text)  # '신청 ｜ https://forms.gle/…' → '신청'
    text = re.sub(r"[\s:：\-–~～(|｜]+$", "", text)
    return normalize_ws(_LABEL_PREFIX.sub("", text).strip(" :：-"))


def _range_end(hit: _Hit, start: date) -> date | None:
    """요일이 틀린 기간의 끝 날짜를 시작일로 정합니다: '2027. 1. 18.(월) ~ 1. 22.(수)' (#6347).

    한 달을 넘으면 월 자체의 오타일 수 있어('October 7 ~ November 16 (Fri)') 쓰지 않습니다.
    """
    for year in (start.year, start.year + 1):
        try:
            end = date(year, hit.month, hit.day)
        except ValueError:
            continue
        if start <= end <= start + timedelta(days=31):
            return end
    return None


def _label(line: str, first: _Hit, last: _Hit, context: str, section: str = "") -> str:
    """날짜 앞 문구 → 날짜 뒤 문구 → (표 형식일 때) 소제목·앞 칸 순으로 라벨을 찾습니다."""
    head = line[: first.start]
    if section and head.lstrip().startswith((":", "：")):
        # ': 이외는 10/22(목) 14:00 까지 …' — 앞 항목('3) 신청 서류제출')에 이어지는 줄
        head = section + head
    label = _clean_label(head)
    # '3) 심사 후 최종 서류 제출: 논문심사일 일주일 후까지(최대 2026.12.30.까지)'
    # — 콜론 앞이 항목 이름입니다 (gsai-18530, gsai-18582)
    name = _LABEL_COLON.split(label, maxsplit=1)[0].strip()
    if name and name.replace(" ", "") not in _PERIOD_LABELS:
        label = name  # '일정: 신청 12. 1.까지' 처럼 콜론 앞이 뜻 없는 말이면 그대로 둡니다
    # '지원서류는 2026. 12. 15.(화) 17:00까지 도착분에 한하여 …' — 문장의 주어에서 조사를 뗍니다
    label = _TOPIC_PARTICLE.sub("", label)
    if _EXCLUDED_DAY.search(label):
        label = ""  # '※ 10.15.(개교기념일) 제외' 는 이 날짜의 이름이 아님 (#6235)
    if len(label) > LABEL_MAX:
        # 날짜 앞이 긴 문장이면 날짜 뒤의 '…까지 서류를 제출' 을 쓰고, 없으면 앞을 다듬습니다.
        tail = re.sub(r"^[\s,)\]~]*(?:까지\s*)?(?:\[[^\]]{0,12}\]\s*)?", "", line[last.end :])
        tail = re.split(r"[.(\[<),]", tail, maxsplit=1)[0]
        action = _STRONG_WORDS.search(tail)
        label = tail[: action.end()].strip() if action else _cut(label)
    if _is_generic(label):
        label = ""
    if not label:
        after = re.sub(r"^[\s,)\]~]*(?:까지\s*)?", "", line[last.end :])
        if after and not after[0].isdigit():
            label = re.split(r"[.(\[<)]", after, maxsplit=1)[0].strip()
    label = _SPACED_PERIOD.sub("기간", label or context)
    if section and _ROUND.fullmatch(label):
        label = _prefixed(section, label)  # '❍ 신청서 제출기간' 아래의 '- 1차 : …' (#6350)
    return re.sub(r"[\s(\[·:~\-]+$", "", label[:LABEL_MAX])


def _heading_name(line: str) -> str:
    """소제목에서 번호를 뗀 이름 ('1 납부 및 고지서 출력 기간' 처럼 점 없는 번호 포함)."""
    return _clean_label(re.sub(r"^\s*\d\s+(?=[가-힣])", "", line))


def _outline_kind(line: str) -> str:
    """소제목 번호의 종류 ('1.', '가.', '①', 'Ⅰ'). 같은 종류면 같은 단계의 항목입니다."""
    match = _HEADING.match(line)
    if match is None:
        return ""
    mark = re.sub(r"[가-하]", "가", re.sub(r"\d{1,2}", "1", match.group().strip()))
    return re.sub(r"[Ⅰ-Ⅻ].*", "Ⅰ", re.sub(r"[①-⑳]", "①", mark))


def _is_generic(label: str) -> bool:
    return _SPACED_PERIOD.sub("기간", label).replace(" ", "") in _GENERIC_LABELS


def _cut(label: str) -> str:
    """긴 문장 머리를 낱말 중간·열린 괄호·조사에서 끝나지 않게 자릅니다."""
    head = label[:LABEL_MAX]
    if label[LABEL_MAX] not in " (,[" and head[-1] not in " (,[" and " " in head[24:]:
        return head[: head.rindex(" ")].rstrip(" ,(") + "…"
    return _TOPIC_PARTICLE.sub("", head.rstrip(" ,([")).rstrip()


def _prefixed(prefix: str, name: str) -> str:
    """'소제목 · 행 이름'. 길면 구별에 필요한 행 이름을 남기고 소제목 쪽을 줄입니다."""
    room = LABEL_MAX - len(name) - 3
    if not prefix or not name or room < 4:
        return name or prefix
    return f"{prefix[:room].rstrip()} · {name}"


def _join_ranges(lines: list[str], skip_lines: set[str] | frozenset[str]) -> list[str]:
    """표 칸 안에서 '12. 11.(금) 10:00' / '~ 12. 15.(화) 17:00' 로 줄이 나뉜 기간을 잇습니다.

    따로 읽으면 시작일이 마감으로 잡힙니다 (snuai-77). 행사 일시로 쓴 줄은 그대로 둡니다.
    """
    joined: list[str] = []
    for line in lines:
        previous = joined[-1] if joined else ""
        if (
            _RANGE_REST.match(line)
            and _DATE_TAIL.search(previous)
            and normalize_ws(previous) not in skip_lines
            and normalize_ws(line) not in skip_lines
        ):
            joined[-1] = f"{previous.rstrip()} {line.strip()}"
        else:
            joined.append(line)
    return joined


def extract_deadlines(
    text: str, reference: date, title: str = "", skip_lines: set[str] | frozenset[str] = frozenset()
) -> list[Deadline]:
    """본문(+제목)에서 기준일 이후의 마감 목록을 날짜순으로 반환합니다.

    skip_lines: 행사 일시로 이미 쓴 줄 (events.normalize_line 형태). 마감으로 보지 않습니다.
    """
    found: dict[date, tuple[int, Deadline]] = {}
    # 제목은 본문 다음에 봅니다: 같은 날짜가 본문에도 있으면
    # 본문 줄('나. 신청기간: …')이 라벨이 됩니다
    # (#5401·#5047 처럼 제목 전체가 라벨이 되던 문제).
    lines = [*_join_ranges(text.splitlines(), skip_lines), title]
    restricted = bool(_NON_DEADLINE_TITLE.search(title))
    event_post = bool(_EVENT_TITLE.search(title))
    heading = ""  # 가장 가까운 소제목 ('가. 수강료 및 납부기간')
    # 표의 행 라벨 후보: 날짜 줄 '바로 위'의 짧은 칸 ('1차').
    # 그 칸이 앞 행의 설명(날짜 줄 다음 칸)이면 엉뚱한 라벨이 붙으므로 쓰지 않습니다.
    previous_cell = ""
    after_date_line = False
    row_cells: list[str] = []  # 이전 날짜 줄 이후의 짧은 칸들 (표의 행 이름) — 성격 판단용
    section = ""  # '1차' 같은 라벨 앞에 붙일 가장 가까운 항목 이름 ('❍ 신청서 제출기간')
    section_strong = False  # 그 항목 줄에 마감 단어가 있었는지 ('○ 일시: … 마감까지 확인서 제출')
    last_range: tuple[date | None, date, str] | None = None  # 바로 앞 기간 (시작, 끝, 라벨)
    superseded: set[date] = set()  # '연장:' 줄로 밀려난 옛 마감
    round_group = ""  # 표의 '(1차)' 칸이 속한 묶음 이름 ('수업료 납부')
    outline: dict[str, str] = {}  # 단계별 소제목 (번호 종류 → 이름)
    headings: dict[date, str] = {}  # 마감마다 그 위의 소제목 (라벨이 겹치거나 비었을 때 씀)
    for position, raw_line in enumerate(lines):
        is_title = position == len(lines) - 1
        line = normalize_ws(raw_line.replace("～", "~").replace("〜", "~").replace("∼", "~"))
        if not line:
            continue
        hits = _find_hits(line) if re.search(r"\d", line) and line not in skip_lines else []
        # '12. 28.(월) …' 처럼 날짜로 시작하는 줄은 번호가 아닙니다
        kind = "" if hits and hits[0].start == 0 else _outline_kind(line)
        if kind:
            while kind in outline:
                outline.popitem()
        parent = next(reversed(outline.values()), "")
        if kind:
            outline[kind] = "" if hits or re.search(r"[:：]\s*\S", line) else _heading_name(line)
        if _HEADING.match(line) or _SECTION.match(line):
            # '2. 접수기간 :' 처럼 콜론이나 날짜가 붙은 소제목도 이름만 씁니다.
            name = _heading_name((line[: hits[0].start] if hits else line).split(":")[0])
            if not _ROUND.fullmatch(name):
                section = name if len(name) <= 30 else ""
                section_strong = bool(_STRONG_WORDS.search(line))
        if not hits:
            if _HEADING.match(line) and len(line) <= 60:
                heading = _heading_name(line)
                previous_cell = ""
                row_cells = []
                after_date_line = False
                continue  # 소제목은 표의 행 이름 칸이 아님 (#6248 '5. 모집기간')
            if len(line) <= 25 and line not in _GENERIC_CELLS and not after_date_line:
                previous_cell = line
            else:
                previous_cell = ""
            if len(line) <= 40 and line not in _GENERIC_CELLS:
                row_cells = [*row_cells, line][-2:]
            after_date_line = False
            continue
        cell, previous_cell, after_date_line = previous_cell, "", True
        cells_text, last_cells, row_cells = " ".join(row_cells), row_cells, []
        strong = bool(_STRONG_WORDS.search(line))
        weak = bool(_WEAK_WORDS.search(line))
        is_event = bool(_EVENT_WORDS.search(line))
        bare_row = not _clean_label(line[: hits[0].start])
        if bare_row and not (strong or weak or is_event) and heading:
            # 표의 행처럼 날짜만 있는 줄은 소제목으로 성격을 판단합니다.
            strong = bool(_STRONG_WORDS.search(heading))
            weak = bool(_WEAK_WORDS.search(heading))
            is_event = bool(_EVENT_WORDS.search(heading))
        elif not strong and heading and _EVENT_WORDS.search(heading):
            is_event = True  # '1. 통제일시' 아래의 '가. 일반전형: …까지' 는 행사 날짜
        if bare_row and not (strong or weak or is_event) and cells_text:
            # 표가 '행 이름 칸 / 날짜 칸' 으로 풀린 경우
            # (#6255 '수강신청' / '2026. 10. 27.(화) ∼ 11. 3.(화)')
            strong = bool(_STRONG_WORDS.search(cells_text))
            is_event = bool(_EVENT_WORDS.search(cells_text))
        if restricted and not _STRONG_WORDS.search(line):
            continue
        if (
            _SUPERSEDED_OLD.search(line)
            and _SUPERSEDED_VERB.search(line)
            and not _SUPERSEDED_NEW.search(line)
        ):
            continue
        if (
            _TERM_WORDS.search(line) or (bare_row and _TERM_WORDS.search(f"{heading} {cells_text}"))
        ) and not _STRONG_WORDS.search(_clean_label(line[: hits[0].start])):
            continue
        informational = _INFO_WORDS.search(line) or (
            bare_row and heading and _INFO_WORDS.search(heading)
        )
        if informational and not _STRONG_WORDS.search(_MENU_PATH.sub("", line)):
            continue
        line_label = _clean_label(line[: hits[0].start]).replace(" ", "")
        if event_post and not strong and line_label in _PERIOD_LABELS:
            continue
        if bare_row and not cell and last_cells:
            cell = last_cells[-1]  # 날짜 줄 바로 다음 칸이 행 이름인 표 (#6255)
        if bare_row and (mark := _PAREN_ROUND.fullmatch(cell)):
            if mark.group("n") == "1" and len(last_cells) > 1:
                round_group = last_cells[-2]
            cell = f"{round_group} {cell}".strip()
        named = "" if _is_generic(heading) else heading
        context = _prefixed(named, _clean_label(cell)) if bare_row else ""
        # '○ 일시: 총 3라운드(각 라운드 마감까지 확인서 제출)' 아래의 '- 1차: … 16:00까지' 는
        # 소제목에 '면접' 이 있어도 마감입니다 (snuai-72)
        round_deadline = section_strong and bool(
            _ROUND.fullmatch(_clean_label(line[: hits[0].start]))
        )
        year_hint: int | None = None
        previous_date: date | None = None  # 같은 줄의 바로 앞 날짜
        previous_explicit = False
        for index, hit in enumerate(hits):
            following = hits[index + 1] if index + 1 < len(hits) else None
            between = line[hit.end : following.start] if following else ""
            starts_range = following is not None and bool(_RANGE_SEP.match(between))
            ends_range = index > 0 and bool(_RANGE_SEP.match(line[hits[index - 1].end : hit.start]))
            tilde_before = line[: hit.start].rstrip().endswith("~")

            resolved = _resolve_year(hit, reference, year_hint)
            range_start = previous_date if ends_range else None
            if resolved is None and range_start is not None and previous_explicit:
                resolved = _range_end(hit, range_start)
            previous_date, previous_explicit = resolved, hit.year is not None
            if resolved is None:
                continue
            year_hint = resolved.year
            if starts_range or _FROM.match(line[hit.end :]):
                continue  # 기간의 시작일·'…부터' 는 마감이 아님
            if hit.hour is None and _AS_OF.match(line[hit.end :]):
                continue

            strength = 0
            if _UNTIL.match(line[hit.end :]) and (strong or not is_event or round_deadline):
                strength = 3  # '…까지', '…마감'
            elif (ends_range or tilde_before) and (strong or not is_event):
                strength = 2  # 기간의 끝
            elif (strong and not is_event) or (strong and weak):
                strength = 1  # 같은 줄의 '제출', 'Deadline:' 등
            if not strength:
                continue
            if strength == 1 and _EXCLUDED_DAY.search(line):
                continue
            if (
                range_start is not None
                and (resolved - range_start).days > SUPPORT_TERM_DAYS
                and not strong
                and _SUPPORT_TERM.search(f"{cells_text} {line}" if bare_row else line)
            ):
                continue
            if resolved < reference or resolved > reference + timedelta(days=400):
                continue

            has_time = hit.hour is not None
            at = datetime.combine(
                resolved, time(hit.hour, hit.minute) if has_time else time(23, 59), tzinfo=KST
            )
            first_hit = hits[index - 1] if ends_range else hit
            prefix = section
            if section.replace(" ", "") in _PERIOD_LABELS and heading:
                # '○ 일시' 는 이름이 아니므로 소제목('□ 심층구술면접(…): …')의 이름을 씁니다
                prefix = heading.split(":")[0].strip()[:30]
            # 제목은 알림에 늘 함께 나오므로 라벨로 되풀이하지 않습니다 (#5953, gsai-18674)
            label = "" if is_title else _label(line, first_hit, hit, context, prefix)
            if range_start is not None:
                if (
                    label == "연장"
                    and last_range is not None
                    and last_range[0] == range_start
                    and resolved > last_range[1]
                ):
                    # '조사기간: 10.29 ~ 11.5' 다음 줄 '연장: 10.29 ~ 11.12' (gsai-18568)
                    _, old_end, label = last_range
                    old = found.get(old_end)
                    if old is not None and old[1].label == label:
                        del found[old_end]
                        superseded.add(old_end)
                last_range = (range_start, resolved, label)
            if is_title and resolved in superseded:
                continue
            candidate = Deadline(at=at, label=label, has_time=has_time)
            previous = found.get(resolved)
            if is_title and previous is not None and previous[1].label:
                # 라벨은 본문 것을, 시각은 더 확실한 쪽 것을 씁니다.
                if has_time and strength > previous[0]:
                    previous = (previous[0], Deadline(at, previous[1].label, True))
                strength = min(strength, previous[0])
            found[resolved] = _merge(previous, (strength, candidate))
            if found[resolved][1].label == label and not is_title:
                headings[resolved] = parent
    return _tell_apart({day: item[1] for day, item in found.items()}, headings)


def _tell_apart(found: dict[date, Deadline], headings: dict[date, str]) -> list[Deadline]:
    """'신청기간' 이 셋이면 어느 것인지 알 수 없으므로 소제목을 붙입니다: '재입학(복적) · 신청기간'.

    라벨이 비었을 때도('1. 기간: …') 위의 소제목('Ⅰ 등록〔재학생…〕')을 이름으로 씁니다 (#6343).
    """
    labels = [deadline.label for deadline in found.values()]
    result = []
    for day, deadline in found.items():
        name = re.split(r"[:：〔\[<]", headings.get(day, ""), maxsplit=1)[0].strip()
        repeated = bool(deadline.label) and labels.count(deadline.label) > 1
        if (
            (repeated or not deadline.label)
            and 2 <= len(name) <= 30
            and not _is_generic(name)
            and name not in deadline.label
        ):
            deadline = replace(deadline, label=_prefixed(name, deadline.label))
        result.append(deadline)
    return sorted(result, key=lambda d: d.at)


def _merge(
    previous: tuple[int, Deadline] | None, current: tuple[int, Deadline]
) -> tuple[int, Deadline]:
    """같은 날짜의 신호를 합칩니다: 라벨은 더 강한 신호, 시각은 어느 쪽이든 있는 것."""
    if previous is None:
        return current
    (old_strength, old), (new_strength, new) = previous, current
    if old_strength >= 2 and old.label:
        winner, other = old, new  # 둘 다 확실한 마감이면 먼저 나온 줄(본 일정)의 라벨 (#6213)
    else:
        winner, other = (new, old) if new_strength > old_strength else (old, new)
    label = winner.label or other.label
    if winner.has_time:
        at, has_time = winner.at, True
    elif other.has_time:
        at, has_time = other.at, True
    else:
        at, has_time = winner.at, False
    return max(old_strength, new_strength), Deadline(at=at, label=label, has_time=has_time)


def upcoming(deadlines: list[Deadline], now: datetime) -> list[Deadline]:
    return [deadline for deadline in deadlines if deadline.at >= now]


def fmt_deadline(deadline: Deadline) -> str:
    at = deadline.at.astimezone(KST)
    text = f"{at:%m.%d} ({_KO_WEEKDAYS[at.weekday()]})"
    return f"{text} {at:%H:%M}" if deadline.has_time else text


def fmt_dday(days: int) -> str:
    if days <= 0:
        return "오늘 마감"
    if days == 1:
        return "내일 마감"
    return f"D-{days}"


# 추출 규칙이 바뀌면 올립니다. 규칙 변경으로 달라진 마감은 '마감 변경' 알림 없이 조용히 갱신됩니다.
RULES_VERSION = 11
# 캘린더 링크의 제목 길이: 한글은 URL 인코딩으로 약 9배 길어지므로 짧게
# (Slack section 3000자 안에 링크가 온전히 들어가게)
GCAL_TEXT_MAX = 80


def diff_deadlines(
    old: list[Deadline], new: list[Deadline], now: datetime
) -> list[tuple[Deadline | None, Deadline]]:
    """본문 수정으로 달라진 '다가오는' 마감: (이전, 새) — 새로 생긴 마감은 이전이 None.

    같은 라벨의 마감 날짜가 바뀌면 이동(연장/단축)으로, 라벨이 다르면 추가로 봅니다.
    사라지기만 한 마감은 알리지 않습니다 (글 정리일 가능성이 큼).
    """
    old_at = {deadline.at for deadline in old}
    new_at = {deadline.at for deadline in new}
    vanished = [deadline for deadline in old if deadline.at not in new_at]
    appeared = [d for d in new if d.at not in old_at and d.at >= now]
    lone = sum(not d.label for d in appeared) == sum(not d.label for d in vanished) == 1
    changes: list[tuple[Deadline | None, Deadline]] = []
    for deadline in new:
        if deadline.at in old_at or deadline.at < now:
            continue
        # 라벨 없는 마감은 사라진 것과 새로 생긴 것이 하나씩일 때만 같은 마감의 이동으로 봅니다.
        previous = next(
            (d for d in vanished if d.label == deadline.label and (d.label or lone)), None
        )
        if previous is not None:
            vanished.remove(previous)
        changes.append((previous, deadline))
    return changes


def calendar_window(deadline: Deadline) -> tuple[datetime, datetime] | tuple[date, date]:
    """캘린더 일정 범위: 시각이 있으면 마감 30분 전~마감, 없으면 그날 종일."""
    at = deadline.at.astimezone(KST)
    if deadline.has_time:
        return at - timedelta(minutes=30), at
    return at.date(), at.date() + timedelta(days=1)


def gcal_url(title: str, deadline: Deadline, link: str) -> str:
    """Google Calendar '일정 추가' 링크."""
    start, end = calendar_window(deadline)
    if deadline.has_time:
        dates = f"{start:%Y%m%dT%H%M%S}/{end:%Y%m%dT%H%M%S}"
    else:
        dates = f"{start:%Y%m%d}/{end:%Y%m%d}"
    name = f"[마감] {deadline.label} — {title}" if deadline.label else f"[마감] {title}"
    query = urlencode(
        {
            "action": "TEMPLATE",
            "text": name[:GCAL_TEXT_MAX],
            "dates": dates,
            "details": f"원문: {link}",
            "ctz": "Asia/Seoul",
        }
    )
    return f"https://calendar.google.com/calendar/render?{query}"
