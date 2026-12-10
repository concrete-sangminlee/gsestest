"""게시판 스크래퍼 (gses 자체 CMS · gsai WordPress 피드 · snuai KBoard).

사이트별 구조는 boards.py 의 설명을 보세요. 아래는 gses.snu.ac.kr 구조입니다.

목록 페이지 구조 (2026-11 기준):

    div.boardlist > ... > ul.tbl_tbody > li
        div.label-text > span.badge "공지"   ← 상단 고정글 (일반 글은 번호 텍스트)
        div.td_left > a[href*=bbsidx]
            span.bbs_category "[학사 논문]"
            제목 텍스트 (길면 '...' 로 잘림)
            i.bi-paperclip (첨부 있음) / i.bi-brightness-high (새 글)
        div "2026.11.02."

상세 페이지: div.boardview > h2.bbs-title, ul.bbs-info, div.bbs-cont, div.bbs-file

gsai (WordPress RSS 2.0): channel > item > title, link(/<id>/), pubDate(GMT), category*,
    content:encoded(본문 HTML). 피드 하나에 본문까지 있어 목록 단계에서 상세가 채워집니다.
snuai (KBoard): ul.board_body > li(.kboard-list-notice = 상단 고정)
    span.uid / div.subject > a[href*=uid=] > .cut-strings / span.attach / span.date
    상세: div.kboard-document-wrap > .detail-attr .detail-name(분류), h1.tit,
    .kboard-info(.date/.view .value), .kboard-content .content-view, .kboard-attach a
"""

from __future__ import annotations

import html as html_lib
import logging
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import date
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, FeatureNotFound, NavigableString, Tag
from bs4.element import Comment

from gses_bot.boards import BOARDS, Board
from gses_bot.config import Settings
from gses_bot.http import build_session
from gses_bot.models import Attachment, Post
from gses_bot.utils import KST, normalize_ws, truncate

log = logging.getLogger(__name__)

_BBSIDX = re.compile(r"bbsidx=(\d+)")
_DATE = re.compile(r"(\d{4})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})")
_CATEGORY_PREFIX = re.compile(r"^\[([^\]]{1,30})\]\s*")
_BLOCK_TAGS = ("p", "div", "li", "tr", "table", "ul", "ol", "blockquote", "h1", "h2", "h3", "h4")
_DECORATION_LINE = re.compile(r"^[\W_]{1,}$")

PREVIEW_CHARS = 280
PREVIEW_LINES = 4


