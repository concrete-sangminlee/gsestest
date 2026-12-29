from __future__ import annotations

import json
import re
from datetime import datetime

import pytest
from test_documents import pdf

from gses_bot.bot import EXIT_FAILURE, EXIT_OK, Bot, RunReport, has_images
from gses_bot.deadlines import RULES_VERSION
from gses_bot.events import EVENT_RULES_VERSION
from gses_bot.models import AISummary
from gses_bot.scraper import make_soup
from gses_bot.slack import SlackError
from gses_bot.state import State, StateError
from gses_bot.utils import KST

from conftest import BASE, NOW, FakeSlack

NEW_NOTICE = ["6303", "6301", "6298"]
NEW_SEMINAR = ["6290"]


def make_bot(settings, scraper, slack=None, alert=None) -> Bot:
    return Bot(settings, scraper=scraper, slack=slack, alert_slack=alert, clock=lambda: NOW)


def baseline(settings, scraper, forget=()):
    """기준점을 잡은 뒤 일부 글을 '아직 못 본 글'로 되돌립니다 (기준점은 NOW 한 시간 전)."""
    before = NOW.replace(hour=NOW.hour - 1)
    Bot(settings, scraper=scraper, slack=FakeSlack(), clock=lambda: before).run()
    state = State.load(settings.state_file)
    for bbsidx in forget:
        del state.seen[bbsidx]
    state.save(settings.state_file, NOW)
    scraper.request_count = 0


def saved(settings) -> dict:
    return json.loads(settings.state_file.read_text(encoding="utf-8"))


def notices(slack: FakeSlack) -> list[dict]:
    """리마인더(⏰ 마감 / 🕒 행사)를 뺀 메시지 — 기준점 단계에서도 임박한 리마인더는 갑니다."""
    return [m for m in slack.messages if not m["text"].startswith(("⏰", "🕒 오늘", "🕒 내일"))]


def sent_ids(slack: FakeSlack) -> list[str]:
    ids = []
    for message in slack.messages:
        for block in message["attachments"][0]["blocks"]:
            action = block.get("accessory", {}).get("action_id", "")
            if action.startswith("open-"):
                ids.append(action.removeprefix("open-"))
    return ids


def test_first_run_sets_baseline_silently(settings, scraper):
    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run()
    assert report.exit_code == EXIT_OK
    assert report.baseline == {"notice": 40, "seminars": 10}
    assert notices(slack) == []  # 새 글 알림 없음 (같은 날 세미나의 '오늘 행사' 리마인더만)
    data = saved(settings)
    assert set(data["boards"]) == {"notice", "seminars"}
    assert len(data["seen"]) == 50


def test_new_posts_are_sent_once(settings, scraper):
    baseline(settings, scraper, forget=NEW_NOTICE + NEW_SEMINAR)
    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run()

    assert report.exit_code == EXIT_OK
    assert len(slack.messages) == 2  # 게시판별 메시지
    assert sent_ids(slack) == ["6303", "6301", "6298", "6290"]  # 최신순 (등록일, ID)
    assert {p.bbsidx for p in report.sent} == set(NEW_NOTICE + NEW_SEMINAR)
    enriched = {p.bbsidx: p for p in report.sent}
    assert enriched["6298"].views == 92  # 상세 페이지 정보 반영
    assert enriched["6303"].detail_loaded is False  # 상세 404 여도 목록 정보로 전송
    assert set(NEW_NOTICE + NEW_SEMINAR) <= set(saved(settings)["seen"])

    again = FakeSlack()
    assert make_bot(settings, scraper, again).run().new_posts == []
    assert again.messages == []


def test_steady_state_uses_one_request_per_board(settings, scraper, session):
    baseline(settings, scraper)
    make_bot(settings, scraper, FakeSlack()).run()  # 최근 행사 글의 일시 보충 (한 번만)
    scraper.request_count = 0
    session.calls.clear()
    report = make_bot(settings, scraper, FakeSlack()).run()
    assert report.requests == 2
    assert not report.state_saved  # 변경 없으면 state 파일(=state 브랜치 커밋)도 그대로


def test_slack_failure_keeps_posts_for_retry(settings, scraper):
    baseline(settings, scraper, forget=NEW_NOTICE)
    report = make_bot(settings, scraper, FakeSlack(fail_on=1)).run()
    assert report.exit_code == EXIT_FAILURE
    assert report.slack_error
    assert not set(NEW_NOTICE) & set(saved(settings)["seen"])

    retry = FakeSlack()
    make_bot(settings, scraper, retry).run()
    assert sorted(sent_ids(retry)) == sorted(NEW_NOTICE)


def test_partial_failure_does_not_duplicate_sent_messages(settings, scraper):
    baseline(settings, scraper, forget=NEW_NOTICE + NEW_SEMINAR)
    first = FakeSlack(fail_on=2)
    report = make_bot(settings, scraper, first).run()
    assert sent_ids(first) == ["6303", "6301", "6298"]
    assert report.exit_code == EXIT_FAILURE
    assert [p.bbsidx for p in report.pending] == ["6290"]

    second = FakeSlack()
    make_bot(settings, scraper, second).run()
    assert sent_ids(second) == ["6290"]


def test_exclude_and_include_filters(settings, scraper):
    baseline(settings, scraper, forget=NEW_NOTICE)
    settings.exclude_keywords = ("공모전",)
    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run()
    assert sorted(sent_ids(slack)) == ["6298", "6301"]
    assert [p.bbsidx for p in report.filtered] == ["6303"]
    assert "6303" in saved(settings)["seen"]  # 제외된 글도 다시 판정하지 않도록 기록

    baseline(settings, scraper, forget=NEW_NOTICE)
    settings.exclude_keywords = ()
    settings.include_keywords = ("논문",)
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    assert sent_ids(slack) == ["6298"]


def test_cap_summarises_overflow(settings, scraper):
    forget = ["6303", "6302", "6301", "6300", "6299"]
    baseline(settings, scraper, forget=forget)
    settings.max_posts_per_run = 2
    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run()
    assert sent_ids(slack) == ["6303", "6302"]
    assert len(report.overflow) == 3
    assert "*3건*은 생략" in json.dumps(slack.messages[0], ensure_ascii=False)
    assert set(forget) <= set(saved(settings)["seen"])


def test_title_change_is_notified_once(settings, scraper):
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.update_title("6184", "[신입생 필독] 2026학년도 2학기 대학원생 연구윤리 교육 실시 안내")
    state.save(settings.state_file, NOW)

    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run()
    assert [c.post.bbsidx for c in report.title_changes] == ["6184"]
    assert len(slack.messages) == 1
    text = json.dumps(slack.messages[0], ensure_ascii=False)
    assert "제목이 바뀐 글" in text and "(연장)" in text
    assert saved(settings)["seen"]["6184"]["title"].endswith("(연장)")

    again = FakeSlack()
    make_bot(settings, scraper, again).run()
    assert again.messages == []


def test_title_change_silent_when_disabled(settings, scraper):
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.update_title("6184", "옛 제목")
    state.save(settings.state_file, NOW)
    settings.notify_title_changes = False
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    assert slack.messages == []
    assert saved(settings)["seen"]["6184"]["title"].endswith("(연장)")


def test_board_added_later_is_baselined_without_spam(settings, scraper):
    settings.boards = ("notice",)
    make_bot(settings, scraper, FakeSlack()).run()
    settings.boards = ("notice", "seminars")
    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run()
    assert report.baseline == {"seminars": 10}
    assert notices(slack) == []


def test_send_on_first_run_sends_only_latest(settings, scraper):
    settings.send_on_first_run = True
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    assert sent_ids(slack) == ["6303"]


def test_highlight_mentions(settings, scraper):
    baseline(settings, scraper, forget=["6298"])
    settings.highlight_keywords = ("논문",)
    settings.mention = "<!channel>"
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    assert slack.messages[0]["text"].startswith("<!channel> 🔥")


def test_image_block_error_falls_back_to_text(settings, scraper):
    baseline(settings, scraper, forget=["6301"])

    class ImageHostileSlack(FakeSlack):
        def post(self, payload):
            if has_images(payload):
                raise SlackError("invalid_blocks", code="invalid_blocks", status=400)
            super().post(payload)

    slack = ImageHostileSlack()
    report = make_bot(settings, scraper, slack).run()
    assert report.exit_code == EXIT_OK
    assert sent_ids(slack) == ["6301"]
    assert not has_images(slack.messages[0])


def test_failure_alert_and_recovery(settings, scraper, session):
    baseline(settings, scraper)
    settings.failure_alert_threshold = 2
    notice_url = f"{BASE}/news/notice/notice"
    session.fail.add(notice_url)
    slack, alert = FakeSlack(), FakeSlack()

    first = make_bot(settings, scraper, slack, alert).run()
    assert first.failed and first.exit_code == EXIT_OK  # 일시 장애는 조용히 넘김
    assert alert.messages == []

    second = make_bot(settings, scraper, slack, alert).run()
    assert second.exit_code == EXIT_FAILURE
    assert second.alert == "sent"
    assert "게시판 수집 장애" in json.dumps(alert.messages[0], ensure_ascii=False)

    make_bot(settings, scraper, slack, alert).run()
    assert len(alert.messages) == 1  # 장애 알림은 한 번만
    assert saved(settings)["health"]["consecutive_failures"] == 3

    session.fail.clear()
    recovered = make_bot(settings, scraper, slack, alert).run()
    assert recovered.alert == "recovered"
    assert "정상화" in json.dumps(alert.messages[-1], ensure_ascii=False)
    assert saved(settings)["health"]["consecutive_failures"] == 0


def test_failed_board_is_not_baselined(settings, scraper, session):
    session.fail.add(f"{BASE}/news/notice/seminars")
    report = make_bot(settings, scraper, FakeSlack()).run()
    assert report.baseline == {"notice": 40}
    assert "seminars" not in saved(settings)["boards"]


