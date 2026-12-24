from __future__ import annotations

import json
from datetime import date, datetime

from gses_bot.boards import BOARDS
from gses_bot.bot import has_images, strip_images
from gses_bot.config import Settings
from gses_bot.deadlines import Deadline
from gses_bot.events import Event
from gses_bot.messages import (
    MAX_BLOCKS,
    build_alert_message,
    build_deadline_change_message,
    build_digest_message,
    build_event_reminder_message,
    build_ping_message,
    build_post_messages,
    build_recovery_message,
    build_reminder_message,
    build_title_change_message,
    deadline_line,
    post_blocks,
)
from gses_bot.models import AISummary, Attachment, NoticeRef, Post, TitleChange, Twin
from gses_bot.state import Health
from gses_bot.utils import KST

from conftest import BASE, NOW


def rich_post(bbsidx: int, **overrides) -> Post:
    post = Post(
        board="notice",
        bbsidx=str(bbsidx),
        title="긴 제목 " * 40,
        url=f"{BASE}/news/notice/notice?md=v&bbsidx={bbsidx}",
        category="학사 논문",
        posted=date(2026, 11, 2),
        pinned=True,
        has_attachment=True,
        full_title="<script> & 「특수」 제목 " * 30,
        views=1234,
        preview="본문 미리보기 " * 30,
        attachments=[
            Attachment(f"[붙임{i}] 양식.hwp", f"{BASE}/down/{i}", "42 KB") for i in range(6)
        ],
        image_url=f"{BASE}/webdata/upimages/x.png",
        highlight="논문",
    )
    for key, value in overrides.items():
        setattr(post, key, value)
    return post


def all_blocks(message: dict) -> list[dict]:
    return message["blocks"] + [b for a in message["attachments"] for b in a["blocks"]]


def assert_slack_limits(message: dict) -> None:
    blocks = all_blocks(message)
    assert len(blocks) <= MAX_BLOCKS
    for block in blocks:
        if block["type"] == "header":
            assert len(block["text"]["text"]) <= 150
        if block["type"] == "section":
            assert len(block["text"]["text"]) <= 3000
        if block["type"] == "context":
            assert 1 <= len(block["elements"]) <= 10
            assert all(len(e["text"]) <= 3000 for e in block["elements"])
        for button in [block.get("accessory"), *block.get("elements", [])]:
            if button and button.get("type") == "button":
                assert len(button["text"]["text"]) <= 75
    assert len(message["text"]) <= 3000
    action_ids = [b["accessory"]["action_id"] for b in blocks if "accessory" in b]
    assert len(action_ids) == len(set(action_ids))


def test_worst_case_message_respects_slack_limits():
    posts = [rich_post(i) for i in range(8)]
    ((message, included),) = build_post_messages(
        BOARDS["notice"], posts, NOW, base_url=BASE, mention="<!here>", overflow=5
    )
    assert included == posts
    assert_slack_limits(message)
    json.dumps(message)  # 직렬화 가능


def test_chunking_splits_large_batches():
    posts = [rich_post(i) for i in range(19)]
    results = build_post_messages(BOARDS["notice"], posts, NOW, base_url=BASE, per_message=8)
    assert [len(chunk) for _, chunk in results] == [8, 8, 3]
    assert "(1/3)" in results[0][0]["blocks"][0]["text"]["text"]
    for message, _ in results:
        assert_slack_limits(message)


def test_mrkdwn_is_escaped():
    post = rich_post(1, full_title="A <b> & C", preview="x < y")
    blocks = post_blocks(post)
    mrkdwn = json.dumps(
        [b.get("text") or b.get("elements") for b in blocks if b["type"] != "image"],
        ensure_ascii=False,
    )
    assert "A &lt;b&gt; &amp; C" in mrkdwn
    assert "x &lt; y" in mrkdwn
    assert "<b>" not in mrkdwn
    # alt_text 는 plain_text 이므로 이스케이프하지 않습니다.
    image = next(b for b in blocks if b["type"] == "image")
    assert image["alt_text"] == "A <b> & C"


