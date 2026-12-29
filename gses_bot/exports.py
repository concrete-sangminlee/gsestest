"""구독용 파일 내보내기: 마감 캘린더(.ics)와 새 글 피드(Atom).

bot-state 브랜치에 state.json 과 함께 커밋되므로 아래 주소로 구독할 수 있습니다.

    https://raw.githubusercontent.com/<owner>/<repo>/bot-state/deadlines.ics   (Google/Apple 캘린더)
    https://raw.githubusercontent.com/<owner>/<repo>/bot-state/feed.xml        (RSS 리더)

출력은 결정적(같은 state → 같은 바이트)이어서, 내용이 실제로 바뀔 때만 커밋이 생깁니다.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from gses_bot.boards import BOARDS, brand, key_number, key_order
from gses_bot.deadlines import Deadline, calendar_window, fmt_deadline
from gses_bot.events import Event, fmt_event_time
from gses_bot.models import NoticeRef
from gses_bot.utils import KST

log = logging.getLogger(__name__)

UTC = timezone.utc  # datetime.UTC 는 3.11+ 전용 (3.10 지원)

ICS_NAME = "deadlines.ics"
EVENTS_ICS_NAME = "events.ics"
EVENTS_CALENDAR_TITLE = "서울대 환경대학원 세미나·행사"
FEED_NAME = "feed.xml"
SCHEDULE_NAME = "schedule.md"
SCHEDULE_RECENT = 20
CALENDAR_TITLE = "서울대 환경대학원 공지 마감"
FEED_TITLE = "서울대학교 환경대학원 게시판"


def export_titles(board_keys: Sequence[str]) -> tuple[str, str, str]:
    """(마감 캘린더, 행사 캘린더, 피드) 제목. 환경대학원만 볼 때는 기존 제목을 그대로 씁니다
    (이미 구독 중인 캘린더 이름이 바뀌지 않도록)."""
    if all(BOARDS[key].site == "gses" for key in board_keys if key in BOARDS):
        return CALENDAR_TITLE, EVENTS_CALENDAR_TITLE, FEED_TITLE
    name = brand(board_keys)
    return f"{name} 공지 마감", f"{name} 세미나·행사", f"{name} 게시판"


@dataclass(frozen=True)
class CalendarItem:
    ref: NoticeRef
    deadline: Deadline
    stamp: datetime  # 변하지 않는 값(최초 발견 시각)이어야 파일이 매번 바뀌지 않습니다
    # 다른 사이트에 올라온 같은 공지의 같은 마감 (한 일정으로 합침)
    also: tuple[tuple[NoticeRef, Deadline], ...] = ()


# ---------------------------------------------------------------------- iCalendar (RFC 5545)
_ICS_ESCAPES = {"\\": "\\\\", ";": "\\;", ",": "\\,", "\n": "\\n"}


def _ics_text(value: str) -> str:
    """RFC 5545 TEXT 이스케이프: 백슬래시, 세미콜론, 쉼표, 줄바꿈."""
    return "".join(_ICS_ESCAPES.get(char, char) for char in value)


def _fold(line: str) -> str:
    """75 옥텟마다 줄을 접습니다. UTF-8 멀티바이트 문자를 쪼개지 않습니다."""
    out: list[str] = []
    current, size, limit = "", 0, 75
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > limit:
            out.append(current)
            current, size, limit = " ", 1, 75
        current += char
        size += width
    out.append(current)
    return "\r\n".join(out)


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def build_ics(items: Sequence[CalendarItem], *, url: str, title: str = CALENDAR_TITLE) -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//GSES Notice Bot//gses.snu.ac.kr//KO",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_text(title)}",
        "X-WR-TIMEZONE:Asia/Seoul",
        f"X-WR-CALDESC:{_ics_text('게시판 공지에서 자동 추출한 마감 일정 · ' + url)}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]
    for item in sorted(items, key=lambda i: (i.deadline.at, key_order(i.ref.bbsidx))):
        ref, deadline = item.ref, item.deadline
        board = BOARDS[ref.board]
        start, end = calendar_window(deadline)
        summary = f"⏰ {deadline.label} 마감" if deadline.label else "⏰ 마감"
        details = [f"{board.name} · {ref.title}", ref.url]
        for other, twin in item.also:
            label = f" ({twin.label})" if twin.label and twin.label != deadline.label else ""
            details += [f"{BOARDS[other.board].name} · {other.title}{label}", other.url]
        lines += [
            "BEGIN:VEVENT",
            f"UID:gses-{ref.bbsidx}-{deadline.at.astimezone(UTC):%Y%m%dT%H%M}@gses-notice-bot",
            f"DTSTAMP:{_utc(item.stamp)}",
        ]
        if isinstance(start, datetime):
            lines += [f"DTSTART:{_utc(start)}", f"DTEND:{_utc(end)}"]
        else:
            lines += [f"DTSTART;VALUE=DATE:{start:%Y%m%d}", f"DTEND;VALUE=DATE:{end:%Y%m%d}"]
        lines += [
            f"SUMMARY:{_ics_text(f'{summary} — {ref.title}')}",
            f"DESCRIPTION:{_ics_text(chr(10).join(details))}",
            f"URL:{ref.url}",
            f"CATEGORIES:{_ics_text(board.name)}",
            "TRANSP:TRANSPARENT",
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{_ics_text(summary)}",
            "TRIGGER:-P1D",
            "END:VALARM",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


@dataclass(frozen=True)
class EventItem:
    ref: NoticeRef
    event: Event
    stamp: datetime


def build_events_ics(
    items: Sequence[EventItem], *, url: str, title: str = EVENTS_CALENDAR_TITLE
) -> str:
    """세미나·설명회 일정 캘린더. 마감 캘린더와 따로 두어 원하는 것만 구독할 수 있게 합니다."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//GSES Notice Bot//gses.snu.ac.kr//KO",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_text(title)}",
        "X-WR-TIMEZONE:Asia/Seoul",
        f"X-WR-CALDESC:{_ics_text('게시판 공지에서 자동 추출한 세미나·행사 일정 · ' + url)}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]
    for item in sorted(items, key=lambda i: (i.event.start, key_order(i.ref.bbsidx))):
        ref, event = item.ref, item.event
        board = BOARDS[ref.board]
        prefix = "[취소] " if event.cancelled else ""
        label = f"{event.label} · " if event.label else ""
        lines += [
            "BEGIN:VEVENT",
            f"UID:gses-ev-{ref.bbsidx}-{event.start.astimezone(UTC):%Y%m%dT%H%M}@gses-notice-bot",
            f"DTSTAMP:{_utc(item.stamp)}",
        ]
        if event.all_day:
            last = (event.end or event.start).date()
            lines += [
                f"DTSTART;VALUE=DATE:{event.start:%Y%m%d}",
                f"DTEND;VALUE=DATE:{date.fromordinal(last.toordinal() + 1):%Y%m%d}",
            ]
        else:
            lines += [f"DTSTART:{_utc(event.start)}", f"DTEND:{_utc(event.finish)}"]
        details = [f"{board.name} · {ref.title}", fmt_event_time(event), ref.url]
        if event.link:
            details.append(f"온라인: {event.link}")
        lines += [
            f"SUMMARY:{_ics_text(f'{prefix}{label}{ref.title}')}",
            f"DESCRIPTION:{_ics_text(chr(10).join(details))}",
        ]
        if event.place:
            lines.append(f"LOCATION:{_ics_text(event.place)}")
        lines += [
            f"URL:{ref.url}",
            f"CATEGORIES:{_ics_text(board.name)}",
            f"STATUS:{'CANCELLED' if event.cancelled else 'CONFIRMED'}",
            "TRANSP:TRANSPARENT",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


# ---------------------------------------------------------------------- Atom
def _entry_time(ref: NoticeRef, fallback: datetime) -> str:
    if ref.posted:
        return datetime.combine(ref.posted, time(0, 0), tzinfo=KST).isoformat()
    return fallback.astimezone(KST).isoformat(timespec="seconds")


def build_atom(
    refs: Sequence[tuple[NoticeRef, datetime]],
    *,
    home: str,
    self_url: str | None = None,
    title: str = FEED_TITLE,
) -> str:
    """refs: (글, 최초 발견 시각). 최신순으로 정렬해 넣습니다."""
    ordered = sorted(
        refs,
        key=lambda item: (item[0].posted or date.min, key_number(item[0].bbsidx)),
        reverse=True,
    )
    updated = _entry_time(*ordered[0]) if ordered else "2026-01-01T00:00:00+09:00"
    parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="ko">',
        f"  <title>{escape(title)}</title>",
        "  <subtitle>GSES Notice Bot 이 모은 새 글</subtitle>",
        f'  <link rel="alternate" href={quoteattr(home)}/>',
    ]
    if self_url:
        parts.append(f'  <link rel="self" href={quoteattr(self_url)}/>')
    parts += [
        "  <id>tag:gses-notice-bot,2026:feed</id>",
        f"  <updated>{updated}</updated>",
        "  <author><name>GSES Notice Bot</name></author>",
    ]
    for ref, first_seen in ordered:
        board = BOARDS[ref.board]
        when = _entry_time(ref, first_seen)
        parts += [
            "  <entry>",
            f"    <title>{escape(f'[{board.name}] {ref.title}')}</title>",
            f"    <link href={quoteattr(ref.url)}/>",
            f"    <id>tag:gses-notice-bot,2026:post-{ref.bbsidx}</id>",
            f"    <updated>{when}</updated>",
            f"    <published>{when}</published>",
        ]
        if ref.category:
            parts.append(f"    <category term={quoteattr(ref.category)}/>")
        summary = " · ".join(filter(None, (board.name, ref.category)))
        parts += [f"    <summary>{escape(summary)}</summary>", "  </entry>"]
    parts.append("</feed>")
    return "\n".join(parts) + "\n"