def test_dry_run_writes_nothing(settings, scraper):
    report = make_bot(settings, scraper).run(dry_run=True)
    assert report.baseline
    assert not settings.state_file.exists()

    baseline(settings, scraper, forget=["6298"])
    before = settings.state_file.read_text(encoding="utf-8")
    report = make_bot(settings, scraper).run(dry_run=True)
    assert [p.bbsidx for p in report.pending] == ["6298"]
    assert len(report.payloads) == 1
    assert settings.state_file.read_text(encoding="utf-8") == before


def test_force_init_reseeds_without_sending(settings, scraper):
    baseline(settings, scraper, forget=NEW_NOTICE)
    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run(force_init=True)
    assert slack.messages == []
    assert report.baseline == {"notice": 40, "seminars": 10}
    assert set(NEW_NOTICE) <= set(saved(settings)["seen"])


def test_v1_state_migrates_without_spam(settings, scraper):
    """v1 --init 은 최신 글 1개만 저장 → 그대로 쓰면 나머지 19개가 '새 글'로 쏟아졌음."""
    settings.state_file.write_text(
        json.dumps(
            {
                "processed_bbsidx": ["6303"],
                "last_updated": "2026-05-07T22:52:39",
                "initialized": True,
            }
        ),
        encoding="utf-8",
    )
    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run()
    assert notices(slack) == []
    assert report.baseline == {"notice": 40, "seminars": 10}
    assert saved(settings)["version"] == 2


def test_corrupt_state_fails_loudly(settings, scraper):
    settings.state_file.write_text("{broken", encoding="utf-8")
    with pytest.raises(StateError):
        make_bot(settings, scraper, FakeSlack()).run()


def test_test_post_does_not_touch_state(settings, scraper):
    slack = FakeSlack()
    post, message = make_bot(settings, scraper, slack).test_post("notice", "6298")
    assert post.bbsidx == "6298"
    assert "테스트 전송" in message["blocks"][0]["text"]["text"]
    assert len(slack.messages) == 1
    assert not settings.state_file.exists()


def test_ping(settings, scraper):
    slack = FakeSlack()
    make_bot(settings, scraper, slack).ping()
    assert "연결 테스트" in json.dumps(slack.messages[0], ensure_ascii=False)


def test_filtered_title_change_is_recorded_silently(settings, scraper):
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.update_title("6184", "옛 제목")
    state.save(settings.state_file, NOW)
    settings.exclude_keywords = ("연구윤리",)
    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run()
    assert report.title_changes == []
    assert slack.messages == []
    assert saved(settings)["seen"]["6184"]["title"].endswith("(연장)")


# ---------------------------------------------------------------------- 마감 리마인더
def at(month: int, day: int, hour: int = 9, minute: int = 10) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=KST)


def bot_at(settings, scraper, when, slack=None, **kwargs) -> Bot:
    return Bot(settings, scraper=scraper, slack=slack, clock=lambda: when, **kwargs)


def reminder_texts(slack: FakeSlack) -> list[str]:
    return [m["text"] for m in slack.messages if m["text"].startswith(("⏰", "<!"))]


def test_baseline_records_deadlines_of_recent_posts(settings, scraper):
    report = make_bot(settings, scraper, FakeSlack()).run()
    assert report.baseline_enriched >= 2
    deadlines = saved(settings)["seen"]["6298"]["deadlines"]
    assert deadlines[0] == {
        "at": "2026-11-27T17:00+09:00",
        "label": "논문 프로포절 신청서 제출",
        "has_time": True,
    }


def test_reminder_sent_once_on_the_morning_before(settings, scraper):
    baseline(settings, scraper)
    early = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 7, 50), early).run()
    assert reminder_texts(early) == []  # 아침 8시 전에는 대기

    slack = FakeSlack()
    report = bot_at(settings, scraper, at(11, 26, 9, 10), slack).run()
    assert [(r.bbsidx, d.label) for r, d in report.reminders] == [
        ("6298", "논문 프로포절 신청서 제출")
    ]
    (text,) = reminder_texts(slack)
    assert text.startswith("⏰ 내일 마감: 논문 프로포절 신청서 제출 (11.27 (금) 17:00)")
    assert saved(settings)["seen"]["6298"]["reminded"] == ["2026-11-27T17:00+09:00|1"]

    again = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 15, 0), again).run()
    bot_at(settings, scraper, at(11, 27, 9, 10), again).run()
    assert reminder_texts(again) == []


def test_multiple_offsets_and_late_recovery(settings, scraper):
    baseline(settings, scraper)
    settings.reminder_days = (3, 1, 0)
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 24, 10), slack).run()  # D-3
    bot_at(settings, scraper, at(11, 27, 9, 30), slack).run()  # D-1 을 놓치고 당일에 복귀
    texts = reminder_texts(slack)
    assert len(texts) == 2
    assert texts[1].startswith("⏰ 오늘 마감")
    keys = saved(settings)["seen"]["6298"]["reminded"]
    assert set(keys) == {f"2026-11-27T17:00+09:00|{k}" for k in (0, 1, 3)}


def test_reminders_respect_filters_and_disable(settings, scraper):
    baseline(settings, scraper)
    settings.exclude_keywords = ("프로포절",)
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 26), slack).run()
    assert reminder_texts(slack) == []

    settings.exclude_keywords = ()
    settings.reminder_days = ()
    bot_at(settings, scraper, at(11, 26), slack).run()
    assert reminder_texts(slack) == []


def test_init_and_dry_run_never_send_reminders(settings, scraper):
    baseline(settings, scraper)
    slack = FakeSlack()
    report = bot_at(settings, scraper, at(11, 26), slack).run(force_init=True)
    assert slack.messages == [] and report.reminders == []
    report = bot_at(settings, scraper, at(11, 26), slack).run(dry_run=True)
    assert slack.messages == [] and len(report.reminders) == 1
    assert "reminded" not in saved(settings)["seen"]["6298"]


def test_reminder_failure_is_retried(settings, scraper):
    baseline(settings, scraper)
    report = bot_at(settings, scraper, at(11, 26), FakeSlack(fail_on=1)).run()
    assert report.exit_code == EXIT_FAILURE
    assert "reminded" not in saved(settings)["seen"]["6298"]
    retry = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 9, 40), retry).run()
    assert len(reminder_texts(retry)) == 1


def test_passed_deadlines_are_pruned(settings, scraper):
    """지난 마감은 30일 동안 캘린더에 남았다가 정리됩니다 (리마인더는 다가오는 것만)."""
    baseline(settings, scraper)
    bot_at(settings, scraper, at(12, 20), FakeSlack()).run()
    kept = saved(settings)["seen"]["6298"]["deadlines"]
    assert kept and all(d["at"] < "2026-12-20" for d in kept)
    later = datetime(2027, 1, 20, 9, 0, tzinfo=KST)
    Bot(settings, scraper=scraper, slack=FakeSlack(), clock=lambda: later).run()
    assert "deadlines" not in saved(settings)["seen"]["6298"]


# ---------------------------------------------------------------------- 신규 글 카드
def test_new_post_card_shows_dday(settings, scraper):
    baseline(settings, scraper, forget=["6298"])
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    card = json.dumps(slack.messages[0], ensure_ascii=False)
    assert "*D-23* · 11.27 (금) 17:00 — 논문 프로포절 신청서 제출" in card
    # 마감 4건 → 3건은 한 줄씩, 나머지는 '외 1건'
    assert "⏰ *D-30* · 12.04 (금) 17:00 — 사유서 제출일" in card
    assert "_외 1건_" in card


def test_ai_summary_is_used_and_budgeted(settings, scraper):
    baseline(settings, scraper, forget=["6298", "6301"])

    class FakeSummarizer:
        def __init__(self):
            self.calls = []

        def summarize(self, post):
            self.calls.append(post.bbsidx)
            return AISummary("2줄 요약입니다.", "환경관리학과 석사과정", "11/27까지 제출")

    summarizer = FakeSummarizer()
    settings.ai_max_posts_per_run = 1
    slack = FakeSlack()
    report = make_bot_with(settings, scraper, slack, summarizer=summarizer).run()
    assert len(summarizer.calls) == 1  # 실행당 상한
    assert report.ai_summaries == 1
    card = json.dumps(slack.messages, ensure_ascii=False)
    assert "🤖 2줄 요약입니다." in card and "👥 환경관리학과 석사과정" in card


def make_bot_with(settings, scraper, slack, **kwargs) -> Bot:
    return Bot(settings, scraper=scraper, slack=slack, clock=lambda: NOW, **kwargs)


def test_board_routing(settings, scraper):
    baseline(settings, scraper, forget=["6303", "6290"])
    default, seminars = FakeSlack(), FakeSlack()
    make_bot_with(settings, scraper, default, routes={"seminars": seminars}).run()
    assert sent_ids(default) == ["6303"]
    assert sent_ids(seminars) == ["6290"]


def test_ping_reaches_every_channel(settings, scraper):
    default, seminars = FakeSlack(), FakeSlack()
    count = make_bot_with(settings, scraper, default, routes={"seminars": seminars}).ping()
    assert count == 2 and len(default.messages) == len(seminars.messages) == 1


# ---------------------------------------------------------------------- 주간 브리핑
def test_digest_lists_deadlines_and_new_posts(settings, scraper):
    baseline(settings, scraper)
    slack = FakeSlack()
    message = bot_at(settings, scraper, at(11, 23, 8, 41), slack).digest()
    text = json.dumps(message, ensure_ascii=False)
    assert "다가오는 마감 1건" in text and "논문 프로포절 신청서 제출" in text
    assert len(slack.messages) == 1
    assert saved(settings)["digest"]["last_sent_at"].startswith("2026-11-23T08:41")

    # 6일 안에는 다시 보내지 않고, force 면 보냄
    assert bot_at(settings, scraper, at(11, 25), slack).digest() is None
    assert bot_at(settings, scraper, at(11, 25), slack).digest(force=True) is not None
    assert len(slack.messages) == 2


def test_digest_counts_recent_posts(settings, scraper):
    baseline(settings, scraper)
    message = bot_at(settings, scraper, at(11, 9), FakeSlack()).digest(dry_run=True)
    text = json.dumps(message, ensure_ascii=False)
    assert "지난 7일 새 글" in text and "6303" in text
    assert "last_sent_at" not in saved(settings).get("digest", {})