def test_attachments_are_listed_without_direct_links():
    """다운로드 URL 은 Referer 없이 404 → 이름만 보여주고 원문으로 안내."""
    blocks = post_blocks(rich_post(1))
    context_texts = [e["text"] for b in blocks if b["type"] == "context" for e in b["elements"]]
    attachment_line = next(t for t in context_texts if t.startswith("📎"))
    assert "/down/" not in attachment_line
    assert "외 2개" in attachment_line


def test_image_only_for_short_posts():
    assert any(b["type"] == "image" for b in post_blocks(rich_post(1, preview="짧음")))
    assert not any(b["type"] == "image" for b in post_blocks(rich_post(1)))
    assert not any(
        b["type"] == "image" for b in post_blocks(rich_post(1, preview=None), include_images=False)
    )


def test_mention_only_when_highlighted():
    plain = rich_post(1, highlight=None)
    ((message, _),) = build_post_messages(
        BOARDS["notice"], [plain], NOW, base_url=BASE, mention="<!channel>"
    )
    assert "<!channel>" not in json.dumps(message)
    ((message, _),) = build_post_messages(
        BOARDS["notice"], [rich_post(2)], NOW, base_url=BASE, mention="<!channel>"
    )
    assert message["text"].startswith("<!channel>")
    assert message["blocks"][2]["text"]["text"].startswith("<!channel>")


def test_board_color_and_list_button():
    ((message, _),) = build_post_messages(
        BOARDS["seminars"], [rich_post(1, board="seminars")], NOW, base_url=BASE
    )
    assert message["attachments"][0]["color"] == BOARDS["seminars"].color
    actions = next(b for b in message["attachments"][0]["blocks"] if b["type"] == "actions")
    assert actions["elements"][0]["url"] == f"{BASE}/news/notice/seminars"
    assert message["unfurl_links"] is False


def test_strip_images():
    ((message, _),) = build_post_messages(
        BOARDS["notice"], [rich_post(1, preview=None)], NOW, base_url=BASE
    )
    assert has_images(message)
    stripped = strip_images(message)
    assert not has_images(stripped)
    assert has_images(message)  # 원본은 그대로


def test_operational_messages_are_valid():
    health = Health(
        consecutive_failures=3,
        first_failure_at="2026-11-04T10:00:00+09:00",
        last_error="HTTP 503 " * 300,
        alert_sent=True,
    )
    recovery = build_recovery_message(health, NOW)
    for message in (
        build_ping_message(Settings(include_keywords=("장학",)), NOW, 150, "2026-11-04"),
        build_alert_message(health, 3, NOW),
        recovery,
        build_title_change_message([TitleChange(rich_post(1), "옛 제목")], NOW),
    ):
        assert_slack_limits(message)
    assert "3시간 30분" in json.dumps(recovery, ensure_ascii=False)


# ---------------------------------------------------------------------- 마감·요약·리마인더·브리핑
def _deadline(day: int, label: str = "신청서 제출", hour: int | None = 17) -> Deadline:
    has_time = hour is not None
    return Deadline(
        at=datetime(2026, 11, day, hour if has_time else 23, 0 if has_time else 59, tzinfo=KST),
        label=label,
        has_time=has_time,
    )


def test_deadline_line_shows_next_upcoming():
    deadlines = [_deadline(3), _deadline(27, "프로포절 <신청>"), _deadline(30)]
    line = deadline_line(deadlines, NOW)
    assert line == (
        "⏰ *D-23* · 11.27 (금) 17:00 — 프로포절 &lt;신청&gt;\n⏰ *D-26* · 11.30 (월) 17:00 — 신청서 제출"
    )
    many = [_deadline(day) for day in (20, 21, 22, 23, 24)]
    lines = deadline_line(many, NOW).split("\n")
    assert len(lines) == 4 and lines[-1] == "_외 2건_"
    assert deadline_line([_deadline(5)], NOW).startswith("🚨 *내일 마감*")
    assert deadline_line([_deadline(3)], NOW) is None


