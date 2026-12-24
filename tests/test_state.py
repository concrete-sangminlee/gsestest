from __future__ import annotations

import json

import pytest

from gses_bot.models import Post
from gses_bot.state import State, StateError

from conftest import NOW


def _post(bbsidx: str, title: str = "제목", board: str = "notice") -> Post:
    return Post(board=board, bbsidx=bbsidx, title=title, url=f"u{bbsidx}", category="분류")


def test_missing_file_is_fresh(tmp_path):
    state = State.load(tmp_path / "state.json")
    assert not state.exists
    assert state.seen == {}
    assert not state.board_initialized("notice")


def test_round_trip_and_sorted_output(tmp_path):
    path = tmp_path / "state.json"
    state = State()
    for bbsidx in ("5", "100", "42"):
        state.remember(_post(bbsidx), NOW)
    state.mark_board_initialized("notice", NOW)
    assert state.save(path, NOW)

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 2
    assert list(raw["seen"]) == ["100", "42", "5"]
    assert raw["seen"]["42"] == {
        "board": "notice",
        "title": "제목",
        "category": "분류",
        "first_seen": "2026-11-04T13:30:00+09:00",
    }
    loaded = State.load(path)
    assert loaded.exists and loaded.is_seen("42") and loaded.board_initialized("notice")
    assert not loaded.dirty


def test_save_is_skipped_when_unchanged(tmp_path):
    path = tmp_path / "state.json"
    state = State()
    state.remember(_post("1"), NOW)
    assert state.save(path, NOW)
    before = path.read_text(encoding="utf-8")
    loaded = State.load(path)
    assert loaded.save(path, NOW.replace(hour=20)) is False
    assert path.read_text(encoding="utf-8") == before


def test_save_leaves_no_temp_files(tmp_path):
    path = tmp_path / "nested" / "state.json"
    State().save(path, NOW)
    assert [p.name for p in path.parent.iterdir()] == ["state.json"]


def test_v1_migration(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "processed_bbsidx": ["6300", 6299, "abc"],
                "last_updated": "2026-05-07T22:52:00",
                "initialized": True,
            }
        ),
        encoding="utf-8",
    )
    state = State.load(path)
    assert state.migrated_from == 1
    assert set(state.seen) == {"6300", "6299"}
    # v1 기준점은 신뢰할 수 없으므로 게시판은 미초기화 → 첫 실행에서 조용히 기준점을 다시 잡음
    assert not state.board_initialized("notice")
    assert state.dirty
    assert state.save(path, NOW)
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 2


def test_remember_fills_missing_metadata_without_overwriting_title():
    state = State(seen={"7": {"board": None, "title": None, "category": None, "first_seen": None}})
    state.remember(_post("7", "새 제목"), NOW)
    assert state.stored_title("7") == "새 제목"
    state.remember(_post("7", "또 다른 제목"), NOW)
    assert state.stored_title("7") == "새 제목"
    state.update_title("7", "변경됨")
    assert state.stored_title("7") == "변경됨"


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", '{"version": 99}'])
def test_invalid_files_raise(tmp_path, content):
    path = tmp_path / "state.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(StateError):
        State.load(path)


def test_prune_keeps_visible_posts():
    state = State()
    for bbsidx in range(1, 11):
        state.remember(_post(str(bbsidx)), NOW)
    removed = state.prune(5, protect={"1", "2"})
    assert removed == 5
    assert set(state.seen) == {"1", "2", "8", "9", "10"}


def test_health_failure_and_recovery():
    state = State()
    assert state.record_success() is None
    state.record_failure("x" * 5000, NOW)
    health = state.record_failure("timeout", NOW)
    assert health.consecutive_failures == 2
    assert health.first_failure_at == "2026-11-04T13:30:00+09:00"
    health.alert_sent = True
    previous = state.record_success()
    assert previous.consecutive_failures == 2 and previous.alert_sent
    assert state.health.consecutive_failures == 0 and not state.health.alert_sent