def test_digest_without_state_is_skipped(settings, scraper):
    assert bot_at(settings, scraper, at(11, 9), FakeSlack()).digest() is None


# ---------------------------------------------------------------------- 마감 재확인 / 구독 파일
DETAIL_6298 = f"{BASE}/news/notice/notice?md=v&bbsidx=6298"


def move_proposal_deadline(session) -> None:
    """실제 공지처럼 제목은 그대로 두고 본문의 마감만 11/27 → 12/1 로 수정."""
    session.pages[DETAIL_6298] = session.pages[DETAIL_6298].replace("11. 27.(금)", "12. 1.(화)")


def change_texts(slack: FakeSlack) -> list[str]:
    return [m["text"] for m in slack.messages if m["text"].startswith("📅")]


def test_body_edit_moves_deadline_and_reminders_follow(settings, scraper, session):
    baseline(settings, scraper)
    move_proposal_deadline(session)

    soon = FakeSlack()
    bot_at(settings, scraper, at(11, 5, 9, 0), soon).run()  # 24시간 안 → 재확인 안 함
    assert change_texts(soon) == []

    slack = FakeSlack()
    report = bot_at(settings, scraper, at(11, 5, 14, 0), slack).run()
    assert report.rechecked >= 1
    assert [(r.bbsidx, o.at.day, n.at.day) for r, o, n in report.deadline_changes] == [
        ("6298", 27, 1)
    ]
    (text,) = change_texts(slack)
    assert text.startswith("📅 마감 일정 변경: 논문 프로포절 신청서 제출 12.01 (화) 17:00")
    assert saved(settings)["seen"]["6298"]["deadlines"][0]["at"] == "2026-12-01T17:00+09:00"

    again = FakeSlack()
    bot_at(settings, scraper, at(11, 6, 15, 0), again).run()
    assert change_texts(again) == []

    # 리마인더는 새 날짜 기준: 11/26 에는 없음, 11/30 아침에 '내일 마감'
    old_day, new_day = FakeSlack(), FakeSlack()
    bot_at(settings, scraper, at(11, 26), old_day).run()
    bot_at(settings, scraper, at(11, 30), new_day).run()
    assert reminder_texts(old_day) == []
    assert reminder_texts(new_day)[0].startswith("⏰ 내일 마감: 논문 프로포절 신청서 제출 (12.01")


def test_rules_upgrade_updates_silently(settings, scraper, session):
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.seen["6298"]["rules"] = 1  # 예전 규칙으로 뽑은 마감
    state.save(settings.state_file, NOW)
    move_proposal_deadline(session)
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 5, 14, 0), slack).run()
    assert change_texts(slack) == []
    entry = saved(settings)["seen"]["6298"]
    assert (
        entry["rules"] == RULES_VERSION and entry["deadlines"][0]["at"] == "2026-12-01T17:00+09:00"
    )


def test_deadline_change_failure_is_retried(settings, scraper, session):
    baseline(settings, scraper)
    move_proposal_deadline(session)
    report = bot_at(settings, scraper, at(11, 5, 14, 0), FakeSlack(fail_on=1)).run()
    assert report.exit_code == EXIT_FAILURE
    assert saved(settings)["seen"]["6298"]["deadlines"][0]["at"] == "2026-11-27T17:00+09:00"
    retry = FakeSlack()
    bot_at(settings, scraper, at(11, 5, 14, 30), retry).run()
    assert len(change_texts(retry)) == 1


def test_recheck_can_be_disabled(settings, scraper, session):
    baseline(settings, scraper)
    move_proposal_deadline(session)
    settings.deadline_recheck_hours = 0
    report = bot_at(settings, scraper, at(11, 6), FakeSlack()).run()
    assert report.rechecked == 0 and report.deadline_changes == []


def test_exports_written_once_and_deterministic(settings, scraper):
    report = make_bot(settings, scraper, FakeSlack()).run()
    directory = settings.state_file.parent
    assert sorted(report.exports_written) == [
        "deadlines.ics",
        "events.ics",
        "feed.xml",
        "schedule.md",
    ]
    ics = (directory / "deadlines.ics").read_bytes()
    assert b"UID:gses-6298-20261127T0800@gses-notice-bot" in ics
    assert b"<id>tag:gses-notice-bot,2026:post-6303</id>" in (directory / "feed.xml").read_bytes()
    again = make_bot(settings, scraper, FakeSlack()).run()
    assert again.exports_written == []
    settings.exports = False
    (directory / "deadlines.ics").unlink()
    make_bot(settings, scraper, FakeSlack()).run()
    assert not (directory / "deadlines.ics").exists()


def test_card_and_digest_have_calendar_links(settings, scraper):
    baseline(settings, scraper, forget=["6298"])
    settings.export_base_url = "https://raw.githubusercontent.com/o/r/bot-state"
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    assert "calendar.google.com/calendar/render?action=TEMPLATE" in json.dumps(slack.messages[0])
    digest = bot_at(settings, scraper, at(11, 23, 8, 41), FakeSlack()).digest()
    buttons = [
        e
        for b in digest["attachments"][0]["blocks"]
        if b["type"] == "actions"
        for e in b["elements"]
    ]
    urls = {b["action_id"]: b["url"] for b in buttons}
    assert urls["digest-calendar"] == (
        "https://calendar.google.com/calendar/render?cid="
        "webcal%3A%2F%2Fraw.githubusercontent.com%2Fo%2Fr%2Fbot-state%2Fdeadlines.ics"
    )
    assert urls["digest-events-calendar"].endswith("%2Fevents.ics")
    assert len(buttons) <= 5


# ---------------------------------------------------------------------- 자동 주간 브리핑
def digest_texts(slack: FakeSlack) -> list[str]:
    return [m["text"] for m in slack.messages if m["text"].startswith("🗓")]


def test_auto_digest_once_per_week_from_any_run(settings, scraper):
    baseline(settings, scraper)  # 11/04 (수)
    before = FakeSlack()
    bot_at(settings, scraper, at(11, 9, 7, 30), before).run()  # 월 07:30 — 아직 브리핑 시각 전
    assert digest_texts(before) == []

    slack = FakeSlack()
    report = bot_at(
        settings, scraper, at(11, 9, 11, 0), slack
    ).run()  # 월 11:00 (08:41 슬롯이 버려진 상황)
    assert report.digest_sent and len(digest_texts(slack)) == 1
    assert saved(settings)["digest"]["last_sent_at"].startswith("2026-11-09T11:00")

    again = FakeSlack()
    bot_at(settings, scraper, at(11, 10, 9, 0), again).run()  # 같은 주 → 다시 보내지 않음
    assert digest_texts(again) == []
    next_week = FakeSlack()
    bot_at(settings, scraper, at(11, 16, 8, 30), next_week).run()
    assert len(digest_texts(next_week)) == 1


def test_auto_digest_skips_when_too_late_or_disabled(settings, scraper):
    baseline(settings, scraper)
    late = FakeSlack()
    bot_at(settings, scraper, at(11, 12, 10, 0), late).run()  # 목요일: 월 08:00 에서 2일 넘음
    assert digest_texts(late) == []
    settings.digest_weekday = None
    off = FakeSlack()
    bot_at(settings, scraper, at(11, 9, 11, 0), off).run()
    assert digest_texts(off) == []


def test_auto_digest_dry_run_and_failure_retry(settings, scraper):
    baseline(settings, scraper)
    report = bot_at(settings, scraper, at(11, 9, 11, 0), FakeSlack()).run(dry_run=True)
    assert any(p["text"].startswith("🗓") for p in report.payloads)
    assert saved(settings).get("digest") == {}

    class DigestFails(FakeSlack):
        def post(self, payload):
            if payload["text"].startswith("🗓"):
                raise SlackError("boom", code="channel_not_found", status=404)
            super().post(payload)

    failed = bot_at(settings, scraper, at(11, 9, 11, 0), DigestFails()).run()
    assert failed.exit_code == EXIT_FAILURE and not failed.digest_sent
    retry = FakeSlack()
    bot_at(settings, scraper, at(11, 9, 11, 30), retry).run()
    assert len(digest_texts(retry)) == 1


def test_manual_digest_skips_after_auto_digest(settings, scraper):
    baseline(settings, scraper)
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 9, 8, 45), slack).run()
    assert bot_at(settings, scraper, at(11, 9, 8, 46), slack).digest() is None
    assert len(digest_texts(slack)) == 1


def test_manual_digest_mode_sends_exactly_one(settings, scraper):
    """workflow_dispatch mode=digest = run --with-digest: 자동 브리핑과 겹쳐도 한 번만."""
    baseline(settings, scraper)
    monday = FakeSlack()
    report = bot_at(settings, scraper, at(11, 9, 9, 10), monday).run(force_digest=True)
    assert report.digest_sent and len(digest_texts(monday)) == 1

    thursday = FakeSlack()  # 슬롯에서 2일 넘게 지나도 수동 요청이면 보냄
    bot_at(settings, scraper, at(11, 12, 10, 0), thursday).run(force_digest=True)
    assert len(digest_texts(thursday)) == 1
    after = FakeSlack()
    bot_at(settings, scraper, at(11, 12, 13, 0), after).run()
    assert digest_texts(after) == []


# ---------------------------------------------------------------------- 새 글 카드 = 리마인더
def test_new_post_card_replaces_reminder_due_now(settings, scraper):
    """리마인더 시각 이후에 올라온 글은 카드에 이미 '내일 마감'이 있으므로 리마인더를 또 보내지 않음."""
    baseline(settings, scraper, forget=["6298"])
    slack = FakeSlack()
    report = bot_at(settings, scraper, at(11, 26, 10, 0), slack).run()
    assert "6298" in sent_ids(slack)
    assert report.reminders == [] and reminder_texts(slack) == []
    assert saved(settings)["seen"]["6298"]["reminded"] == ["2026-11-27T17:00+09:00|1"]

    next_day = FakeSlack()
    bot_at(settings, scraper, at(11, 27, 9, 10), next_day).run()
    assert reminder_texts(next_day) == []