def test_ai_summary_replaces_preview():
    post = rich_post(1, ai=AISummary("요약 <b>", "석사과정", "11/27까지 제출"))
    texts = [e["text"] for b in post_blocks(post) if b["type"] == "context" for e in b["elements"]]
    assert texts[0] == "🤖 요약 &lt;b&gt;\n👥 석사과정  ·  ✅ 11/27까지 제출"
    assert not any("본문 미리보기" in t for t in texts)


def _ref(i: int) -> NoticeRef:
    return NoticeRef(
        "notice",
        str(i),
        "긴 공지 제목 " * 30,
        f"{BASE}/x?bbsidx={i}",
        posted=date(2026, 11, 2),
        highlight="논문" if i % 2 else None,
    )


def test_reminder_message_limits_and_mention():
    items = [(_ref(i), _deadline(5, "라벨 " * 30)) for i in range(30)]
    message = build_reminder_message(items, NOW, mention="<!here>")
    assert_slack_limits(message)
    assert message["text"].startswith("<!here> ⏰ 내일 마감")
    assert "12건" in message["blocks"][0]["text"]["text"]


def test_digest_message_limits():
    deadlines = [(_ref(i), _deadline(5 + i % 5)) for i in range(40)]
    posts = [_ref(i) for i in range(60)]
    message = build_digest_message(
        deadlines,
        posts,
        NOW,
        days=7,
        base_url=BASE,
        boards=("notice", "seminars", "admissions", "news"),
    )
    assert_slack_limits(message)
    text = json.dumps(message, ensure_ascii=False)
    assert "외 25건" in text and "외 48건" in text
    empty = build_digest_message([], [], NOW, days=7, base_url=BASE, boards=("notice",))
    assert "마감되는 공지가 없어요" in json.dumps(empty, ensure_ascii=False)


def test_deadline_change_message_limits():
    changes = [
        (_ref(i), _deadline(5) if i % 2 else None, _deadline(9, "라벨 " * 30)) for i in range(20)
    ]
    message = build_deadline_change_message(changes, NOW)
    assert_slack_limits(message)
    text = json.dumps(message, ensure_ascii=False)
    assert "~11.05 (목) 17:00~ → *11.09 (월) 17:00*" in text
    assert "🆕 *11.09 (월) 17:00* 추가" in text
    assert "20건" in message["blocks"][0]["text"]["text"] and "외 8건은" in text


def test_deadline_line_calendar_link():
    line = deadline_line([_deadline(27)], NOW, title="공지", url=f"{BASE}/1")
    assert "|📅 캘린더>" in line and "calendar.google.com" in line
    assert "캘린더" not in deadline_line([_deadline(27)], NOW)


def test_ping_includes_calendar_subscription():
    message = build_ping_message(
        Settings(), NOW, 1, None, calendar_url="https://calendar.google.com/x"
    )
    assert "마감 캘린더 구독하기" in json.dumps(message, ensure_ascii=False)


# ---------------------------------------------------------------------- v2.9: 출력 리뷰
def _all_blocks(message: dict) -> list[dict]:
    return message["blocks"] + message["attachments"][0]["blocks"]


def test_many_title_changes_stay_within_block_limit():
    """제목 변경 13건 이상이 한 실행에 오면 블록 상한(50)을 넘어 실행 전체가 죽던 문제."""
    changes = []
    for index in range(16):
        post = rich_post(6000 + index)
        post.deadlines = [Deadline(datetime(2026, 11, 27, 17, 0, tzinfo=KST), "신청", True)]
        changes.append(TitleChange(post, f"옛 제목 {index} (~11/20)"))
    message = build_title_change_message(changes, NOW)
    assert len(_all_blocks(message)) <= MAX_BLOCKS
    text = json.dumps(message, ensure_ascii=False)
    assert "외 6건" in text and "제목이 바뀐 글 16건" in text
    assert "~옛 제목" not in text  # 제목 속 '~' 와 겹치는 취소선을 쓰지 않음


