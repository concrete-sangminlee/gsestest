"""여러 사이트 지원: 협동과정 인공지능전공(gsai, WordPress 피드) · AI대학원(snuai, KBoard)."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

import pytest
from test_documents import pdf

from gses_bot.boards import BOARDS, DEFAULT_BOARDS, brand, key_number, key_order, key_site
from gses_bot.bot import EXIT_OK, Bot, RunReport
from gses_bot.config import Settings
from gses_bot.deadlines import extract_deadlines
from gses_bot.events import fmt_event_time, is_event_post
from gses_bot.exports import CALENDAR_TITLE, export_titles
from gses_bot.models import Attachment, Post
from gses_bot.scraper import (
    ParseError,
    Scraper,
    html_to_text,
    make_soup,
    parse_detail,
    parse_list,
    parse_seminar_list,
    rank_documents,
)
from gses_bot.state import State
from gses_bot.utils import KST

from conftest import (
    BASE,
    GSAI,
    GSAI_VIEW,
    SNUAI,
    SNUAI_CONTRACT,
    SNUAI_NOTICE,
    FakeSession,
    FakeSlack,
    fixture,
    site_pages,
)

GSAI_BOARD = BOARDS["gsai"]
SNUAI_BOARD = BOARDS["snuai"]


# ---------------------------------------------------------------------- 게시판 정의
class TestBoards:
    def test_new_boards_are_monitored_by_default(self):
        assert {"gsai", "snuai", "snuai_contract"} <= set(DEFAULT_BOARDS)
        assert DEFAULT_BOARDS[:4] == ("notice", "seminars", "admissions", "news")

    def test_keys_are_namespaced_per_site(self):
        assert BOARDS["notice"].post_key("6303") == "6303"
        assert GSAI_BOARD.post_key("18656") == "gsai-18656"
        assert BOARDS["snuai_contract"].post_key("74") == "snuai-74"
        assert GSAI_BOARD.raw_id("gsai-18656") == "18656"
        assert BOARDS["notice"].raw_id("6303") == "6303"

    def test_key_helpers(self):
        assert key_number("6303") == 6303
        assert key_number("gsai-18656") == 18656
        assert key_number("weird") == 0
        assert key_site("6303") == "gses" and key_site("snuai-7") == "snuai"
        assert sorted(["snuai-9", "6303", "snuai-10", "gsai-1"], key=key_order) == [
            "gsai-1",
            "6303",
            "snuai-9",
            "snuai-10",
        ]

    def test_urls(self):
        assert GSAI_BOARD.list_url(BASE) == f"{GSAI}/feed/"
        assert GSAI_BOARD.list_url(BASE, 2) == f"{GSAI}/feed/?paged=2"
        assert GSAI_BOARD.home_url(BASE) == f"{GSAI}{GSAI_VIEW.split('?')[0]}"
        assert GSAI_BOARD.view_url(BASE, "gsai-18656") == f"{GSAI}{GSAI_VIEW}18656"
        assert SNUAI_BOARD.list_url(BASE, 3) == f"{SNUAI}{SNUAI_NOTICE}?pageid=3"
        assert SNUAI_BOARD.view_url(BASE, "snuai-76") == (
            f"{SNUAI}{SNUAI_NOTICE}?mod=document&uid=76"
        )
        # GSES_BASE_URL 은 환경대학원에만 적용됩니다.
        assert BOARDS["notice"].view_url("http://mirror", "1") == (
            "http://mirror/news/notice/notice?md=v&bbsidx=1"
        )
        assert GSAI_BOARD.view_url("http://mirror", "gsai-1") == f"{GSAI}{GSAI_VIEW}1"

    def test_brand(self):
        assert brand(["notice", "seminars"]) == "서울대학교 환경대학원"
        assert brand(["snuai", "snuai_contract"]) == "서울대학교 AI대학원"
        assert brand(["notice", "gsai", "snuai"]) == "서울대학교 환경대학원·AI협동과정·AI대학원"
        assert brand([]) == "서울대학교 환경대학원"

    def test_export_titles_keep_existing_names_for_gses_only(self):
        assert export_titles(("notice", "seminars"))[0] == CALENDAR_TITLE
        calendar, events, feed = export_titles(("notice", "gsai"))
        assert calendar == "서울대학교 환경대학원·AI협동과정 공지 마감"
        assert events.endswith("세미나·행사") and feed.endswith("게시판")

    def test_event_detection_uses_board_flag(self):
        assert is_event_post("무엇이든", "seminars")
        assert not is_event_post("강의 평가 안내", "gsai")
        assert is_event_post("[IPAI Seminar] Human-Centered Edge AI", "gsai")


# ---------------------------------------------------------------------- gsai (WordPress)
class TestWordPressFeed:
    def test_parse_feed(self):
        posts = parse_list(fixture("gsai_feed.xml"), GSAI_BOARD, BASE)
        assert [p.bbsidx for p in posts] == ["gsai-18656", "gsai-18635", "gsai-18625", "gsai-18619"]
        first = posts[0]
        assert first.board == "gsai"
        assert first.url == f"{GSAI}{GSAI_VIEW}18656"
        assert first.title == "2026학년도 2학기 강의 평가 실시 안내(~12/28)"
        assert first.category == "수학/성적"  # '분류되지 않음' 은 건너뜀
        assert first.posted == date(2026, 12, 8)
        assert first.body_text and not first.detail_loaded  # 본문은 있어도 상세는 아직
        assert "강의평가" in (first.preview or "")
        assert not first.pinned

    def test_pubdate_is_korean_time_despite_its_offset(self):
        posts = {p.bbsidx: p for p in parse_list(fixture("gsai_feed.xml"), GSAI_BOARD, BASE)}
        # 'Tue, 24 Nov 2026 15:09:21 +0000' 은 사실 15:09 KST → 25일로 넘기지 않음
        assert posts["gsai-18625"].posted == date(2026, 11, 24)

    def test_wordpress_footer_is_removed(self):
        for post in parse_list(fixture("gsai_feed.xml"), GSAI_BOARD, BASE):
            assert "appeared first on" not in (post.body_text or "")

    def test_image_only_post_has_image_but_no_preview(self):
        post = parse_list(fixture("gsai_feed.xml"), GSAI_BOARD, BASE)[-1]
        assert post.image_url and post.image_url.startswith(f"{GSAI}/")
        assert not post.preview

    def test_post_without_permalink_yet_is_not_lost(self):
        post = parse_list(fixture("gsai_feed_pending.xml"), GSAI_BOARD, BASE)[0]
        assert post.bbsidx == "gsai-18679"  # 링크가 ?p=18679
        assert post.title == "2027학년도 1학기 창업학점제 신청 안"  # 피드에는 잘려 나옴

    def test_view_page(self):
        post = Post("gsai", "gsai-18679", "잘린 제목", f"{GSAI}{GSAI_VIEW}18679")
        parse_detail(fixture("gsai_view.html"), post, BASE)
        assert post.full_title == "2027학년도 1학기 창업학점제 신청 안내(~1/8까지 신청가능)"
        assert post.category == "성적" and post.posted == date(2026, 12, 22)
        assert [a.name for a in post.attachments] == [
            "붙임1 2027학년도 1학기 창업학점제 신청 안내문.hwp",
            "붙임2 신청서 등 서식.hwp",
        ]
        assert post.image_url.endswith(".png") and post.detail_loaded

    def test_pdf_in_img_tag_is_an_attachment_not_an_image(self):
        post = Post("gsai", "gsai-18674", "t", f"{GSAI}{GSAI_VIEW}18674")
        parse_detail(fixture("gsai_view_pdf.html"), post, BASE)
        assert post.image_url is None
        assert any(a.url.endswith(".pdf") for a in post.attachments)

    def test_empty_view_page_is_an_error(self):
        html = "<div class='board_type_view'><strong class='tit'></strong></div>"
        with pytest.raises(ParseError, match="글이 없습니다"):
            parse_detail(html, Post("gsai", "gsai-1", "t", "u"), BASE)

    def test_escaped_quotes_in_attributes(self):
        xml = fixture("gsai_feed.xml").replace("<p>", '<p><img src=\\"/up/a.png\\">', 1)
        assert '\\"' in xml
        for post in parse_list(xml, GSAI_BOARD, BASE):
            assert '"' not in (post.image_url or "") and "\\" not in (post.image_url or "")

    def test_attachment_links_are_collected(self):
        xml = (
            '<?xml version="1.0"?><rss xmlns:content="http://purl.org/rss/1.0/modules/content/">'
            "<channel><item><title>첨부 글</title><link>https://gsai.snu.ac.kr/5/</link>"
            "<guid>https://gsai.snu.ac.kr/?p=5</guid>"
            "<content:encoded><![CDATA[<p>본문</p>"
            '<a href="/wp-content/uploads/2026/12/form.hwp">신청서</a>'
            '<a href="https://example.com/page">외부 링크</a>]]></content:encoded>'
            "</item></channel></rss>"
        )
        (post,) = parse_list(xml, GSAI_BOARD, BASE)
        assert post.bbsidx == "gsai-5"
        assert [(a.name, a.url) for a in post.attachments] == [
            ("신청서", f"{GSAI}/wp-content/uploads/2026/12/form.hwp")
        ]
        assert post.has_attachment

    @pytest.mark.parametrize(
        "body",
        ["<html><body>점검 중</body></html>", '<?xml version="1.0"?><feed></feed>'],
    )
    def test_not_a_feed_is_a_parse_error(self, body):
        with pytest.raises(ParseError):
            parse_list(body, GSAI_BOARD, BASE)

    def test_empty_feed_is_empty_list(self):
        xml = '<?xml version="1.0"?><rss><channel><title>x</title></channel></rss>'
        assert parse_list(xml, GSAI_BOARD, BASE) == []


# ---------------------------------------------------------------------- snuai (KBoard)
class TestKBoard:
    def test_parse_list(self):
        posts = parse_list(fixture("snuai_list.html"), SNUAI_BOARD, BASE)
        assert [p.bbsidx for p in posts] == [
            "snuai-75",
            "snuai-72",
            "snuai-76",
            "snuai-69",
            "snuai-48",
            "snuai-49",
        ]
        pinned, regular = posts[0], posts[2]
        assert pinned.pinned and pinned.number is None
        assert not regular.pinned and regular.number == "4"
        assert regular.title == "2027학년도 1학기 한국장학재단 학자금지원구간 산정 신청 안내"
        assert regular.url == f"{SNUAI}{SNUAI_NOTICE}?mod=document&uid=76"
        assert regular.posted == date(2026, 12, 7)
        assert regular.has_attachment and not posts[3].has_attachment

    def test_contract_board_shares_uid_space(self):
        posts = parse_list(fixture("snuai_contract_list.html"), BOARDS["snuai_contract"], BASE)
        assert [p.bbsidx for p in posts] == ["snuai-74", "snuai-73"]
        assert posts[0].url.startswith(f"{SNUAI}{SNUAI_CONTRACT}")

    def test_missing_list_is_parse_error(self):
        with pytest.raises(ParseError, match="board_body"):
            parse_list("<html><body>점검</body></html>", SNUAI_BOARD, BASE)

    def test_detail(self):
        url = SNUAI_BOARD.view_url(BASE, "snuai-76")
        post = Post("snuai", "snuai-76", "목록 제목", url)
        parse_detail(fixture("snuai_detail.html"), post, BASE)
        assert post.full_title == "2027학년도 1학기 한국장학재단 학자금지원구간 산정 신청 안내"
        assert post.category == "학사"
        assert post.views == 290
        assert post.posted == date(2026, 12, 7)
        assert len(post.attachments) == 1
        # 내려받기 링크는 일회용 nonce 라 글 주소로 안내
        assert post.attachments[0].url == url
        assert post.attachments[0].name.endswith(".zip")
        assert ".zip" not in (post.body_text or "")
        assert "경제적 사정" in (post.preview or "")

    def test_missing_detail_is_parse_error(self):
        with pytest.raises(ParseError, match="kboard-document-wrap"):
            parse_detail("<html></html>", Post("snuai", "snuai-1", "t", "u"), BASE)


# ---------------------------------------------------------------------- Scraper
@pytest.fixture
def multi_settings(settings: Settings) -> Settings:
    settings.boards = ("notice", "gsai", "snuai", "snuai_contract")
    return settings


class TestScraper:
    def test_scan_wordpress_board(self, multi_settings):
        session = FakeSession(site_pages())
        scraper = Scraper(multi_settings, session=session, sleep=lambda _: None)
        posts = scraper.scan_board("gsai", lambda _key: True)
        assert len(posts) == 4 and session.calls[0][0] == f"{GSAI}/feed/"
        # 상세를 못 읽어도 피드 본문으로 마감을 기록할 수 있습니다.
        scraper.enrich(posts[0])
        assert len(session.calls) == 2
        assert posts[0].detail_loaded and posts[0].body_text

    def test_scan_kboard_stops_when_only_pinned_left(self, multi_settings):
        session = FakeSession(
            {
                **site_pages(),
                f"{SNUAI}{SNUAI_NOTICE}?pageid=2": fixture("snuai_list.html").replace(
                    '<li class="">', '<li class="kboard-list-notice">'
                ),
            }
        )
        scraper = Scraper(multi_settings, session=session, sleep=lambda _: None)
        posts = scraper.scan_board("snuai", lambda _key: False)
        assert len(posts) == 6
        assert [url for url, _ in session.calls] == [
            f"{SNUAI}{SNUAI_NOTICE}",
            f"{SNUAI}{SNUAI_NOTICE}?pageid=2",
        ]

    def test_enrich_kboard(self, multi_settings):
        session = FakeSession(site_pages())
        scraper = Scraper(multi_settings, session=session, sleep=lambda _: None)
        post = parse_list(fixture("snuai_list.html"), SNUAI_BOARD, BASE)[2]
        scraper.enrich(post)
        assert post.detail_loaded and post.views == 290
        assert session.calls[-1][1]["headers"]["Referer"] == f"{SNUAI}{SNUAI_NOTICE}"

    def test_fetch_post_accepts_raw_or_namespaced_id(self, multi_settings):
        scraper = Scraper(multi_settings, session=FakeSession(site_pages()), sleep=lambda _: None)
        for raw in ("18679", "gsai-18679"):
            post = scraper.fetch_post("gsai", raw)
            assert post.bbsidx == "gsai-18679"
            assert post.url == f"{GSAI}{GSAI_VIEW}18679"
            assert post.title.endswith("(~1/8까지 신청가능)")
        assert scraper.fetch_post("snuai", "76").category == "학사"


# ---------------------------------------------------------------------- state · 설정
def test_prune_uses_first_seen_across_sites():
    state = State(
        seen={
            "6000": {"board": "notice", "first_seen": "2026-01-01T00:00:00+09:00"},
            "snuai-5": {"board": "snuai", "first_seen": "2026-12-01T00:00:00+09:00"},
            "gsai-18000": {"board": "gsai", "first_seen": "2026-06-01T00:00:00+09:00"},
        }
    )
    assert state.prune(1, protect=set()) == 2
    assert list(state.seen) == ["snuai-5"]  # 번호는 가장 작아도 가장 최근에 본 글


def test_state_serialization_orders_mixed_keys():
    state = State(seen={"snuai-5": {}, "6303": {}, "gsai-18000": {}, "6290": {}})
    assert list(state.to_dict()["seen"]) == ["snuai-5", "6303", "6290", "gsai-18000"]


def test_site_level_webhook_routing():
    settings = Settings.from_env(
        {
            "SLACK_WEBHOOK_URL_SNUAI": "https://hooks.slack.test/ai",
            "SLACK_WEBHOOK_URL_SNUAI_CONTRACT": "https://hooks.slack.test/contract",
            "SLACK_WEBHOOK_URL_GSES": "https://hooks.slack.test/gses",
            "SLACK_WEBHOOK_URL_SEMINARS": "https://hooks.slack.test/sem",
        }
    )
    routes = settings.board_webhooks
    assert routes["snuai"] == "https://hooks.slack.test/ai"
    assert routes["snuai_contract"] == "https://hooks.slack.test/contract"
    assert routes["seminars"] == "https://hooks.slack.test/sem"  # 게시판 설정이 우선
    assert routes["notice"] == routes["news"] == "https://hooks.slack.test/gses"
    assert "gsai" not in routes


# ---------------------------------------------------------------------- 봇 전체 흐름
def test_new_sites_baseline_silently_then_notify(multi_settings):
    now = datetime(2026, 12, 9, 9, 0, tzinfo=KST)
    session = FakeSession(site_pages())
    scraper = Scraper(multi_settings, session=session, sleep=lambda _: None)

    # 1) 환경대학원만 보던 기존 state 에 새 사이트가 추가되는 상황
    multi_settings.boards = ("notice",)
    Bot(multi_settings, scraper=scraper, slack=FakeSlack(), clock=lambda: now).run()
    multi_settings.boards = ("notice", "gsai", "snuai", "snuai_contract")
    slack = FakeSlack()
    report = Bot(multi_settings, scraper=scraper, slack=slack, clock=lambda: now).run()
    assert report.exit_code == EXIT_OK
    assert report.baseline == {"gsai": 4, "snuai": 6, "snuai_contract": 2}
    assert not [m for m in slack.messages if "새 글" in m["text"]]
    data = json.loads(multi_settings.state_file.read_text(encoding="utf-8"))
    assert {"gsai-18656", "snuai-76", "snuai-74", "6303"} <= set(data["seen"])
    # 기준점 단계에서도 피드 본문으로 마감을 기록 (강의 평가 ~12/28)
    assert data["seen"]["gsai-18656"]["deadlines"]

    # 2) 새 글이 올라온 것처럼 되돌린 뒤 실행 → 사이트별 카드
    state = State.load(multi_settings.state_file)
    for key in ("gsai-18656", "snuai-76"):
        del state.seen[key]
    state.save(multi_settings.state_file, now)
    slack = FakeSlack()
    report = Bot(multi_settings, scraper=scraper, slack=slack, clock=lambda: now).run()
    assert report.exit_code == EXIT_OK
    assert {p.bbsidx for p in report.sent} == {"gsai-18656", "snuai-76"}
    texts = json.dumps(slack.messages, ensure_ascii=False)
    assert "🏫 서울대학교 협동과정 인공지능전공" in texts
    assert "🏫 서울대학교 AI대학원" in texts
    assert f"{GSAI}{GSAI_VIEW}18656" in texts
    assert f"{SNUAI}{SNUAI_NOTICE}?mod=document&uid=76" in texts


def gsai_bot(settings, session, now, slack=None):
    scraper = Scraper(settings, session=session, sleep=lambda _: None)
    return Bot(settings, scraper=scraper, slack=slack or FakeSlack(), clock=lambda: now)


def seen(settings, key):
    return json.loads(settings.state_file.read_text(encoding="utf-8"))["seen"][key]


def test_feed_board_deadlines_survive_later_runs(settings):
    """v3.0.0 회귀: 다음 실행이 피드 본문만 보고 기록된 마감을 지워 리마인더가 가지 않았습니다."""
    settings.boards = ("gsai",)
    session = FakeSession(site_pages())
    start = datetime(2026, 12, 9, 9, 0, tzinfo=KST)
    for hours in (0, 1, 2, 30):
        gsai_bot(settings, session, start + timedelta(hours=hours)).run()
        assert seen(settings, "gsai-18656")["deadlines"][0]["at"].startswith("2026-12-28")
    slack = FakeSlack()
    gsai_bot(settings, session, datetime(2026, 12, 27, 9, 0, tzinfo=KST), slack).run()
    assert [m for m in slack.messages if m["text"].startswith("⏰")]


def test_wiped_deadlines_are_restored_silently(settings):
    settings.boards = ("gsai",)
    session = FakeSession(site_pages())
    now = datetime(2026, 12, 9, 9, 0, tzinfo=KST)
    gsai_bot(settings, session, now).run()
    state = State.load(settings.state_file)
    for key in ("deadlines", "rules", "checked_at"):
        state.seen["gsai-18656"].pop(key)
    state.seen["gsai-18656"]["dates_lost"] = True  # 상세를 3번 못 읽어 지운 상태
    state.save(settings.state_file, now)
    slack = FakeSlack()
    gsai_bot(settings, session, now + timedelta(hours=1), slack).run()
    assert seen(settings, "gsai-18656")["deadlines"]
    assert slack.messages == []


def test_pending_post_is_sent_once_with_its_full_title(settings):
    settings.boards = ("gsai",)
    session = FakeSession(site_pages())
    now = datetime(2026, 12, 22, 12, 0, tzinfo=KST)
    gsai_bot(settings, session, now).run()
    pending = fixture("gsai_feed_pending.xml")
    session.pages[f"{GSAI}/feed/"] = pending
    slack = FakeSlack()
    report = gsai_bot(settings, session, now, slack).run()
    assert [p.bbsidx for p in report.sent] == ["gsai-18679"]
    assert "안내(~1/8까지 신청가능)" in json.dumps(slack.messages, ensure_ascii=False)
    assert seen(settings, "gsai-18679")["deadlines"][0]["at"].startswith("2027-01-08")

    # 고유 주소가 생기며 피드 제목도 온전해짐 → 새 글도 제목 변경도 아님
    session.pages[f"{GSAI}/feed/"] = pending.replace(
        "<title>2027학년도 1학기 창업학점제 신청 안</title>",
        "<title>2027학년도 1학기 창업학점제 신청 안내(~1/8까지 신청가능)</title>",
    ).replace(f"{GSAI}/?p=18679", f"{GSAI}/18679/")
    slack = FakeSlack()
    gsai_bot(settings, session, now + timedelta(hours=10), slack).run()
    assert slack.messages == []
    entry = seen(settings, "gsai-18679")
    assert entry["title"].endswith("신청가능)") and "full_title" not in entry


def test_before_after_table_keeps_only_the_new_schedule():
    """snuai-77: '최초 공고' 열의 옛 접수 마감(12.11)으로 리마인더가 나갔습니다."""
    html = """<div><table>
      <tr><td>구 분</td><td>최초 공고</td><td>변경 공고</td><td>비 고</td></tr>
      <tr><td>1. 입학지원서 접수</td><td>2026. 12. 7.(월) 10:00<br>~ 12. 11.(금) 17:00</td>
          <td>2026. 12. 11.(금) 10:00<br>~ 12. 15.(화) 17:00</td><td>인터넷 접수</td></tr>
    </table></div>"""
    text = html_to_text(make_soup(html))
    assert "12. 7." not in text and "구 분" in text
    found = extract_deadlines(text, date(2026, 12, 10), "모집안내 변경 공지")
    assert [f"{d.at:%m-%d %H:%M}" for d in found] == ["12-15 17:00"]
    # 전후 비교 표가 아니면 그대로
    plain = (
        "<table><tr><td>최초 공고</td><td>비고</td></tr><tr><td>12. 1.</td><td>x</td></tr></table>"
    )
    assert "12. 1." in html_to_text(make_soup(plain))


# ---------------------------------------------------------------------- 세미나 일정 목록 (gsai)
SEMINARS = f"{GSAI}/category/board-3-SM-C3hoa745-20210308115330/"


def test_parse_seminar_list():
    events = parse_seminar_list(fixture("gsai_seminars.html"), GSAI_BOARD)
    event = events["gsai-18669"]
    assert fmt_event_time(event) == "12.29 (화) 10:00~10:50"
    assert event.place == "303동 661-6호"
    assert fmt_event_time(events["gsai-18635"]) == "12.03 (목) 13:00~14:00"
    with pytest.raises(ParseError):
        parse_seminar_list("<html></html>", GSAI_BOARD)


def test_seminar_schedule_reaches_calendar_and_reminder(settings):
    settings.boards = ("gsai",)
    session = FakeSession(site_pages())
    gsai_bot(settings, session, datetime(2026, 12, 2, 7, 0, tzinfo=KST)).run()
    event = seen(settings, "gsai-18635")["events"][0]
    assert event["start"] == "2026-12-03T13:00+09:00" and event["place"] == "301동 106호"
    assert "301동 106호" in (settings.state_file.parent / "events.ics").read_text(encoding="utf-8")
    slack = FakeSlack()
    gsai_bot(settings, session, datetime(2026, 12, 2, 9, 0, tzinfo=KST), slack).run()
    assert [m["text"][:4] for m in slack.messages] == ["🕒 내일"]


def test_calendar_folds_the_same_notice_from_two_sites(settings):
    settings.boards = ("notice", "gsai")
    now = datetime(2026, 12, 14, 9, 0, tzinfo=KST)
    state = State(boards={"notice": {"initialized_at": "x"}, "gsai": {"initialized_at": "x"}})
    title, at = "2027학년도 1학기 대학원생 교내장학금 신청 안내", "2026-12-30T18:00+09:00"
    for key, board, label, first_seen in (
        ("gsai-18656", "gsai", "신청기간", "2026-12-11T09:00:00+09:00"),
        ("6303", "notice", "제출 기한", "2026-12-10T09:00:00+09:00"),
    ):
        state.seen[key] = {
            "board": board,
            "title": title,
            "first_seen": first_seen,
            "posted": first_seen[:10],
            "deadlines": [{"at": at, "label": label, "has_time": True}],
        }
    scraper = Scraper(settings, session=FakeSession(site_pages()), sleep=lambda _: None)
    Bot(settings, scraper=scraper, clock=lambda: now)._write_exports(state, RunReport())
    ics = (settings.state_file.parent / "deadlines.ics").read_text(encoding="utf-8")
    ics = ics.replace("\n ", "")
    assert ics.count("BEGIN:VEVENT") == 1
    assert "UID:gses-6303-" in ics and "신청기간" in ics
    assert "bid=18656" in ics and "bbsidx=6303" in ics


def test_cancelled_title_wins_even_without_the_seminar_list(settings):
    settings.boards = ("gsai",)
    session = FakeSession(site_pages())
    gsai_bot(settings, session, datetime(2026, 12, 1, 9, 0, tzinfo=KST)).run()
    session.fail.add(SEMINARS)
    feed = session.pages[f"{GSAI}/feed/"]
    session.pages[f"{GSAI}/feed/"] = feed.replace("<title>[IPAI", "<title>[취소] [IPAI")
    assert session.pages[f"{GSAI}/feed/"] != feed
    gsai_bot(settings, session, datetime(2026, 12, 1, 18, 0, tzinfo=KST)).run()
    assert seen(settings, "gsai-18635")["events"][0]["cancelled"] is True
    slack = FakeSlack()
    gsai_bot(settings, session, datetime(2026, 12, 2, 9, 0, tzinfo=KST), slack).run()
    assert not [m for m in slack.messages if m["text"].startswith("🕒 내일")]


VIEW_18635 = (
    '<div class="board_type_view"><div class="board_view_header">'
    '<em class="cate">세미나 게시판</em>'
    '<strong class="tit">[IPAI Seminar] Human-Centered Edge AI: From Robotics to AR Glasses</strong>'
    '<p class="info"><span class="date">2026-12-01</span></p></div>'
    '<div class="board_view_content"><p>김예린 박사님이 세미나를 진행합니다.</p></div></div>'
)


def test_unreadable_seminar_list_does_not_erase_a_recorded_seminar(settings):
    """보기 화면은 읽히는데 세미나 목록만 막힌 실행: 기록된 일시를 지우지 않고 리마인더도 보냅니다."""
    settings.boards = ("gsai",)
    session = FakeSession(site_pages())
    session.pages[f"{GSAI}{GSAI_VIEW}18635"] = VIEW_18635
    gsai_bot(settings, session, datetime(2026, 12, 1, 9, 0, tzinfo=KST)).run()
    session.fail.add(SEMINARS)
    session.calls.clear()
    slack = FakeSlack()
    report = gsai_bot(settings, session, datetime(2026, 12, 2, 10, 0, tzinfo=KST), slack).run()
    assert report.rechecked == 1 and SEMINARS in [url for url, _ in session.calls]
    assert seen(settings, "gsai-18635")["events"][0]["start"] == "2026-12-03T13:00+09:00"
    assert [m["text"][:4] for m in slack.messages] == ["🕒 내일"]


def test_old_seminar_post_keeps_its_far_ahead_event(settings):
    """60일 넘은 글은 목록을 찾지 않지만, 다시 읽어도 기록된 (아직 남은) 일정은 그대로입니다."""
    settings.boards = ("gsai",)
    session = FakeSession(site_pages())
    session.pages[f"{GSAI}{GSAI_VIEW}18635"] = VIEW_18635
    start = datetime(2026, 12, 1, 9, 0, tzinfo=KST)
    gsai_bot(settings, session, start).run()
    state = State.load(settings.state_file)
    entry = state.seen["gsai-18635"]
    entry["posted"] = "2026-09-01"
    entry["events"][0].update(start="2026-12-15T13:00+09:00", end="2026-12-15T14:00+09:00")
    state.save(settings.state_file, start)
    report = gsai_bot(settings, session, datetime(2026, 12, 3, 9, 0, tzinfo=KST)).run()
    assert report.rechecked == 1
    assert seen(settings, "gsai-18635")["events"][0]["start"] == "2026-12-15T13:00+09:00"


def test_cancelled_title_cancels_a_seminar_that_is_still_listed(settings):
    """제목에 [취소] 가 붙고 세미나 목록에는 일정이 그대로인 경우: 취소로 알리고 리마인더는 보내지 않음."""
    settings.boards = ("gsai",)
    session = FakeSession(site_pages())
    gsai_bot(settings, session, datetime(2026, 12, 1, 9, 0, tzinfo=KST)).run()
    feed = session.pages[f"{GSAI}/feed/"]
    session.pages[f"{GSAI}/feed/"] = feed.replace("<title>[IPAI", "<title>[취소] [IPAI")
    slack = FakeSlack()
    gsai_bot(settings, session, datetime(2026, 12, 1, 18, 0, tzinfo=KST), slack).run()
    assert seen(settings, "gsai-18635")["events"][0].get("cancelled") is True
    assert [m for m in slack.messages if m["text"].startswith("🕒 행사 일정 변경")]
    eve = FakeSlack()
    gsai_bot(settings, session, datetime(2026, 12, 2, 9, 0, tzinfo=KST), eve).run()
    assert not [m for m in eve.messages if m["text"].startswith("🕒 내일")]


def test_seminar_list_skips_rows_it_cannot_date():
    """날짜가 없거나 읽을 수 없는 행 하나 때문에 나머지 세미나 일정(과 실행 전체)을 잃지 않습니다."""
    html = fixture("gsai_seminars.html")
    undated = html.replace("<em>2026.12</em>", "", 1)  # 첫 행: 날짜 칸 없음
    undated = undated.replace("<em>2026.12</em>", "<em>미정</em>", 1)  # 둘째 행: 읽을 수 없는 날짜
    events = parse_seminar_list(undated, GSAI_BOARD)
    assert set(events) == {"gsai-18635", "gsai-18601", "gsai-18560"}  # 18669·18664 만 건너뜀
    untimed = html.replace('<span class="seminar_time">10:00 ~ 10:50</span>', "", 1)
    event = parse_seminar_list(untimed, GSAI_BOARD)["gsai-18669"]
    assert event.all_day and fmt_event_time(event) == "12.29 (화)"


# ---------------------------------------------------------------------- 첨부 내려받기
def test_attachment_download_targets(multi_settings):
    gsai = parse_detail(
        fixture("gsai_view.html"), Post("gsai", "gsai-18679", "x", "u"), multi_settings.base_url
    )
    html = fixture("gsai_view.html").replace(
        "<a href='#none'>", "<a href='#none' onclick=\"download_file('SINGLE', '18680');\">", 1
    )
    if gsai.attachments[0].download is None:  # 픽스처에 onclick 이 없으면 넣어서 확인
        html = re.sub(
            r"(board_view_attach.*?<a )",
            r"""\1onclick="download_file('SINGLE', '18680');" """,
            fixture("gsai_view.html"),
            count=1,
            flags=re.S,
        )
        gsai = parse_detail(html, Post("gsai", "gsai-18679", "x", "u"), multi_settings.base_url)
    first = gsai.attachments[0]
    assert first.download == f"{GSAI}/attach-download/"
    assert first.form == {"down_mode": "SINGLE", "this_blog_id": "89", "bid": "18680"}

    kboard = parse_detail(
        fixture("snuai_detail.html"), Post("snuai", "snuai-76", "x", "u"), multi_settings.base_url
    )
    assert "action=kboard_file_download" in (kboard.attachments[0].download or "")
    assert kboard.attachments[0].url == "u"  # 사람에게는 곧 만료되는 링크 대신 글 주소


def test_forms_and_archives_are_not_read():
    def item(name: str) -> Attachment:
        return Attachment(name, "u", download="https://x/f")

    names = [
        "(붙임2) 신청서 등 서식.hwp",
        "Eng Winter 2026 Session Payment.pdf",
        "매뉴얼.zip",
        "첨부.docx",
        "국문 동계 계절수업 수강료 납부 안내.pdf",
        "포스터.pdf",
    ]
    linked = Attachment("공지 포스터", "u", download="https://x/wp-content/p.pdf")
    assert rank_documents([linked]) == [linked]
    ranked = rank_documents([*map(item, names), Attachment("안내.hwp", "u")])
    assert [a.name for a in ranked] == [names[4], names[5], names[1]]


def test_downloads_stay_on_the_board_site(multi_settings, monkeypatch):
    session = FakeSession(site_pages())
    scraper = Scraper(multi_settings, session=session, sleep=lambda _: None)
    for url in ("https://evil.example/안내.pdf", "http://gses.snu.ac.kr/안내.pdf"):
        post = Post(
            "notice", "1", "x", "u", attachments=[Attachment("안내.pdf", url, download=url)]
        )
        assert list(scraper.documents(post)) == []
    assert session.calls == []

    monkeypatch.setattr("gses_bot.scraper.MAX_DOCUMENT_BYTES", 10)
    big = f"{BASE}/big.pdf"
    session.files[big] = b"%PDF" + b"0" * 100
    post = Post("notice", "1", "x", "u", attachments=[Attachment("안내.pdf", big, download=big)])
    assert list(scraper.documents(post)) == [] and not post.deadlines_unknown


def test_document_budget_leaves_the_rest_for_the_next_run(multi_settings, monkeypatch):
    monkeypatch.setattr("gses_bot.scraper.MAX_DOCUMENTS_PER_RUN", 1)
    session = FakeSession(site_pages())
    scraper = Scraper(multi_settings, session=session, sleep=lambda _: None)
    url = f"{BASE}/a.pdf"
    posts = [
        Post("notice", str(n), "x", "u", attachments=[Attachment("안내.pdf", url, download=url)])
        for n in range(2)
    ]
    for post in posts:
        list(scraper.documents(post))
    assert [post.deadlines_unknown for post in posts] == [False, True]


def test_error_page_or_foreign_redirect_is_not_a_document(multi_settings):
    session = FakeSession(site_pages())
    scraper = Scraper(multi_settings, session=session, sleep=lambda _: None)
    url = f"{BASE}/a.pdf"

    def read() -> Post:
        post = Post(
            "notice", "1", "x", "u", attachments=[Attachment("안내.pdf", url, download=url)]
        )
        assert list(scraper.documents(post)) == []
        return post

    session.files[url] = b"<!DOCTYPE html><script>alert('error')</script>"
    assert read().deadlines_unknown  # 200 으로 온 오류 화면 → 다음에 다시
    session.files[url] = pdf("Deadline: January 8, 2027")
    session.redirects[url] = "https://evil.example/a.pdf"
    assert not read().deadlines_unknown  # 다시 받아도 같으므로 재시도하지 않음


def test_slow_downloads_stop_before_the_job_limit(multi_settings, monkeypatch):
    clock = iter(range(0, 100_000, 100))
    monkeypatch.setattr("gses_bot.scraper.time.monotonic", lambda: next(clock))
    session = FakeSession(site_pages())
    scraper = Scraper(multi_settings, session=session, sleep=lambda _: None)
    url = f"{BASE}/a.pdf"
    session.files[url] = b"%PDF broken"
    for number in range(6):
        post = Post("notice", str(number), "x", "u")
        post.attachments = [Attachment("안내.pdf", url, download=url)]
        list(scraper.documents(post))
    assert post.deadlines_unknown and len(session.calls) < 6


FEED_ONLY = f"{GSAI}{GSAI_VIEW}18674"


def gsai_with_attachment(session) -> str:
    """18674 를 '본문에는 날짜가 없고 첨부에만 마감이 있는 글'로 바꿉니다."""
    file = f"{GSAI}/attach-download/#18675"
    session.files[file] = pdf("Application deadline: January 8, 2027 18:00")
    session.pages[FEED_ONLY] = (
        '<div class="board_type_view"><div class="board_view_header"><em class="cate">장학</em>'
        '<strong class="tit">글로벌 장학생 선발 안내</strong><span class="date">2026-12-19</span>'
        '</div><div class="board_view_content"><p>붙임과 같이 안내드립니다.</p></div>'
        "<div class='board_view_attach'><ul><li><a href='#none' "
        "onclick=\"download_file('SINGLE', '18675');\">선발 안내.pdf</a></li></ul></div></div>"
    )
    session.pages[f"{GSAI}/feed/"] = (
        '<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>'
        "<item><title>글로벌 장학생 선발 안내</title><link>https://gsai.snu.ac.kr/18674/</link>"
        "<pubDate>Sat, 19 Dec 2026 10:00:00 +0000</pubDate><category>장학</category>"
        "<content:encoded>&lt;p&gt;붙임과 같이 안내드립니다.&lt;/p&gt;</content:encoded></item>"
        "<item><title>기준이 되는 옛 글</title><link>https://gsai.snu.ac.kr/18000/</link>"
        "<pubDate>Tue, 01 Dec 2026 10:00:00 +0000</pubDate><category>장학</category>"
        "<content:encoded>&lt;p&gt;안내&lt;/p&gt;</content:encoded></item></channel></rss>"
    )
    return file


def test_view_page_failure_does_not_hide_the_attachment(settings):
    """보기 화면이 안 열려 피드 본문만 본 실행: 첨부를 못 봤으므로 다음 실행에서 조용히 읽습니다."""
    settings.boards = ("gsai",)
    session = FakeSession(site_pages())
    now = datetime(2026, 12, 21, 9, 0, tzinfo=KST)
    gsai_bot(settings, session, now).run()
    gsai_with_attachment(session)
    session.fail.add(FEED_ONLY)
    state = State.load(settings.state_file)
    state.seen.pop("gsai-18674", None)
    state.save(settings.state_file, now)
    gsai_bot(settings, session, now + timedelta(hours=1)).run()
    session.fail.clear()
    slack = FakeSlack()
    gsai_bot(settings, session, now + timedelta(hours=5), slack).run()
    entry = seen(settings, "gsai-18674")
    assert entry["deadlines"][0]["at"] == "2027-01-08T18:00+09:00"
    assert not [m for m in slack.messages if m["text"].startswith("📅")]

    # 기록된 뒤에는 보기 화면이 막힌 채 제목이 바뀌어도 마감을 지우지 않음
    session.fail.add(FEED_ONLY)
    session.pages[f"{GSAI}/feed/"] = session.pages[f"{GSAI}/feed/"].replace("선발", "추가 선발")
    gsai_bot(settings, session, now + timedelta(hours=9)).run()
    assert seen(settings, "gsai-18674")["deadlines"]


def test_dateless_feed_posts_do_not_download_every_run(settings):
    settings.boards = ("gsai",)
    session = FakeSession(site_pages())
    now = datetime(2026, 12, 21, 9, 0, tzinfo=KST)
    file = gsai_with_attachment(session)
    session.files[file] = pdf("Poster")
    link = '&lt;a href="https://gsai.snu.ac.kr/p.pdf"&gt;포스터&lt;/a&gt;'
    feed = f"{GSAI}/feed/"
    session.pages[feed] = session.pages[feed].replace("붙임과 같이 안내드립니다.", link)
    session.files[f"{GSAI}/p.pdf"] = pdf("Poster")
    gsai_bot(settings, session, now).run()
    session.calls.clear()
    for hours in (2, 5, 8):
        gsai_bot(settings, session, now + timedelta(hours=hours)).run()
    assert not [url for url, _ in session.calls if "p.pdf" in url or "attach-download" in url]