def test_post_seen_before_reminder_time_still_gets_reminder(settings, scraper):
    baseline(settings, scraper, forget=["6298"])
    bot_at(settings, scraper, at(11, 26, 7, 0), FakeSlack()).run()  # 새 글 알림 (리마인더 시각 전)
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 8, 10), slack).run()
    (text,) = reminder_texts(slack)
    assert text.startswith("⏰ 내일 마감: 논문 프로포절 신청서 제출")


def test_baseline_posts_are_not_treated_as_announced(settings, scraper):
    """기준점으로 조용히 기록된 글은 카드를 받은 적이 없으므로 리마인더를 보냅니다."""
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 10, 0), slack).run()  # 첫 실행 = 기준점
    assert len(reminder_texts(slack)) == 1


# ---------------------------------------------------------------------- 행사 일시·장소 (v2.4)
SEMINAR = f"{BASE}/news/notice/seminars?md=v&bbsidx=6290"


def event_reminder_texts(slack: FakeSlack) -> list[str]:
    return [m["text"] for m in slack.messages if m["text"].startswith("🕒 ")]


def card_texts(slack: FakeSlack) -> str:
    return "\n".join(
        block["text"]["text"]
        for message in slack.messages
        for block in message["attachments"][0]["blocks"]
        if block["type"] == "section"
    )


def test_new_seminar_card_shows_time_and_place(settings, scraper):
    baseline(settings, scraper, forget=["6290"])
    slack = FakeSlack()
    report = bot_at(settings, scraper, at(11, 4, 13, 40), slack).run()  # 세미나는 같은 날 15:00
    assert "6290" in sent_ids(slack)
    text = card_texts(slack)
    assert "🕒 *11.04 (수) 15:00~17:00*" in text
    assert "📍 서울대학교 환경대학원 82동 113호" in text
    # 새 글 카드가 일시를 이미 알렸으므로 같은 실행에서 '오늘 행사' 리마인더는 보내지 않음
    assert report.event_reminders == [] and event_reminder_texts(slack) == []
    stored = saved(settings)["seen"]["6290"]
    assert stored["events"] == [
        {
            "start": "2026-11-04T15:00+09:00",
            "all_day": False,
            "end": "2026-11-04T17:00+09:00",
            "place": "서울대학교 환경대학원 82동 113호",
        }
    ]
    assert stored["event_rules"] == EVENT_RULES_VERSION
    assert "deadlines" not in stored  # 행사 일시는 마감이 아님


def test_event_reminder_on_the_morning_before(settings, scraper):
    bot_at(settings, scraper, at(11, 2, 10, 0), FakeSlack()).run()  # 기준점 (세미나 일시 기록)
    early = FakeSlack()
    bot_at(settings, scraper, at(11, 3, 7, 30), early).run()
    assert event_reminder_texts(early) == []  # 아침 8시 전에는 대기

    slack = FakeSlack()
    report = bot_at(settings, scraper, at(11, 3, 10, 0), slack).run()
    assert [ref.bbsidx for ref, _ in report.event_reminders] == ["6290"]
    (text,) = event_reminder_texts(slack)
    assert text.startswith("🕒 내일 행사: [서울대학교 협동과정 조경학")
    assert "*내일* · 🕒 *11.04 (수) 15:00~17:00*" in card_texts(slack)

    again = FakeSlack()
    bot_at(settings, scraper, at(11, 3, 15, 0), again).run()
    bot_at(settings, scraper, at(11, 4, 16, 0), again).run()  # 행사 시작 후
    assert event_reminder_texts(again) == []


def test_event_reminders_can_be_disabled(settings, scraper):
    settings.event_reminder_days = ()
    bot_at(settings, scraper, at(11, 2, 10, 0), FakeSlack()).run()
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 3, 10, 0), slack).run()
    assert event_reminder_texts(slack) == []
    settings.event_reminder_days = (1,)
    settings.events = False
    bot_at(settings, scraper, at(11, 3, 11, 0), slack).run()
    assert event_reminder_texts(slack) == []


def test_digest_lists_this_weeks_events_and_ics_is_written(settings, scraper):
    settings.export_base_url = "https://raw.githubusercontent.com/o/r/bot-state"
    bot_at(settings, scraper, at(11, 1, 10, 0), FakeSlack()).run()
    slack = FakeSlack()
    report = bot_at(settings, scraper, at(11, 2, 9, 0), slack).run()  # 월요일 → 자동 브리핑
    assert report.digest_sent
    (digest,) = [m for m in slack.messages if m["text"].startswith("🗓")]
    assert digest["text"].endswith("행사 1건")
    assert "*🕒 앞으로 7일 행사 1건*" in card_texts(slack)
    ics = (settings.state_file.parent / "events.ics").read_text(encoding="utf-8")
    assert "UID:gses-ev-6290-20261104T0600@gses-notice-bot" in ics
    assert "LOCATION:서울대학교 환경대학원 82동 113호" in ics
    assert "STATUS:CONFIRMED" in ics


def test_cancelled_event_is_announced_once_and_not_reminded(settings, scraper, session):
    bot_at(settings, scraper, at(11, 2, 10, 0), FakeSlack()).run()
    session.pages[SEMINAR] = session.pages[SEMINAR].replace(
        '<span style="font-size: 24px;">',
        '<p>------------- 취 소 -------------</p><span style="font-size: 24px;">',
        1,
    )
    slack = FakeSlack()
    report = bot_at(settings, scraper, at(11, 3, 10, 30), slack).run()
    assert [(ref.bbsidx, new.cancelled) for ref, _, new in report.event_changes] == [("6290", True)]
    texts = [m["text"] for m in slack.messages]
    assert any(text.startswith("🕒 행사 일정 변경") and "(취소)" in text for text in texts)
    assert event_reminder_texts(slack) == [
        text for text in texts if text.startswith("🕒 행사 일정 변경")
    ]  # 취소된 행사는 리마인더 없음

    again = FakeSlack()
    bot_at(settings, scraper, at(11, 3, 12, 0), again).run()
    assert again.messages == []


# ---------------------------------------------------------------------- v2.7: 변경 감지·실패 처리 보강
def test_title_change_also_reports_deadline_change(settings, scraper, session):
    """제목과 마감이 같은 실행에서 바뀌어도 '마감 변경'(옛 날짜 → 새 날짜)을 알립니다."""
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.update_title("6298", "옛 제목")
    state.save(settings.state_file, NOW)
    move_proposal_deadline(session)
    for notify in (True, False):
        settings.notify_title_changes = notify
        slack = FakeSlack()
        report = bot_at(settings, scraper, at(11, 5, 14, 0), slack).run()
        if notify:
            assert [d[2].at.day for d in report.deadline_changes] == [1]
            assert len(change_texts(slack)) == 1
            assert "11.27" in change_texts(slack)[0] or "11.27" in json.dumps(slack.messages)
            break


def test_unsent_change_is_retried_when_other_change_message_fails(settings, scraper, session):
    """마감 변경 알림 전송이 실패하면 같은 실행의 행사 변경도 기록하지 않아 다음 실행에서 둘 다 다시 감지."""
    bot_at(settings, scraper, at(11, 2, 10, 0), FakeSlack()).run()
    move_proposal_deadline(session)
    session.pages[SEMINAR] = session.pages[SEMINAR].replace("15:00~17:00", "16:00~18:00", 1)
    failed = bot_at(settings, scraper, at(11, 3, 10, 30), FakeSlack(fail_on=1)).run()
    assert failed.exit_code == EXIT_FAILURE
    stored = saved(settings)["seen"]["6290"]["events"][0]
    assert stored["start"] == "2026-11-04T15:00+09:00"  # 알리지 못한 행사 변경은 반영 안 됨
    retry = FakeSlack()
    report = bot_at(settings, scraper, at(11, 3, 11, 0), retry).run()
    assert report.deadline_changes and report.event_changes
    texts = [m["text"] for m in retry.messages]
    assert any(t.startswith("📅 마감 일정 변경") for t in texts)
    assert any(t.startswith("🕒 행사 일정 변경") for t in texts)


def test_deleted_post_leaves_recheck_queue_and_stops_reminders(settings, scraper, session):
    """다시 읽기가 3번(하루 간격) 연속 실패한 글은 삭제된 것으로 보고 마감을 지웁니다."""
    baseline(settings, scraper)
    del session.pages[DETAIL_6298]  # 글 삭제 → 상세 404
    for day in (6, 7, 8):
        bot_at(settings, scraper, at(11, day, 10), FakeSlack()).run()
        entry = saved(settings)["seen"]["6298"]
        if day < 8:
            assert entry["detail_failures"] == day - 5 and entry["deadlines"]
    assert "deadlines" not in entry and "detail_failures" not in entry
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 9, 10), slack).run()
    assert reminder_texts(slack) == []


def test_all_day_event_reminder_until_noon(settings, scraper):
    """종일 행사는 당일 정오 전까지는 '오늘 행사'로 알릴 수 있음 (실행 간격이 18시간씩 벌어져도)."""
    from gses_bot.events import Event

    bot_at(settings, scraper, at(11, 2, 10, 0), FakeSlack()).run()
    settings.deadline_recheck_hours = 0  # 아래에서 넣은 종일 행사를 다시 읽기로 덮어쓰지 않게
    state = State.load(settings.state_file)
    state.seen["6290"]["events"] = [
        Event(at(11, 10, 0, 0), None, True).to_dict()  # 종일 행사
    ]
    state.save(settings.state_file, NOW)
    early = FakeSlack()
    bot_at(settings, scraper, at(11, 9, 7, 0), early).run()  # 전날 아침 8시 전
    assert event_reminder_texts(early) == []
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 10, 1, 0), slack).run()  # 다음 실행은 당일 새벽
    assert [t.split(":")[0] for t in event_reminder_texts(slack)] == ["🕒 오늘 행사"]
    late = FakeSlack()
    bot_at(settings, scraper, at(11, 10, 13, 0), late).run()
    assert event_reminder_texts(late) == []


