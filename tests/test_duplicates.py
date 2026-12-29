"""여러 사이트에 올라온 같은 공지: 실제 제목 쌍으로 묶는 기준과 메시지를 확인합니다."""

import json
from datetime import date, datetime

import pytest

from gses_bot.boards import BOARDS
from gses_bot.bot import Bot
from gses_bot.deadlines import Deadline
from gses_bot.duplicates import fold, is_repost, same_notice, title_key
from gses_bot.messages import build_digest_message, build_post_messages
from gses_bot.models import NoticeRef, Post
from gses_bot.state import State
from gses_bot.utils import KST

from conftest import FakeSlack

NOW = datetime(2026, 12, 27, 9, 0, tzinfo=KST)


def ref(key, title, posted=date(2026, 12, 8)):
    board = "gsai" if key.startswith("gsai") else "snuai" if key.startswith("snuai") else "notice"
    return NoticeRef(board, key, title, f"https://x/{key}", posted=posted)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("2026학년도 2학기 강의평가 실시 안내", "2026학년도 2학기 강의 평가 실시 안내(~12/28)"),
        (
            "2027학년도 1학기 창업학점제 신청 안내",
            "2027학년도 1학기 창업학점제 신청 안내(~1/8까지 신청가능)",
        ),
        ("2027학년도 1학기 창업학점제 신청 안내", "2027-1 창업학점제 신청 공고"),
    ],
)
def test_same_notice_on_two_sites(a, b):
    assert same_notice(ref("6346", a), ref("gsai-18656", b))


@pytest.mark.parametrize(
    ("a", "b"),
    [
        # 실제로 마감이 다른 공지 (12.11 ↔ 12.23)
        ("2027학년도 1학기 교내장학금 신청 안내", "2027학년도 1학기 신입생 교내장학금 신청 안내"),
        ("2026학년도 2학기 강의평가 실시 안내", "2027학년도 1학기 강의평가 실시 안내"),
        ("2026학년도 2학기 장학생 선발 안내(석사)", "2026학년도 2학기 장학생 선발 안내(박사)"),
        ("합격자 안내", "합격자 안내"),  # 너무 짧아 구별이 안 됨
    ],
)
def test_similar_titles_are_not_merged(a, b):
    assert not same_notice(ref("6346", a), ref("snuai-75", b))


def test_far_apart_is_not_a_twin():
    title = "2026학년도 2학기 강의평가 실시 안내"
    assert title_key(title)
    assert not same_notice(ref("6346", title, date(2026, 6, 8)), ref("gsai-1", title))
    assert not same_notice(ref("6346", title, date(2026, 11, 8)), ref("6347", title))


def test_repost_on_the_same_site_needs_the_whole_title():
    title = "AI대학원 신설에 따른 소속 변경 신청 안내(1차)_1.18까지"
    assert is_repost(ref("gsai-18687", title), ref("gsai-18706", title))
    assert same_notice(ref("gsai-18687", title), ref("gsai-18706", title))
    assert not is_repost(ref("gsai-18687", title), ref("gsai-18706", title.replace("1차", "2차")))
    assert not is_repost(ref("gsai-18687", title), ref("snuai-80", title))  # 다른 사이트
    assert not is_repost(ref("6346", title), ref("6346", title))


def test_fold_needs_the_same_value():
    title = "2026학년도 2학기 강의평가 실시 안내"
    items = [(ref("6346", title), 1), (ref("gsai-1", title), 1), (ref("snuai-1", title), 2)]
    assert fold(items) == [(0, [1]), (2, [])]


def put(state, key, title, at, board):
    post = Post(board, key, title, f"https://x/{key}", posted=date(2026, 12, 8), detail_loaded=True)
    post.deadlines = [Deadline(at, "기간", True)] if at else []
    state.remember(post, datetime(2026, 12, 10, 9, 0, tzinfo=KST))
    state.mark_board_initialized(board, NOW)


class NoNetwork:
    request_count = 0

    def scan_board(self, *args, **kwargs):
        return []

    def enrich(self, post):
        return post


def test_reminder_is_sent_once_for_both_posts(settings):
    settings.boards = ("notice", "gsai")
    settings.deadline_recheck_hours = 0
    at = datetime(2026, 12, 28, 23, 59, tzinfo=KST)
    state = State.load(settings.state_file)
    put(state, "6346", "2026학년도 2학기 강의평가 실시 안내", at, "notice")
    put(state, "gsai-18656", "2026학년도 2학기 강의 평가 실시 안내(~12/28)", at, "gsai")
    state.save(settings.state_file, NOW)
    slack = FakeSlack()
    Bot(settings, scraper=NoNetwork(), slack=slack, clock=lambda: NOW).run()
    reminders = [m for m in slack.messages if m["text"].startswith("⏰")]
    assert len(reminders) == 1
    text = json.dumps(reminders[0], ensure_ascii=False)
    assert "내일 마감 · 1건" in text and "bid=18656" in text and "6346" in text
    seen = json.loads(settings.state_file.read_text(encoding="utf-8"))["seen"]
    assert seen["6346"]["reminded"] == seen["gsai-18656"]["reminded"]
    slack = FakeSlack()
    Bot(settings, scraper=NoNetwork(), slack=slack, clock=lambda: NOW).run()
    assert not [m for m in slack.messages if m["text"].startswith("⏰")]


def test_card_links_the_twin_and_its_deadline(settings):
    """6356 은 본문이 이미지뿐이라 마감을 모르지만, gsai 의 같은 공지에는 1/8 로 적혀 있습니다."""
    settings.boards = ("notice", "gsai")
    state = State()
    put(
        state,
        "gsai-18679",
        "2027학년도 1학기 창업학점제 신청 안내(~1/8까지 신청가능)",
        datetime(2027, 1, 8, 23, 59, tzinfo=KST),
        "gsai",
    )
    post = Post(
        "notice",
        "6356",
        "2027학년도 1학기 창업학점제 신청 안내",
        "https://x/6356",
        posted=date(2026, 12, 18),
    )
    Bot(settings, scraper=NoNetwork(), slack=FakeSlack())._link_twins(
        state, {"notice": [post]}, NOW
    )
    [(message, _)] = build_post_messages(BOARDS["notice"], [post], NOW, base_url="https://b")
    text = json.dumps(message, ensure_ascii=False)
    assert "🔁 같은 제목의 공지" in text and "마감 01.08" in text and "bid=18679" in text


def test_digest_counts_every_post_but_lists_the_notice_once():
    head = ref("6346", "2026학년도 2학기 강의평가 실시 안내")
    head.also = [ref("gsai-18656", "2026학년도 2학기 강의 평가 실시 안내(~12/28)")]
    message = build_digest_message(
        [], [head], NOW, days=7, base_url="https://b", boards=("notice", "gsai")
    )
    text = json.dumps(message, ensure_ascii=False)
    assert "새 글 2건" in text and "＋" in text and "외 " not in text
