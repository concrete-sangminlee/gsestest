"""Slack Block Kit 메시지 빌더.

레이아웃: 최상위 blocks(헤더/요약) + 게시판 색상 컬러바가 있는 attachment(게시글 카드).
최상위 blocks 가 있으면 `text` 는 화면에 중복 표시되지 않고 푸시 알림 문구로만 쓰입니다.

Slack 제한: 메시지당 블록 50개, section/context 텍스트 3000자, header 150자, 버튼 75자.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from gses_bot import __version__
from gses_bot.boards import BOARDS, Board, brand
from gses_bot.config import Settings
from gses_bot.deadlines import Deadline, fmt_dday, fmt_deadline, gcal_url, upcoming
from gses_bot.events import Event, days_until, fmt_event_time, gcal_event_url, upcoming_events
from gses_bot.models import NoticeRef, Post, TitleChange, Twin
from gses_bot.state import Health
from gses_bot.utils import KST, fmt_date, fmt_datetime, fmt_duration, slack_escape, truncate

Block = dict[str, Any]
Message = dict[str, Any]

BOT_NAME = "GSES Notice Bot"
# 주간 브리핑의 게시판 바로가기 버튼 수 (Slack actions 블록은 최대 25개)
MAX_DIGEST_BOARD_BUTTONS = 10
MAX_BLOCKS = 50
MAX_POSTS_PER_MESSAGE = 8
MAX_ATTACHMENTS_LISTED = 4

COLOR_ALERT = "#e01e5a"
COLOR_OK = "#2eb67d"
COLOR_EDIT = "#ecb22e"


# ---------------------------------------------------------------------- 블록 헬퍼
def header(text: str) -> Block:
    return {
        "type": "header",
        "text": {"type": "plain_text", "text": truncate(text, 150), "emoji": True},
    }


def section(text: str, accessory: Block | None = None) -> Block:
    block: Block = {"type": "section", "text": {"type": "mrkdwn", "text": truncate(text, 3000)}}
    if accessory:
        block["accessory"] = accessory
    return block


def context(*texts: str) -> Block:
    return {
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": truncate(text, 3000)} for text in texts[:10]],
    }


def button(text: str, url: str, action_id: str, primary: bool = False) -> Block:
    block: Block = {
        "type": "button",
        "text": {"type": "plain_text", "text": truncate(text, 75), "emoji": True},
        "url": url,
        "action_id": action_id[:255],
    }
    if primary:
        block["style"] = "primary"
    return block


def divider() -> Block:
    return {"type": "divider"}


def link(url: str, text: str) -> str:
    return f"<{url}|{slack_escape(text)}>"


def _footer() -> Block:
    return context(f"🤖 {BOT_NAME} v{__version__}  ·  서울대학교 게시판 자동 알림")


_MENTION_LEAD = re.compile(
    r"(?:(?:<!(?:here|channel|everyone)>|<@[A-Z0-9]+>|<!subteam\^[A-Z0-9]+>) )+"
)


def _escape_text(text: str) -> str:
    """푸시 알림·대체 문구(`text`)도 mrkdwn 으로 해석되므로 제목의 & < > 를 이스케이프합니다.

    봇이 맨 앞에 붙인 멘션 토큰(<!here>, <@U…>, <!subteam^…>)만 그대로 둡니다.
    제목 안에 적힌 '<!channel>' 은 글자 그대로 보여야 합니다.
    """
    lead = _MENTION_LEAD.match(text)
    head = lead.group(0) if lead else ""
    return head + slack_escape(text[len(head) :])


def _message(text: str, blocks: list[Block], color: str, card: list[Block]) -> Message:
    total = len(blocks) + len(card)
    if total > MAX_BLOCKS:  # pragma: no cover - 빌더가 지키는 불변식
        raise ValueError(f"Slack 블록 수 제한 초과: {total}")
    text = _escape_text(text)
    return {
        "text": truncate(text, 3000),
        "blocks": blocks,
        "attachments": [{"color": color, "blocks": card, "fallback": truncate(text, 300)}],
        "unfurl_links": False,
        "unfurl_media": False,
    }


def _chunks(items: Sequence[Any], size: int) -> list[Sequence[Any]]:
    return [items[index : index + size] for index in range(0, len(items), size)] or [items]


# ---------------------------------------------------------------------- 게시글 카드
def _meta_line(post: Post) -> str:
    parts: list[str] = []
    if post.pinned:
        parts.append("📌 상단 고정")
    if post.category:
        parts.append(f"`{slack_escape(post.category)}`")
    if post.posted:
        parts.append(f"🗓 {fmt_date(post.posted)}")
    if post.views is not None:
        parts.append(f"👀 {post.views:,}")
    if post.attachments:
        parts.append(f"📎 {len(post.attachments)}")
    elif post.has_attachment:
        parts.append("📎 첨부")
    return "  ·  ".join(parts)


def calendar_link(title: str, deadline: Deadline, url: str) -> str:
    return f"<{gcal_url(title, deadline, url)}|📅 캘린더>"


MAX_CARD_DEADLINES = 3


def deadline_line(
    deadlines: Sequence[Deadline],
    now: datetime,
    *,
    title: str | None = None,
    url: str | None = None,
    limit: int = MAX_CARD_DEADLINES,
) -> str | None:
    """다가오는 마감을 최대 limit 건까지 한 줄씩:

        🚨 *내일 마감* · 12.09 (수) 17:00 — 프로포절 원고 제출  ·  📅 캘린더
        ⏰ *D-6* · 12.14 (월) 08:59 — 프로포절 발표자료 제출
        _외 1건_

    캘린더 링크는 길어서(한글 제목이 URL 인코딩되면 수백 자) 첫 줄에만 붙입니다
    (section 3000자 제한).
    """
    pending = upcoming(list(deadlines), now)
    if not pending:
        return None
    lines = []
    for position, deadline in enumerate(pending[:limit]):
        days = deadline.days_left(now)
        icon = "🚨" if days <= 1 else "⏰"
        text = f"{icon} *{fmt_dday(days)}* · {fmt_deadline(deadline)}"
        if deadline.label:
            text += f" — {slack_escape(truncate(deadline.label, 40))}"
        if position == 0 and title and url:
            text += f"  ·  {calendar_link(title, deadline, url)}"
        lines.append(text)
    if len(pending) > limit:
        lines.append(f"_외 {len(pending) - limit}건_")
    return "\n".join(lines)


def event_line(
    events: Sequence[Event],
    now: datetime,
    *,
    title: str | None = None,
    url: str | None = None,
) -> str | None:
    """'🕒 *11.16 (월) 10:00~12:50*  ·  📍 82동 113호  ·  💻 온라인  ·  📅 캘린더'"""
    pending = upcoming_events(list(events), now)
    if not pending:
        return None
    first = pending[0]
    when = fmt_event_time(first)
    if first.label:
        when = f"{first.label} {when}"
    if first.cancelled:
        text = f"❌ *행사 취소* · {slack_escape(when)}"  # 취소선은 '10:00~10:50' 의 물결과 충돌
    else:
        text = f"🕒 *{slack_escape(when)}*"
        if first.place:
            text += f"  ·  📍 {slack_escape(truncate(first.place, 60))}"
        if first.link:
            text += f"  ·  <{first.link}|💻 온라인>"
        if len(pending) > 1:
            text += f"  _외 {len(pending) - 1}회_"
        if title and url:
            text += f"  ·  <{gcal_event_url(title, first, url)}|📅 캘린더>"
    return text


MAX_TWINS = 3


def _also(ref: NoticeRef) -> str:
    """합쳐진 다른 사이트 글의 링크: '  ·  ＋ 🤖 AI협동과정 공지'"""
    return "".join(
        f"  ·  ＋ {BOARDS[other.board].emoji} {link(other.url, BOARDS[other.board].name)}"
        for other in ref.also
    )


def twin_line(twins: Sequence[Twin], own_board: str | None = None) -> str | None:
    """'🔁 같은 제목의 공지: AI협동과정 공지 12.22 (마감 01.08 (금) 23:59)'

    같은 게시판의 이전 글은 '♻️ 다시 올라온 글이에요 · 이전 글 12.24 (삭제됨)' 로 따로 씁니다.
    """
    parts = []
    for twin in twins[:MAX_TWINS]:
        board = BOARDS[twin.ref.board]
        name = "이전 글" if board.key == own_board else board.name
        text = name if twin.gone else link(twin.ref.url, name)
        if board.key != own_board:
            text = f"{board.emoji} {text}"
        if twin.ref.posted:
            text += f" {twin.ref.posted:%m.%d}"
        if twin.gone:
            text += " (삭제됨)"
        elif twin.deadline:
            text += f" (마감 {fmt_deadline(twin.deadline)})"
        parts.append((board.key == own_board, text))
    lines = []
    if earlier := [text for own, text in parts if own]:
        lines.append("♻️ 다시 올라온 글이에요  ·  " + "  ·  ".join(earlier))
    if others := [text for own, text in parts if not own]:
        lines.append("🔁 같은 제목의 공지: " + "  ·  ".join(others))
    return "\n".join(lines) or None


def post_blocks(
    post: Post, include_images: bool = True, now: datetime | None = None
) -> list[Block]:
    """게시글 1건 → 최대 4블록 (본문 섹션, 요약/미리보기, 첨부, 이미지)."""
    prefix = "🔥 " if post.highlight else ""
    title = truncate(post.display_title, 280)
    text = f"{prefix}*{link(post.url, title)}*"
    meta = _meta_line(post)
    if meta:
        text += f"\n{meta}"
    due = (
        deadline_line(post.deadlines, now, title=post.display_title, url=post.url)
        if now and post.deadlines
        else None
    )
    if due:
        text += f"\n{due}"
    when = (
        event_line(post.events, now, title=post.display_title, url=post.url)
        if now and post.events
        else None
    )
    if when:
        text += f"\n{when}"
    if post.dates_from and (due or when):
        text += f"\n📎 첨부 「{slack_escape(truncate(post.dates_from, 60))}」에서 읽은 일정이에요"
    if twins := twin_line(post.twins, post.board):
        text += f"\n{twins}"
    if len(text) > 3000:  # 캘린더 링크(각 1,000~1,900자)를 빼서 다른 링크가 중간에서 잘리지 않게
        text = re.sub(r"  ·  <https://calendar\.google\.com/[^|>]+\|📅 캘린더>", "", text)
    blocks = [section(text, accessory=button("열기", post.url, f"open-{post.bbsidx}"))]

    if post.ai:
        lines = [f"🤖 {slack_escape(post.ai.summary)}"]
        extra = [f"👥 {slack_escape(post.ai.audience)}"] if post.ai.audience else []
        if post.ai.action:
            extra.append(f"✅ {slack_escape(post.ai.action)}")
        if extra:
            lines.append("  ·  ".join(extra))
        blocks.append(context("\n".join(lines)))
    elif post.preview:
        blocks.append(context(slack_escape(post.preview)))

    if post.attachments:
        names = [
            slack_escape(truncate(item.name, 60)) + (f" ({item.size})" if item.size else "")
            for item in post.attachments[:MAX_ATTACHMENTS_LISTED]
        ]
        extra = len(post.attachments) - MAX_ATTACHMENTS_LISTED
        if extra > 0:
            names.append(f"외 {extra}개")
        # 첨부 다운로드는 사이트가 Referer 를 요구해 Slack 에서 직접 링크하면 404 가 납니다.
        blocks.append(context("📎 " + "  ·  ".join(names) + "  _(원문에서 내려받기)_"))

    short_text = not post.preview or len(post.preview) < 80
    if include_images and post.image_url and short_text:
        blocks.append(
            {"type": "image", "image_url": post.image_url, "alt_text": truncate(title, 1900)}
        )
    return blocks


def build_post_messages(
    board: Board,
    posts: Sequence[Post],
    now: datetime,
    *,
    base_url: str,
    mention: str | None = None,
    include_images: bool = True,
    overflow: int = 0,
    per_message: int = MAX_POSTS_PER_MESSAGE,
    label: str = "새 글",
) -> list[tuple[Message, list[Post]]]:
    """게시판 하나의 새 글 목록 → (메시지, 그 메시지에 담긴 글들) 리스트."""
    per_message = max(1, min(per_message, MAX_POSTS_PER_MESSAGE))
    chunks = _chunks(list(posts), per_message)
    results: list[tuple[Message, list[Post]]] = []
    for index, chunk in enumerate(chunks, start=1):
        page = f"  ({index}/{len(chunks)})" if len(chunks) > 1 else ""
        blocks = [
            header(f"{board.emoji}  {board.name} · {label} {len(posts)}건{page}"),
            context(f"🏫 {board.site_info.name}  ·  🕐 {fmt_datetime(now)} KST"),
        ]
        highlighted = [post for post in chunk if post.highlight]
        if highlighted:
            keywords = ", ".join(
                dict.fromkeys(f"`{slack_escape(p.highlight or '')}`" for p in highlighted)
            )
            blocks.append(
                section(f"{mention + ' ' if mention else ''}🔥 *주요 키워드 공지* — {keywords}")
            )

        card: list[Block] = []
        for position, post in enumerate(chunk):
            if position:
                card.append(divider())
            card.extend(post_blocks(post, include_images=include_images, now=now))
        if index == len(chunks) and overflow:
            card.append(divider())
            card.append(
                context(
                    f"⚠️ 한 번에 새 글이 너무 많아 *{overflow}건*은 생략했어요. "
                    "게시판에서 확인해 주세요."
                )
            )
        card.append(
            {
                "type": "actions",
                "elements": [
                    button(
                        f"📋 {board.name} 전체 보기",
                        board.home_url(base_url),
                        f"board-{board.key}-{index}",
                    )
                ],
            }
        )
        card.append(_footer())

        first = chunk[0]
        summary = (
            f"{first.display_title}"
            if len(posts) == 1
            else f"{len(posts)}건 — {first.display_title} 외"
        )
        text = f"{board.emoji} [{board.name}] {label}: {summary}"
        if highlighted and mention:
            text = f"{mention} 🔥 {text}"
        results.append((_message(text, blocks, board.color, card), list(chunk)))
    return results


MAX_TITLE_CHANGES = 10  # 1건당 최대 4블록(구분선·본문·메타·마감) → 10건이면 44블록 (상한 50)


def build_title_change_message(changes: Sequence[TitleChange], now: datetime) -> Message:
    total = len(changes)
    changes = list(changes)[:MAX_TITLE_CHANGES]
    blocks = [
        header(f"✏️  제목이 바뀐 글 {total}건"),
        context(
            f"🏫 {brand(c.post.board for c in changes)}  ·  🕐 {fmt_datetime(now)} KST"
            "  ·  마감 연장·일정 변경일 수 있어요"
        ),
    ]
    card: list[Block] = []
    for position, change in enumerate(changes):
        post = change.post
        board = BOARDS[post.board]
        if position:
            card.append(divider())
        card.append(
            section(
                f"*{link(post.url, truncate(post.display_title, 280))}*\n"
                # 취소선(~…~)은 제목 안의 '~'(예: '(~11/30)')와 겹쳐 깨지므로 쓰지 않습니다.
                f"이전 제목: {slack_escape(truncate(change.old_title, 200))}",
                accessory=button("열기", post.url, f"edit-{post.bbsidx}"),
            )
        )
        meta = _meta_line(post)
        card.append(context(f"{board.emoji} {board.name}" + (f"  ·  {meta}" if meta else "")))
        due = deadline_line(post.deadlines, now, title=post.display_title, url=post.url)
        if due:
            card.append(context(due))  # 제목이 '(연장)' 처럼 바뀐 경우 새 마감을 바로 보여 줌
    if total > len(changes):
        card.append(context(f"_외 {total - len(changes)}건은 게시판에서 확인해 주세요._"))
    card.append(_footer())
    first = changes[0].post.display_title if changes else ""
    return _message(f"✏️ 제목 변경 {total}건: {first}", blocks, COLOR_EDIT, card)


# ---------------------------------------------------------------------- 운영 메시지
def build_ping_message(
    settings: Settings,
    now: datetime,
    seen_count: int,
    last_updated: str | None,
    *,
    calendar_url: str | None = None,
    events_calendar_url: str | None = None,
) -> Message:
    boards = ", ".join(f"{BOARDS[key].emoji} {BOARDS[key].name}" for key in settings.boards)
    blocks = [
        header("🧪  연결 테스트"),
        section(
            f"*{BOT_NAME}* 이(가) 이 채널에 정상적으로 연결되어 있습니다.\n"
            f"{brand(settings.boards)} 게시판에 새 글이 올라오면 이곳으로 알려드릴게요."
        ),
    ]
    filters = []
    if settings.include_keywords:
        filters.append("포함: " + ", ".join(settings.include_keywords))
    if settings.exclude_keywords:
        filters.append("제외: " + ", ".join(settings.exclude_keywords))
    if settings.highlight_keywords:
        filters.append("강조: " + ", ".join(settings.highlight_keywords))
    card = [
        section(f"*감시 중인 게시판*\n{boards}"),
        context(
            "✅ *Status: Connected*",
            f"📦 추적 중인 글 {seen_count:,}개"
            + (f" · 마지막 확인 {_fmt_iso(last_updated)}" if last_updated else ""),
        ),
    ]
    if filters:
        card.insert(1, context("🔎 " + slack_escape("  |  ".join(filters))))
    if calendar_url:
        card.append(context(f"📅 <{calendar_url}|마감 캘린더 구독하기> (Google Calendar)"))
    if events_calendar_url:
        card.append(
            context(f"🕒 <{events_calendar_url}|세미나·행사 캘린더 구독하기> (Google Calendar)")
        )
    card.append(context(f"🕐 {fmt_datetime(now)} KST  ·  🤖 {BOT_NAME} v{__version__}"))
    return _message(f"{BOT_NAME} 연결 테스트", blocks, COLOR_OK, card)


def build_alert_message(health: Health, threshold: int, now: datetime) -> Message:
    since = _fmt_iso(health.first_failure_at) or "-"
    # 오류 문자열의 '<urllib3…>' 같은 꺾쇠는 이스케이프해야 링크·멘션으로 해석되지 않습니다.
    error = slack_escape(truncate(health.last_error or "알 수 없는 오류", 900))
    error = error.replace("```", "'" * 3)
    blocks = [
        header("🚨  게시판 수집 장애"),
        section(
            f"연속 *{health.consecutive_failures}회* (기준 {threshold}회) "
            "게시판을 가져오지 못했습니다."
        ),
    ]
    card = [
        section(f"*최초 실패* {since}\n*마지막 오류*\n```{error}```"),
        context(
            "사이트 점검/개편 또는 네트워크 문제일 수 있어요. "
            "복구되면 밀린 새 글을 자동으로 보내고 알려드릴게요."
        ),
        context(f"🕐 {fmt_datetime(now)} KST  ·  🤖 {BOT_NAME} v{__version__}"),
    ]
    return _message(
        f"🚨 GSES 게시판 수집 장애 ({health.consecutive_failures}회 연속)",
        blocks,
        COLOR_ALERT,
        card,
    )


def build_recovery_message(previous: Health, now: datetime) -> Message:
    duration = ""
    if previous.first_failure_at:
        try:
            started = datetime.fromisoformat(previous.first_failure_at)
            duration = f" (장애 지속 약 {fmt_duration(now - started)})"
        except ValueError:
            duration = ""
    blocks = [
        header("✅  게시판 수집 정상화"),
        section(f"게시판 수집이 다시 정상 동작합니다{duration}."),
    ]
    card = [context(f"이전 실패 {previous.consecutive_failures}회  ·  🕐 {fmt_datetime(now)} KST")]
    return _message("✅ GSES 게시판 수집 정상화", blocks, COLOR_OK, card)


# ---------------------------------------------------------------------- 마감 리마인더
COLOR_REMIND = "#f2994a"
MAX_REMINDERS_PER_MESSAGE = 12


def build_reminder_message(
    items: Sequence[tuple[NoticeRef, Deadline]], now: datetime, *, mention: str | None = None
) -> Message:
    items = list(items)[:MAX_REMINDERS_PER_MESSAGE]
    soonest = min((deadline.days_left(now) for _, deadline in items), default=0)
    latest = max((deadline.days_left(now) for _, deadline in items), default=0)
    # 모든 항목이 같은 날일 때만 '오늘/내일' (D-3·D-1 이 섞이면 '마감 임박')
    if latest <= 0:
        title = "오늘 마감"
    elif soonest == latest == 1:
        title = "내일 마감"
    else:
        title = "마감 임박"
    blocks = [
        header(f"⏰  {title} · {len(items)}건"),
        context(f"🏫 {brand(ref.board for ref, _ in items)}  ·  🕐 {fmt_datetime(now)} KST"),
    ]
    highlighted = [ref for ref, _ in items if ref.highlight]
    if highlighted and mention:
        blocks.append(section(f"{mention} 🔥 주요 키워드 공지의 마감이 다가왔어요."))
    card: list[Block] = []
    for position, (ref, deadline) in enumerate(items):
        if position:
            card.append(divider())
        board = BOARDS[ref.board]
        label = f" — {slack_escape(truncate(deadline.label, 40))}" if deadline.label else ""
        fire = "🔥 " if ref.highlight else ""
        card.append(
            section(
                f"*{fmt_dday(deadline.days_left(now))}* · *{fmt_deadline(deadline)}*{label}"
                f"  ·  {calendar_link(ref.title, deadline, ref.url)}\n"
                f"{board.emoji} {fire}{link(ref.url, truncate(ref.title, 200))}{_also(ref)}",
                accessory=button("열기", ref.url, f"remind-{ref.bbsidx}-{position}"),
            )
        )
    card.append(_footer())
    first_ref, first = items[0]
    summary = f"{first.label or first_ref.title} ({fmt_deadline(first)})"
    if first.label:  # '1차'·'신청기간' 같은 라벨만으로는 어느 공지인지 알 수 없음
        summary += f" — {truncate(first_ref.title, 60)}"
    if len(items) > 1:
        summary += f" 외 {len(items) - 1}건"
    text = f"⏰ {title}: {summary}"
    if highlighted and mention:
        text = f"{mention} {text}"
    return _message(text, blocks, COLOR_REMIND, card)


# ---------------------------------------------------------------------- 주간 브리핑
MAX_DIGEST_DEADLINES = 15
MAX_DIGEST_POSTS = 12


def _list_sections(heading: str, lines: Sequence[str]) -> list[Block]:
    """줄 목록을 3000자 제한 안에서 여러 section 으로 나눕니다."""
    blocks: list[Block] = []
    chunk = heading
    for line in lines:
        if len(chunk) + len(line) + 1 > 2900:
            blocks.append(section(chunk))
            chunk = line
        else:
            chunk += "\n" + line
    blocks.append(section(chunk))
    return blocks


def _digest_post_line(ref: NoticeRef) -> str:
    when = f"`{ref.posted:%m.%d}` " if ref.posted else ""
    return (
        f"• {when}{BOARDS[ref.board].emoji} {link(ref.url, truncate(ref.title, 110))}{_also(ref)}"
    )


MAX_DIGEST_EVENTS = 10


def build_digest_message(
    deadlines: Sequence[tuple[NoticeRef, Deadline]],
    new_posts: Sequence[NoticeRef],
    now: datetime,
    *,
    days: int,
    base_url: str,
    boards: Sequence[str],
    calendar_url: str | None = None,
    events: Sequence[tuple[NoticeRef, Event]] = (),
    events_calendar_url: str | None = None,
    schedule_url: str | None = None,
) -> Message:
    start = now.astimezone(KST).date()
    end = start + timedelta(days=days - 1)
    blocks = [
        header(f"🗓  주간 브리핑 · {fmt_date(start)} ~ {fmt_date(end)}"),
        context(f"🏫 {brand(boards)}  ·  다가오는 마감·행사와 지난 {days}일 새 글을 모았어요"),
    ]
    card: list[Block] = []
    if events:
        lines = []
        for ref, event in list(events)[:MAX_DIGEST_EVENTS]:
            place = f" · 📍 {slack_escape(truncate(event.place, 30))}" if event.place else ""
            label = f" {slack_escape(event.label)}" if event.label else ""
            cancelled = " ❌ 취소" if event.cancelled else ""
            lines.append(
                f"• *{slack_escape(fmt_event_time(event))}*{label}{cancelled}{place} — "
                f"{BOARDS[ref.board].emoji} {link(ref.url, truncate(ref.title, 90))}"
            )
        extra = len(events) - MAX_DIGEST_EVENTS
        if extra > 0:
            lines.append(f"_외 {extra}건_")
        card.extend(_list_sections(f"*🕒 앞으로 {days}일 행사 {len(events)}건*", lines))
        card.append(divider())
    if deadlines:
        lines = []
        for ref, deadline in list(deadlines)[:MAX_DIGEST_DEADLINES]:
            label = f" {slack_escape(truncate(deadline.label, 30))}" if deadline.label else ""
            lines.append(
                f"• *{fmt_deadline(deadline)}* `{fmt_dday(deadline.days_left(now))}`{label} — "
                f"{BOARDS[ref.board].emoji} {link(ref.url, truncate(ref.title, 90))}{_also(ref)}"
            )
        extra = len(deadlines) - MAX_DIGEST_DEADLINES
        if extra > 0:
            lines.append(f"_외 {extra}건_")
        card.extend(_list_sections(f"*⏰ 다가오는 마감 {len(deadlines)}건*", lines))
    else:
        card.append(section(f"*⏰ 다가오는 마감*\n앞으로 {days}일 안에 마감되는 공지가 없어요."))
    card.append(divider())

    counts: dict[str, int] = {}
    for ref in [r for head in new_posts for r in (head, *head.also)]:
        counts[ref.board] = counts.get(ref.board, 0) + 1
    if new_posts:
        tally = "  ·  ".join(
            f"{BOARDS[key].emoji} {BOARDS[key].name} {counts[key]}"
            for key in boards
            if key in counts
        )
        lines = [_digest_post_line(ref) for ref in list(new_posts)[:MAX_DIGEST_POSTS]]
        total = sum(counts.values())
        extra = total - sum(1 + len(ref.also) for ref in new_posts[:MAX_DIGEST_POSTS])
        if extra > 0:
            lines.append(f"_외 {extra}건_")
        card.extend(_list_sections(f"*🆕 지난 {days}일 새 글 {total}건*\n{tally}", lines))
    else:
        card.append(section(f"*🆕 지난 {days}일 새 글*\n새 글이 없었어요."))

    card.append(
        {
            "type": "actions",
            "elements": [
                button(
                    f"{BOARDS[key].emoji} {BOARDS[key].name}",
                    BOARDS[key].home_url(base_url),
                    f"digest-{key}",
                )
                for key in boards[:MAX_DIGEST_BOARD_BUTTONS]
            ]
            + (
                [button("📅 마감 캘린더 구독", calendar_url, "digest-calendar")]
                if calendar_url
                else []
            )
            + (
                [button("🕒 행사 캘린더 구독", events_calendar_url, "digest-events-calendar")]
                if events_calendar_url
                else []
            ),
        }
    )
    if schedule_url:
        card.append(context(f"📋 {link(schedule_url, '다가오는 일정 전체 보기')}"))
    card.append(_footer())
    text = f"🗓 주간 브리핑: 마감 {len(deadlines)}건 · 새 글 {sum(counts.values())}건"
    if events:
        text += f" · 행사 {len(events)}건"
    return _message(text, blocks, BOARDS["notice"].color, card)


# ---------------------------------------------------------------------- 내려간 공지
def build_removed_message(
    items: Sequence[tuple[NoticeRef, Sequence[Deadline], Sequence[Event]]], now: datetime
) -> Message:
    """일정이 남아 있는데 게시판에서 사라진 글. 링크는 열리지 않으므로 게시판으로 안내합니다."""
    total = len(items)
    blocks = [
        header(f"🗑️  게시판에서 내려간 공지 · {total}건"),
        context(
            f"🏫 {brand(ref.board for ref, _, _ in items)}  ·  🕐 {fmt_datetime(now)} KST"
            "  ·  리마인더를 멈춥니다. 고쳐서 다시 올라오면 새 글로 알려요"
        ),
    ]
    card: list[Block] = []
    for ref, deadlines, events in list(items)[:MAX_TITLE_CHANGES]:
        dates = [f"마감 {fmt_deadline(d)}" for d in deadlines[:3]]
        dates += [f"행사 {fmt_event_time(e)}" for e in events[:3]]
        board = BOARDS[ref.board]
        card.append(
            section(
                f"*{slack_escape(truncate(ref.title, 280))}*\n"
                f"{board.emoji} {board.name}  ·  {slack_escape(' · '.join(dates))}"
            )
        )
    if total > MAX_TITLE_CHANGES:
        card.append(context(f"_외 {total - MAX_TITLE_CHANGES}건_"))
    card.append(_footer())
    more = f" 외 {total - 1}건" if total > 1 else ""
    return _message(
        f"🗑️ 게시판에서 내려간 공지: {truncate(items[0][0].title, 80)}{more}",
        blocks,
        COLOR_EDIT,
        card,
    )


# ---------------------------------------------------------------------- 마감 변경
MAX_DEADLINE_CHANGES = 12


def build_deadline_change_message(
    changes: Sequence[tuple[NoticeRef, Deadline | None, Deadline]], now: datetime
) -> Message:
    """본문 수정으로 마감이 바뀐 글: '11.27 (금) 17:00 → 12.04 (금) 17:00'."""
    total = len(changes)
    what = "마감 추가" if all(old is None for _, old, _ in changes) else "마감 일정 변경"
    changes = list(changes)[:MAX_DEADLINE_CHANGES]
    blocks = [
        header(f"📅  {what} · {total}건"),
        context(
            f"🏫 {brand(ref.board for ref, _, _ in changes)}  ·  🕐 {fmt_datetime(now)} KST"
            "  ·  공지 본문이나 첨부가 수정되었어요"
        ),
    ]
    card: list[Block] = []
    for position, (ref, old, new) in enumerate(changes):
        if position:
            card.append(divider())
        label = slack_escape(truncate(new.label, 40)) if new.label else "마감"
        if old is None:
            change = f"🆕 *{fmt_deadline(new)}* 추가"
        else:
            change = f"~{fmt_deadline(old)}~ → *{fmt_deadline(new)}*"
        card.append(
            section(
                f"*{label}* · {change} · `{fmt_dday(new.days_left(now))}`"
                f"  ·  {calendar_link(ref.title, new, ref.url)}\n"
                f"{BOARDS[ref.board].emoji} {link(ref.url, truncate(ref.title, 200))}",
                accessory=button("열기", ref.url, f"moved-{ref.bbsidx}-{position}"),
            )
        )
    if total > len(changes):
        card.append(context(f"_외 {total - len(changes)}건은 게시판에서 확인해 주세요._"))
    card.append(_footer())
    ref, old, new = changes[0]
    first = f"{new.label or ref.title} {fmt_deadline(new)}"
    if new.label:
        first += f" — {truncate(ref.title, 60)}"
    more = f" 외 {total - 1}건" if total > 1 else ""
    return _message(f"📅 {what}: {first}{more}", blocks, COLOR_EDIT, card)


# ---------------------------------------------------------------------- 행사 리마인더·변경
COLOR_EVENT = "#4a90d9"
MAX_EVENT_ITEMS = 12


def build_event_reminder_message(
    items: Sequence[tuple[NoticeRef, Event]], now: datetime, *, mention: str | None = None
) -> Message:
    """'🕒 내일 행사 · 2건' — 행사 전날(기본) 아침에 보냅니다."""
    items = list(items)[:MAX_EVENT_ITEMS]
    soonest = min((days_until(event, now) for _, event in items), default=0)
    latest = max((days_until(event, now) for _, event in items), default=0)
    # 모든 항목이 같은 날일 때만 '오늘/내일' (마감 리마인더와 같은 규칙)
    if latest <= 0:
        title = "오늘 행사"
    elif soonest == latest == 1:
        title = "내일 행사"
    else:
        title = "다가오는 행사"
    blocks = [
        header(f"🕒  {title} · {len(items)}건"),
        context(f"🏫 {brand(ref.board for ref, _ in items)}  ·  🕐 {fmt_datetime(now)} KST"),
    ]
    highlighted = [ref for ref, _ in items if ref.highlight]
    if highlighted and mention:
        blocks.append(section(f"{mention} 🔥 주요 키워드 공지의 행사가 다가왔어요."))
    card: list[Block] = []
    for position, (ref, event) in enumerate(items):
        if position:
            card.append(divider())
        board = BOARDS[ref.board]
        line = event_line([event], now, title=ref.title, url=ref.url) or fmt_event_time(event)
        days = days_until(event, now)
        when = "오늘" if days <= 0 else "내일" if days == 1 else f"D-{days}"
        line = f"*{when}* · {line}"
        fire = "🔥 " if ref.highlight else ""
        card.append(
            section(
                f"{line}\n{board.emoji} {fire}{link(ref.url, truncate(ref.title, 200))}",
                accessory=button("열기", ref.url, f"event-{ref.bbsidx}-{position}"),
            )
        )
    card.append(_footer())
    first_ref, first = items[0]
    summary = f"{first_ref.title} ({fmt_event_time(first)})"
    if len(items) > 1:
        summary += f" 외 {len(items) - 1}건"
    text = f"🕒 {title}: {summary}"
    if highlighted and mention:
        text = f"{mention} {text}"
    return _message(text, blocks, COLOR_EVENT, card)


def build_event_change_message(
    changes: Sequence[tuple[NoticeRef, Event, Event]], now: datetime
) -> Message:
    """본문 수정으로 행사가 취소되거나 시각·장소가 바뀐 글."""
    changes = list(changes)[:MAX_EVENT_ITEMS]
    blocks = [
        header(f"🕒  행사 일정 변경 · {len(changes)}건"),
        context(
            f"🏫 {brand(ref.board for ref, _, _ in changes)}  ·  🕐 {fmt_datetime(now)} KST"
            "  ·  공지 본문이나 첨부가 수정되었어요"
        ),
    ]
    card: list[Block] = []
    for position, (ref, old, new) in enumerate(changes):
        if position:
            card.append(divider())
        # 시각 표기(10:30~11:30)에 '~' 가 들어 있어 취소선(~…~)은 쓰지 않습니다.
        before, after = slack_escape(fmt_event_time(old)), slack_escape(fmt_event_time(new))
        moved = (old.start, old.end, old.all_day) != (new.start, new.end, new.all_day)
        if new.cancelled:
            change = f"❌ *행사 취소* · {before}"
        elif moved:
            change = f"🕒 *{after}* (이전 {before})"
        else:
            change = f"🕒 {after}"
        if not new.cancelled and old.place != new.place and new.place:
            place = f"📍 *{slack_escape(truncate(new.place, 60))}*"
            if old.place:
                place += f" (이전 {slack_escape(truncate(old.place, 40))})"
            change += f"  ·  {place}"
        card.append(
            section(
                f"{change}\n{BOARDS[ref.board].emoji} {link(ref.url, truncate(ref.title, 200))}",
                accessory=button("열기", ref.url, f"event-moved-{ref.bbsidx}-{position}"),
            )
        )
    card.append(_footer())
    ref, _, new = changes[0]
    state = "취소" if new.cancelled else f"→ {fmt_event_time(new)}"
    more = f" 외 {len(changes) - 1}건" if len(changes) > 1 else ""
    return _message(f"🕒 행사 일정 변경: {ref.title} ({state}){more}", blocks, COLOR_EDIT, card)


def _fmt_iso(value: str | None) -> str | None:
    """state 의 ISO 시각 → '2026.12.08 (화) 16:34' (읽을 수 없으면 원문)."""
    if not value:
        return None
    try:
        return fmt_datetime(datetime.fromisoformat(value))
    except ValueError:
        return value