def test_failed_board_scan_does_not_prune(settings, scraper, session):
    """수집에 실패한 게시판의 글은 '보이는 글'이 아니므로, 그 실행에서는 state 를 정리하지 않습니다."""
    baseline(settings, scraper)
    settings.max_state_entries = 40  # 50건 → 정리 대상 10건
    session.fail.add(f"{BASE}/news/notice/notice")
    report = make_bot(settings, scraper, FakeSlack()).run()
    assert report.failed and len(saved(settings)["seen"]) == 50
    session.fail.clear()
    make_bot(settings, scraper, FakeSlack()).run()
    assert len(saved(settings)["seen"]) <= 50


def test_stale_full_title_is_dropped_after_title_change(settings, scraper):
    from gses_bot.models import Post

    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.seen["6298"]["full_title"] = "아주 긴 옛 전체 제목"
    post = Post(board="notice", bbsidx="6298", title=state.seen["6298"]["title"], url="x")
    post.full_title = state.seen["6298"]["title"]
    post.detail_loaded = True
    state.update_details(post, NOW)
    assert "full_title" not in state.seen["6298"]


# ---------------------------------------------------------------------- 실패한 알림을 잃지 않기
def rename_6298(settings) -> None:
    state = State.load(settings.state_file)
    state.update_title("6298", "옛 제목")
    state.save(settings.state_file, NOW)


def change_kinds(slack: FakeSlack) -> list[str]:
    """제목 변경(✏️)·마감 변경(📅) 알림만."""
    return [m["text"][0] for m in slack.messages if m["text"][0] in "✏📅"]


@pytest.mark.parametrize(("fail_on", "retried"), [(1, ["✏", "📅"]), (2, ["📅"])])
def test_failed_change_alerts_are_sent_next_run(settings, scraper, session, fail_on, retried):
    baseline(settings, scraper)
    rename_6298(settings)
    move_proposal_deadline(session)
    failed = bot_at(settings, scraper, at(11, 5, 9, 0), FakeSlack(fail_on=fail_on)).run()
    assert failed.exit_code == EXIT_FAILURE

    retry = FakeSlack()
    bot_at(settings, scraper, at(11, 5, 9, 30), retry).run()
    assert change_kinds(retry) == retried
    assert "change_pending" not in saved(settings)["seen"]["6298"]

    again = FakeSlack()
    bot_at(settings, scraper, at(11, 5, 10, 0), again).run()
    assert change_kinds(again) == []


def test_unsent_extension_survives_the_old_deadline(settings, scraper, session):
    """연장 알림이 실패한 뒤 옛 마감이 지나도, 다음 실행이 연장을 알리고 리마인더도 보냅니다."""
    baseline(settings, scraper)
    rename_6298(settings)
    move_proposal_deadline(session)
    bot_at(settings, scraper, at(11, 27, 16, 0), FakeSlack(fail_on=2)).run()
    assert saved(settings)["seen"]["6298"]["change_pending"] is True

    later, eve = FakeSlack(), FakeSlack()
    bot_at(settings, scraper, at(11, 27, 18, 0), later).run()
    assert change_kinds(later) == ["📅"]
    bot_at(settings, scraper, at(11, 30, 9, 0), eve).run()
    assert reminder_texts(eve)[0].startswith("⏰ 내일 마감")


def test_unreadable_detail_is_read_later(settings, scraper, session):
    """새 글 카드를 보낼 때 상세를 못 읽어도 다음 실행에서 마감을 찾아 리마인더를 보냅니다."""
    baseline(settings, scraper, forget=["6298"])
    session.fail.add(DETAIL_6298)
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    assert sent_ids(slack) == ["6298"]
    assert "deadlines" not in saved(settings)["seen"]["6298"]

    session.fail.clear()
    quiet = FakeSlack()
    make_bot(settings, scraper, quiet).run()
    entry = saved(settings)["seen"]["6298"]
    assert entry["deadlines"] and "detail_pending" not in entry
    assert change_texts(quiet) == []

    eve = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 9, 0), eve).run()
    assert len(reminder_texts(eve)) == 1


def test_unreadable_detail_is_not_retried_forever(settings, scraper, session):
    baseline(settings, scraper, forget=["6298"])
    session.fail.add(DETAIL_6298)
    for _ in range(12):
        make_bot(settings, scraper, FakeSlack()).run()
    assert "detail_pending" not in saved(settings)["seen"]["6298"]
    session.calls.clear()
    make_bot(settings, scraper, FakeSlack()).run()
    assert DETAIL_6298 not in [url for url, _ in session.calls]


def test_dates_added_after_the_card_are_reminded_once(settings, scraper, session):
    """카드를 보낼 때 없던 마감이 리마인더 시각 뒤에 생기면 '카드로 알렸음'으로 치지 않습니다."""
    baseline(settings, scraper, forget=["6298"])
    page = session.pages[DETAIL_6298]
    session.pages[DETAIL_6298] = re.sub(r"\d+\.\s*\d+\.\s*\([월화수목금]\)", "추후 공지", page)
    bot_at(settings, scraper, at(11, 26, 10, 0), FakeSlack()).run()
    state = State.load(settings.state_file)
    assert "deadlines" not in state.seen["6298"]
    state.update_title("6298", "옛 제목")  # 제목을 고치며 마감을 추가한 상황
    state.save(settings.state_file, NOW)
    session.pages[DETAIL_6298] = page

    slack, again = FakeSlack(), FakeSlack()
    bot_at(settings, scraper, at(11, 26, 14, 0), slack).run()
    bot_at(settings, scraper, at(11, 26, 18, 0), again).run()
    assert len(reminder_texts(slack)) == 1
    assert reminder_texts(again) == []


def test_dead_routed_channel_does_not_block_others(settings, scraper):
    baseline(settings, scraper, forget=["6303", "6290"])
    default, dead = FakeSlack(), FakeSlack(fail_on=1)
    bot = Bot(
        settings,
        scraper=scraper,
        slack=default,
        routes={"notice": dead},
        clock=lambda: at(11, 26),
    )
    report = bot.run()
    assert report.exit_code == EXIT_FAILURE
    assert sent_ids(default) == ["6290"]
    assert reminder_texts(default)  # 기본 채널의 리마인더도 그대로
    assert "6303" not in saved(settings)["seen"] and "6290" in saved(settings)["seen"]


def test_overflow_of_a_failed_board_is_not_marked_seen(settings, scraper):
    baseline(settings, scraper, forget=NEW_NOTICE)
    settings.max_posts_per_run = 1
    routes = {"notice": FakeSlack(fail_on=1)}
    make_bot_with(settings, scraper, FakeSlack(), routes=routes).run()
    assert not set(NEW_NOTICE) & set(saved(settings)["seen"])


def test_failed_event_reminder_stops_the_digest(settings, scraper):
    """기본 채널이 실패하면 같은 실행의 나머지 알림(월요일 브리핑)도 다음으로 미룹니다."""
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    for entry in state.seen.values():
        for key in ("deadlines", "events", "rules"):
            entry.pop(key, None)
        entry["event_rules"] = EVENT_RULES_VERSION
        entry["dates_lost"] = True
    state.seen["6290"]["events"] = [
        {"start": "2026-11-10T14:00+09:00", "end": "2026-11-10T15:00+09:00", "all_day": False}
    ]
    state.seen["6290"]["checked_at"] = at(11, 9).isoformat()
    state.save(settings.state_file, NOW)
    slack = FakeSlack(fail_on=1)
    report = bot_at(settings, scraper, at(11, 9, 11, 0), slack).run()
    assert report.event_reminders and report.slack_down
    assert slack.attempts == 1 and not report.digest_sent


# ---------------------------------------------------------------------- 다시 읽기 주기
def detail_reads(session, bbsidx: str = "6298") -> int:
    return sum(1 for url, _ in session.calls if url.endswith(f"bbsidx={bbsidx}"))


def test_imminent_deadline_is_reread_every_run(settings, scraper, session):
    """마감 이틀 전부터는 하루 한 번이 아니라 실행마다 읽어 막판 연장을 잡습니다."""
    baseline(settings, scraper)
    bot_at(settings, scraper, at(11, 20, 9, 0), FakeSlack()).run()
    session.calls.clear()
    bot_at(settings, scraper, at(11, 20, 15, 0), FakeSlack()).run()  # 일주일 전: 하루 한 번
    assert detail_reads(session) == 0

    bot_at(settings, scraper, at(11, 26, 9, 0), FakeSlack()).run()
    session.calls.clear()
    bot_at(settings, scraper, at(11, 26, 10, 0), FakeSlack()).run()  # 3시간 안에는 다시 읽지 않음
    assert detail_reads(session) == 0
    move_proposal_deadline(session)
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 13, 0), slack).run()
    assert detail_reads(session) == 1
    assert change_texts(slack)[0].startswith("📅 마감 일정 변경")


def test_extension_after_the_deadline_is_caught_once(settings, scraper, session):
    """마감이 지난 뒤 본문만 고쳐 연장한 공지: 반나절 뒤 한 번 더 읽어 알립니다."""
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    entry = state.seen["6298"]
    entry["deadlines"] = entry["deadlines"][:1]  # 11/27 17:00 하나만 남김
    entry["checked_at"] = at(11, 27, 15, 0).isoformat()
    state.save(settings.state_file, NOW)
    page = session.pages[DETAIL_6298]
    keep = page.split("11. 27.(금)")
    session.pages[DETAIL_6298] = re.sub(r"\d+\.\s*\d+\.\s*\([월화수목]\)", "추후 공지", page)
    assert len(keep) > 1 and "11. 27.(금)" in session.pages[DETAIL_6298]

    session.calls.clear()
    bot_at(settings, scraper, at(11, 27, 20, 0), FakeSlack()).run()  # 지난 지 3시간: 아직
    assert detail_reads(session) == 0
    move_proposal_deadline(session)
    slack = FakeSlack()
    report = bot_at(settings, scraper, at(11, 28, 9, 0), slack).run()
    assert detail_reads(session) == 1
    assert (27, 1) in [(o.at.day, n.at.day) for _, o, n in report.deadline_changes if o]
    assert change_texts(slack)[0].startswith("📅 마감 일정 변경")

    session.calls.clear()
    session.pages[DETAIL_6298] = session.pages[DETAIL_6298].replace("12. 1.(화)", "11. 27.(금)")
    state = State.load(settings.state_file)
    state.seen["6298"]["deadlines"] = state.seen["6298"]["deadlines"][:1]
    state.seen["6298"]["deadlines"][0]["at"] = "2026-11-27T17:00+09:00"
    state.save(settings.state_file, NOW)
    bot_at(settings, scraper, at(11, 28, 13, 0), FakeSlack()).run()  # 이미 한 번 확인함
    assert detail_reads(session) == 0