class ScrapeError(RuntimeError):
    """게시판을 가져오거나 해석하지 못함."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ParseError(ScrapeError):
    """페이지 구조가 예상과 다름 (사이트 개편 가능성)."""


def make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except FeatureNotFound:  # pragma: no cover - lxml 미설치 환경
        return BeautifulSoup(html, "html.parser")


def parse_date(text: str | None) -> date | None:
    if not text:
        return None
    match = _DATE.search(text)
    if not match:
        return None
    try:
        return date(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def _text_without(anchor: Tag, skip: Tag | None) -> str:
    parts: list[str] = []
    for node in anchor.descendants:
        if not isinstance(node, NavigableString) or isinstance(node, Comment):
            continue
        if skip is not None and any(parent is skip for parent in node.parents):
            continue
        parts.append(str(node))
    return normalize_ws("".join(parts))


def parse_list(html: str, board: Board, base_url: str) -> list[Post]:
    """목록 페이지 → Post 리스트 (페이지에 나온 순서 그대로). 게시판 종류별로 나눠 해석합니다."""
    if board.kind == "wp_feed":
        return parse_wp_feed(html, board, base_url)
    if board.kind == "kboard":
        return parse_kboard_list(html, board, base_url)
    return _parse_gses_list(html, board, base_url)


def _parse_gses_list(html: str, board: Board, base_url: str) -> list[Post]:
    soup = make_soup(html)
    body = soup.select_one("div.boardlist ul.tbl_tbody")
    if body is None:
        raise ParseError(
            f"[{board.key}] 게시판 목록(div.boardlist ul.tbl_tbody)을 찾을 수 없습니다"
        )

    posts: list[Post] = []
    unparsed_rows = 0
    for row in body.find_all("li", recursive=False):
        if row.select_one(".no-data"):
            continue
        anchor = row.select_one("a[href*='bbsidx=']")
        match = _BBSIDX.search(anchor.get("href", "")) if anchor else None
        if anchor is None or match is None:
            unparsed_rows += 1
            continue

        cells = row.find_all("div", recursive=False)
        first_cell = cells[0] if cells else None
        pinned = bool(
            first_cell is not None
            and (first_cell.select_one(".badge") or "label-text" in (first_cell.get("class") or []))
        )
        number = None
        if first_cell is not None and not pinned:
            number = first_cell.get_text(strip=True) or None

        category_el = anchor.select_one(".bbs_category")
        category = None
        if category_el is not None:
            category = normalize_ws(category_el.get_text()).strip("[] ") or None

        title = _text_without(anchor, category_el)
        if not title:
            unparsed_rows += 1
            continue

        posted = parse_date(cells[-1].get_text(" ", strip=True)) if len(cells) >= 2 else None
        posts.append(
            Post(
                board=board.key,
                bbsidx=match.group(1),
                title=title,
                url=urljoin(base_url + "/", anchor["href"]),
                category=category,
                posted=posted,
                pinned=pinned,
                number=number,
                has_attachment=anchor.select_one("i.bi-paperclip") is not None,
            )
        )

    if unparsed_rows and not posts:
        raise ParseError(f"[{board.key}] 목록 행 {unparsed_rows}개를 해석하지 못했습니다")
    if unparsed_rows:
        log.warning("[%s] 해석하지 못한 목록 행 %d개를 건너뜁니다", board.key, unparsed_rows)
    return posts


def html_to_text(element: Tag) -> str:
    """본문 HTML → 줄 단위 평문 (장식용 구분선 제거)."""
    for br in element.find_all("br"):
        br.replace_with("\n")
    for block in element.find_all(_BLOCK_TAGS):
        block.append("\n")
    for cell in element.find_all(["td", "th"]):
        cell.append(" ")
    lines = (normalize_ws(line) for line in element.get_text().splitlines())
    return "\n".join(line for line in lines if line and not _DECORATION_LINE.match(line))


def _same_text(line: str, title: str) -> bool:
    """본문 첫 줄이 제목을 되풀이하는지 (기호·공백 무시, 한쪽이 다른 쪽을 포함)."""
    a, b = (re.sub(r"[\W_]+", "", value).lower() for value in (line, title))
    if len(a) < 8 or len(b) < 8:
        return False
    # 줄이 제목의 일부이거나, 제목을 담되 거의 같은 길이일 때만 (제목을 품은 긴 문장은 유지)
    return a in b or (b in a and len(a) <= len(b) * 1.3 + 5)


def make_preview(text: str, title: str = "") -> str | None:
    if not text:
        return None
    all_lines = text.splitlines()
    # 세미나 글은 본문 첫 줄이 제목과 같은 경우가 많습니다 (실측 60건 중 31건) → 건너뜀.
    while title and len(all_lines) > 1 and _same_text(all_lines[0], title):
        all_lines = all_lines[1:]
    lines = all_lines[:PREVIEW_LINES]
    preview = "\n".join(lines)
    clipped = len(lines) < len(all_lines)
    if len(preview) > PREVIEW_CHARS:
        return truncate(preview, PREVIEW_CHARS)
    return preview + ("…" if clipped else "")


def parse_detail(html: str, post: Post, base_url: str) -> Post:
    """상세 페이지 정보를 post 에 채워 넣고 반환합니다 (게시판 종류별)."""
    board = BOARDS.get(post.board)
    if board is not None and board.kind == "wp_feed":
        return _parse_wp_detail(html, post, board, base_url)
    if board is not None and board.kind == "kboard":
        return _parse_kboard_detail(html, post, board, base_url)
    return _parse_gses_detail(html, post, base_url)


def _parse_gses_detail(html: str, post: Post, base_url: str) -> Post:
    soup = make_soup(html)
    view = soup.select_one("div.boardview")
    if view is None:
        raise ParseError(
            f"[{post.board}#{post.bbsidx}] 상세 페이지(div.boardview)를 찾을 수 없습니다"
        )

    title_el = view.select_one(".bbs-title")
    if title_el is not None:
        full_title = normalize_ws(title_el.get_text())
        prefix = _CATEGORY_PREFIX.match(full_title)
        if prefix and (post.category is None or prefix.group(1).strip() == post.category):
            post.category = post.category or prefix.group(1).strip()
            full_title = full_title[prefix.end() :]
        post.full_title = full_title or None

    for item in view.select(".bbs-info li"):
        label_el = item.select_one(".bbs-info-tit")
        value_el = item.select_one(".bbs-info-txt")
        label = normalize_ws(label_el.get_text()) if label_el else ""
        value = normalize_ws(value_el.get_text()) if value_el else ""
        if "조회" in label:
            digits = re.sub(r"\D", "", value)
            post.views = int(digits) if digits else None
        elif "등록" in label and post.posted is None:
            post.posted = parse_date(value)

    attachments: list[Attachment] = []
    for link in view.select(".bbs-file a[href]"):
        size_el = link.select_one(".filesize")
        size = normalize_ws(size_el.get_text()).strip("()") if size_el else None
        if size_el is not None:
            size_el.extract()
        name = normalize_ws(link.get_text())
        if name:
            attachments.append(
                Attachment(name=name, url=urljoin(base_url + "/", link["href"]), size=size)
            )
    post.attachments = attachments
    if attachments:
        post.has_attachment = True

    content = view.select_one(".bbs-cont")
    if content is not None:
        image = content.select_one("img[src]")
        if image is not None:
            src = image["src"].strip()
            if src and not src.startswith("data:"):
                post.image_url = urljoin(base_url + "/", src)
        post.body_text = html_to_text(content)
        post.preview = make_preview(post.body_text, post.full_title or post.title)

    post.detail_loaded = True
    return post


# ---------------------------------------------------------------------- 공통 (본문 HTML)
_FILE_EXT = re.compile(r"\.(?:pdf|hwpx?|docx?|xlsx?|pptx?|zip|txt|csv)(?:$|\?)", re.I)
_UNCATEGORIZED = {"분류되지 않음", "미분류", "uncategorized"}


def _fill_body(post: Post, content: Tag, root: str) -> None:
    """본문 요소 → 대표 이미지·본문·미리보기."""
    image = content.select_one("img[src]")
    if image is not None:
        src = image["src"].strip()
        if src and not src.startswith("data:"):
            post.image_url = urljoin(root + "/", src)
    post.body_text = html_to_text(content)
    post.preview = make_preview(post.body_text, post.full_title or post.title)


# ---------------------------------------------------------------------- gsai (WordPress RSS)
_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"


def _feed_items(xml: str, board: Board) -> list[ET.Element]:
    try:
        root = ET.fromstring(xml.lstrip("\ufeff \r\n\t").encode("utf-8"))
    except ET.ParseError as exc:
        raise ParseError(f"[{board.key}] RSS 피드를 해석하지 못했습니다 ({exc})") from exc
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ParseError(f"[{board.key}] RSS 피드 형식(rss > channel)이 아닙니다")
    return channel.findall("item")


def _wp_post_id(item: ET.Element) -> str | None:
    """글 ID: guid(?p=123) 우선, 없으면 퍼머링크 /123/."""
    guid = item.findtext("guid") or ""
    ids = parse_qs(urlparse(guid).query).get("p")
    if ids and ids[0].isdigit():
        return ids[0]
    match = re.search(r"/(\d+)/?$", urlparse(item.findtext("link") or "").path)
    return match.group(1) if match else None


def _feed_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        moment = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        return moment.date()
    return moment.astimezone(KST).date()


def _fill_wp_item(post: Post, item: ET.Element, root: str) -> None:
    """피드 item 의 본문 HTML → 상세 정보."""
    content_html = item.findtext(_CONTENT) or item.findtext("description") or ""
    soup = make_soup(f"<div id='wp-body'>{content_html}</div>")
    content = soup.select_one("#wp-body")
    if content is None:  # pragma: no cover - make_soup 가 항상 감싸 줍니다
        return
    # WordPress 가 피드 끝에 붙이는 "The post … appeared first on …" 문단은 본문이 아닙니다.
    for para in content.find_all("p"):
        if normalize_ws(para.get_text()).startswith("The post ") and "appeared first on" in (
            para.get_text()
        ):
            para.decompose()
    attachments: list[Attachment] = []
    seen_urls: set[str] = set()
    for link in content.select("a[href]"):
        href = urljoin(root + "/", link["href"].strip())
        if not _FILE_EXT.search(urlparse(href).path) or href in seen_urls:
            continue
        seen_urls.add(href)
        name = normalize_ws(link.get_text()) or urlparse(href).path.rsplit("/", 1)[-1]
        attachments.append(Attachment(name=name, url=href))
    post.attachments = attachments
    if attachments:
        post.has_attachment = True
    _fill_body(post, content, root)
    post.detail_loaded = True


def _wp_category(item: ET.Element) -> str | None:
    for element in item.findall("category"):
        name = normalize_ws(html_lib.unescape(element.text or ""))
        if name and name.lower() not in _UNCATEGORIZED:
            return name
    return None


def parse_wp_feed(xml: str, board: Board, base_url: str) -> list[Post]:
    """WordPress RSS → Post 리스트. 피드에 본문이 있어 상세 정보까지 채웁니다."""
    root = board.root(base_url)
    posts: list[Post] = []
    skipped = 0
    items = _feed_items(xml, board)
    for item in items:
        raw_id = _wp_post_id(item)
        title = normalize_ws(html_lib.unescape(item.findtext("title") or ""))
        if raw_id is None or not title:
            skipped += 1
            continue
        key = board.post_key(raw_id)
        post = Post(
            board=board.key,
            bbsidx=key,
            title=title,
            url=board.view_url(base_url, key),
            category=_wp_category(item),
            posted=_feed_date(item.findtext("pubDate")),
        )
        post.full_title = title
        _fill_wp_item(post, item, root)
        posts.append(post)
    if skipped and not posts:
        raise ParseError(f"[{board.key}] 피드 항목 {skipped}개를 해석하지 못했습니다")
    if skipped:
        log.warning("[%s] 해석하지 못한 피드 항목 %d개를 건너뜁니다", board.key, skipped)
    return posts


def _parse_wp_detail(xml: str, post: Post, board: Board, base_url: str) -> Post:
    """글 1건짜리 피드(/<id>/feed/?withoutcomments=1) → 상세 정보."""
    want = board.raw_id(post.bbsidx)
    items = _feed_items(xml, board)
    item = next((it for it in items if _wp_post_id(it) == want), None)
    if item is None:
        raise ParseError(f"[{post.board}#{post.bbsidx}] 피드에서 글을 찾지 못했습니다")
    title = normalize_ws(html_lib.unescape(item.findtext("title") or ""))
    post.full_title = title or None
    post.category = _wp_category(item) or post.category
    post.posted = post.posted or _feed_date(item.findtext("pubDate"))
    _fill_wp_item(post, item, board.root(base_url))
    return post


# ---------------------------------------------------------------------- snuai (KBoard)
def parse_kboard_list(html: str, board: Board, base_url: str) -> list[Post]:
    soup = make_soup(html)
    body = soup.select_one("ul.board_body")
    if body is None:
        raise ParseError(f"[{board.key}] 게시판 목록(ul.board_body)을 찾을 수 없습니다")
    posts: list[Post] = []
    unparsed = 0
    for row in body.find_all("li", recursive=False):
        anchor = row.select_one(".subject a[href*='uid=']") or row.select_one("a[href*='uid=']")
        uid = None
        if anchor is not None:
            uid = (parse_qs(urlparse(anchor.get("href", "")).query).get("uid") or [None])[0]
        title_el = anchor.select_one(".cut-strings") if anchor is not None else None
        title = normalize_ws((title_el or anchor).get_text()) if anchor is not None else ""
        if not uid or not uid.isdigit() or not title:
            if row.get_text(strip=True):
                unparsed += 1
            continue
        classes = row.get("class") or []
        pinned = "kboard-list-notice" in classes or "notice" in classes
        number_el = row.select_one(".uid")
        number = None
        if number_el is not None and not pinned:
            number = number_el.get_text(strip=True) or None
        date_el = row.select_one(".date")
        key = board.post_key(uid)
        posts.append(
            Post(
                board=board.key,
                bbsidx=key,
                title=title,
                url=board.view_url(base_url, key),
                posted=parse_date(date_el.get_text(" ", strip=True)) if date_el else None,
                pinned=pinned,
                number=number,
                has_attachment=row.select_one(".attach") is not None,
            )
        )
    if unparsed and not posts:
        raise ParseError(f"[{board.key}] 목록 행 {unparsed}개를 해석하지 못했습니다")
    if unparsed:
        log.warning("[%s] 해석하지 못한 목록 행 %d개를 건너뜁니다", board.key, unparsed)
    return posts


def _parse_kboard_detail(html: str, post: Post, board: Board, base_url: str) -> Post:
    soup = make_soup(html)
    view = soup.select_one("div.kboard-document-wrap")
    if view is None:
        raise ParseError(
            f"[{post.board}#{post.bbsidx}] 상세 페이지(div.kboard-document-wrap)를 찾을 수 없습니다"
        )
    title_el = view.select_one("h1.tit") or view.select_one(".kboard-title")
    if title_el is not None:
        post.full_title = normalize_ws(title_el.get_text()) or None
    category_el = view.select_one(".detail-attr .detail-name")
    if category_el is not None and not post.category:
        post.category = normalize_ws(category_el.get_text()) or None
    for item in view.select(".kboard-info > div"):
        value_el = item.select_one(".value")
        value = normalize_ws(value_el.get_text()) if value_el else ""
        classes = item.get("class") or []
        if "view" in classes:
            digits = re.sub(r"\D", "", value)
            post.views = int(digits) if digits else None
        elif "date" in classes and post.posted is None:
            post.posted = parse_date(value)

    attachments: list[Attachment] = []
    for attach in view.select(".kboard-attach"):
        for link in attach.select("a, button"):
            name = normalize_ws(link.get_text())
            if name:
                # 내려받기 링크는 일회용 nonce 가 붙어 곧 만료되므로 글 주소로 안내합니다.
                attachments.append(Attachment(name=name, url=post.url))
        attach.decompose()
    post.attachments = attachments
    if attachments:
        post.has_attachment = True

    content = view.select_one(".kboard-content .content-view") or view.select_one(".kboard-content")
    if content is not None:
        _fill_body(post, content, board.root(base_url))
    post.detail_loaded = True
    return post


class Scraper:
    def __init__(
        self,
        settings: Settings,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self.session = session or build_session(settings.user_agent)
        self._sleep = sleep
        self.request_count = 0

    def _get(self, url: str, referer: str | None = None) -> str:
        if self.request_count and self.settings.request_delay:
            self._sleep(self.settings.request_delay)
        self.request_count += 1
        headers = {"Referer": referer} if referer else None
        try:
            response = self.session.get(url, timeout=self.settings.timeout, headers=headers)
        except requests.RequestException as exc:
            raise ScrapeError(f"요청 실패: {url} ({exc.__class__.__name__}: {exc})") from exc
        if response.status_code != 200:
            raise ScrapeError(f"HTTP {response.status_code}: {url}", status=response.status_code)
        response.encoding = (
            response.encoding if response.encoding not in (None, "ISO-8859-1") else "utf-8"
        )
        return response.text

    def list_page(self, board: Board, page: int = 1) -> list[Post]:
        url = board.list_url(self.settings.base_url, page)
        return parse_list(self._get(url), board, self.settings.base_url)

    def scan_board(
        self, board_key: str, is_known: Callable[[str], bool], max_pages: int | None = None
    ) -> list[Post]:
        """새 글이 남아 있을 수 있는 동안 페이지를 넘기며 수집합니다.

        한 페이지의 일반 글이 모두 이미 아는 글이면 그 뒤로는 더 오래된 글뿐이므로 멈춥니다.
        (bbsidx 는 등록일 순서와 일치하지 않을 수 있어 '최대 ID' 비교는 쓰지 않습니다.)
        """
        board = BOARDS[board_key]
        limit = max_pages or self.settings.max_pages
        collected: dict[str, Post] = {}
        for page in range(1, limit + 1):
            try:
                posts = self.list_page(board, page)
            except ScrapeError as exc:
                # WordPress 피드는 마지막 쪽을 넘기면 404 를 돌려줍니다 → 목록의 끝.
                if page > 1 and exc.status == 404:
                    break
                raise
            if page == 1 and not posts:
                # 실제 게시판은 몇 년치 글이 있으므로 1쪽이 비면 점검 페이지·구조 변경입니다.
                # '새 글 없음'으로 넘기지 않고 수집 실패로 세어 장애 알림까지 이어지게 합니다.
                raise ScrapeError(f"[{board.key}] 게시판 1쪽에 글이 없습니다 (점검·개편 의심)")
            regular = [post for post in posts if not post.pinned]
            for post in posts:
                collected.setdefault(post.bbsidx, post)
            if not regular:
                break
            if all(is_known(post.bbsidx) for post in regular):
                break
        return list(collected.values())

    def enrich(self, post: Post) -> Post:
        """상세 페이지 정보 추가. 실패해도 목록 정보만으로 알림이 가도록 예외를 삼킵니다."""
        if post.detail_loaded:
            return post
        board = BOARDS[post.board]
        try:
            html = self._get(
                board.detail_url(self.settings.base_url, post.bbsidx),
                referer=board.home_url(self.settings.base_url),
            )
            parse_detail(html, post, self.settings.base_url)
        except ScrapeError as exc:
            log.warning("상세 페이지를 가져오지 못해 목록 정보만 사용합니다: %s", exc)
        return post

    def fetch_post(self, board_key: str, bbsidx: str) -> Post:
        """ID 로 게시글 1건을 직접 가져옵니다 (테스트 전송용)."""
        board = BOARDS[board_key]
        key = bbsidx if bbsidx.startswith(board.site_info.id_prefix) else board.post_key(bbsidx)
        url = board.view_url(self.settings.base_url, key)
        post = Post(board=board_key, bbsidx=key, title=f"#{board.raw_id(key)}", url=url)
        parse_detail(
            self._get(
                board.detail_url(self.settings.base_url, key),
                referer=board.home_url(self.settings.base_url),
            ),
            post,
            self.settings.base_url,
        )
        if not post.full_title:
            raise ParseError(f"[{board_key}#{bbsidx}] 게시글 제목을 찾을 수 없습니다")
        post.title = post.full_title
        return post

    def latest_post(self, board_key: str) -> Post:
        posts = self.list_page(BOARDS[board_key], 1)
        if not posts:
            raise ScrapeError(f"[{board_key}] 게시글이 없습니다")
        return max(posts, key=lambda post: post.sort_key)
