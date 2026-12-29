"""내려간 글·다시 올라온 글·첨부 출처·일정 페이지의 표시, 설정과 문서의 짝 확인."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from test_messages import all_blocks, assert_slack_limits

from gses_bot.bot import Bot, RunReport, schedule_page_url
from gses_bot.config import Settings
from gses_bot.deadlines import Deadline
from gses_bot.events import Event
from gses_bot.exports import CalendarItem, EventItem, build_schedule
from gses_bot.messages import (
    MAX_TITLE_CHANGES,
    build_deadline_change_message,
    build_removed_message,
    post_blocks,
    twin_line,
)
from gses_bot.models import NoticeRef, Post, Twin
from gses_bot.report import summary_markdown
from gses_bot.state import State
from gses_bot.utils import KST

from conftest import BASE, NOW, FakeSlack

ROOT = Path(__file__).resolve().parent.parent


def test_summary_lists_removed_posts():
    ref = NoticeRef("notice", "6298", "논문 프로포절 공고", BASE)
    assert "내려간 공지 1건" in summary_markdown(RunReport(dry_run=True, removed=[(ref, [], [])]))


def test_source_line_needs_a_schedule():
    post = Post("notice", "1", "제목", BASE, dates_from="안내.hwp")
    post.deadlines = [Deadline(NOW - timedelta(hours=1), "신청", True)]
    assert "읽은 일정" not in post_blocks(post, now=NOW)[0]["text"]["text"]


def test_documented_variables_are_wired():
    documented = set(
        re.findall(r"^\| `(GSES_\w+)` \|", (ROOT / "README.md").read_text("utf-8"), re.M)
    )
    workflow = (ROOT / ".github/workflows/check_announcements.yml").read_text("utf-8")
    example = (ROOT / "env.example").read_text("utf-8")
    assert "GSES_DOCUMENTS" in documented
    assert [name for name in sorted(documented) if f"          {name}: $" not in workflow] == []
    assert [name for name in sorted(documented) if f"{name}=" not in example] == []


def test_documents_can_be_turned_off():
    assert Settings.from_env({}).documents
    assert not Settings.from_env({"GSES_DOCUMENTS": "false"}).documents


def _at(day, hour=17):
    return datetime(2026, 11, day, hour, tzinfo=KST)


def test_removed_message_escapes_lists_dates_and_caps():
    ref = NoticeRef("notice", "1", "<!channel> [장학] a|b & `신청` (~1/8)", BASE)
    due = [Deadline(_at(20), "신청", True)]
    seminar = [Event(start=_at(21, 10), end=_at(21, 11), all_day=False)]
    one = build_removed_message([(ref, due, seminar)], NOW)
    text = one["attachments"][0]["blocks"][0]["text"]["text"]
    assert "&lt;!channel&gt;" in text and "<!channel>" not in json.dumps(one)
    assert "마감 11.20 (금) 17:00" in text and "행사 11.21 (토) 10:00~11:00" in text
    many = build_removed_message([(ref, due, [])] * 60, NOW)
    assert_slack_limits(many)
    assert f"_외 {60 - MAX_TITLE_CHANGES}건_" in json.dumps(many, ensure_ascii=False)


def test_twin_line_separates_reposts_and_does_not_link_deleted_posts():
    due = Deadline(_at(20), "신청", True)
    old = NoticeRef("notice", "1", "제목", f"{BASE}/old", posted=date(2026, 11, 2))
    other = NoticeRef("gsai", "gsai-2", "제목", "https://gsai/2", posted=date(2026, 11, 3))
    assert twin_line([Twin(old, due, gone=True), Twin(other, due)], "notice") == (
        "♻️ 다시 올라온 글이에요  ·  이전 글 11.02 (삭제됨)\n"
        "🔁 같은 제목의 공지: 🤖 <https://gsai/2|AI협동과정 공지> 11.03 (마감 11.20 (금) 17:00)"
    )


def test_attachment_source_line_is_escaped():
    post = Post("notice", "1", "제목", BASE, deadlines=[Deadline(_at(20), "신청", True)])
    post.dates_from = "<안내> A&B.hwp"
    text = post_blocks(post, now=NOW)[0]["text"]["text"]
    assert "📎 첨부 「&lt;안내&gt; A&amp;B.hwp」에서 읽은 일정이에요" in text


def test_added_deadline_header():
    ref = NoticeRef("notice", "1", "제목", BASE)
    message = build_deadline_change_message([(ref, None, Deadline(_at(20), "신청", True))], NOW)
    assert all_blocks(message)[0]["text"]["text"] == "📅  마감 추가 · 1건"


def test_schedule_escapes_sorts_and_hides_past_items():
    def at(day, hour=17):
        return datetime(2026, 11, day, hour, tzinfo=KST)

    def ref(number, title):
        return NoticeRef("notice", str(number), title, f"{BASE}/?bbsidx={number}")

    twin = NoticeRef("gsai", "gsai-9", "제목", "https://gsai/9")
    late = Deadline(at(25), "늦은 마감", True)
    items = [
        CalendarItem(ref(1, "나중"), late, NOW, also=((twin, late),)),
        CalendarItem(ref(2, "a|b [x] <i>_c_ ~d~"), Deadline(at(20), "", True), NOW),
        CalendarItem(ref(3, "지난 마감"), Deadline(at(1), "", True), NOW),
    ]
    events = [
        EventItem(
            ref(4, "취소된 특강"), Event(start=at(9), end=None, all_day=False, cancelled=True), NOW
        ),
        EventItem(ref(5, "지난 특강"), Event(start=at(1), end=at(1, 18), all_day=False), NOW),
    ]
    page = build_schedule(items, events, [], NOW, title="서울대")
    rows = [line for line in page.splitlines() if line.startswith("| **")]
    assert rows == [
        rf"| **11.20 (금) 17:00** | 마감 | [a\|b \[x\] &lt;i&gt;\_c\_ \~d\~]({BASE}/?bbsidx=2) | 공지사항 |",
        f"| **11.25 (수) 17:00** | 늦은 마감 | [나중]({BASE}/?bbsidx=1) | 공지사항 · AI협동과정 공지 |",
        f"| **11.09 (월) 17:00** ❌ 취소 | - | [취소된 특강]({BASE}/?bbsidx=4) | 공지사항 |",
    ]
    assert "마감 2건" in page and "행사 1건" in page


def test_removal_notice_covers_only_upcoming_dates_of_wanted_posts():
    state = State()
    for key, title, days in (
        ("1", "장학금 신청", 5),
        ("2", "장학금 마감됨", -5),
        ("3", "셔틀버스 신청", 5),
    ):
        when = (NOW + timedelta(days=days)).isoformat()
        state.seen[key] = {
            "board": "notice",
            "title": title,
            "posted": "2026-11-01",
            "deadlines": [{"at": when, "label": "신청", "has_time": True}],
        }
    bot = Bot(Settings(exclude_keywords=("셔틀버스",)), scraper=object(), slack=FakeSlack())
    report = RunReport(dry_run=True)
    bot._mark_removed(state, report, list(state.seen.items()), NOW, True)
    assert [ref.bbsidx for ref, _, _ in report.removed] == ["1"]


def test_same_title_on_two_boards_of_one_site_keeps_both_cards():
    title = "AI대학원 2027학년도 장학생 선발 안내"
    posts = [
        Post(board, key, title, BASE, posted=date(2026, 11, 4))
        for board, key in (("snuai", "snuai-2"), ("snuai_contract", "snuai-1"))
    ]
    bot = Bot(Settings(fetch_details=False), scraper=object(), slack=FakeSlack())
    selected = bot._select(RunReport(new_posts=posts), NOW)
    assert {key: [p.bbsidx for p in chosen] for key, chosen in selected.items()} == {
        "snuai": ["snuai-2"],
        "snuai_contract": ["snuai-1"],
    }


def test_deleted_twin_on_another_site_is_not_shown():
    title = "2027학년도 1학기 창업학점제 신청 안내"
    state = State()
    for key, board in (("gsai-1", "gsai"), ("2", "notice")):
        state.seen[key] = {
            "board": board,
            "title": title,
            "posted": "2026-11-03",
            "first_seen": NOW.isoformat(),
            "gone_at": NOW.isoformat(),
        }
    post = Post("notice", "3", title, BASE, posted=date(2026, 11, 4))
    Bot(Settings(), scraper=object(), slack=FakeSlack())._link_twins(state, {"notice": [post]}, NOW)
    assert [(twin.ref.bbsidx, twin.gone) for twin in post.twins] == [("2", True)]


def test_schedule_link_needs_exports():
    settings = Settings(export_base_url="https://raw.githubusercontent.com/o/r/bot-state")
    assert schedule_page_url(settings) == "https://github.com/o/r/tree/bot-state"
    settings.exports = False
    assert schedule_page_url(settings) is None