def test_new_rules_rescan_recent_posts_silently(settings, scraper, session):
    """추출 규칙이 좋아지면 이미 지나간 최근 글에서도 새 마감을 찾습니다 (알림 없이)."""
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    assert state.rules == {"deadlines": RULES_VERSION, "events": EVENT_RULES_VERSION}
    state.rules = {"deadlines": RULES_VERSION - 1, "events": EVENT_RULES_VERSION}
    for key in ("deadlines", "rules", "checked_at"):  # 옛 규칙으로는 마감을 못 찾았던 글
        state.seen["6298"].pop(key)
    state.save(settings.state_file, NOW)

    settings.deadline_recheck_max = 50
    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run()
    data = saved(settings)
    assert data["seen"]["6298"]["deadlines"] and data["seen"]["6298"]["dates_added_at"]
    assert "rescan" not in data["seen"]["6298"]
    assert notices(slack) == [] and report.deadline_changes == []

    for _ in range(2):  # 가짜 사이트에 상세가 없는 글들은 세 번 시도하고 그만둠
        make_bot(settings, scraper, FakeSlack()).run()
    assert not any("rescan" in entry for entry in saved(settings)["seen"].values())
    session.calls.clear()
    scraper.request_count = 0
    again = make_bot(settings, scraper, FakeSlack()).run()
    assert again.requests == 2 and not again.state_saved

    eve = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 9, 0), eve).run()
    assert len(reminder_texts(eve)) == 1


def test_rescan_gives_up_on_deleted_posts(settings, scraper, session):
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.rules = {}
    state.save(settings.state_file, NOW)
    settings.deadline_recheck_max = 50
    for _ in range(4):
        make_bot(settings, scraper, FakeSlack()).run()
    assert not any("rescan" in entry for entry in saved(settings)["seen"].values())


def test_rescan_waits_out_a_site_outage(settings, scraper, session):
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.rules = {}
    state.save(settings.state_file, NOW)
    settings.deadline_recheck_max = 50
    session.fail.add(f"{BASE}/news/notice/seminars")
    for _ in range(4):
        make_bot(settings, scraper, FakeSlack()).run()
    pending = [k for k, entry in saved(settings)["seen"].items() if "rescan" in entry]
    assert pending  # 장애 중에 읽지 못한 글은 표시를 유지


def keep_only_the_proposal_deadline(session) -> None:
    """6298 본문에 마감이 11/27 17:00 하나만 남게 합니다."""
    page = session.pages[DETAIL_6298].replace("2026.12.4.(금)", "추후 공지")
    session.pages[DETAIL_6298] = re.sub(r"\d+\.\s*\d+\.\s*\([월수]\)", "추후 공지", page)


def test_unsent_extension_is_retried_when_no_other_deadline_remains(settings, scraper, session):
    """마감이 하나뿐인 글: 연장 알림이 실패한 사이 옛 마감이 지나도 다음 실행이 바로 알립니다."""
    keep_only_the_proposal_deadline(session)
    baseline(settings, scraper)
    assert len(saved(settings)["seen"]["6298"]["deadlines"]) == 1
    move_proposal_deadline(session)
    failed = bot_at(settings, scraper, at(11, 27, 16, 0), FakeSlack(fail_on=1)).run()
    assert failed.deadline_changes and failed.slack_down

    later, eve = FakeSlack(), FakeSlack()
    bot_at(settings, scraper, at(11, 27, 18, 0), later).run()  # 17:00 마감은 지남
    assert len(change_texts(later)) == 1
    bot_at(settings, scraper, at(11, 30, 9, 0), eve).run()
    assert reminder_texts(eve)[0].startswith("⏰ 내일 마감")


def test_unsent_event_change_is_announced_after_the_old_time(settings, scraper, session):
    """행사 연기 알림이 실패한 사이 옛 시각이 지나도, 다음 실행이 새 일정을 알립니다."""
    bot_at(settings, scraper, at(11, 2, 10, 0), FakeSlack()).run()  # 기준점: 11/04 15:00~17:00
    moved = session.pages[SEMINAR].replace("11. 04.(수) 15:00", "11. 11.(수) 15:00", 1)
    assert moved != session.pages[SEMINAR]
    session.pages[SEMINAR] = moved
    failed = bot_at(settings, scraper, at(11, 4, 14, 0), FakeSlack(fail_on=1)).run()
    assert failed.event_changes and failed.slack_down
    assert saved(settings)["seen"]["6290"]["events"][0]["start"] == "2026-11-04T15:00+09:00"

    retry = FakeSlack()
    bot_at(settings, scraper, at(11, 4, 18, 0), retry).run()  # 옛 행사(~17:00)는 이미 끝남
    assert [m["text"] for m in retry.messages if m["text"].startswith("🕒 행사 일정 변경")]
    assert saved(settings)["seen"]["6290"]["events"][0]["start"] == "2026-11-11T15:00+09:00"


def stale_rules(settings, *, forget_dates_of: str | None = None) -> None:
    state = State.load(settings.state_file)
    state.rules = {"deadlines": RULES_VERSION - 1, "events": EVENT_RULES_VERSION}
    if forget_dates_of:
        for key in ("deadlines", "rules", "checked_at"):
            state.seen[forget_dates_of].pop(key)
    state.save(settings.state_file, NOW)
    settings.deadline_recheck_max = 50


def test_rescan_retries_a_post_that_could_not_be_read_once(settings, scraper, session):
    """다시 읽기가 한 번 실패했다고 포기하지 않습니다 (게시판 목록은 정상, 이 글만 잠깐 안 읽힘)."""
    baseline(settings, scraper)
    stale_rules(settings, forget_dates_of="6298")
    session.fail.add(DETAIL_6298)
    make_bot(settings, scraper, FakeSlack()).run()
    assert saved(settings)["seen"]["6298"]["rescan"] == 1
    session.fail.clear()
    make_bot(settings, scraper, FakeSlack()).run()
    entry = saved(settings)["seen"]["6298"]
    assert entry["deadlines"] and "rescan" not in entry


def test_rescan_does_not_rush_the_deletion_of_a_dated_post(settings, scraper, session):
    """일정이 남은 글은 규칙이 바뀐 뒤에도 하루 간격으로만 실패를 셉니다 (연속 3번 실행 ≠ 사흘)."""
    baseline(settings, scraper)
    stale_rules(settings)
    session.fail.add(DETAIL_6298)
    for hour in (14, 18, 22):
        bot_at(settings, scraper, at(11, 5, hour, 0), FakeSlack()).run()
    entry = saved(settings)["seen"]["6298"]
    assert entry["deadlines"] and entry["detail_failures"] == 1 and "rescan" not in entry


def test_unreadable_detail_waits_out_a_site_outage(settings, scraper, session):
    """사이트 장애 중의 실패는 '상세를 못 읽은 새 글'의 재시도 횟수로 세지 않습니다."""
    baseline(settings, scraper, forget=["6298"])
    session.fail.add(DETAIL_6298)
    make_bot(settings, scraper, FakeSlack()).run()  # 카드는 보냈지만 상세는 못 읽음
    session.fail.add(f"{BASE}/news/notice/seminars")
    for _ in range(10):
        make_bot(settings, scraper, FakeSlack()).run()
    assert "detail_pending" in saved(settings)["seen"]["6298"]
    session.fail.clear()
    make_bot(settings, scraper, FakeSlack()).run()
    assert saved(settings)["seen"]["6298"]["deadlines"]


def test_overflow_posts_still_get_their_deadlines_and_reminders(settings, scraper):
    """상한을 넘어 '외 N건'으로만 알린 글도 상세를 읽어 마감을 기록하고 리마인더를 보냅니다."""
    baseline(settings, scraper, forget=NEW_NOTICE)
    settings.max_posts_per_run = 1
    slack = FakeSlack()
    report = make_bot(settings, scraper, slack).run()
    assert sent_ids(slack) == ["6303"] and "6298" in [p.bbsidx for p in report.overflow]
    entry = saved(settings)["seen"]["6298"]
    assert entry["deadlines"][0]["at"] == "2026-11-27T17:00+09:00" and "detail_pending" not in entry

    eve = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 9, 0), eve).run()
    assert len(reminder_texts(eve)) == 1


def test_extension_after_the_deadline_survives_a_long_gap_between_runs(settings, scraper, session):
    """실행이 하루 넘게 비어도(실측 최대 26시간) 마감 뒤 연장을 놓치지 않습니다."""
    keep_only_the_proposal_deadline(session)
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.seen["6298"]["checked_at"] = at(11, 27, 15, 0).isoformat()
    state.save(settings.state_file, NOW)
    move_proposal_deadline(session)
    slack = FakeSlack()
    report = bot_at(settings, scraper, at(11, 29, 9, 0), slack).run()  # 마감 40시간 뒤
    assert [(o.at.day, n.at.day) for _, o, n in report.deadline_changes] == [(27, 1)]
    assert len(change_texts(slack)) == 1


