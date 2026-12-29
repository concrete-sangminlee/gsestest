"""실행 오케스트레이션: 수집 → 신규/변경 판정 → 필터 → Slack 전송 → 상태 저장."""

from __future__ import annotations

import copy
import json
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import Any
from urllib.parse import quote

from gses_bot import __version__
from gses_bot.ai import Summarizer
from gses_bot.boards import BOARDS, brand, key_number, key_order
from gses_bot.config import Settings
from gses_bot.deadlines import RULES_VERSION, Deadline, diff_deadlines, extract_deadlines
from gses_bot.duplicates import fold, is_repost, same_notice
from gses_bot.events import (
    CANCELLED_TITLE,
    EVENT_RULES_VERSION,
    Event,
    days_until,
    diff_events,
    extract_events,
    find_link,
)
from gses_bot.exports import (
    EVENTS_ICS_NAME,
    FEED_NAME,
    ICS_NAME,
    SCHEDULE_NAME,
    SCHEDULE_RECENT,
    CalendarItem,
    EventItem,
    build_atom,
    build_events_ics,
    build_ics,
    build_schedule,
    export_titles,
    write_if_changed,
)
from gses_bot.messages import (
    MAX_REMINDERS_PER_MESSAGE,
    Message,
    build_alert_message,
    build_deadline_change_message,
    build_digest_message,
    build_event_change_message,
    build_event_reminder_message,
    build_ping_message,
    build_post_messages,
    build_recovery_message,
    build_reminder_message,
    build_removed_message,
    build_title_change_message,
)
from gses_bot.models import NoticeRef, Post, TitleChange, Twin
from gses_bot.scraper import ScrapeError, Scraper, make_preview
from gses_bot.slack import SlackClient, SlackError
from gses_bot.state import RESCAN_LIMIT, State
from gses_bot.utils import KST, find_keyword, now_kst

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CONFIG = 2
EXIT_STATE = 3


@dataclass
class RunReport:
    dry_run: bool = False
    scanned: dict[str, int] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    baseline: dict[str, int] = field(default_factory=dict)
    new_posts: list[Post] = field(default_factory=list)
    sent: list[Post] = field(default_factory=list)
    pending: list[Post] = field(default_factory=list)
    filtered: list[Post] = field(default_factory=list)
    overflow: list[Post] = field(default_factory=list)
    title_changes: list[TitleChange] = field(default_factory=list)
    messages_sent: int = 0
    slack_error: str | None = None  # 어느 채널이든 전송에 실패함 → 종료 코드 1
    slack_down: bool = False  # 기본 채널이 실패함 → 이번 실행에서는 더 보내지 않음
    alert: str | None = None
    state_saved: bool = False
    requests: int = 0
    exit_code: int = EXIT_OK
    payloads: list[Message] = field(default_factory=list)
    reminders: list[tuple[NoticeRef, Deadline]] = field(default_factory=list)
    baseline_enriched: int = 0
    ai_summaries: int = 0
    rechecked: int = 0
    deadline_changes: list[tuple[NoticeRef, Deadline | None, Deadline]] = field(
        default_factory=list
    )
    exports_written: list[str] = field(default_factory=list)
    digest_sent: bool = False
    event_reminders: list[tuple[NoticeRef, Event]] = field(default_factory=list)
    event_changes: list[tuple[NoticeRef, Event, Event]] = field(default_factory=list)
    removed: list[tuple[NoticeRef, list[Deadline], list[Event]]] = field(default_factory=list)


def strip_images(message: Message) -> Message:
    stripped = copy.deepcopy(message)
    for container in [stripped, *stripped.get("attachments", [])]:
        if "blocks" in container:
            container["blocks"] = [b for b in container["blocks"] if b.get("type") != "image"]
    return stripped


def has_images(message: Message) -> bool:
    containers = [message, *message.get("attachments", [])]
    return any(b.get("type") == "image" for c in containers for b in c.get("blocks", []))