def test_deadlines_reminders_and_pruning(tmp_path):
    from datetime import datetime

    from gses_bot.deadlines import Deadline
    from gses_bot.utils import KST

    path = tmp_path / "state.json"
    post = _post("7")
    post.detail_loaded = True
    post.full_title = "전체 제목"
    post.deadlines = [
        Deadline(datetime(2026, 11, 27, 17, 0, tzinfo=KST), "신청", True),
        Deadline(datetime(2026, 9, 1, 23, 59, tzinfo=KST), "지난 마감", False),  # 30일 넘게 지남
    ]
    state = State()
    state.remember(post, NOW)
    state.mark_reminded("7", {"2026-11-27T17:00+09:00|1", "2026-09-01T23:59+09:00|1"})
    state.digest["last_sent_at"] = "2026-11-02T08:41:00+09:00"
    state.save(path, NOW)

    loaded = State.load(path)
    assert loaded.seen["7"]["full_title"] == "전체 제목"
    assert [d.label for *_, d in loaded.deadlines()] == ["지난 마감", "신청"]
    assert loaded.digest == {"last_sent_at": "2026-11-02T08:41:00+09:00"}
    loaded.prune_deadlines(NOW)
    assert [d.label for *_, d in loaded.deadlines()] == ["신청"]
    assert loaded.reminded("7") == {"2026-11-27T17:00+09:00|1"}

    post.deadlines = []
    loaded.update_details(post)
    assert "deadlines" not in loaded.seen["7"]


def test_recheck_queue_puts_urgent_work_before_the_rescan_backlog():
    """실행당 다시 읽는 글 수(기본 8건)가 정해져 있어, 이 순서가 곧 우선순위입니다."""
    from datetime import timedelta

    from gses_bot.events import EVENT_RULES_VERSION

    def entry(posted="2026-11-01", **extra):
        base = {"board": "notice", "title": "제목", "posted": posted}
        return {**base, "event_rules": EVENT_RULES_VERSION, **extra}

    def deadline(**delta):
        at = (NOW + timedelta(**delta)).isoformat(timespec="minutes")
        return [{"at": at, "label": "신청", "has_time": True}]

    state = State(
        seen={  # 기대 순서의 반대로 넣습니다
            "backfill": {"board": "seminars", "title": "세미나", "posted": "2026-11-02"},
            "rescan-old": entry(posted="2026-10-01", rescan=0),
            "rescan-new": entry(posted="2026-11-03", rescan=0),
            "unread": entry(detail_pending=0),
            "expired": entry(deadlines=deadline(hours=-20)),
            "due-far": entry(deadlines=deadline(days=20)),
            "due-near": entry(deadlines=deadline(hours=30)),
            "unsent": entry(deadlines=deadline(days=25), change_pending=True),
        }
    )
    order = [key for key, _ in state.recheck_candidates(NOW, timedelta(hours=24))]
    assert order == [
        "unsent",  # 알리지 못한 변경
        "due-near",  # 다가오는 일정, 임박 순
        "due-far",
        "expired",  # 막 지난 마감
        "unread",  # 상세를 못 읽은 새 글
        "rescan-new",  # 규칙 변경으로 다시 읽을 글, 최신 순
        "rescan-old",
        "backfill",
    ]


def test_note_rules_flags_recent_and_dated_posts_once(tmp_path):
    from datetime import timedelta

    from gses_bot.deadlines import RULES_VERSION
    from gses_bot.events import EVENT_RULES_VERSION

    def entry(days_ago: int, **extra):
        posted = (NOW - timedelta(days=days_ago)).date().isoformat()
        return {"board": "notice", "title": "제목", "posted": posted, **extra}

    soon = (NOW + timedelta(days=3)).isoformat(timespec="minutes")
    path = tmp_path / "state.json"
    State(
        seen={
            "recent": entry(34),  # 실제 사례: 11/20 글의 '27.1.4까지' 를 12/24 에 다시 읽음
            "old": entry(50),
            "old-dated": entry(50, deadlines=[{"at": soon, "label": "신청", "has_time": True}]),
            "unread": entry(1, detail_pending=2),
        },
        rules={"deadlines": RULES_VERSION - 1, "events": EVENT_RULES_VERSION},
    ).save(path, NOW)
    state = State.load(path)
    assert state.note_rules(NOW) == 2
    assert {key for key, item in state.seen.items() if "rescan" in item} == {"recent", "old-dated"}
    assert state.note_rules(NOW) == 0  # 같은 규칙으로는 다시 표시하지 않음