# ---------------------------------------------------------------------- 일정·알림을 잃지 않기
def test_detail_outage_of_a_few_hours_keeps_imminent_deadlines(settings, scraper, session):
    """목록은 되고 상세만 몇 시간 막힌 경우: 세 번 연속 실행에서 실패해도 마감을 지우지 않습니다."""
    baseline(settings, scraper)
    bot_at(settings, scraper, at(11, 26, 8, 30), FakeSlack()).run()
    session.fail.add(DETAIL_6298)
    for hour in (12, 16, 20, 23):
        bot_at(settings, scraper, at(11, 26, hour, 0), FakeSlack()).run()
    entry = saved(settings)["seen"]["6298"]
    assert len(entry["deadlines"]) == 4 and entry["detail_failures"] == 1

    session.fail.clear()
    bot_at(settings, scraper, at(11, 27, 3, 0), FakeSlack()).run()
    assert "detail_failures" not in saved(settings)["seen"]["6298"]
    assert "detail_failed_at" not in saved(settings)["seen"]["6298"]
    eve = FakeSlack()
    bot_at(settings, scraper, at(12, 3, 9, 0), eve).run()
    assert "사유서 제출일" in reminder_texts(eve)[0]


def test_failed_check_after_the_deadline_is_retried(settings, scraper, session):
    """마감 뒤 확인이 한 번 실패해도 사흘 안에는 다시 읽어 연장을 알립니다."""
    keep_only_the_proposal_deadline(session)
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.seen["6298"]["checked_at"] = at(11, 27, 15, 0).isoformat()
    state.save(settings.state_file, NOW)
    move_proposal_deadline(session)
    session.fail.add(DETAIL_6298)
    bot_at(settings, scraper, at(11, 28, 9, 0), FakeSlack()).run()
    session.fail.clear()
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 28, 13, 0), slack).run()
    assert len(change_texts(slack)) == 1


def test_title_change_seen_first_by_a_recheck_is_still_announced(settings, scraper, session):
    """목록 수집이 실패한 실행에서 상세만 다시 읽어도, 다음 실행이 제목 변경을 알립니다."""
    baseline(settings, scraper)
    listing = f"{BASE}/news/notice/notice"
    old = saved(settings)["seen"]["6298"]["title"]
    for url in (listing, DETAIL_6298):
        assert old in session.pages[url]
        session.pages[url] = session.pages[url].replace(old, f"{old} (기한 연장)")
    bot = bot_at(settings, scraper, at(11, 5, 14, 0), FakeSlack())
    state = State.load(settings.state_file)
    post = scraper.fetch_post("notice", "6298")  # 목록 스캔보다 먼저 새 제목을 본 상황
    bot._extract_deadlines(post, at(11, 5, 14, 0))
    entry = state.seen["6298"]
    entry["checked_at"] = at(11, 4, 9, 0).isoformat()
    bot._recheck_deadlines(state, RunReport(), at(11, 5, 14, 0), False)
    state.save(settings.state_file, at(11, 5, 14, 0))
    assert entry["checked_at"].startswith("2026-11-05")

    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 5, 18, 0), slack).run()
    assert "✏" in change_kinds(slack)


def test_reminder_is_not_repeated_when_wiped_dates_come_back(settings, scraper):
    baseline(settings, scraper)
    bot_at(settings, scraper, at(11, 26, 9, 0), FakeSlack()).run()
    state = State.load(settings.state_file)
    kept = state.seen["6298"].pop("deadlines")
    state.prune_deadlines(at(11, 26, 10, 0))
    state.seen["6298"]["deadlines"] = kept
    state.save(settings.state_file, at(11, 26, 10, 0))
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 14, 0), slack).run()
    assert reminder_texts(slack) == []
    state.prune_deadlines(at(12, 31, 9, 0))  # 한 달이 지나면 기록도 정리
    assert "2026-11-27T17:00+09:00|1" not in state.seen["6298"].get("reminded", [])


@pytest.mark.parametrize("phase", ["_send_event_reminders", "_update_health"])
def test_crash_after_sending_does_not_repeat_messages(settings, scraper, monkeypatch, phase):
    """알림을 보낸 뒤 실행이 끊겨도 다음 실행이 같은 제목 변경·리마인더를 다시 보내지 않습니다."""
    baseline(settings, scraper)
    rename_6298(settings)

    def crash(*args, **kwargs):
        raise RuntimeError("실행 중단")

    first, second = FakeSlack(), FakeSlack()
    with monkeypatch.context() as patch:
        patch.setattr(Bot, phase, crash)
        with pytest.raises(RuntimeError):
            bot_at(settings, scraper, at(11, 26, 9, 0), first).run()
    assert change_kinds(first) == ["✏"] and len(reminder_texts(first)) == 1
    bot_at(settings, scraper, at(11, 26, 9, 30), second).run()
    assert change_kinds(second) == [] and reminder_texts(second) == []


def test_unreachable_board_is_not_reread_and_reminders_still_go(settings, scraper, session):
    """목록이 응답하지 않는 사이트의 상세까지 기다리다 실행 제한 시간을 넘기지 않습니다."""
    baseline(settings, scraper)
    session.fail.add(f"{BASE}/news/notice/notice")
    session.calls.clear()
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 26, 9, 0), slack).run()
    assert detail_reads(session) == 0
    assert len(reminder_texts(slack)) == 1


def test_title_change_filter_uses_the_full_title(settings, scraper, session):
    baseline(settings, scraper)
    rename_6298(settings)
    title = saved(settings)["seen"]["6298"].get("full_title") or ""
    session.pages[DETAIL_6298] = re.sub(
        r"(\(Master/Dept\. of Environmental Management\))",
        r"\1 꼬리말키워드",
        session.pages[DETAIL_6298],
    )
    assert "꼬리말키워드" not in title
    settings.include_keywords = ("꼬리말키워드",)
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 5, 9, 0), slack).run()
    assert change_kinds(slack)[:1] == ["✏"]


def test_summary_says_state_was_saved_when_only_a_card_was_sent(settings, scraper):
    baseline(settings, scraper, forget=["6301"])
    assert make_bot(settings, scraper, FakeSlack()).run().state_saved


# ---------------------------------------------------------------------- 첨부 문서의 일정
FILE_6301 = f"{BASE}/news/notice/notice?md=down&bbsidx=6301&fileidx=5704"
DETAIL_6301 = f"{BASE}/news/notice/notice?md=v&bbsidx=6301"


def with_document(session, text: str = "Application deadline: November 27, 2026 17:00") -> None:
    session.files[FILE_6301] = pdf(text)


def test_deadline_is_read_from_the_attachment(settings, scraper, session):
    """본문에 날짜가 없고 '붙임 참조' 뿐인 글: 카드에 첨부에서 읽은 마감과 그 출처를 보여 줍니다."""
    baseline(settings, scraper, forget=["6301"])
    with_document(session)
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    card = json.dumps(notices(slack), ensure_ascii=False)
    assert "11.27 (금) 17:00" in card and "에서 읽은 일정이에요" in card
    entry = saved(settings)["seen"]["6301"]
    assert entry["deadlines"][0]["at"] == "2026-11-27T17:00+09:00"
    assert entry["dates_from"].endswith(".pdf")
    eve = FakeSlack()
    bot_at(settings, scraper, at(11, 26), eve).run()
    assert any("6301" in json.dumps(m) for m in eve.messages if m["text"].startswith("⏰"))


def test_attachment_is_not_downloaded_when_the_body_has_dates(settings, scraper, session):
    baseline(settings, scraper, forget=["6298"])
    session.calls.clear()
    make_bot(settings, scraper, FakeSlack()).run()
    assert not [url for url, _ in session.calls if "md=down" in url]


def test_document_reading_can_be_turned_off(settings, scraper, session):
    settings.documents = False
    baseline(settings, scraper, forget=["6301"])
    with_document(session)
    session.calls.clear()
    make_bot(settings, scraper, FakeSlack()).run()
    assert FILE_6301 not in [url for url, _ in session.calls]


def test_failed_download_is_retried_next_run(settings, scraper, session):
    baseline(settings, scraper, forget=["6301"])
    with_document(session)
    session.fail.add(FILE_6301)
    make_bot(settings, scraper, FakeSlack()).run()
    assert "detail_pending" in saved(settings)["seen"]["6301"]
    session.fail.clear()
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    entry = saved(settings)["seen"]["6301"]
    assert entry["deadlines"] and "detail_pending" not in entry
    assert change_texts(slack) == []  # 처음부터 있던 마감이므로 '추가' 알림이 아님


def test_recorded_dates_survive_a_failed_download(settings, scraper, session):
    baseline(settings, scraper, forget=["6301"])
    with_document(session)
    make_bot(settings, scraper, FakeSlack()).run()
    session.fail.add(FILE_6301)
    session.calls.clear()
    bot_at(settings, scraper, at(11, 6), FakeSlack()).run()
    assert FILE_6301 in [url for url, _ in session.calls]
    entry = saved(settings)["seen"]["6301"]
    assert entry["deadlines"] and entry["dates_from"]


# ---------------------------------------------------------------------- 날짜 없던 글의 후속 확인
def test_deadline_added_later_is_announced(settings, scraper, session):
    """올라올 때는 날짜가 없던 글에 며칠 뒤 마감이 생기면 '마감 추가' 로 알립니다."""
    baseline(settings, scraper, forget=["6301"])
    make_bot(settings, scraper, FakeSlack()).run()
    assert "deadlines" not in saved(settings)["seen"]["6301"]
    session.calls.clear()
    bot_at(settings, scraper, at(11, 4, 20), FakeSlack()).run()  # 하루가 지나기 전
    assert DETAIL_6301 not in [url for url, _ in session.calls]

    with_document(session)
    slack, again = FakeSlack(), FakeSlack()
    bot_at(settings, scraper, at(11, 5, 14), slack).run()
    (text,) = change_texts(slack)
    assert text.startswith("📅 마감 추가:") and "11.27 (금) 17:00" in text
    bot_at(settings, scraper, at(11, 5, 18), again).run()
    assert change_texts(again) == []


def test_dateless_post_is_followed_up_three_times_only(settings, scraper, session):
    baseline(settings, scraper, forget=["6301"])
    make_bot(settings, scraper, FakeSlack()).run()
    session.calls.clear()
    for day in range(5, 16):
        for hour in (9, 15, 21):
            bot_at(settings, scraper, at(11, day, hour), FakeSlack()).run()
    assert [url for url, _ in session.calls].count(DETAIL_6301) == 3


