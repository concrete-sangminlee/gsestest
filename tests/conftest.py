from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from gses_bot.config import Settings
from gses_bot.scraper import Scraper
from gses_bot.slack import SlackError
from gses_bot.utils import KST

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "https://gses.snu.ac.kr"
GSAI = "https://gsai.snu.ac.kr"
GSAI_VIEW = "/category/board-89-GN-XLpzHDEo-20220216190236/?board_mode=VIEW&bid="
SNUAI = "https://snuai.snu.ac.kr"
SNUAI_NOTICE = "/%ea%b3%b5%ec%a7%80%ec%82%ac%ed%95%ad/"
SNUAI_CONTRACT = (
    "/%ec%88%98%eb%a6%ac%ec%a0%95%eb%b3%b4%ea%b3%bc%ed%95%99%ea%b3%bc"
    "%ea%b3%84%ec%95%bd%ed%95%99%ea%b3%bc/"
)
NOW = datetime(2026, 11, 4, 13, 30, tzinfo=KST)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@dataclass
class FakeResponse:
    status_code: int = 200
    text: str = ""
    encoding: str | None = "utf-8"
    headers: dict[str, str] = field(default_factory=dict)
    payload: Any = None
    content: bytes = b""
    url: str = ""

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def iter_content(self, size: int):
        yield from (self.content[i : i + size] for i in range(0, len(self.content), size))

    def json(self) -> Any:
        if self.payload is None:
            raise ValueError("no json")
        return self.payload


class FakeSession:
    """URL → HTML 매핑으로 동작하는 requests.Session 대역."""

    def __init__(self, pages: dict[str, str] | None = None, fail: set[str] | None = None) -> None:
        self.pages = dict(pages or {})
        self.fail = set(fail or ())
        self.files: dict[str, bytes] = {}  # 첨부 (POST 는 'URL#bid')
        self.redirects: dict[str, str] = {}  # 첨부 주소 → 넘겨진 주소
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def request(self, method: str, url: str, data: dict | None = None, **kwargs: Any):
        key = f"{url}#{data['bid']}" if data else url
        self.calls.append((key, {"method": method}))
        if key in self.fail:
            return FakeResponse(status_code=503)
        if key in self.files:
            return FakeResponse(content=self.files[key], url=self.redirects.get(url, url))
        return FakeResponse(status_code=404)

    def get(self, url: str, timeout: float | None = None, headers: dict | None = None):
        self.calls.append((url, {"headers": headers}))
        if url in self.fail:
            return FakeResponse(status_code=503, text="down")
        if url in self.pages:
            return FakeResponse(text=self.pages[url])
        return FakeResponse(status_code=404, text="not found")


def site_pages() -> dict[str, str]:
    """실제 사이트에서 떠온 픽스처로 구성한 가짜 사이트."""
    empty = fixture("empty_page.html")
    return {
        f"{BASE}/news/notice/notice": fixture("notice_p1.html"),
        f"{BASE}/news/notice/notice?page=2": fixture("notice_p2.html"),
        f"{BASE}/news/notice/notice?page=3": empty,
        f"{BASE}/news/notice/seminars": fixture("seminars_p1.html"),
        f"{BASE}/news/notice/seminars?page=2": empty,
        f"{BASE}/news/notice/admissions": empty,
        f"{BASE}/news/notice/news": empty,
        f"{BASE}/news/notice/notice?md=v&bbsidx=6298": fixture("detail_attachments.html"),
        f"{BASE}/news/notice/notice?md=v&bbsidx=6301": fixture("detail_image.html"),
        f"{BASE}/news/notice/seminars?md=v&bbsidx=6290": fixture("detail_seminar.html"),
        # 협동과정 인공지능전공 (WordPress 피드)
        f"{GSAI}/feed/": fixture("gsai_feed.xml"),
        f"{GSAI}/category/board-3-SM-C3hoa745-20210308115330/": fixture("gsai_seminars.html"),
        f"{GSAI}{GSAI_VIEW}18679": fixture("gsai_view.html"),
        f"{GSAI}{GSAI_VIEW}18674": fixture("gsai_view_pdf.html"),
        # AI대학원 (KBoard)
        f"{SNUAI}{SNUAI_NOTICE}": fixture("snuai_list.html"),
        f"{SNUAI}{SNUAI_NOTICE}?pageid=2": fixture("snuai_list_p2.html"),  # 상단 고정글만
        f"{SNUAI}{SNUAI_NOTICE}?mod=document&uid=76": fixture("snuai_detail.html"),
        f"{SNUAI}{SNUAI_CONTRACT}": fixture("snuai_contract_list.html"),
        f"{SNUAI}{SNUAI_CONTRACT}?pageid=2": '<div><ul class="board_body"></ul></div>',  # 빈 쪽
    }


class FakeSlack:
    def __init__(self, fail_on: int | None = None, error: SlackError | None = None) -> None:
        self.messages: list[dict[str, Any]] = []
        self.fail_on = fail_on  # 몇 번째 전송(1부터)에서 실패할지
        self.error = error or SlackError("boom", code="channel_not_found", status=404)
        self.attempts = 0
        self.mode = "webhook"

    def post(self, payload: dict[str, Any]) -> None:
        self.attempts += 1
        if self.fail_on is not None and self.attempts >= self.fail_on:
            raise self.error
        self.messages.append(payload)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        slack_webhook_url="https://hooks.slack.test/T/B/X",
        state_file=tmp_path / "state.json",
        request_delay=0,
        boards=("notice", "seminars"),
    )


@pytest.fixture
def session() -> FakeSession:
    return FakeSession(site_pages())


@pytest.fixture
def scraper(settings: Settings, session: FakeSession) -> Scraper:
    return Scraper(settings, session=session, sleep=lambda _: None)
