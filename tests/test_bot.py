from __future__ import annotations

import json
import re
from datetime import datetime

import pytest

from gses_bot.bot import EXIT_FAILURE, EXIT_OK, Bot, has_images
from gses_bot.deadlines import RULES_VERSION
from gses_bot.events import EVENT_RULES_VERSION
from gses_bot.models import AISummary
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
    assert sorted(report.exports_written) == ["deadlines.ics", "events.ics", "feed.xml"]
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
    state.seen["6290"]["events"] = [
        {"start": "2026-11-10T14:00+09:00", "end": "2026-11-10T15:00+09:00", "all_day": False}
    ]
    state.seen["6290"]["checked_at"] = at(11, 9).isoformat()
    state.save(settings.state_file, NOW)
    slack = FakeSlack(fail_on=1)
    report = bot_at(settings, scraper, at(11, 9, 11, 0), slack).run()
    assert report.event_reminders and report.slack_down
    assert slack.attempts == 1 and not report.digest_sent