def test_unsent_added_deadline_is_retried(settings, scraper, session):
    baseline(settings, scraper, forget=["6301"])
    make_bot(settings, scraper, FakeSlack()).run()
    with_document(session)
    bot_at(settings, scraper, at(11, 5, 14), FakeSlack(fail_on=1)).run()
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 5, 14, 30), slack).run()
    assert [t for t in change_texts(slack) if t.startswith("📅 마감 추가")]


# ---------------------------------------------------------------------- 내려간 글 · 다시 올라온 글
def take_down(session, bbsidx: str) -> None:
    """목록과 상세에서 글을 지웁니다."""
    for url in [u for u in session.pages if f"bbsidx={bbsidx}" in u]:
        del session.pages[url]
    for page in ("", "?page=2"):
        url = f"{BASE}/news/notice/notice{page}"
        soup = make_soup(session.pages[url])
        for row in soup.select("ul.tbl_tbody > li"):
            if row.select_one(f"a[href*='bbsidx={bbsidx}']"):
                row.decompose()
        session.pages[url] = str(soup)


def removed_texts(slack: FakeSlack) -> list[str]:
    return [m["text"] for m in slack.messages if m["text"].startswith("🗑")]


def test_removed_post_stops_reminders_and_is_announced_once(settings, scraper, session):
    baseline(settings, scraper)
    take_down(session, "6298")
    slack, again, eve = FakeSlack(), FakeSlack(), FakeSlack()
    bot_at(settings, scraper, at(11, 4, 20), slack).run()
    assert len(removed_texts(slack)) == 1 and "프로포절" in removed_texts(slack)[0]
    assert saved(settings)["seen"]["6298"]["gone_at"]
    directory = settings.state_file.parent
    for name in ("deadlines.ics", "feed.xml", "schedule.md"):
        assert "6298" not in (directory / name).read_text(encoding="utf-8")
    bot_at(settings, scraper, at(11, 5), again).run()
    bot_at(settings, scraper, at(11, 26), eve).run()
    assert removed_texts(again) == [] and reminder_texts(eve) == []


def test_unsent_removal_notice_is_retried(settings, scraper, session):
    baseline(settings, scraper)
    take_down(session, "6298")
    bot_at(settings, scraper, at(11, 4, 20), FakeSlack(fail_on=1)).run()
    assert "gone_at" not in saved(settings)["seen"]["6298"]
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 4, 21), slack).run()
    assert len(removed_texts(slack)) == 1


def test_missing_from_the_list_alone_is_not_a_removal(settings, scraper, session):
    """목록에서만 안 보이고 글은 열리면(목록 개편, 게시판 이동) 그대로 두고, 매번 확인하지 않습니다."""
    baseline(settings, scraper)
    page = session.pages[DETAIL_6298]
    take_down(session, "6298")
    session.pages[DETAIL_6298] = page
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 4, 20), slack).run()
    assert removed_texts(slack) == [] and "gone_at" not in saved(settings)["seen"]["6298"]
    session.calls.clear()
    bot_at(settings, scraper, at(11, 4, 22), FakeSlack()).run()
    assert detail_reads(session) == 0


def test_outage_is_not_mistaken_for_a_removal(settings, scraper, session):
    baseline(settings, scraper)
    take_down(session, "6298")
    session.fail.add(DETAIL_6298)  # 503
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 4, 20), slack).run()
    assert removed_texts(slack) == [] and saved(settings)["seen"]["6298"]["deadlines"]


def test_post_that_comes_back_is_tracked_again(settings, scraper, session):
    baseline(settings, scraper)
    pages = dict(session.pages)
    take_down(session, "6298")
    bot_at(settings, scraper, at(11, 4, 20), FakeSlack()).run()
    session.pages = pages
    bot_at(settings, scraper, at(11, 5), FakeSlack()).run()
    assert "gone_at" not in saved(settings)["seen"]["6298"]
    eve = FakeSlack()
    bot_at(settings, scraper, at(11, 26), eve).run()
    assert len(reminder_texts(eve)) == 1


def test_repost_card_names_the_earlier_post(settings, scraper, session):
    """지우고 같은 제목으로 다시 올린 글: 카드에 '다시 올라온 글' 표시, 삭제 알림은 보내지 않음."""
    baseline(settings, scraper, forget=["6303"])
    state = State.load(settings.state_file)
    listed = next(p for p in scraper.scan_board("notice", lambda _: True) if p.bbsidx == "6303")
    state.seen["6900"] = {
        "board": "notice",
        "title": listed.title,
        "posted": "2026-11-03",
        "first_seen": at(11, 3).isoformat(),
        "deadlines": [{"at": "2026-11-20T18:00+09:00", "label": "신청", "has_time": True}],
        "rules": RULES_VERSION,
        "event_rules": EVENT_RULES_VERSION,
        "checked_at": at(11, 4).isoformat(),
    }
    state.save(settings.state_file, NOW)
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 4, 20), slack).run()
    card = json.dumps(notices(slack), ensure_ascii=False)
    assert "♻️ 다시 올라온 글이에요" in card
    assert "이전 글 11.03 (삭제됨)" in card and "bbsidx=6900" not in card
    assert removed_texts(slack) == []
    assert saved(settings)["seen"]["6900"]["gone_at"]


def test_same_title_twice_in_one_run_is_one_card(settings, scraper, session):
    baseline(settings, scraper, forget=["6303", "6301"])
    url = f"{BASE}/news/notice/notice"
    posts = {p.bbsidx: p for p in scraper.scan_board("notice", lambda _: True)}
    session.pages[url] = session.pages[url].replace(posts["6301"].title, posts["6303"].title)
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    assert sent_ids(slack) == ["6303"]
    assert "♻️ 다시 올라온 글이에요" in json.dumps(slack.messages, ensure_ascii=False)
    assert "6301" in saved(settings)["seen"]
    again = FakeSlack()
    make_bot(settings, scraper, again).run()
    assert sent_ids(again) == []


# ---------------------------------------------------------------------- 일정 페이지
def test_schedule_page_and_digest_link(settings, scraper):
    settings.export_base_url = "https://raw.githubusercontent.com/o/r/bot-state"
    make_bot(settings, scraper, FakeSlack()).run()
    page = (settings.state_file.parent / "schedule.md").read_text(encoding="utf-8")
    assert "| **11.27 (금) 17:00** | 논문 프로포절 신청서 제출 |" in page
    assert "다가오는 행사" in page and "D-" not in page
    digest = bot_at(settings, scraper, at(11, 23, 8, 41), FakeSlack()).digest(dry_run=True)
    assert "https://github.com/o/r/tree/bot-state" in json.dumps(digest)


def test_error_page_instead_of_the_file_keeps_recorded_dates(settings, scraper, session):
    baseline(settings, scraper, forget=["6301"])
    with_document(session)
    make_bot(settings, scraper, FakeSlack()).run()
    session.files[FILE_6301] = b"<html><script>alert('error')</script></html>"
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 6), slack).run()
    assert saved(settings)["seen"]["6301"]["deadlines"] and change_texts(slack) == []


def test_another_attachment_does_not_replace_the_recorded_one(settings, scraper, session):
    """두 첨부 중 앞의 것을 못 받은 실행이 뒤의 것(영문판) 일정으로 바꾸고 알리지 않습니다."""
    second = f"{BASE}/guide.pdf"
    baseline(settings, scraper, forget=["6301"])
    with_document(session)
    make_bot(settings, scraper, FakeSlack()).run()
    page = session.pages[DETAIL_6301]
    soup = make_soup(page)
    files = soup.select_one(".bbs-file")
    extra = make_soup(f"<p><a href='{second}'>Guide.pdf</a></p>").p
    files.append(extra)
    session.pages[DETAIL_6301] = str(soup)
    session.files[second] = pdf("Submission deadline: December 4, 2026")
    session.fail.add(FILE_6301)
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 6), slack).run()
    entry = saved(settings)["seen"]["6301"]
    assert [d["at"][:10] for d in entry["deadlines"]] == ["2026-11-27"]
    assert second in [url for url, _ in session.calls] and change_texts(slack) == []


def test_baseline_retries_an_attachment_it_could_not_download(settings, scraper, session):
    with_document(session)
    session.fail.add(FILE_6301)
    make_bot(settings, scraper, FakeSlack()).run()
    session.fail.clear()
    slack = FakeSlack()
    make_bot(settings, scraper, slack).run()
    assert saved(settings)["seen"]["6301"]["deadlines"] and change_texts(slack) == []


def test_failed_followup_is_tried_again(settings, scraper, session):
    baseline(settings, scraper, forget=["6301"])
    make_bot(settings, scraper, FakeSlack()).run()
    with_document(session)
    session.fail.add(DETAIL_6301)
    bot_at(settings, scraper, at(11, 11, 14), FakeSlack()).run()  # 7일째 확인이 실패
    session.fail.clear()
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 11, 18), slack).run()
    assert [t for t in change_texts(slack) if t.startswith("📅 마감 추가")]


def test_removing_a_cancelled_event_is_silent(settings, scraper, session):
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    entry = state.seen["6298"]
    entry.pop("deadlines")
    entry["events"] = [
        {"start": "2026-11-20T14:00+09:00", "all_day": False, "cancelled": True},
    ]
    state.save(settings.state_file, NOW)
    take_down(session, "6298")
    slack = FakeSlack()
    bot_at(settings, scraper, at(11, 4, 20), slack).run()
    assert saved(settings)["seen"]["6298"]["gone_at"] and removed_texts(slack) == []


def test_status_does_not_count_removed_posts_as_pending(settings, scraper):
    baseline(settings, scraper)
    state = State.load(settings.state_file)
    state.seen["6298"].update(rescan=0, gone_at=NOW.isoformat())
    state.seen["6301"]["rescan"] = 0
    state.save(settings.state_file, NOW)
    assert make_bot(settings, scraper).status()["rescan_pending"] == 1