# ---------------------------------------------------------------------- 일정 페이지 (Markdown 표)
def _md(text: str) -> str:
    """표 칸 안에 넣을 글: 표·링크·서식 문자를 글자 그대로 보이게."""
    text = escape(" ".join(text.split()))
    return "".join(f"\\{char}" if char in "\\`*_[]|~#" else char for char in text)


def _md_link(ref: NoticeRef) -> str:
    url = ref.url.replace("(", "%28").replace(")", "%29").replace("|", "%7C")
    return f"[{_md(ref.title)}]({url})"


def _md_table(head: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    return [
        f"| {' | '.join(head)} |",
        f"|{'---|' * len(head)}",
        *(f"| {' | '.join(row)} |" for row in rows),
        "",
    ]


def build_schedule(
    deadlines: Sequence[CalendarItem],
    events: Sequence[EventItem],
    recent: Sequence[NoticeRef],
    now: datetime,
    *,
    title: str,
) -> str:
    """다가오는 마감·행사와 최근 글을 한눈에 보는 Markdown. bot-state 브랜치의 README 가 됩니다.

    'D-3' 처럼 날마다 바뀌는 값은 넣지 않습니다 (일정이 바뀐 실행에서만 커밋되도록).
    """
    lines = [f"# {_md(title)} 일정", ""]
    coming = sorted(
        (item for item in deadlines if item.deadline.at >= now),
        key=lambda item: (item.deadline.at, key_order(item.ref.bbsidx)),
    )
    lines += [f"## ⏰ 다가오는 마감 {len(coming)}건", ""]
    if coming:
        rows = []
        for item in coming:
            boards = [item.ref, *(ref for ref, _ in item.also)]
            rows.append(
                (
                    f"**{fmt_deadline(item.deadline)}**",
                    _md(item.deadline.label) or "마감",
                    _md_link(item.ref),
                    " · ".join(BOARDS[ref.board].name for ref in boards),
                )
            )
        lines += _md_table(("마감", "내용", "공지", "게시판"), rows)
    else:
        lines += ["예정된 마감이 없습니다.", ""]
    ahead = sorted(
        (item for item in events if item.event.finish >= now),
        key=lambda item: (item.event.start, key_order(item.ref.bbsidx)),
    )
    if ahead:
        lines += [f"## 🕒 다가오는 행사 {len(ahead)}건", ""]
        rows = [
            (
                f"**{_md(fmt_event_time(item.event))}**"
                + (" ❌ 취소" if item.event.cancelled else ""),
                _md(item.event.place) or "-",
                _md_link(item.ref),
                BOARDS[item.ref.board].name,
            )
            for item in ahead
        ]
        lines += _md_table(("일시", "장소", "행사", "게시판"), rows)
    if recent:
        lines += ["## 🆕 최근 글", ""]
        rows = [
            (f"{ref.posted:%m.%d}" if ref.posted else "-", _md_link(ref), BOARDS[ref.board].name)
            for ref in recent
        ]
        lines += _md_table(("등록일", "제목", "게시판"), rows)
    lines += ["공지에서 자동으로 뽑은 일정입니다. 신청 전에 원문을 확인하세요.", ""]
    return "\n".join(lines)


def write_if_changed(path: Path, content: str) -> bool:
    data = content.encode("utf-8")
    try:
        # 바이트로 비교: read_text 는 CRLF 를 LF 로 바꿔 .ics 가 매번 '변경됨'으로 보입니다.
        if path.exists() and path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return True