def test_push_text_is_escaped_but_mention_kept():
    post = rich_post(7001, title="문화도시 R&D <지원사업> 안내", highlight="R&D")
    post.full_title = None
    (message, _), *_ = build_post_messages(
        BOARDS["notice"], [post], NOW, base_url=BASE, mention="<!here>"
    )
    assert message["text"].startswith("<!here> ")
    assert "R&amp;D &lt;지원사업&gt;" in message["text"]
    assert "<지원사업>" not in message["text"]


def test_alert_escapes_raw_error_text():
    health = Health(
        consecutive_failures=3,
        first_failure_at="2026-12-08T03:00:00+09:00",
        last_error="요청 실패 (<urllib3.connection.HTTPSConnection object>) <!channel> ```x```",
    )
    text = json.dumps(build_alert_message(health, 3, NOW), ensure_ascii=False)
    assert "<!channel>" not in text and "<urllib3" not in text
    assert "&lt;!channel&gt;" in text
    assert "2026-12-08T03:00" not in text  # 읽기 쉬운 시각으로


def test_place_only_event_change_shows_old_and_new_place():
    from gses_bot.events import Event
    from gses_bot.messages import build_event_change_message

    ref = NoticeRef(board="seminars", bbsidx="1", title="콜로키움", url=f"{BASE}/x")
    start = datetime(2026, 12, 9, 10, 30, tzinfo=KST)
    end = datetime(2026, 12, 9, 11, 30, tzinfo=KST)
    old = Event(start, end, False, "82동 113호")
    new = Event(start, end, False, "39동 201호")
    text = json.dumps(build_event_change_message([(ref, old, new)], NOW), ensure_ascii=False)
    assert "📍 *39동 201호* (이전 82동 113호)" in text
    assert "~12.09" not in text  # 시각에는 취소선 없음 (시각이 안 바뀜)


def test_reminder_header_with_mixed_days():
    ref = NoticeRef(board="notice", bbsidx="1", title="공고", url=f"{BASE}/x")
    now = datetime(2026, 11, 24, 9, 0, tzinfo=KST)
    items = [
        (ref, Deadline(datetime(2026, 11, 25, 17, 0, tzinfo=KST), "1차", True)),
        (ref, Deadline(datetime(2026, 11, 27, 17, 0, tzinfo=KST), "2차", True)),
    ]
    assert build_reminder_message(items, now)["text"].startswith("⏰ 마감 임박")
    assert build_reminder_message(items[:1], now)["text"].startswith("⏰ 내일 마감")


def test_card_with_many_deadlines_and_event_fits_section_limit():
    """마감 여러 줄 + 행사 줄 + 긴 제목이어도 section 3000자 안에서 잘리지 않아야 링크가 깨지지 않음."""
    from gses_bot.events import Event

    post = rich_post(7100)
    post.deadlines = [_deadline(day, "가" * 40) for day in (20, 21, 22, 23, 24)]
    post.events = [
        Event(
            datetime(2026, 11, 25, 14, 0, tzinfo=KST),
            datetime(2026, 11, 25, 17, 0, tzinfo=KST),
            False,
            "나" * 80,
            "https://snu-ac-kr.zoom.us/j/123456789",
        )
    ]
    section = post_blocks(post, now=NOW)[0]["text"]["text"]
    assert len(section) < 3000 and not section.endswith("…")
    assert section.count("calendar.google.com") == 2  # 첫 마감 + 행사


def test_cancelled_event_line_is_plain_text_without_strikethrough():
    """취소선(~…~)은 '10:00~10:50' 의 물결과 겹쳐 Slack 에서 깨집니다."""
    from gses_bot.events import Event
    from gses_bot.messages import event_line

    event = Event(
        datetime(2026, 12, 29, 10, 0, tzinfo=KST),
        datetime(2026, 12, 29, 10, 50, tzinfo=KST),
        False,
        "303동 661-6호",
        cancelled=True,
    )
    line = event_line([event], datetime(2026, 12, 28, 9, 0, tzinfo=KST))
    assert line == "❌ *행사 취소* · 12.29 (화) 10:00~10:50"