class Bot:
    def __init__(
        self,
        settings: Settings,
        *,
        scraper: Scraper | None = None,
        slack: SlackClient | None = None,
        alert_slack: SlackClient | None = None,
        routes: dict[str, SlackClient] | None = None,
        summarizer: Summarizer | None = None,
        clock: Callable[[], datetime] = now_kst,
    ) -> None:
        self.settings = settings
        self.scraper = scraper or Scraper(settings)
        self.slack = slack
        self.alert_slack = alert_slack or slack
        self.routes = routes or {}
        self.summarizer = summarizer
        self.clock = clock
        self._ai_budget = settings.ai_max_posts_per_run
        self._state_boards: dict[str, dict[str, Any]] = {}
        self._covered: list[tuple[str, set[str]]] = []

    def _client_for(self, board: str) -> SlackClient | None:
        """게시판별 채널 라우팅 (SLACK_WEBHOOK_URL_<BOARD>), 없으면 기본 채널."""
        return self.routes.get(board) or self.slack

    # ------------------------------------------------------------------ 공통
    def _deliver(self, message: Message, client: SlackClient | None = None) -> None:
        client = client or self.slack
        if client is None:
            raise SlackError("Slack 전송 설정이 없습니다")
        try:
            client.post(message)
        except SlackError as exc:
            if not (exc.is_block_error and has_images(message)):
                raise
            log.warning("이미지 블록 오류(%s) → 이미지 없이 다시 보냅니다", exc)
            client.post(strip_images(message))

    @staticmethod
    def _slack_failed(report: RunReport, exc: SlackError) -> None:
        """기본 채널 전송 실패: 같은 채널로 가는 나머지 알림은 다음 실행으로 미룹니다."""
        report.slack_error = report.slack_error or str(exc)
        report.slack_down = True

    def _matches_filters(self, post: Post) -> bool:
        text = post.search_text()
        if self.settings.include_keywords and not find_keyword(
            text, self.settings.include_keywords
        ):
            return False
        return not (
            self.settings.exclude_keywords and find_keyword(text, self.settings.exclude_keywords)
        )

    def _extract_deadlines(self, post: Post, now: datetime, *, documents: bool = True) -> None:
        """행사 일시를 먼저 뽑고, 그 줄은 빼고 마감을 뽑습니다 (한 줄이 둘 다 되지 않게)."""
        reference = post.posted or now.astimezone(KST).date()
        body, title = post.body_text or "", post.display_title
        consumed: set[str] = set()
        post.events = []
        if self.settings.events and body:
            post.events, consumed = extract_events(body, reference, title, post.board)
        if self._listed_seminar(post) and not post.events:
            age = (now.astimezone(KST).date() - reference).days
            event = self.scraper.seminar_event(post) if age <= SEMINAR_LOOKUP_DAYS else None
            if event is None:
                post.events_unknown = True
            else:
                cancelled = bool(CANCELLED_TITLE.search(title))
                post.events = [
                    replace(event, link=find_link(body.splitlines()), cancelled=cancelled)
                ]
        post.deadlines = extract_deadlines(body, reference, title, skip_lines=consumed)
        if documents and not post.deadlines and not post.events:
            self._read_documents(post, reference, now)

    def _read_documents(self, post: Post, reference: date, now: datetime) -> None:
        """본문에 날짜가 없으면 첨부 문서(HWP·PDF)에서 찾습니다 ('붙임과 같이 안내드립니다')."""
        settings = self.settings
        if not (settings.documents and settings.fetch_details and post.attachments):
            return
        if (now.astimezone(KST).date() - reference).days > DOCUMENT_DAYS:
            post.deadlines_unknown = True  # 오래된 글은 받지 않고, 이미 기록된 일정은 그대로 둠
            return
        for item, text in self.scraper.documents(post):
            consumed: set[str] = set()
            if settings.events:
                post.events, consumed = extract_events(
                    text, reference, post.display_title, post.board
                )
            post.deadlines = extract_deadlines(
                text, reference, post.display_title, skip_lines=consumed
            )
            if post.preview is None and post.image_url is None:
                post.preview = make_preview(text, post.display_title)
            if post.deadlines or post.events:
                post.dates_from = item.name
                post.events_unknown = False  # 앞 첨부를 못 받았으면 deadlines_unknown 은 그대로
                return

    def _listed_seminar(self, post: Post) -> bool:
        """일시·장소가 세미나 목록에만 있는 글인가 (gsai '세미나 게시판')."""
        return (
            self.settings.events
            and self.settings.fetch_details
            and BOARDS[post.board].seminar_list is not None
            and (post.category or "").startswith("세미나")  # '채용/행사/세미나' 는 다른 게시판
        )

    def _prepare(self, post: Post, now: datetime, *, use_ai: bool = True) -> Post:
        """상세 정보 → 마감 추출 → (선택) AI 요약 → 강조 키워드."""
        if self.settings.fetch_details:
            self.scraper.enrich(post)
        self._extract_deadlines(post, now)
        if use_ai and self.summarizer is not None and post.body_text and self._ai_budget > 0:
            self._ai_budget -= 1
            post.ai = self.summarizer.summarize(post)
        post.highlight = find_keyword(post.search_text(), self.settings.highlight_keywords)
        return post

    def _ref(
        self, bbsidx: str, entry: dict[str, Any], *, include_gone: bool = False
    ) -> NoticeRef | None:
        """기록된 글의 참조. 게시판에서 내려간 글은 어떤 알림에도 쓰지 않도록 None."""
        board = entry.get("board")
        if board not in BOARDS or (entry.get("gone_at") and not include_gone):
            return None
        title = entry.get("full_title") or entry.get("title") or f"#{bbsidx}"
        posted = None
        if entry.get("posted"):
            try:
                posted = datetime.fromisoformat(entry["posted"]).date()
            except ValueError:
                posted = None
        text = " ".join(filter(None, (entry.get("category"), title)))
        return NoticeRef(
            board=board,
            bbsidx=bbsidx,
            title=title,
            url=BOARDS[board].view_url(self.settings.base_url, bbsidx),
            category=entry.get("category"),
            posted=posted,
            highlight=find_keyword(text, self.settings.highlight_keywords),
        )

    def _ref_matches_filters(self, ref: NoticeRef) -> bool:
        if ref.board not in self.settings.boards:
            return False
        text = " ".join(filter(None, (ref.category, ref.title)))
        if self.settings.include_keywords and not find_keyword(
            text, self.settings.include_keywords
        ):
            return False
        return not (
            self.settings.exclude_keywords and find_keyword(text, self.settings.exclude_keywords)
        )

    # ------------------------------------------------------------------ 정기 실행
    def run(
        self, *, dry_run: bool = False, force_init: bool = False, force_digest: bool = False
    ) -> RunReport:
        settings = self.settings
        state = State.load(settings.state_file)
        now = self.clock()
        report = RunReport(dry_run=dry_run)
        fresh = not state.exists
        rechecking = settings.fetch_details and settings.deadline_recheck_hours > 0
        flagged = state.note_rules(now, rescan=rechecking and not force_init)
        if flagged:
            log.info("🔄 추출 규칙이 바뀌어 최근 글 %d건을 다시 읽습니다 (알림 없이 갱신)", flagged)
        if state.migrated_from:
            log.info(
                "ℹ️  v%d state 를 v2 로 변환합니다 (게시판 기준점은 이번 실행에서 다시 잡습니다)",
                state.migrated_from,
            )

        scanned = self._scan(state, report, force_init)
        visible = {post.bbsidx for posts in scanned.values() for post in posts}
        for bbsidx in visible:
            if state.seen.get(bbsidx, {}).pop("gone_at", None):
                log.info("♻️  #%s 내려갔던 글이 다시 올라왔습니다", bbsidx)
        absent = self._absent_posts(state, scanned, visible, now) if rechecking else {}

        # ---- 분류: 기준점 / 새 글 / 제목 변경
        baseline_posts: list[Post] = []
        new_posts: dict[str, Post] = {}
        changes: list[TitleChange] = []
        unrecorded: list[Post] = []  # 목록에 본문이 있는데 state 에는 마감이 없는 글
        for key, posts in scanned.items():
            if force_init or not state.board_initialized(key):
                report.baseline[key] = len(posts)
                baseline_posts.extend(posts)
                continue
            for post in posts:
                if not state.is_seen(post.bbsidx):
                    new_posts.setdefault(post.bbsidx, post)
                    continue
                old_title = state.stored_title(post.bbsidx)
                if old_title and old_title != post.title:
                    if state.seen[post.bbsidx].get("full_title") == post.title:
                        # 목록에 잘려 있던 제목이 온전해졌을 뿐, 바뀐 것이 아닙니다 (gsai 새 글).
                        state.complete_title(post.bbsidx)
                    else:
                        changes.append(TitleChange(post, old_title))
                elif post.body_text and state.needs_dates(post.bbsidx):
                    unrecorded.append(post)

        self._enrich_baseline(baseline_posts, report, now)
        for post in baseline_posts:
            state.remember(post, now)
            if post.deadlines_unknown and state.needs_dates(post.bbsidx):
                state.seen[post.bbsidx]["rescan"] = 0  # 첨부를 못 받음 → 조용히 다시 읽음
        for key in report.baseline:
            state.mark_board_initialized(key, now)
        if report.baseline:
            log.info(
                "📌 기준점 설정: %s (알림 없이 현재 글을 기록합니다)",
                ", ".join(f"{BOARDS[k].name} {n}건" for k, n in report.baseline.items()),
            )
            if fresh and settings.send_on_first_run and not force_init and baseline_posts:
                latest = max(baseline_posts, key=lambda post: post.sort_key)
                new_posts.setdefault(latest.bbsidx, latest)
                log.info("🆕 SEND_ON_FIRST_RUN: 최신 글 1건을 전송합니다 — %s", latest.title)

        report.new_posts = sorted(new_posts.values(), key=lambda post: post.sort_key, reverse=True)
        to_send = self._select(report, now)
        if settings.fetch_details:
            # 제목이 바뀌면 마감이 연장됐을 수 있으므로 상세를 다시 읽어 마감도 갱신합니다.
            for change in changes:
                self._prepare(change.post, now, use_ai=False)
        # 새 글과 같은 기준(전체 제목 포함)으로 거릅니다 — 목록 제목은 잘려 있을 수 있습니다.
        report.title_changes = [c for c in changes if self._matches_filters(c.post)]

        self._link_twins(state, to_send, now, absent)
        self._log_plan(report, to_send)

        # ---- 전송
        if dry_run:
            report.pending = [post for posts in to_send.values() for post in posts]
            report.payloads = [m for m, _ in self._post_messages(to_send, report, now)]
            if settings.notify_title_changes and report.title_changes:
                report.payloads.append(build_title_change_message(report.title_changes, now))
            for post in [p for ps in to_send.values() for p in ps]:
                state.remember(post, now)  # 리마인더 미리보기용 (저장하지 않음)
        else:
            unsent_boards = self._send_posts(state, to_send, report, now)
            if not report.slack_down:
                for post in report.filtered:
                    state.remember(post, now)
            for post in report.overflow:  # '외 N건' 은 그 게시판 카드와 함께 알려졌을 때만
                if post.board not in unsent_boards:
                    self._remember_sent(state, post, now)
            if not report.slack_down:
                self._send_title_changes(state, report, changes, now)
        if not report.slack_down and not force_init:  # init 은 어떤 알림도 보내지 않음
            # 본문 수정으로 바뀐 마감을 먼저 반영해야 리마인더가 새 날짜로 갑니다.
            # 제목이 바뀐 글은 이미 상세를 다시 읽었으므로 같은 비교에 넣어
            # 바뀐 마감·행사도 알립니다.
            prepared = [c.post for c in changes if state.is_seen(c.post.bbsidx)]
            prepared += self._find_unrecorded(unrecorded, now)
            self._recheck_deadlines(
                state,
                report,
                now,
                dry_run,
                prepared,
                absent=absent,
                retitled={c.post.bbsidx for c in changes if settings.notify_title_changes},
            )
        if not report.slack_down and not force_init:
            self._send_reminders(state, report, now, dry_run)
        if not report.slack_down and not force_init:
            self._send_event_reminders(state, report, now, dry_run)
        if not report.slack_down and not force_init:
            self._auto_digest(state, report, now, dry_run, force=force_digest)

        # v1 에서 넘어온 항목처럼 메타데이터가 빈 기존 글을 보충합니다 (기존 제목은 덮어쓰지 않음).
        # 제목이 바뀐 글은 위에서 처리했습니다. 여기서 다시 기록하면 알리지 못한 변경까지
        # 반영돼 다음 실행이 알아채지 못합니다.
        changed = {change.post.bbsidx for change in changes}
        for posts in scanned.values():
            for post in posts:
                if state.is_seen(post.bbsidx) and post.bbsidx not in changed:
                    state.remember(post, now)

        self._update_health(state, report, now, dry_run)
        state.prune_deadlines(now)
        # 수집에 실패한 게시판의 글은 '보이는 글'에 없으므로, 그런 실행에서는 정리하지 않습니다
        # (고정 글이 지워졌다가 다음 실행에서 새 글로 다시 알림되는 것 방지).
        pruned = 0 if report.failed else state.prune(settings.max_state_entries, protect=visible)
        if pruned:
            log.info("🧹 오래된 state 항목 %d개 정리", pruned)
        if not dry_run:
            report.state_saved = state.save(settings.state_file, now) or report.state_saved
            self._write_exports(state, report)
        report.requests = self.scraper.request_count
        report.ai_summaries = sum(1 for post in report.sent + report.pending if post.ai)
        if report.slack_error:
            report.exit_code = EXIT_FAILURE
        return report

    def _scan(self, state: State, report: RunReport, force_init: bool) -> dict[str, list[Post]]:
        scanned: dict[str, list[Post]] = {}
        for key in self.settings.boards:
            baseline = force_init or not state.board_initialized(key)

            def is_known(bbsidx: str, _baseline: bool = baseline) -> bool:
                return not _baseline and state.is_seen(bbsidx)

            try:
                posts = self.scraper.scan_board(key, is_known)
            except ScrapeError as exc:
                report.failed[key] = str(exc)
                log.error("❌ [%s] 수집 실패: %s", BOARDS[key].name, exc)
                continue
            except Exception as exc:  # 파서 버그 등 예상 못 한 오류도 다른 게시판 처리는 계속
                report.failed[key] = f"{exc.__class__.__name__}: {exc}"
                log.exception("❌ [%s] 예상치 못한 오류", BOARDS[key].name)
                continue
            scanned[key] = posts
            report.scanned[key] = len(posts)
            log.info("📋 [%s] %d건 확인", BOARDS[key].name, len(posts))
        return scanned

    @staticmethod
    def _absent_posts(
        state: State, scanned: dict[str, list[Post]], visible: set[str], now: datetime
    ) -> dict[str, dict[str, Any]]:
        """목록에서 사라진 최근 글 (삭제됐는지 상세를 열어 확인할 대상)."""
        listed = {}
        for key, posts in scanned.items():
            dates = [post.posted for post in posts if post.posted and not post.pinned]
            if dates:
                listed[key] = min(dates)
        return dict(state.absent_posts(listed, visible, now))

    def _find_unrecorded(self, posts: Iterable[Post], now: datetime) -> list[Post]:
        """목록(피드)의 본문만으로 마감·행사를 찾아, 다가오는 것이 있는 글만 돌려줍니다.

        추가 요청 없이 '나중에 마감이 추가된 글'과 v3.0.0 이 지운 기록을 되살립니다.
        """
        found = []
        for post in posts:
            self._extract_deadlines(post, now, documents=False)
            if any(d.at >= now for d in post.deadlines) or any(
                e.finish >= now for e in post.events
            ):
                post.detail_loaded = True
                found.append(post)
        if found:
            log.info("🩹 기록에 없던 마감·행사 보충 %d건", len(found))
        return found

    def _enrich_baseline(self, posts: list[Post], report: RunReport, now: datetime) -> None:
        """기준점 글 중 최근·고정 글은 상세를 읽어 마감을 기록 → 재가동 직후에도 리마인더가 동작."""
        days = self.settings.baseline_detail_days
        if not days or not self.settings.fetch_details:
            return
        since = now.astimezone(KST).date() - timedelta(days=days)
        targets = [p for p in posts if p.pinned or (p.posted and p.posted >= since)]
        targets.sort(key=lambda post: post.sort_key, reverse=True)
        for post in targets[: self.settings.baseline_detail_max]:
            self.scraper.enrich(post)
            self._extract_deadlines(post, now)
            report.baseline_enriched += 1
        if report.baseline_enriched:
            found = sum(1 for post in targets if post.deadlines)
            log.info(
                "🔎 기준점 글 %d건의 상세 확인 (마감 있는 글 %d건)", report.baseline_enriched, found
            )

    def _recheck_deadlines(
        self,
        state: State,
        report: RunReport,
        now: datetime,
        dry_run: bool,
        prepared: Iterable[Post] = (),
        *,
        absent: dict[str, dict[str, Any]] | None = None,
        retitled: set[str] | frozenset[str] = frozenset(),
    ) -> None:
        """마감·행사가 남은 글을 하루 한 번 다시 읽어 본문 수정(연장, 변경·취소)을 잡습니다.

        실제 공지도 '★ 프로포절 신청서 제출일 11. 27.(금) 17:00 로 변경' 처럼 제목은 그대로 두고
        본문만 고치는 경우가 많습니다. 추출 규칙 버전이 바뀐 항목은 알림 없이 조용히 갱신합니다.

        prepared: 이번 실행에서 이미 상세를 다시 읽은 글(제목이 바뀐 글). 같은 방식으로 비교해
        제목 변경과 함께 바뀐 마감·행사도 '변경' 알림으로 알립니다.
        absent: 목록에서 사라진 글. 상세도 없으면 삭제된 것으로 보고 리마인더를 멈춥니다.
        retitled: 제목 변경 알림에 마감이 함께 실리는 글 (마감 '추가' 알림을 따로 보내지 않음).
        """
        absent = absent or {}
        removed: list[tuple[str, dict[str, Any]]] = []
        settled: set[str] = set()  # 마감이 없던 글 — 새로 보이면 '추가' 로 알림
        settings = self.settings
        items: list[tuple[Post, dict[str, Any], NoticeRef]] = []
        done: set[str] = set()
        for post in prepared:
            entry = state.seen.get(post.bbsidx)
            ref = self._ref(post.bbsidx, entry) if entry is not None else None
            if entry is not None and ref is not None and post.detail_loaded:
                if state.settled_without_deadline(entry) and post.bbsidx not in retitled:
                    settled.add(post.bbsidx)
                items.append((post, entry, ref))
                done.add(post.bbsidx)

        if settings.fetch_details and settings.deadline_recheck_hours > 0:
            interval = timedelta(hours=settings.deadline_recheck_hours)
            queue = {**absent, **dict(state.recheck_candidates(now, interval))}
            candidates = [
                (bbsidx, entry)
                for bbsidx, entry in queue.items()
                # 이번 실행에서 목록조차 못 읽은 게시판(사이트 무응답)의 글은 다음 실행으로 미룹니다
                if bbsidx not in done and entry.get("board") not in report.failed
            ][: settings.deadline_recheck_max]
            for bbsidx, entry in candidates:
                ref = self._ref(bbsidx, entry)
                if ref is None:
                    continue
                post = Post(
                    board=ref.board,
                    bbsidx=bbsidx,
                    title=entry.get("title") or ref.title,
                    url=ref.url,
                    category=entry.get("category"),
                    posted=ref.posted,
                )
                self.scraper.enrich(post)
                if bbsidx in absent and post.missing:
                    removed.append((bbsidx, entry))
                    continue
                if not post.detail_loaded:
                    if bbsidx in absent and state.needs_dates(bbsidx):
                        entry["absent_checked"] = now.isoformat(timespec="seconds")
                    self._detail_failed(entry, bbsidx, report, now, dry_run)
                    continue
                report.rechecked += 1
                if bbsidx in absent:
                    entry["absent_checked"] = now.isoformat(timespec="seconds")
                if "followups" in entry or state.followups_passed(entry, now):
                    entry["followups"] = state.followups_passed(entry, now)
                dated = entry.get("deadlines") or entry.get("events")
                self._extract_deadlines(post, now)
                if ref.posted and (now.astimezone(KST).date() - ref.posted).days > DOCUMENT_DAYS:
                    # 첨부를 받지 않는 오래된 글: 다시 시도할 것이 없습니다
                    post.deadlines_unknown = post.deadlines_unknown and bool(dated)
                if post.deadlines_unknown and not (dated or post.deadlines or post.events):
                    # 첨부를 받지 못함: 상세를 못 읽은 것과 같이 다음 실행에서 다시 시도
                    if "rescan" not in entry:
                        entry.setdefault("detail_pending", 0)
                    self._detail_failed(entry, bbsidx, report, now, dry_run)
                    continue
                if state.settled_without_deadline(entry):
                    settled.add(bbsidx)
                items.append((post, entry, ref))
        if report.rechecked:
            log.info("🔁 마감·행사 재확인 %d건", report.rechecked)
        self._mark_removed(state, report, removed, now, dry_run)

        deadline_diffs: dict[str, list[tuple[Deadline | None, Deadline]]] = {}
        event_diffs: dict[str, list[tuple[Event, Event]]] = {}
        for post, entry, ref in items:
            if (
                post.deadlines_unknown
                and (entry.get("deadlines") or entry.get("events"))
                and post.dates_from != entry.get("dates_from")
            ):
                # 일정을 읽었던 첨부를 이번에 받지 못함: 다른 첨부의 일정으로 바꾸지 않습니다
                post.deadlines, post.events, post.dates_from = [], [], None
            if post.events_unknown and CANCELLED_TITLE.search(post.display_title):
                # 목록에서 일정이 빠졌어도 제목이 '[취소]' 면 기록된 행사를 취소로 바꿉니다.
                stored = [e for raw in entry.get("events") or [] if (e := Event.from_dict(raw))]
                post.events = [replace(event, cancelled=True) for event in stored]
            if not self._ref_matches_filters(ref):
                continue
            if entry.get("rules") == RULES_VERSION:
                old = [d for raw in entry.get("deadlines") or [] if (d := Deadline.from_dict(raw))]
                if diff := diff_deadlines(old, post.deadlines, now):
                    deadline_diffs[post.bbsidx] = diff
            elif post.bbsidx in settled or (
                entry.get("change_pending") and not entry.get("deadlines")
            ):
                # 마감이 없던 글의 본문·첨부에 마감이 새로 생김
                if diff := diff_deadlines([], post.deadlines, now):
                    deadline_diffs[post.bbsidx] = diff
            if entry.get("event_rules") == EVENT_RULES_VERSION:
                retry = bool(entry.get("change_pending"))
                old_events = [e for raw in entry.get("events") or [] if (e := Event.from_dict(raw))]
                if diff := diff_events(old_events, post.events, now, retry=retry):
                    event_diffs[post.bbsidx] = diff
        refs = {post.bbsidx: ref for post, _, ref in items}
        report.deadline_changes = [
            (refs[key], old, new) for key, diff in deadline_diffs.items() for old, new in diff
        ]
        report.event_changes = [
            (refs[key], old, new) for key, diff in event_diffs.items() for old, new in diff
        ]
        for ref, old, new in report.deadline_changes:
            log.info(
                "   📅 #%s %s: %s → %s",
                ref.bbsidx,
                new.label,
                old.at.strftime("%m.%d %H:%M") if old else "(추가)",
                new.at.strftime("%m.%d %H:%M"),
            )
        for ref, _, new_event in report.event_changes:
            note = " (취소)" if new_event.cancelled else ""
            log.info("   🕒 #%s 행사 변경%s", ref.bbsidx, note)

        deadlines_sent = self._send_change(
            report,
            build_deadline_change_message(report.deadline_changes, now)
            if report.deadline_changes
            else None,
            "마감 변경",
            dry_run,
        )
        events_sent = self._send_change(
            report,
            build_event_change_message(report.event_changes, now) if report.event_changes else None,
            "행사 변경",
            dry_run,
        )
        # 알리지 못한 변경은 기록하지 않아 다음 실행에서 다시 감지합니다 (알린 쪽만 반영).
        for post, entry, _ in items:
            unsent_deadlines = post.bbsidx in deadline_diffs and not deadlines_sent
            unsent_events = post.bbsidx in event_diffs and not events_sent
            kept = {
                key: entry[key]
                for key in (
                    *(("deadlines", "rules") if unsent_deadlines else ()),
                    *(("events", "event_rules") if unsent_events else ()),
                )
                if key in entry
            }
            gained = (post.deadlines and not entry.get("deadlines")) or (
                post.events and not entry.get("events")
            )
            if post.bbsidx not in done and "event_rules" in entry and "full_title" not in entry:
                # 목록 제목과 같던 상세 제목이 달라졌다면 제목이 바뀐 것입니다. 여기서 기록하면 다음
                # 목록 스캔이 '잘린 제목이 온전해진 것'으로 보고 제목 변경 알림을 삼킵니다.
                post.full_title = None
            state.update_details(post, now)
            if post.deadlines_unknown and state.needs_dates(post.bbsidx):
                entry.setdefault("rescan", 0)  # 제목이 바뀐 글의 첨부를 못 받음 → 다시 읽음
            if gained:
                # 카드를 보낸 뒤에 알게 된 날짜 → '카드로 이미 알렸음'으로 치지 않고 리마인더를 보냄
                entry["dates_added_at"] = now.isoformat(timespec="seconds")
            if unsent_deadlines:
                for key in ("deadlines", "rules"):
                    entry.pop(key, None)
            if unsent_events:
                for key in ("events", "event_rules"):
                    entry.pop(key, None)
            entry.update(kept)
            if unsent_deadlines or unsent_events:
                entry.pop("checked_at", None)  # 다음 실행에서 바로 다시 읽어 알림을 재시도
                entry["change_pending"] = True  # 옛 마감이 이미 지났어도 다시 읽도록
        if not dry_run and (report.deadline_changes or report.event_changes):
            self._checkpoint(state, report, now)

    def _mark_removed(
        self,
        state: State,
        report: RunReport,
        removed: list[tuple[str, dict[str, Any]]],
        now: datetime,
        dry_run: bool,
    ) -> None:
        """게시판에서 내려간 글: 리마인더·브리핑·캘린더에서 빼고, 남은 일정이 있었으면 알립니다.

        같은 제목으로 다시 올라온 글이 있으면 그 글이 대신하므로 알리지 않습니다.
        """
        if not removed:
            return
        gone = {bbsidx for bbsidx, _ in removed}
        current = [
            ref
            for bbsidx, entry in state.seen.items()
            if bbsidx not in gone and (ref := self._ref(bbsidx, entry)) is not None
        ] + [self._post_ref(post) for post in report.new_posts]
        for bbsidx, entry in removed:
            ref = self._ref(bbsidx, entry)
            log.info("🗑  #%s 게시판에서 내려간 글입니다: %s", bbsidx, entry.get("title"))
            if ref is None or not self._ref_matches_filters(ref):
                continue
            deadlines = [
                d
                for raw in entry.get("deadlines") or []
                if (d := Deadline.from_dict(raw)) and d.at >= now
            ]
            events = [
                e
                for raw in entry.get("events") or []
                if (e := Event.from_dict(raw)) and e.finish >= now and not e.cancelled
            ]
            if (deadlines or events) and not any(is_repost(ref, other) for other in current):
                report.removed.append((ref, deadlines, events))
        message = build_removed_message(report.removed, now) if report.removed else None
        if not self._send_change(report, message, "내려간 공지", dry_run):
            return  # 표시하지 않고 두면 다음 실행이 다시 확인해 알립니다
        for _, entry in removed:
            entry["gone_at"] = now.isoformat(timespec="seconds")
        if message is not None and not dry_run:
            self._checkpoint(state, report, now)

    def _send_change(
        self, report: RunReport, message: Message | None, what: str, dry_run: bool
    ) -> bool:
        """변경 알림 1건 전송. 보낼 게 없거나 보냈으면 True (dry-run 은 미리보기만)."""
        if message is None:
            return True
        if dry_run:
            report.payloads.append(message)
            return True
        if report.slack_down:
            return False  # 앞선 전송이 실패한 실행에서는 더 보내지 않음
        try:
            self._deliver(message)
        except SlackError as exc:
            self._slack_failed(report, exc)
            log.error("❌ %s 알림 전송 실패: %s", what, exc)
            return False
        report.messages_sent += 1
        return True

    def _detail_failed(
        self,
        entry: dict[str, Any],
        bbsidx: str,
        report: RunReport,
        now: datetime,
        dry_run: bool,
    ) -> None:
        """다시 읽기에 실패한 글: 대기열 맨 뒤로 보내고, 3번 연속(하루 간격) 실패하면
        삭제된 글로 보고 마감·행사를 지웁니다 (삭제된 글의 리마인더 방지).
        사이트 전체 장애 중에는 세지 않습니다.
        """
        if "detail_pending" in entry:
            # 카드를 보낼 때부터 상세를 못 읽은 글: 실행마다 다시 시도하되 끝없이 하지는 않음
            if report.failed or dry_run:
                return
            attempts = int(entry["detail_pending"] or 0) + 1
            if attempts < DETAIL_PENDING_LIMIT:
                entry["detail_pending"] = attempts
                return
            entry.pop("detail_pending")
        if not entry.get("deadlines") and not entry.get("events"):
            entry.pop("change_pending", None)
            # 행사 정보 보충 대상(삭제된 글 등)은 매 실행 다시 시도하지 않도록 확인 표시만
            entry["event_rules"] = EVENT_RULES_VERSION
            passed = State.followups_passed(entry, now)
            if passed > int(entry.get("followups") or 0) and not (report.failed or dry_run):
                # 후속 확인(1·3·7일)이 한 번 실패했다고 그 차례를 써 버리지 않습니다
                tries = int(entry.get("detail_failures") or 0) + 1
                if tries < RESCAN_LIMIT:
                    entry["detail_failures"] = tries
                else:
                    entry.pop("detail_failures", None)
                    entry["followups"] = passed
            if "rescan" in entry and not (report.failed or dry_run):
                attempts = int(entry["rescan"] or 0) + 1
                if attempts < RESCAN_LIMIT:
                    entry["rescan"] = attempts
                else:
                    entry.pop("rescan")
            return
        if report.failed or dry_run:
            return
        entry.pop("rescan", None)  # 일정이 남은 글은 어차피 하루 한 번 새 규칙으로 다시 읽습니다
        entry["checked_at"] = now.isoformat(timespec="seconds")
        # 임박한 일정은 몇 시간마다 다시 읽지만, 실패는 재확인 주기(기본 하루)에 한 번만 셉니다.
        # 상세가 몇 시간 응답하지 않았다고 내일 마감을 지우지 않게.
        counted = _parse_time(entry.get("detail_failed_at"))
        spacing = timedelta(hours=self.settings.deadline_recheck_hours)
        if counted is not None and now - counted < spacing:
            return
        failures = int(entry.get("detail_failures") or 0) + 1
        if failures >= DETAIL_FAILURE_LIMIT:
            log.warning("🗑  #%s 상세를 %d번 연속 읽지 못해 마감·행사를 지웁니다", bbsidx, failures)
            for key in (
                "deadlines",
                "rules",
                "events",
                "detail_failures",
                "detail_failed_at",
                "checked_at",
                "change_pending",
                "dates_from",
            ):
                entry.pop(key, None)
            entry["dates_lost"] = True  # 되살아나도 '마감 추가' 로 알리지 않도록
        else:
            entry["detail_failures"] = failures
            entry["detail_failed_at"] = entry["checked_at"]

    def _write_exports(self, state: State, report: RunReport) -> None:
        """구독용 마감 캘린더(.ics)와 새 글 피드(Atom)를 state 옆에 씁니다."""
        settings = self.settings
        if not settings.exports:
            return
        directory = settings.state_file.parent
        items = []
        for bbsidx, entry, deadline in state.deadlines():
            ref = self._ref(bbsidx, entry)
            if ref is None or not self._ref_matches_filters(ref):
                continue
            items.append(
                CalendarItem(ref, deadline, _parse_time(entry.get("first_seen")) or deadline.at)
            )
        # 같은 공지의 같은 마감은 먼저 발견한 글로 합칩니다 (UID 가 실행마다 바뀌지 않도록).
        items.sort(key=lambda item: (item.stamp, key_order(item.ref.bbsidx)))
        items = [
            replace(items[head], also=tuple((items[i].ref, items[i].deadline) for i in members))
            for head, members in fold((item.ref, item.deadline.at) for item in items)
        ]
        recent = []
        for bbsidx, entry in state.seen.items():
            ref = self._ref(bbsidx, entry)
            if ref is not None and ref.posted and self._ref_matches_filters(ref):
                recent.append((ref, _parse_time(entry.get("first_seen")) or _EPOCH))
        recent.sort(key=lambda item: (item[0].posted, key_number(item[0].bbsidx)), reverse=True)
        home = BOARDS[settings.boards[0]].home_url(settings.base_url)
        calendar_title, events_title, feed_title = export_titles(settings.boards)
        feed_url = f"{settings.export_base_url}/{FEED_NAME}" if settings.export_base_url else None
        outputs = {
            ICS_NAME: build_ics(items, url=home, title=calendar_title),
            FEED_NAME: build_atom(
                recent[: settings.feed_size], home=home, self_url=feed_url, title=feed_title
            ),
        }
        event_items: list[EventItem] = []
        if settings.events:
            for bbsidx, entry, event in state.events():
                ref = self._ref(bbsidx, entry)
                if ref is None or not self._ref_matches_filters(ref):
                    continue
                stamp = _parse_time(entry.get("first_seen")) or event.start
                event_items.append(EventItem(ref, event, stamp))
            outputs[EVENTS_ICS_NAME] = build_events_ics(event_items, url=home, title=events_title)
        outputs[SCHEDULE_NAME] = build_schedule(
            items,
            event_items,
            [ref for ref, _ in recent[:SCHEDULE_RECENT]],
            self.clock(),
            title=brand(settings.boards),
        )
        for name, content in outputs.items():
            try:
                if write_if_changed(directory / name, content):
                    report.exports_written.append(name)
            except OSError as exc:
                log.warning("⚠️  %s 쓰기 실패: %s", name, exc)

    def _announced_after(self, entry: dict[str, Any], moment: datetime) -> bool:
        """이 글이 moment 이후에 '새 글'로 알려졌는가 (카드에 D-day 가 이미 있었음).

        기준점으로 조용히 기록된 글은 게시판 기준점 시각과 first_seen 이 같으므로 제외됩니다.
        """
        first_seen = _parse_time(entry.get("first_seen"))
        if first_seen is None or first_seen < moment or entry.get("dates_added_at"):
            return False
        board = self._state_boards.get(entry.get("board") or "", {})
        initialized = _parse_time(board.get("initialized_at"))
        return initialized is not None and first_seen > initialized

    def _due_reminders(
        self, state: State, now: datetime
    ) -> list[tuple[NoticeRef, Deadline, set[str]]]:
        """보낼 차례가 된 리마인더. 같은 마감에 대해 오프셋마다 한 번씩만 보냅니다.

        예) GSES_REMINDER_DAYS=3,1 → D-3 아침, D-1 아침. 봇이 멈췄다가 D-0 에 돌아오면
        가장 가까운 리마인더 하나만 보내고 그 이전 단계는 건너뜁니다.
        """
        offsets = sorted(self.settings.reminder_days)
        if not offsets:
            return []
        hour = self.settings.reminder_hour
        morning = now.astimezone(KST).replace(hour=hour, minute=0, second=0, microsecond=0)
        due: list[tuple[NoticeRef, Deadline, set[str]]] = []
        self._state_boards = state.boards
        self._covered = []
        for bbsidx, entry, deadline in state.deadlines():
            if deadline.at < now:
                continue
            days = deadline.days_left(now)
            applicable = [k for k in offsets if days <= k]
            if not applicable:
                continue
            step = applicable[0]
            at = deadline.to_dict()["at"]
            sent = state.reminded(bbsidx)
            if any(f"{at}|{k}" in sent for k in offsets if k <= step):
                continue
            if days == step and now < morning and deadline.at > morning:
                continue  # 당일 아침 시간까지 기다림
            keys = {f"{at}|{k}" for k in offsets if k >= step}
            slot = datetime.combine(
                deadline.at.astimezone(KST).date() - timedelta(days=step), time(hour), tzinfo=KST
            )
            if self._announced_after(entry, min(slot, deadline.at)):
                # 리마인더 시각 이후에 올라온 글: 방금 보낸 새 글 카드가 리마인더 역할을 했습니다.
                self._covered.append((bbsidx, keys))
                continue
            ref = self._ref(bbsidx, entry)
            if ref is None or not self._ref_matches_filters(ref):
                continue
            due.append((ref, deadline, keys))
        return due

    @staticmethod
    def _fold_reminders(
        due: list[tuple[NoticeRef, Deadline, set[str]]],
    ) -> list[tuple[NoticeRef, Deadline, set[str], list[tuple[str, set[str]]]]]:
        """여러 사이트에 올라온 같은 공지의 같은 마감은 한 줄로 합칩니다."""
        folded = []
        for head, members in fold((ref, deadline.at) for ref, deadline, _ in due):
            ref, deadline, keys = due[head]
            others = [due[i] for i in members]
            merged = replace(ref, also=[other for other, _, _ in others])
            folded.append((merged, deadline, keys, [(o.bbsidx, k) for o, _, k in others]))
        return folded

    def _send_reminders(
        self, state: State, report: RunReport, now: datetime, dry_run: bool
    ) -> None:
        due = self._fold_reminders(self._due_reminders(state, now))[:MAX_REMINDERS_PER_MESSAGE]
        if not dry_run:
            for bbsidx, keys in self._covered:
                state.mark_reminded(bbsidx, keys)
        if not due:
            return
        report.reminders = [(ref, deadline) for ref, deadline, _, _ in due]
        message = build_reminder_message(report.reminders, now, mention=self.settings.mention)
        log.info("⏰ 마감 리마인더 %d건", len(due))
        for ref, deadline, _, _ in due:
            log.info(
                "   - %s · %s (#%s)",
                deadline.at.strftime("%m.%d %H:%M"),
                deadline.label,
                ref.bbsidx,
            )
        if dry_run:
            report.payloads.append(message)
            return
        try:
            self._deliver(message)
        except SlackError as exc:
            self._slack_failed(report, exc)
            log.error("❌ 리마인더 전송 실패: %s", exc)
            return
        report.messages_sent += 1
        for ref, _, keys, folded in due:
            state.mark_reminded(ref.bbsidx, keys)
            for bbsidx, other_keys in folded:
                state.mark_reminded(bbsidx, other_keys)
        self._checkpoint(state, report, now)

    def _due_event_reminders(
        self, state: State, now: datetime
    ) -> tuple[list[tuple[NoticeRef, Event, set[str]]], list[tuple[str, set[str]]]]:
        """행사 전날(기본) 아침 리마인더. 시작한 뒤에는 보내지 않고, 취소된 행사는 제외합니다."""
        offsets = sorted(self.settings.event_reminder_days)
        if not offsets or not self.settings.events:
            return [], []
        hour = self.settings.reminder_hour
        self._state_boards = state.boards
        due: list[tuple[NoticeRef, Event, set[str]]] = []
        covered: list[tuple[str, set[str]]] = []
        for bbsidx, entry, event in state.events():
            # 종일 행사는 그날 정오까지 '오늘 행사'로 알릴 수 있게 합니다
            # (00:00 기준이면 전날 낮에만 가능해
            # 실행 간격이 18시간씩 벌어지면 놓침). 시각이 있는 행사는 시작 전까지.
            cutoff = (
                datetime.combine(event.start.astimezone(KST).date(), time(12), tzinfo=KST)
                if event.all_day
                else event.start
            )
            if event.cancelled or now >= cutoff:
                continue
            days = days_until(event, now)
            applicable = [k for k in offsets if days <= k]
            if not applicable:
                continue
            step = applicable[0]
            start = event.start.isoformat(timespec="minutes")
            if any(f"{start}|{k}" in state.event_reminded(bbsidx) for k in offsets if k <= step):
                continue
            slot = datetime.combine(
                event.start.astimezone(KST).date() - timedelta(days=step), time(hour), tzinfo=KST
            )
            slot = min(slot, event.start - timedelta(hours=1))
            if now < slot:
                continue  # 그날 아침 시간까지 기다림
            keys = {f"{start}|{k}" for k in offsets if k >= step}
            if self._announced_after(entry, slot):
                covered.append((bbsidx, keys))  # 방금 보낸 새 글 카드에 일시가 있었음
                continue
            ref = self._ref(bbsidx, entry)
            if ref is None or not self._ref_matches_filters(ref):
                continue
            due.append((ref, event, keys))
        return due, covered

    def _send_event_reminders(
        self, state: State, report: RunReport, now: datetime, dry_run: bool
    ) -> None:
        due, covered = self._due_event_reminders(state, now)
        due = due[:MAX_REMINDERS_PER_MESSAGE]
        if not dry_run:
            for bbsidx, keys in covered:
                state.mark_event_reminded(bbsidx, keys)
        if not due:
            return
        report.event_reminders = [(ref, event) for ref, event, _ in due]
        message = build_event_reminder_message(
            report.event_reminders, now, mention=self.settings.mention
        )
        log.info("🕒 행사 리마인더 %d건", len(due))
        if dry_run:
            report.payloads.append(message)
            return
        try:
            self._deliver(message)
        except SlackError as exc:
            self._slack_failed(report, exc)
            log.error("❌ 행사 리마인더 전송 실패: %s", exc)
            return
        report.messages_sent += 1
        for ref, _, keys in due:
            state.mark_event_reminded(ref.bbsidx, keys)
        self._checkpoint(state, report, now)

    def _select(self, report: RunReport, now: datetime) -> dict[str, list[Post]]:
        """새 글 중 보낼 글을 고릅니다. 게시판별 상한을 넘는 글은 overflow 로 묶습니다.

        상세 페이지는 실제로 보낼 글에 대해서만 가져옵니다.
        """
        cap = self.settings.max_posts_per_run
        selected: dict[str, list[Post]] = {}
        kept: list[Post] = []
        for post in report.new_posts:  # 최신 글부터
            head = next(
                (p for p in kept if is_repost(self._post_ref(p), self._post_ref(post))), None
            )
            if head is not None and head.board == post.board:
                head.duplicates.append(post)  # 최신 글의 카드에 이전 글로 표시
            else:
                kept.append(post)
        for post in kept:
            chosen = selected.setdefault(post.board, [])
            if len(chosen) >= cap:
                if self._matches_filters(post):
                    report.overflow.append(post)
                else:
                    report.filtered.append(post)
                continue
            self._prepare(post, now)
            if self._matches_filters(post):
                chosen.append(post)
            else:
                report.filtered.append(post)
        return {key: posts for key, posts in selected.items() if posts}

    def _link_twins(
        self,
        state: State,
        to_send: dict[str, list[Post]],
        now: datetime,
        absent: Iterable[str] = (),
    ) -> None:
        """새 글에 다른 사이트의 같은 제목 공지를 이어 줍니다 (그쪽에만 마감이 있기도 함)."""
        posts = [post for chosen in to_send.values() for post in chosen]
        if not posts:
            return
        known: list[tuple[NoticeRef, list[Deadline]]] = []
        gone: set[str] = set()
        for bbsidx, entry in state.seen.items():
            ref = self._ref(bbsidx, entry, include_gone=True)
            if ref is not None and self._ref_matches_filters(ref):
                if entry.get("gone_at"):
                    gone.add(bbsidx)
                raw = entry.get("deadlines") or []
                known.append((ref, [d for item in raw if (d := Deadline.from_dict(item))]))
        fresh = [(self._post_ref(post), post.deadlines) for post in posts]
        for post, (ref, _) in zip(posts, fresh, strict=True):
            post.twins = [
                Twin(
                    other,
                    next((d for d in sorted(ds, key=lambda d: d.at) if d.at >= now), None),
                    # 목록에서 사라진 이전 글은 곧 삭제로 확인될 글이므로 링크를 걸지 않습니다
                    gone=other.bbsidx in gone or (other.bbsidx in absent and is_repost(ref, other)),
                )
                for other, ds in [
                    *known,
                    *fresh,
                    *((self._post_ref(older), []) for older in post.duplicates),
                ]
                if other.bbsidx != ref.bbsidx
                and same_notice(ref, other)
                # 내려간 글은 같은 게시판에 다시 올린 경우에만 보여 줍니다
                and (other.bbsidx not in gone or is_repost(ref, other))
            ]

    @staticmethod
    def _post_ref(post: Post) -> NoticeRef:
        return NoticeRef(post.board, post.bbsidx, post.display_title, post.url, posted=post.posted)

    def _post_messages(
        self, to_send: dict[str, list[Post]], report: RunReport, now: datetime
    ) -> list[tuple[Message, list[Post]]]:
        messages: list[tuple[Message, list[Post]]] = []
        for key in self.settings.boards:
            posts = to_send.get(key)
            if not posts:
                continue
            overflow = sum(1 for post in report.overflow if post.board == key)
            messages.extend(
                build_post_messages(
                    BOARDS[key],
                    posts,
                    now,
                    base_url=self.settings.base_url,
                    mention=self.settings.mention,
                    include_images=self.settings.show_images,
                    overflow=overflow,
                    per_message=self.settings.posts_per_message,
                )
            )
        return messages

    def _send_posts(
        self, state: State, to_send: dict[str, list[Post]], report: RunReport, now: datetime
    ) -> set[str]:
        """새 글 카드 전송. 보내지 못한 글이 있는 게시판들을 돌려줍니다.

        실패한 채널로 가는 나머지만 미루고, 다른 채널로 가는 게시판은 계속 보냅니다.
        """
        dead: list[SlackClient | None] = []
        for message, posts in self._post_messages(to_send, report, now):
            client = self._client_for(posts[0].board)
            if any(client is other for other in dead):
                continue
            try:
                self._deliver(message, client)
            except SlackError as exc:
                dead.append(client)
                report.slack_error = report.slack_error or str(exc)
                if client is self.slack:
                    report.slack_down = True
                log.error("❌ [%s] Slack 전송 실패: %s", BOARDS[posts[0].board].name, exc)
                continue
            report.messages_sent += 1
            report.sent.extend(posts)
            for post in posts:
                self._remember_sent(state, post, now)
            # 메시지마다 즉시 저장: 중간에 실패해도 이미 보낸 글이 중복 전송되지 않습니다.
            self._checkpoint(state, report, now)
            log.info("✅ Slack 전송: [%s] %d건", BOARDS[posts[0].board].name, len(posts))
        sent = {post.bbsidx for post in report.sent}
        report.pending = [p for ps in to_send.values() for p in ps if p.bbsidx not in sent]
        if report.pending:
            log.error("   보내지 못한 %d건은 다음 실행에서 재시도합니다", len(report.pending))
        return {post.board for post in report.pending}

    def _checkpoint(self, state: State, report: RunReport, now: datetime) -> None:
        """보낸 직후 저장: 이후 단계에서 실행이 끊겨도 같은 알림이 다시 가지 않습니다."""
        if state.save(self.settings.state_file, now):
            report.state_saved = True

    def _remember_sent(self, state: State, post: Post, now: datetime) -> None:
        """알린 글을 기록. 상세를 읽지 못했으면 마감·행사를 나중에라도 읽도록 표시합니다."""
        state.remember(post, now)
        unread = not post.detail_loaded or (post.deadlines_unknown and not post.deadlines)
        if self.settings.fetch_details and unread:
            state.seen[post.bbsidx]["detail_pending"] = 0
        for older in post.duplicates:
            self._remember_sent(state, older, now)

    def _send_title_changes(
        self, state: State, report: RunReport, changes: list[TitleChange], now: datetime
    ) -> None:
        """필터를 통과한 변경만 알리고, 제목은 (필터에 걸린 것 포함) 모두 갱신합니다."""
        notify = report.title_changes
        if notify and self.settings.notify_title_changes:
            try:
                self._deliver(build_title_change_message(notify, now))
            except SlackError as exc:
                self._slack_failed(report, exc)
                log.error("❌ 제목 변경 알림 전송 실패: %s", exc)
                return
            report.messages_sent += 1
            log.info("✏️  제목 변경 알림 %d건 전송", len(notify))
        for change in changes:
            state.update_title(change.post.bbsidx, change.post.title)
        self._checkpoint(state, report, now)

    def _update_health(self, state: State, report: RunReport, now: datetime, dry_run: bool) -> None:
        threshold = self.settings.failure_alert_threshold
        if report.failed:
            # 게시판마다 같은 오류(사이트 다운)가 반복되므로 오류별로 묶습니다.
            grouped: dict[str, list[str]] = {}
            for key, value in report.failed.items():
                grouped.setdefault(value, []).append(BOARDS[key].name)
            error = " | ".join(f"{', '.join(names)}: {value}" for value, names in grouped.items())
            if dry_run:
                return
            health = state.record_failure(error, now)
            log.warning(
                "⚠️  수집 실패 %d회 연속 (알림 기준 %d회)", health.consecutive_failures, threshold
            )
            if health.consecutive_failures < threshold:
                return
            report.exit_code = EXIT_FAILURE
            if not health.alert_sent and self.alert_slack is not None:
                try:
                    self._deliver(build_alert_message(health, threshold, now), self.alert_slack)
                    health.alert_sent = True
                    report.alert = "sent"
                    log.warning("🚨 장애 알림을 Slack 으로 보냈습니다")
                except SlackError as exc:
                    log.error("❌ 장애 알림 전송 실패: %s", exc)
            return

        if dry_run:
            return
        previous = state.record_success()
        if previous and previous.alert_sent and self.alert_slack is not None:
            try:
                self._deliver(build_recovery_message(previous, now), self.alert_slack)
                report.alert = "recovered"
                log.info("✅ 복구 알림을 Slack 으로 보냈습니다")
            except SlackError as exc:
                log.error("❌ 복구 알림 전송 실패: %s", exc)

    @staticmethod
    def _log_plan(report: RunReport, to_send: dict[str, list[Post]]) -> None:
        total = sum(len(posts) for posts in to_send.values())
        if not report.new_posts and not report.title_changes:
            if not report.baseline:
                log.info("✅ 새 글이 없습니다.")
            return
        if report.new_posts:
            log.info(
                "🆕 새 글 %d건 (전송 %d, 필터 제외 %d, 상한 초과 %d)",
                len(report.new_posts),
                total,
                len(report.filtered),
                len(report.overflow),
            )
        for posts in to_send.values():
            for post in posts:
                mark = "🔥" if post.highlight else "-"
                log.info(
                    "   %s [%s] #%s %s",
                    mark,
                    BOARDS[post.board].name,
                    post.bbsidx,
                    post.display_title,
                )
        for change in report.title_changes:
            log.info(
                "   ✏️  #%s '%s' → '%s'", change.post.bbsidx, change.old_title, change.post.title
            )

    # ------------------------------------------------------------------ 보조 명령
    def ping(self) -> int:
        """기본 채널과 게시판별 채널 모두에 연결 테스트를 보냅니다. 보낸 채널 수를 반환."""
        state = State.load(self.settings.state_file)
        message = build_ping_message(
            self.settings,
            self.clock(),
            len(state.seen),
            state.updated_at,
            calendar_url=calendar_subscribe_url(self.settings),
            events_calendar_url=calendar_subscribe_url(self.settings, EVENTS_ICS_NAME),
        )
        clients = [c for c in [self.slack, *self.routes.values()] if c is not None]
        unique = list({id(client): client for client in clients}.values())
        for client in unique:
            self._deliver(message, client)
        return len(unique)

    def digest_slot(self, now: datetime) -> datetime | None:
        """이번 주 브리핑 시각 (기본: 월요일 08:00 KST). 끄면 None."""
        weekday = self.settings.digest_weekday
        if weekday is None:
            return None
        local = now.astimezone(KST)
        day = local.date() - timedelta(days=(local.weekday() - weekday) % 7)
        slot = datetime.combine(day, time(self.settings.digest_hour, 0), tzinfo=KST)
        return slot - timedelta(days=7) if slot > local else slot

    def _build_digest(self, state: State, now: datetime) -> Message:
        settings = self.settings
        horizon = now + timedelta(days=settings.digest_days)
        deadlines = []
        for bbsidx, entry, deadline in state.deadlines():
            if now <= deadline.at <= horizon:
                ref = self._ref(bbsidx, entry)
                if ref is not None and self._ref_matches_filters(ref):
                    deadlines.append((ref, deadline))
        since = now.astimezone(KST).date() - timedelta(days=settings.digest_days)
        refs = [self._ref(bbsidx, entry) for bbsidx, entry in state.seen.items()]
        new_posts = sorted(
            (
                r
                for r in refs
                if r and r.posted and r.posted >= since and self._ref_matches_filters(r)
            ),
            key=lambda r: (r.posted, key_number(r.bbsidx)),
            reverse=True,
        )
        deadlines = [
            (replace(deadlines[i][0], also=[deadlines[j][0] for j in others]), deadlines[i][1])
            for i, others in fold((ref, deadline.at) for ref, deadline in deadlines)
        ]
        new_posts = [
            replace(new_posts[i], also=[new_posts[j] for j in others])
            for i, others in fold((ref, None) for ref in new_posts)
        ]
        events = []
        if settings.events:
            for bbsidx, entry, event in state.events():
                if now <= event.finish and event.start <= horizon:
                    ref = self._ref(bbsidx, entry)
                    if ref is not None and self._ref_matches_filters(ref):
                        events.append((ref, event))
        log.info(
            "🗓  주간 브리핑: 마감 %d건 · 새 글 %d건 · 행사 %d건",
            len(deadlines),
            len(new_posts),
            len(events),
        )
        return build_digest_message(
            deadlines,
            new_posts,
            now,
            days=settings.digest_days,
            base_url=settings.base_url,
            boards=settings.boards,
            calendar_url=calendar_subscribe_url(settings),
            events=events,
            events_calendar_url=calendar_subscribe_url(settings, EVENTS_ICS_NAME),
            schedule_url=schedule_page_url(settings),
        )

    def _auto_digest(
        self, state: State, report: RunReport, now: datetime, dry_run: bool, *, force: bool = False
    ) -> None:
        """이번 주 브리핑 시각이 지났는데 아직 안 보냈으면 이 실행에서 보냅니다.

        GitHub 는 부하가 높으면 예약 실행을 버리기도 해서(실측 약 10%만 실행), 월요일 08:41 한 번에
        기대면 브리핑이 통째로 빠집니다(2026-11-09 실제 발생). 그 주의 아무 실행이나 보내되,
        시각에서 2일이 지나면 다음 주로 넘깁니다.

        force: 수동 실행(workflow_dispatch mode=digest)에서 시각과 관계없이 지금 보냅니다.
        새 글 확인과 같은 실행에서 한 번만 보내므로 '자동 + 수동' 이중 발송이 생기지 않습니다.
        """
        if not state.boards:
            return
        if not force:
            slot = self.digest_slot(now)
            if slot is None or now - slot > timedelta(days=2):
                return
            last = _parse_time(state.digest.get("last_sent_at"))
            if last is not None and last >= slot:
                return
        message = self._build_digest(state, now)
        if dry_run:
            report.payloads.append(message)
            return
        try:
            self._deliver(message)
        except SlackError as exc:
            self._slack_failed(report, exc)
            log.error("❌ 주간 브리핑 전송 실패: %s", exc)
            return
        report.messages_sent += 1
        report.digest_sent = True
        state.digest["last_sent_at"] = now.isoformat(timespec="seconds")
        self._checkpoint(state, report, now)

    def digest(self, *, dry_run: bool = False, force: bool = False) -> Message | None:
        """주간 브리핑 수동 전송. 6일 안에 보냈으면 건너뜀(force 제외)."""
        settings = self.settings
        state = State.load(settings.state_file)
        now = self.clock()
        if not state.exists:
            log.info("ℹ️  state 가 없어 주간 브리핑을 건너뜁니다 (첫 실행 전)")
            return None
        last = _parse_time(state.digest.get("last_sent_at"))
        if last and not force and now - last < timedelta(days=max(settings.digest_days - 1, 1)):
            log.info(
                "ℹ️  최근(%s)에 주간 브리핑을 보냈습니다 — 건너뜀", state.digest["last_sent_at"]
            )
            return None
        message = self._build_digest(state, now)
        if not dry_run:
            self._deliver(message)
            state.digest["last_sent_at"] = now.isoformat(timespec="seconds")
            state.save(settings.state_file, now)
        return message

    def test_post(
        self, board: str, bbsidx: str | None = None, *, dry_run: bool = False
    ) -> tuple[Post, Message]:
        post = self.scraper.fetch_post(board, bbsidx) if bbsidx else self.scraper.latest_post(board)
        now = self.clock()
        self._prepare(post, now)
        message, _ = build_post_messages(
            BOARDS[board],
            [post],
            now,
            base_url=self.settings.base_url,
            include_images=self.settings.show_images,
            label="테스트 전송",
        )[0]
        if not dry_run:
            self._deliver(message, self._client_for(board))
        return post, message

    def status(self) -> dict[str, Any]:
        """운영 점검용 요약: 최근 저장 시각, 다가오는 마감·행사, 다음 브리핑, 장애 상태."""
        state = State.load(self.settings.state_file)
        now = self.clock()
        updated = _parse_time(state.updated_at)

        def title(entry: dict[str, Any]) -> str:
            return str(entry.get("full_title") or entry.get("title") or "")[:80]

        deadlines = [
            {
                "at": deadline.to_dict()["at"],
                "label": deadline.label,
                "bbsidx": bbsidx,
                "title": title(entry),
            }
            for bbsidx, entry, deadline in state.deadlines()
            if deadline.at >= now
        ]
        events = [
            {
                "start": event.to_dict()["start"],
                "place": event.place,
                "cancelled": event.cancelled,
                "bbsidx": bbsidx,
                "title": title(entry),
            }
            for bbsidx, entry, event in state.events()
            if event.finish >= now
        ]
        slot = self.digest_slot(now)
        next_slot = slot + timedelta(days=7) if slot is not None else None
        last_digest = _parse_time(state.digest.get("last_sent_at"))
        if slot is not None and (last_digest is None or last_digest < slot):
            next_slot = slot  # 이번 주 브리핑이 아직 안 나감 → 다음 실행에서 보냄
        return {
            "version": __version__,
            "state_file": str(self.settings.state_file),
            "exists": state.exists,
            "file_version": state.migrated_from or (2 if state.exists else None),
            "boards_initialized": state.boards,
            "boards_configured": list(self.settings.boards),
            "seen": len(state.seen),
            "updated_at": state.updated_at,
            "minutes_since_update": int((now - updated).total_seconds() // 60) if updated else None,
            "upcoming_deadlines": len(deadlines),
            "next_deadlines": deadlines[:8],
            "upcoming_events": len(events),
            "next_events": events[:8],
            "digest": {
                **state.digest,
                "next_slot": next_slot.isoformat(timespec="minutes") if next_slot else None,
            },
            "rescan_pending": sum(
                1 for e in state.seen.values() if "rescan" in e and not e.get("gone_at")
            ),
            "event_backfill_pending": sum(
                1
                for bbsidx, entry in state.recheck_candidates(now, timedelta(0))
                if "event_rules" not in entry
            ),
            "health": state.health.__dict__,
        }


DETAIL_PENDING_LIMIT = 8  # 상세를 한 번도 못 읽은 글을 다시 시도하는 횟수 (하루 5회 안팎 실행)
DOCUMENT_DAYS = 60  # 이보다 오래된 글의 첨부는 받지 않음
SEMINAR_LOOKUP_DAYS = 60  # 이보다 오래된 세미나 글은 일정 목록을 찾지 않음
DETAIL_FAILURE_LIMIT = 3
_EPOCH = datetime(2026, 1, 1, tzinfo=KST)  # 결정적 출력을 위한 고정 기본값


def calendar_subscribe_url(settings: Settings, name: str = ICS_NAME) -> str | None:
    """Google Calendar 구독 링크 (webcal 주소를 cid 로 넘김)."""
    if not settings.exports or not settings.export_base_url:
        return None
    if name == EVENTS_ICS_NAME and not settings.events:
        return None
    ics = f"{settings.export_base_url}/{name}".replace("https://", "webcal://", 1)
    return "https://calendar.google.com/calendar/render?cid=" + quote(ics, safe="")


def schedule_page_url(settings: Settings) -> str | None:
    """전체 일정 페이지: bot-state 브랜치의 README (raw 주소에서 저장소·브랜치를 얻음)."""
    match = re.fullmatch(
        r"https://raw\.githubusercontent\.com/([^/]+/[^/]+)/(.+)", settings.export_base_url or ""
    )
    if not settings.exports or match is None:
        return None
    return f"https://github.com/{match.group(1)}/tree/{match.group(2)}"


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=KST)


def payloads_json(payloads: Iterable[Message]) -> str:
    return json.dumps(list(payloads), ensure_ascii=False, indent=2)
