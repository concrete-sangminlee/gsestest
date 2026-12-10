"""여러 사이트 지원: 협동과정 인공지능전공(gsai, WordPress 피드) · AI대학원(snuai, KBoard)."""

from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from gses_bot.boards import BOARDS, DEFAULT_BOARDS, brand, key_number, key_order, key_site
from gses_bot.bot import EXIT_OK, Bot
from gses_bot.config import Settings
from gses_bot.events import is_event_post
from gses_bot.exports import CALENDAR_TITLE, export_titles
from gses_bot.models import Post
from gses_bot.scraper import ParseError, Scraper, parse_detail, parse_list
from gses_bot.state import State
from gses_bot.utils import KST

from conftest import (
    BASE,
    GSAI,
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
        assert GSAI_BOARD.home_url(BASE) == f"{GSAI}/"
        assert GSAI_BOARD.view_url(BASE, "gsai-18656") == f"{GSAI}/18656/"
        assert GSAI_BOARD.detail_url(BASE, "gsai-18656") == (
            f"{GSAI}/18656/feed/?withoutcomments=1"
        )
        assert SNUAI_BOARD.list_url(BASE, 3) == f"{SNUAI}{SNUAI_NOTICE}?pageid=3"
        assert SNUAI_BOARD.view_url(BASE, "snuai-76") == (
            f"{SNUAI}{SNUAI_NOTICE}?mod=document&uid=76"
        )
        assert SNUAI_BOARD.detail_url(BASE, "snuai-76") == SNUAI_BOARD.view_url(BASE, "snuai-76")
        # GSES_BASE_URL 은 환경대학원에만 적용됩니다.
        assert BOARDS["notice"].view_url("http://mirror", "1") == (
            "http://mirror/news/notice/notice?md=v&bbsidx=1"
        )
        assert GSAI_BOARD.view_url("http://mirror", "gsai-1") == f"{GSAI}/1/"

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
        assert first.url == f"{GSAI}/18656/"
        assert first.title == first.full_title == "2026학년도 2학기 강의 평가 실시 안내(~12/28)"
        assert first.category == "수학/성적"  # '분류되지 않음' 은 건너뜀
        assert first.posted == date(2026, 12, 8)
        assert first.detail_loaded and first.body_text
        assert "강의평가" in (first.preview or "")
        assert not first.pinned

    def test_pubdate_is_converted_to_kst(self):
        posts = {p.bbsidx: p for p in parse_list(fixture("gsai_feed.xml"), GSAI_BOARD, BASE)}
        # Tue, 24 Nov 2026 15:09:21 +0000 → 11.25 00:09 KST
        assert posts["gsai-18625"].posted == date(2026, 11, 25)

    def test_wordpress_footer_is_removed(self):
        for post in parse_list(fixture("gsai_feed.xml"), GSAI_BOARD, BASE):
            assert "appeared first on" not in (post.body_text or "")

    def test_image_only_post_has_image_but_no_preview(self):
        post = parse_list(fixture("gsai_feed.xml"), GSAI_BOARD, BASE)[-1]
        assert post.image_url and post.image_url.startswith(f"{GSAI}/")
        assert not post.preview

    def test_detail_from_single_post_feed(self):
        post = Post("gsai", "gsai-18635", "옛 제목", f"{GSAI}/18635/")
        parse_detail(fixture("gsai_single.xml"), post, BASE)
        assert post.full_title.startswith("[IPAI Seminar]")
        assert post.category == "세미나 게시판"
        assert post.posted == date(2026, 12, 1)
        assert post.detail_loaded and "Edge AI" in (post.body_text or "")

    def test_detail_for_other_post_is_an_error(self):
        post = Post("gsai", "gsai-1", "t", f"{GSAI}/1/")
        with pytest.raises(ParseError, match="찾지 못했습니다"):
            parse_detail(fixture("gsai_single.xml"), post, BASE)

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
        # 피드에 본문이 있어 상세 요청을 하지 않습니다.
        scraper.enrich(posts[0])
        assert len(session.calls) == 1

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
        for raw in ("18635", "gsai-18635"):
            post = scraper.fetch_post("gsai", raw)
            assert post.bbsidx == "gsai-18635"
            assert post.url == f"{GSAI}/18635/"
            assert post.title.startswith("[IPAI Seminar]")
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
    assert f"{GSAI}/18656/" in texts
    assert f"{SNUAI}{SNUAI_NOTICE}?mod=document&uid=76" in texts