REF = NoticeRef("notice", "6350", "2027학년도 1학기 복적·재입학 업무처리 안내", f"{BASE}/x")


def test_reminder_and_change_text_name_the_notice():
    now = datetime(2026, 12, 27, 8, 30, tzinfo=KST)
    first = Deadline(datetime(2026, 12, 28, 18, 0, tzinfo=KST), "1차", True)
    text = build_reminder_message([(REF, first)], now)["text"]
    assert (
        text == "⏰ 내일 마감: 1차 (12.28 (월) 18:00) — 2027학년도 1학기 복적·재입학 업무처리 안내"
    )
    text = build_deadline_change_message([(REF, None, first)], now)["text"]
    assert (
        text
        == "📅 마감 일정 변경: 1차 12.28 (월) 18:00 — 2027학년도 1학기 복적·재입학 업무처리 안내"
    )
    bare = Deadline(first.at, "", True)  # 라벨이 없으면 제목을 한 번만
    assert build_reminder_message([(REF, bare)], now)["text"].count(REF.title) == 1


def test_card_keeps_twin_links_when_calendar_links_do_not_fit():
    post = rich_post(7100)
    post.deadlines = [_deadline(day, "가" * 40) for day in (20, 21, 22, 23, 24)]
    post.events = [
        Event(
            datetime(2026, 11, 25, 14, 0, tzinfo=KST),
            datetime(2026, 11, 25, 17, 0, tzinfo=KST),
            False,
            "나" * 80,
            "https://snu-ac-kr.zoom.us/j/123456789",
        )
    ]
    post.twins = [
        Twin(
            NoticeRef(
                key,
                f"{BOARDS[key].site_info.id_prefix}90{i}",
                post.display_title,
                BOARDS[key].view_url(BASE, f"{BOARDS[key].site_info.id_prefix}90{i}"),
                posted=date(2026, 11, 1),
            ),
            _deadline(27),
        )
        for i, key in enumerate(("gsai", "snuai"))
    ]
    section = post_blocks(post, now=NOW)[0]["text"]["text"]
    assert len(section) <= 3000 and not section.endswith("…")
    assert section.count("|AI") == 2  # 두 사이트 링크가 모두 온전함
    assert "calendar.google.com" not in section


def test_title_with_mention_tokens_is_escaped_in_push_text():
    post = Post("notice", "7001", "[긴급] <!channel> 공지 <@U0123ABCD>", f"{BASE}/x")
    post.highlight = "긴급"
    (message, _), *_ = build_post_messages(
        BOARDS["notice"], [post], NOW, base_url=BASE, mention="<!here> <@U0456WXYZ>"
    )
    assert message["text"].startswith("<!here> <@U0456WXYZ> 🔥 ")
    assert "&lt;!channel&gt; 공지 &lt;@U0123ABCD&gt;" in message["text"]
    assert "<!channel>" not in message["text"] and "<@U0123ABCD>" not in message["text"]


def test_event_reminder_header_with_mixed_days():
    now = datetime(2027, 1, 4, 8, 30, tzinfo=KST)
    today = Event(datetime(2027, 1, 4, 16, 0, tzinfo=KST), None, False)
    tomorrow = Event(datetime(2027, 1, 5, 11, 0, tzinfo=KST), None, False)
    mixed = build_event_reminder_message([(REF, today), (REF, tomorrow)], now)
    assert mixed["blocks"][0]["text"]["text"] == "🕒  다가오는 행사 · 2건"
    assert build_event_reminder_message([(REF, today)], now)["text"].startswith("🕒 오늘 행사")
    assert build_event_reminder_message([(REF, tomorrow)], now)["text"].startswith("🕒 내일 행사")
