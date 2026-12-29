"""처리 상태 저장소 (state.json, 스키마 v2).

{
  "version": 2,
  "boards": {"notice": {"initialized_at": "..."}},   # 게시판별 기준점 설정 여부
  "seen": {"6303": {"board": "notice", "title": "...", "category": "...", "first_seen": "..."}},
  "health": {"consecutive_failures": 0, ...},
  "created_at": "...", "updated_at": "..."
}

- 내용이 바뀐 경우에만 파일을 다시 씁니다 (state 브랜치 커밋이 실행마다 쌓이지 않도록).
- 임시 파일에 쓴 뒤 os.replace 로 교체하는 원자적 저장을 사용합니다.
- v1(processed_bbsidx 리스트) 파일은 자동으로 변환합니다.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from gses_bot.boards import key_number, key_order
from gses_bot.deadlines import RULES_VERSION, Deadline
from gses_bot.events import EVENT_RULES_VERSION, EVENT_TITLE, Event, is_seminar_board
from gses_bot.models import Post

STATE_VERSION = 2
PAST_RETENTION_DAYS = 30
# 이틀 안으로 다가온 일정은 실행마다(최소 3시간 간격) 다시 읽습니다 — 막판 연장·취소를 놓치지 않게.
IMMINENT_WINDOW = timedelta(hours=48)
IMMINENT_INTERVAL = timedelta(hours=3)
# 마지막 마감이 지나고 반나절 뒤 한 번 더 읽습니다 — 마감 뒤에 본문만 고쳐 연장하는 공지.
EXPIRED_AFTER = timedelta(hours=12)
EXPIRED_WINDOW = timedelta(hours=72)
# 추출 규칙이 바뀌면 최근 글을 새 규칙으로 한 번씩 다시 읽습니다 (알림 없이 갱신).
RESCAN_DAYS = 45
# 날짜가 없던 새 글은 며칠 동안 몇 번 더 읽습니다 — 본문·첨부에 나중에 추가되는 마감.
FOLLOWUP_DAYS = (1, 3, 7)
FOLLOWUP_WINDOW = timedelta(days=10)
# 게시판 목록에서 사라진 글을 확인하는 간격
ABSENT_INTERVAL = timedelta(hours=24)
RESCAN_LIMIT = 3  # 읽지 못한 글(삭제 등)을 다시 시도하는 횟수


class StateError(RuntimeError):
    """state 파일을 읽을 수 없음 (손상, 알 수 없는 버전 등)."""


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _key_time(key: str) -> float:
    """리마인더 기록('<일시>|<며칠 전>')의 일시. 해석하지 못하면 아주 옛날로 칩니다."""
    try:
        return datetime.fromisoformat(key.split("|")[0]).timestamp()
    except ValueError:
        return 0.0


def _upcoming(entry: dict[str, Any], now: datetime) -> list[datetime]:
    """이 글의 다가오는 마감 시각과 (끝나지 않은) 행사 시작 시각."""
    return [
        d.at
        for raw in entry.get("deadlines") or []
        if (d := Deadline.from_dict(raw)) and d.at >= now
    ] + [
        e.start
        for raw in entry.get("events") or []
        if (e := Event.from_dict(raw)) and e.finish >= now
    ]


@dataclass
class Health:
    consecutive_failures: int = 0
    first_failure_at: str | None = None
    last_failure_at: str | None = None
    last_error: str | None = None
    alert_sent: bool = False

    @classmethod
    def from_dict(cls, raw: Any) -> Health:
        if not isinstance(raw, dict):
            return cls()
        return cls(
            consecutive_failures=int(raw.get("consecutive_failures") or 0),
            first_failure_at=raw.get("first_failure_at"),
            last_failure_at=raw.get("last_failure_at"),
            last_error=raw.get("last_error"),
            alert_sent=bool(raw.get("alert_sent", False)),
        )


class State:
    def __init__(
        self,
        seen: dict[str, dict[str, Any]] | None = None,
        boards: dict[str, dict[str, Any]] | None = None,
        health: Health | None = None,
        created_at: str | None = None,
        updated_at: str | None = None,
        migrated_from: int | None = None,
        digest: dict[str, Any] | None = None,
        rules: dict[str, int] | None = None,
    ) -> None:
        self.rules: dict[str, int] = rules or {}  # 마지막으로 쓴 추출 규칙 버전
        self.seen: dict[str, dict[str, Any]] = seen or {}
        self.boards: dict[str, dict[str, Any]] = boards or {}
        self.digest: dict[str, Any] = digest or {}
        self.health = health or Health()
        self.created_at = created_at
        self.updated_at = updated_at
        self.migrated_from = migrated_from
        self.exists = False
        self._snapshot = self._fingerprint()

    # ------------------------------------------------------------------ 로드/저장
    @classmethod
    def load(cls, path: Path) -> State:
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StateError(f"{path} 를 읽을 수 없습니다: {exc}") from exc
        if not isinstance(raw, dict):
            raise StateError(f"{path} 형식이 올바르지 않습니다 (JSON 객체가 아님)")

        version = raw.get("version", 1)
        if "processed_bbsidx" in raw or version == 1:
            state = cls._from_v1(raw)
        elif version == STATE_VERSION:
            state = cls._from_v2(raw)
        else:
            raise StateError(f"지원하지 않는 state 버전입니다: {version!r}")
        state.exists = True
        # 마이그레이션된 상태는 v2 형식으로 다시 저장되도록 dirty 로 둡니다.
        state._snapshot = state._fingerprint() if state.migrated_from is None else ""
        return state

    @classmethod
    def _from_v1(cls, raw: dict[str, Any]) -> State:
        """v1 → v2. 게시판 기준점은 비워 두어 첫 v2 실행이 조용히 기준점을 다시 잡게 합니다.

        v1 의 --init 은 최신 글 1개만 저장했기 때문에, 그대로 이어 쓰면 나머지 글이
        전부 '새 글'로 판정되어 알림 폭탄이 발생합니다.
        """
        processed = raw.get("processed_bbsidx") or []
        seen = {
            str(bbsidx): {"board": "notice", "title": None, "category": None, "first_seen": None}
            for bbsidx in processed
            if str(bbsidx).isdigit()
        }
        return cls(seen=seen, created_at=raw.get("last_updated"), migrated_from=1)

    @classmethod
    def _from_v2(cls, raw: dict[str, Any]) -> State:
        seen_raw = raw.get("seen") or {}
        boards_raw = raw.get("boards") or {}
        if not isinstance(seen_raw, dict) or not isinstance(boards_raw, dict):
            raise StateError("state 의 seen/boards 형식이 올바르지 않습니다")
        seen = {str(key): dict(value or {}) for key, value in seen_raw.items()}
        boards = {str(key): dict(value or {}) for key, value in boards_raw.items()}
        return cls(
            seen=seen,
            boards=boards,
            health=Health.from_dict(raw.get("health")),
            created_at=raw.get("created_at"),
            updated_at=raw.get("updated_at"),
            digest=dict(raw.get("digest") or {}),
            rules=dict(raw.get("rules") or {}) if isinstance(raw.get("rules"), dict) else {},
        )

    def to_dict(self) -> dict[str, Any]:
        ordered = dict(sorted(self.seen.items(), key=lambda item: key_order(item[0]), reverse=True))
        return {
            "version": STATE_VERSION,
            "boards": dict(sorted(self.boards.items())),
            "seen": ordered,
            "health": asdict(self.health),
            "digest": self.digest,
            "rules": self.rules,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def _fingerprint(self) -> str:
        data = self.to_dict()
        data.pop("updated_at", None)
        return json.dumps(data, ensure_ascii=False, sort_keys=True)

    @property
    def dirty(self) -> bool:
        return self._fingerprint() != self._snapshot

    def save(self, path: Path, now: datetime) -> bool:
        """변경 사항이 있을 때만 원자적으로 저장. 저장했으면 True."""
        if not self.dirty and path.exists():
            return False
        self.created_at = self.created_at or _iso(now)
        self.updated_at = _iso(now)
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".state-", suffix=".json", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        self._snapshot = self._fingerprint()
        self.exists = True
        return True

    # ------------------------------------------------------------------ 게시글
    def is_seen(self, bbsidx: str) -> bool:
        return bbsidx in self.seen

    def board_initialized(self, board: str) -> bool:
        return board in self.boards

    def mark_board_initialized(self, board: str, now: datetime) -> None:
        self.boards.setdefault(board, {})["initialized_at"] = _iso(now)

    def remember(self, post: Post, now: datetime) -> None:
        entry = self.seen.get(post.bbsidx)
        if entry is None:
            entry = self.seen[post.bbsidx] = {
                "board": post.board,
                "title": post.title,
                "category": post.category,
                "first_seen": _iso(now),
            }
        else:
            # v1 에서 넘어온 항목 등 비어 있는 메타데이터만 보충합니다.
            if not entry.get("title"):
                entry["title"] = post.title
            if not entry.get("category") and post.category:
                entry["category"] = post.category
            if not entry.get("board"):
                entry["board"] = post.board
        if post.posted and not entry.get("posted"):
            entry["posted"] = post.posted.isoformat()
        if post.detail_loaded:
            self.update_details(post, now)

    def update_details(self, post: Post, now: datetime | None = None) -> None:
        """상세 페이지에서 얻은 전체 제목·마감 정보를 기록 (제목 변경·재확인 시 마감도 갱신)."""
        entry = self.seen.get(post.bbsidx)
        if entry is None:
            return
        if post.full_title and post.full_title != entry.get("title"):
            entry["full_title"] = post.full_title
        elif post.full_title:
            # 제목이 바뀌어 목록 제목과 같아졌으면 옛 전체 제목을 지움
            entry.pop("full_title", None)
        done = ["detail_failures", "detail_failed_at", "change_pending"]
        known = post.deadlines or post.events or entry.get("deadlines") or entry.get("events")
        if known or not post.deadlines_unknown:
            # 첨부를 받지 못해 아직 날짜를 모르는 글은 '다시 읽을 글' 표시를 남깁니다
            done += ["detail_pending", "rescan", "dates_lost"]
        for key in done:
            entry.pop(key, None)
        if post.dates_from:
            entry["dates_from"] = post.dates_from
        elif not post.deadlines_unknown:
            entry.pop("dates_from", None)
        if post.deadlines:
            entry["deadlines"] = [deadline.to_dict() for deadline in post.deadlines]
            entry["rules"] = RULES_VERSION
        elif not post.deadlines_unknown:
            for key in ("deadlines", "rules"):
                entry.pop(key, None)
        if post.events:
            entry["events"] = [event.to_dict() for event in post.events]
        elif not (post.events_unknown or post.deadlines_unknown):
            entry.pop("events", None)
        # 행사 규칙 버전은 행사가 없어도 기록합니다 ('확인했고 없음' ↔ '아직 확인 전' 구분).
        entry["event_rules"] = EVENT_RULES_VERSION
        dated = bool(entry.get("deadlines") or entry.get("events"))
        if dated and now is not None:
            entry["checked_at"] = _iso(now)
        elif not dated:
            entry.pop("checked_at", None)

    def note_rules(self, now: datetime, *, rescan: bool = True) -> int:
        """추출 규칙 버전이 바뀌었으면 최근 글과 일정이 남은 글에 '다시 읽기' 표시를 합니다.

        새 규칙이 찾아낼 마감·행사가 이미 지나간 글에 있어도 놓치지 않게 합니다
        (실제: '27.1.4까지' 를 읽게 된 뒤에도 11/20 글의 그 마감은 기록되지 않았음).
        반환: 표시한 글 수.
        """
        current = {"deadlines": RULES_VERSION, "events": EVENT_RULES_VERSION}
        if self.rules == current:
            return 0
        self.rules = current
        if not rescan or not self.exists or self.migrated_from is not None:
            return 0  # 새 state 는 기준점 단계에서 이미 현재 규칙으로 읽습니다
        recent = (now - timedelta(days=RESCAN_DAYS)).date().isoformat()
        flagged = 0
        for entry in self.seen.values():
            if "detail_pending" in entry or "rescan" in entry:
                continue
            if (entry.get("posted") or "") >= recent or _upcoming(entry, now):
                entry["rescan"] = 0
                flagged += 1
        return flagged

    @staticmethod
    def settled_without_deadline(entry: dict[str, Any]) -> bool:
        """지금 규칙으로 끝까지 읽었고 마감이 없던 글인가. 여기서 마감이 새로 보이면
        규칙이 아니라 공지 내용이 바뀐 것이므로 알릴 만합니다."""
        return (
            entry.get("event_rules") == EVENT_RULES_VERSION
            and not entry.get("deadlines")
            and not any(key in entry for key in ("rescan", "detail_pending", "dates_lost"))
        )

    @staticmethod
    def followups_passed(entry: dict[str, Any], now: datetime) -> int:
        """처음 본 뒤로 지난 후속 확인 시점(1·3·7일)의 수."""
        try:
            first_seen = datetime.fromisoformat(entry.get("first_seen") or "")
        except ValueError:
            return 0
        return sum(now - first_seen >= timedelta(days=days) for days in FOLLOWUP_DAYS)

    def absent_posts(
        self, listed: dict[str, date], visible: set[str], now: datetime
    ) -> list[tuple[str, dict[str, Any]]]:
        """목록에 있어야 하는데 없는 글: 그 게시판 목록의 가장 오래된 글보다 새 글인데 안 보임.

        listed: 이번에 읽은 게시판 → 목록에서 가장 오래된 (고정 아닌) 글의 등록일.
        """
        found = []
        for bbsidx, entry in self.seen.items():
            oldest = listed.get(entry.get("board") or "")
            if oldest is None or bbsidx in visible or entry.get("gone_at"):
                continue
            if (entry.get("posted") or "") <= oldest.isoformat():
                continue
            try:
                checked = datetime.fromisoformat(entry.get("absent_checked") or "")
            except ValueError:
                checked = None
            if checked is None or now - checked >= ABSENT_INTERVAL:
                found.append((bbsidx, entry))
        return found

    def recheck_candidates(self, now: datetime, interval: timedelta) -> list[tuple[str, dict]]:
        """다시 읽을 글, 순서대로:

        1. change_pending: 바뀐 일정을 알리려다 Slack 전송에 실패한 글
        2. 다가오는 마감·행사가 있고 마지막 확인이 interval 보다 오래된 글 (임박 순).
           이틀 안으로 다가온 일정은 IMMINENT_INTERVAL 마다, 규칙이 바뀐 뒤에는 바로.
        3. 마지막 마감이 막 지난 글 (한 번만 — 마감 뒤에 본문만 고쳐 연장하는 경우)
        4. detail_pending: 카드를 보낼 때 상세를 읽지 못해 마감·행사를 모르는 글
        5. rescan: 규칙이 바뀌어 새 규칙으로 다시 읽을 최근 글 (최신 순)
        6. 날짜가 없던 새 글의 후속 확인 (처음 본 뒤 1·3·7일)
        7. 행사 정보를 아직 읽지 않은 최근 행사 글 (v2.4 이전에 기록된 글 보충)
        """
        unsent: list[tuple[str, dict]] = []
        unread: list[tuple[str, dict]] = []
        due: list[tuple[datetime, str, dict]] = []
        expired: list[tuple[datetime, str, dict]] = []
        rescan: list[tuple[str, str, dict]] = []
        followup: list[tuple[str, str, dict]] = []
        watched = (now - FOLLOWUP_WINDOW).date().isoformat()
        backfill: list[tuple[str, str, dict]] = []
        recent = (now - timedelta(days=30)).date().isoformat()
        for bbsidx, entry in self.seen.items():
            if entry.get("gone_at"):
                continue
            upcoming = _upcoming(entry, now)
            try:
                checked = datetime.fromisoformat(entry.get("checked_at") or "")
            except ValueError:
                checked = None
            wait = interval
            if upcoming and min(upcoming) - now <= IMMINENT_WINDOW:
                wait = min(interval, IMMINENT_INTERVAL)
            fresh = checked is not None and now - checked < wait
            if entry.get("change_pending"):
                if not fresh:
                    unsent.append((bbsidx, entry))
                continue
            if "detail_pending" in entry:
                unread.append((bbsidx, entry))
                continue
            if not upcoming:
                last = max(
                    (
                        d.at
                        for raw in entry.get("deadlines") or []
                        if (d := Deadline.from_dict(raw))
                    ),
                    default=None,
                )
                if (
                    last is not None
                    and EXPIRED_AFTER <= now - last <= EXPIRED_WINDOW
                    and (
                        checked is None
                        or checked < last + EXPIRED_AFTER
                        or entry.get("detail_failures")  # 그 한 번을 읽지 못했으면 다시 시도
                    )
                ):
                    expired.append((last, bbsidx, entry))
                elif "rescan" in entry:
                    rescan.append((entry.get("posted") or "", bbsidx, entry))
                elif (
                    (entry.get("posted") or "") >= watched
                    and "event_rules" in entry
                    and not entry.get("deadlines")
                    and not entry.get("events")
                    and self.followups_passed(entry, now) > int(entry.get("followups") or 0)
                ):
                    followup.append((entry.get("posted") or "", bbsidx, entry))
                elif (
                    "event_rules" not in entry
                    and (entry.get("posted") or "") >= recent
                    and (
                        is_seminar_board(entry.get("board"))
                        or EVENT_TITLE.search(entry.get("full_title") or entry.get("title") or "")
                    )
                ):
                    backfill.append((entry.get("posted") or "", bbsidx, entry))
                continue
            if not fresh or "rescan" in entry:
                due.append((min(upcoming), bbsidx, entry))

        def keys(items: list, *, newest: bool = False) -> list[tuple[str, dict]]:
            ordered = sorted(items, key=lambda item: item[:2], reverse=newest)
            return [(bbsidx, entry) for _, bbsidx, entry in ordered]

        return (
            unsent
            + keys(due)
            + keys(expired)
            + unread
            + keys(rescan, newest=True)
            + keys(followup, newest=True)
            + keys(backfill, newest=True)
        )

    # ------------------------------------------------------------------ 마감 리마인더
    def deadlines(self) -> list[tuple[str, dict[str, Any], Deadline]]:
        items = []
        for bbsidx, entry in self.seen.items():
            if entry.get("gone_at"):  # 게시판에서 내려간 글
                continue
            for raw in entry.get("deadlines") or []:
                deadline = Deadline.from_dict(raw)
                if deadline is not None:
                    items.append((bbsidx, entry, deadline))
        return sorted(items, key=lambda item: item[2].at)

    def events(self) -> list[tuple[str, dict[str, Any], Event]]:
        items = []
        for bbsidx, entry in self.seen.items():
            if entry.get("gone_at"):  # 게시판에서 내려간 글
                continue
            for raw in entry.get("events") or []:
                event = Event.from_dict(raw)
                if event is not None:
                    items.append((bbsidx, entry, event))
        return sorted(items, key=lambda item: item[2].start)

    def event_reminded(self, bbsidx: str) -> set[str]:
        return set(self.seen.get(bbsidx, {}).get("event_reminded") or [])

    def mark_event_reminded(self, bbsidx: str, keys: set[str]) -> None:
        entry = self.seen.get(bbsidx)
        if entry is not None:
            entry["event_reminded"] = sorted(set(entry.get("event_reminded") or []) | keys)

    def reminded(self, bbsidx: str) -> set[str]:
        return set(self.seen.get(bbsidx, {}).get("reminded") or [])

    def mark_reminded(self, bbsidx: str, keys: set[str]) -> None:
        entry = self.seen.get(bbsidx)
        if entry is not None:
            entry["reminded"] = sorted(set(entry.get("reminded") or []) | keys)

    def prune_deadlines(self, now: datetime) -> None:
        """30일 넘게 지난 마감·행사와 그 리마인더 기록을 정리합니다.

        지난 일정도 한 달은 남겨 구독 캘린더에서 바로 사라지지 않게 합니다
        (리마인더·브리핑·재확인은 다가오는 것만 봅니다).
        """
        cutoff = now.timestamp() - PAST_RETENTION_DAYS * 86400
        for entry in self.seen.values():
            keep = []
            for raw in entry.get("deadlines") or []:
                deadline = Deadline.from_dict(raw)
                if deadline is not None and deadline.at.timestamp() >= cutoff:
                    keep.append(raw)
            if keep:
                entry["deadlines"] = keep
            else:
                entry.pop("deadlines", None)
            reminded = [key for key in entry.get("reminded") or [] if _key_time(key) >= cutoff]
            if reminded:
                entry["reminded"] = reminded
            else:
                entry.pop("reminded", None)
            # 끝난 지 하루 넘은 행사와 그 리마인더 기록
            events = []
            for raw in entry.get("events") or []:
                event = Event.from_dict(raw)
                if event is not None and event.finish.timestamp() >= cutoff:
                    events.append(raw)
            if events:
                entry["events"] = events
            else:
                entry.pop("events", None)
            if not keep and not events:
                entry.pop("dates_added_at", None)
            sent = [key for key in entry.get("event_reminded") or [] if _key_time(key) >= cutoff]
            if sent:
                entry["event_reminded"] = sent
            else:
                entry.pop("event_reminded", None)

    def stored_title(self, bbsidx: str) -> str | None:
        entry = self.seen.get(bbsidx)
        return entry.get("title") if entry else None

    def needs_dates(self, bbsidx: str) -> bool:
        entry = self.seen.get(bbsidx) or {}
        return not entry.get("deadlines") and not entry.get("events")

    def complete_title(self, bbsidx: str) -> None:
        """잘린 목록 제목을 이미 알고 있던 전체 제목으로 바꿉니다."""
        entry = self.seen[bbsidx]
        entry["title"] = entry.pop("full_title")

    def update_title(self, bbsidx: str, title: str) -> None:
        if bbsidx in self.seen:
            self.seen[bbsidx]["title"] = title

    def prune(self, max_entries: int, protect: set[str]) -> int:
        """처음 본 시각이 오래된 항목부터(같으면 작은 번호부터) 지웁니다. 현재 목록에 보이는 글은
        지우지 않습니다. 사이트마다 번호 체계가 달라 번호만으로는 오래된 순을 알 수 없습니다."""
        excess = len(self.seen) - max_entries
        if excess <= 0:
            return 0
        removable = sorted(
            (key for key in self.seen if key not in protect),
            key=lambda key: (self.seen[key].get("first_seen") or "", key_number(key)),
        )
        for key in removable[:excess]:
            del self.seen[key]
        return min(excess, len(removable))

    # ------------------------------------------------------------------ 상태 감시
    def record_failure(self, error: str, now: datetime) -> Health:
        health = self.health
        health.consecutive_failures += 1
        health.first_failure_at = health.first_failure_at or _iso(now)
        health.last_failure_at = _iso(now)
        health.last_error = error[:1000]
        return health

    def record_success(self) -> Health | None:
        """실패 기록을 초기화. 이전 실패 정보(복구 알림용)를 반환합니다."""
        if self.health.consecutive_failures == 0 and not self.health.alert_sent:
            return None
        previous = Health(**asdict(self.health))
        self.health = Health()
        return previous
