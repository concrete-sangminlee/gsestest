"""모니터링 대상 사이트·게시판 정의.

세 사이트를 지원합니다.

* ``gses``  — 서울대학교 환경대학원 (gses.snu.ac.kr). 자체 CMS, '뉴스 > 공지' 하위 게시판들이
  같은 템플릿을 쓰며 게시글 ID(bbsidx)는 게시판 전체에서 공유되는 전역 번호입니다.
* ``gsai``  — 협동과정 인공지능 전공 (gsai.snu.ac.kr). WordPress. 목록은 전체 RSS 피드
  (``/feed/``, 본문 포함)로 받고, 상세는 게시판 보기 화면(``?board_mode=VIEW&bid=<id>``)에서
  읽습니다. 고유 주소(``/<id>/``)는 본문이 비어 있고, 등록 후 하루쯤 404 이기도 해서 쓰지 않습니다.
* ``snuai`` — AI대학원 (snuai.snu.ac.kr). WordPress + KBoard. 게시판 목록 HTML 을 읽습니다.
  KBoard 의 uid 는 사이트 안의 모든 게시판이 공유하는 전역 번호입니다.

사이트마다 번호 체계가 따로라 state 키가 겹치지 않도록, gses 외 사이트의 글 키에는
``"<site>-"`` 접두어를 붙입니다 (예: ``gsai-18656``). gses 키는 기존과 같은 숫자 그대로입니다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Site:
    key: str
    name: str  # 정식 이름 (카드 꼬리말 등)
    short: str  # 여러 사이트를 함께 표시할 때 쓰는 짧은 이름
    base_url: str | None  # None 이면 설정의 GSES_BASE_URL 을 씁니다 (gses 전용)

    @property
    def id_prefix(self) -> str:
        return "" if self.key == "gses" else f"{self.key}-"


SITES: dict[str, Site] = {
    site.key: site
    for site in (
        Site("gses", "서울대학교 환경대학원", "환경대학원", None),
        Site("gsai", "서울대학교 협동과정 인공지능전공", "AI협동과정", "https://gsai.snu.ac.kr"),
        Site("snuai", "서울대학교 AI대학원", "AI대학원", "https://snuai.snu.ac.kr"),
    )
}


@dataclass(frozen=True)
class Board:
    key: str
    name: str
    path: str
    emoji: str
    color: str
    site: str = "gses"
    kind: str = "gses"  # gses | wp_feed | kboard
    page: str | None = None  # 사람이 보는 목록 페이지 경로 (기본: path)
    seminar: bool = False  # 글 전체가 세미나·행사 글인 게시판
    seminar_list: str | None = None  # 세미나 일시·장소가 목록에만 있는 게시판의 목록 경로

    @property
    def site_info(self) -> Site:
        return SITES[self.site]

    def root(self, base_url: str) -> str:
        """이 게시판 사이트의 루트 URL. gses 만 설정값(base_url)을 따릅니다."""
        return self.site_info.base_url or base_url

    # ---------------------------------------------------------------- 글 키 ↔ 번호
    def post_key(self, raw_id: str) -> str:
        return f"{self.site_info.id_prefix}{raw_id}"

    def raw_id(self, key: str) -> str:
        prefix = self.site_info.id_prefix
        return key[len(prefix) :] if prefix and key.startswith(prefix) else key

    # ---------------------------------------------------------------- URL
    def list_url(self, base_url: str, page: int = 1) -> str:
        """수집용 목록 URL (gsai 는 RSS 피드)."""
        url = f"{self.root(base_url)}{self.path}"
        if page <= 1:
            return url
        param = {"wp_feed": "paged", "kboard": "pageid"}.get(self.kind, "page")
        return f"{url}?{param}={page}"

    def home_url(self, base_url: str) -> str:
        """사람이 여는 게시판 목록 URL (Slack 버튼·피드 링크)."""
        return f"{self.root(base_url)}{self.page or self.path}"

    def view_url(self, base_url: str, key: str) -> str:
        raw = self.raw_id(key)
        root = self.root(base_url)
        if self.kind == "wp_feed":
            return f"{root}{self.page or self.path}?board_mode=VIEW&bid={raw}"
        if self.kind == "kboard":
            return f"{root}{self.path}?mod=document&uid={raw}"
        return f"{root}{self.path}?md=v&bbsidx={raw}"


BOARDS: dict[str, Board] = {
    board.key: board
    for board in (
        Board("notice", "공지사항", "/news/notice/notice", "📢", "#0f3d8a"),
        Board("seminars", "세미나 및 강연", "/news/notice/seminars", "🎤", "#7c3aed", seminar=True),
        Board("admissions", "입학안내", "/news/notice/admissions", "🎓", "#d97706"),
        Board("news", "새소식", "/news/notice/news", "📰", "#0f766e"),
        Board(
            "gsai",
            "AI협동과정 공지",
            "/feed/",
            "🤖",
            "#2563eb",
            site="gsai",
            kind="wp_feed",
            # 보기 화면은 어느 게시판 주소로 열어도 같은 글이 나옵니다 (여기서는 '전공소식').
            page="/category/board-89-GN-XLpzHDEo-20220216190236/",
            seminar_list="/category/board-3-SM-C3hoa745-20210308115330/",
        ),
        Board(
            "snuai",
            "AI대학원 공지사항",
            "/%ea%b3%b5%ec%a7%80%ec%82%ac%ed%95%ad/",
            "🧠",
            "#db2777",
            site="snuai",
            kind="kboard",
        ),
        Board(
            "snuai_contract",
            "AI대학원 계약학과",
            "/%ec%88%98%eb%a6%ac%ec%a0%95%eb%b3%b4%ea%b3%bc%ed%95%99%ea%b3%bc%ea%b3%84%ec%95%bd%ed%95%99%ea%b3%bc/",
            "📐",
            "#9333ea",
            site="snuai",
            kind="kboard",
        ),
    )
}

DEFAULT_BOARDS: tuple[str, ...] = tuple(BOARDS)

_KEY = re.compile(r"^(?:([a-z]+)-)?(\d+)$")


def key_number(key: str) -> int:
    """글 키의 숫자 부분 (정렬용). 형식이 이상하면 0."""
    match = _KEY.match(key)
    return int(match.group(2)) if match else 0


def key_site(key: str) -> str:
    match = _KEY.match(key)
    return (match.group(1) or "gses") if match else ""


def key_order(key: str) -> tuple[str, int]:
    """사이트별 번호 순 정렬 키."""
    return (key_site(key), key_number(key))


def brand(board_keys: Iterable[str]) -> str:
    """게시판들이 속한 사이트 이름. 한 사이트면 정식 이름, 여러 사이트면 짧은 이름을 잇습니다."""
    sites: list[str] = []
    for key in board_keys:
        board = BOARDS.get(key)
        if board is not None and board.site not in sites:
            sites.append(board.site)
    if not sites:
        return SITES["gses"].name
    if len(sites) == 1:
        return SITES[sites[0]].name
    return "서울대학교 " + "·".join(SITES[site].short for site in sites)
