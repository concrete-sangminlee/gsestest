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

gsai (WordPress RSS 2.0): channel > item > title, link(/<id>/ 또는 ?p=<id>), pubDate, category*,
    content:encoded(본문 HTML)
    상세: div.board_type_view > .cate, .tit, .date, .board_view_content, .board_view_attach a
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
from collections.abc import Callable, Iterable, Iterator
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, FeatureNotFound, NavigableString, Tag
from bs4.element import Comment

from gses_bot.boards import BOARDS, Board
from gses_bot.config import Settings
from gses_bot.documents import SUPPORTED, DocumentInterrupted, read_document
from gses_bot.events import Event, clean_place, parse_time_span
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


_OLD_COLUMN = re.compile(r"^(?:기존|당초|종전|최초|(?:변경|수정)전)(?:공고|일정|안내|내용|공지)?$")
_NEW_COLUMN = re.compile(r"^(?:변경|수정|변경된)(?:후|공고|일정|안내|내용|공지)*$")


def _drop_superseded_column(table: Tag) -> None:
    """'최초 공고 | 변경 공고' 처럼 전후를 나란히 적은 표에서 옛 내용 열을 지웁니다.

    snuai-77: 연기 전 접수 마감(12.11)이 유효한 마감으로 잡혀 리마인더까지 나갔습니다.
    칸이 합쳐진 줄은 열을 맞출 수 없어 건드리지 않습니다.
    """
    old: int | None = None
    width = 0
    for row in table.find_all("tr"):
        if row.find_parent("table") is not table:
            continue
        cells = row.find_all(["td", "th"], recursive=False)
        if old is None:
            names = [re.sub(r"\s+", "", cell.get_text()) for cell in cells]
            olds = [i for i, name in enumerate(names) if _OLD_COLUMN.match(name)]
            if len(olds) == 1 and any(_NEW_COLUMN.match(name) for name in names):
                old, width = olds[0], len(cells)
        if old is None or len(cells) != width:
            continue
        if any(cell.get(span, "1") != "1" for cell in cells for span in ("rowspan", "colspan")):
            continue
        cells[old].decompose()


def html_to_text(element: Tag) -> str:
    """본문 HTML → 줄 단위 평문 (장식용 구분선, 변경 전 내용을 적은 표의 열 제거)."""
    for table in element.find_all("table"):
        _drop_superseded_column(table)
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
            url = urljoin(base_url + "/", link["href"])
            attachments.append(Attachment(name=name, url=url, size=size, download=url))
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
_FILE_EXT = re.compile(r"\.(?:pdf|hwpx?|docx?|xlsx?|pptx?|zip|txt|csv)$", re.I)
_UNCATEGORIZED = {"분류되지 않음", "미분류", "uncategorized"}


def _fill_body(post: Post, content: Tag, root: str) -> None:
    """본문 요소 → 대표 이미지·본문·미리보기."""
    linked = {a.url for a in post.attachments}
    for element in content.select("a[href], img[src]"):
        src = (element.get("href") or element.get("src") or "").strip()
        if not src or src.startswith("data:"):
            continue
        url = urljoin(root + "/", src)
        path = urlparse(url).path
        if _FILE_EXT.search(
            path
        ):  # 편집기가 PDF 를 <img src="….pdf"> 로 넣기도 합니다 (gsai-18674)
            if url not in linked:
                linked.add(url)
                name = normalize_ws(element.get_text()) or unquote(path.rsplit("/", 1)[-1])
                post.attachments.append(Attachment(name=name, url=url, download=url))
        elif element.name == "img" and post.image_url is None:
            post.image_url = url
    if post.attachments:
        post.has_attachment = True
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
    """글 ID: 링크의 /123/ 또는 ?p=123 (고유 주소가 아직 없는 새 글), 없으면 guid 의 ?p=123."""
    for tag in ("link", "guid"):
        url = urlparse((item.findtext(tag) or "").strip())
        ids = parse_qs(url.query).get("p")
        if ids and ids[0].isdigit():
            return ids[0]
        if match := re.search(r"/(\d+)/?$", url.path):
            return match.group(1)
    return None


def _feed_date(raw: str | None) -> date | None:
    """pubDate 의 날짜. gsai 는 한국 시각에 '+0000' 을 붙여 내보내므로(실측: 09:57 KST 등록 글이
    'Tue, 22 Dec 2026 09:57:10 +0000') 시간대를 변환하지 않고 적힌 날짜를 그대로 씁니다."""
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw).date()
    except (TypeError, ValueError):
        return None


def _wp_body(content_html: str) -> Tag | None:
    """글 본문 HTML → 요소. 일부 글은 속성의 따옴표가 \\" 로 저장돼 있어 먼저 되돌립니다."""
    soup = make_soup(f"<div id='wp-body'>{content_html}</div>".replace('\\"', '"'))
    content = soup.select_one("#wp-body")
    if content is None:  # pragma: no cover - 항상 감싸 줍니다
        return None
    # WordPress 가 피드 끝에 붙이는 "The post … appeared first on …" 문단은 본문이 아닙니다.
    for para in content.find_all("p"):
        text = normalize_ws(para.get_text())
        if text.startswith("The post ") and "appeared first on" in text:
            para.decompose()
    return content


def _wp_category(item: ET.Element) -> str | None:
    for element in item.findall("category"):
        name = normalize_ws(html_lib.unescape(element.text or ""))
        if name and name.lower() not in _UNCATEGORIZED:
            return name
    return None


def parse_wp_feed(xml: str, board: Board, base_url: str) -> list[Post]:
    """WordPress RSS → Post 리스트. 피드의 본문도 담아 두지만(상세를 못 읽을 때의 대비)
    상세를 읽은 것으로 치지는 않습니다 — 첨부파일과 온전한 제목은 보기 화면에만 있습니다."""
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
        content = _wp_body(item.findtext(_CONTENT) or item.findtext("description") or "")
        if content is not None:
            _fill_body(post, content, root)
        posts.append(post)
    if skipped and not posts:
        raise ParseError(f"[{board.key}] 피드 항목 {skipped}개를 해석하지 못했습니다")
    if skipped:
        log.warning("[%s] 해석하지 못한 피드 항목 %d개를 건너뜁니다", board.key, skipped)
    return posts


_WP_DOWNLOAD = re.compile(r"download_file\('SINGLE',\s*'(\d+)'\)")
WP_BLOG_ID = "89"  # gsai 의 WordPress 사이트 번호 (화면에서 못 찾을 때)
_WP_BLOG_ID = re.compile(r"this_blog_id(?:\.value\s*=|\s*=)\s*[\"'](\d+)[\"']")


def _parse_wp_detail(html: str, post: Post, board: Board, base_url: str) -> Post:
    """게시판 보기 화면(?board_mode=VIEW&bid=) → 상세 정보."""
    soup = make_soup(html.replace('\\"', '"'))
    view = soup.select_one("div.board_type_view")
    title_el = view.select_one(".board_view_header .tit") if view is not None else None
    title = normalize_ws(title_el.get_text()) if title_el is not None else ""
    if view is None or not title:  # 없는 글 번호도 200 으로 빈 화면이 나옵니다
        raise ParseError(
            f"[{post.board}#{post.bbsidx}] 상세 화면(div.board_type_view)에 글이 없습니다"
        )
    post.full_title = title
    category_el = view.select_one(".board_view_header .cate")
    if category_el is not None and not post.category:
        post.category = normalize_ws(category_el.get_text()) or None
    date_el = view.select_one(".board_view_header .date")
    if date_el is not None and post.posted is None:
        post.posted = parse_date(date_el.get_text())
    # 내려받기는 POST 로만 되므로 사람에게는 파일 이름만 보여 주고 글 주소로 안내합니다.
    blog = _WP_BLOG_ID.search(html)
    post.attachments = []
    for link in view.select(".board_view_attach a"):
        name = normalize_ws(link.get_text())
        if not name:
            continue
        item = Attachment(name=name, url=post.url)
        file_id = _WP_DOWNLOAD.search(str(link.get("onclick") or ""))
        if file_id:
            item.download = f"{board.root(base_url)}/attach-download/"
            item.form = {
                "down_mode": "SINGLE",
                "this_blog_id": blog.group(1) if blog else WP_BLOG_ID,
                "bid": file_id.group(1),
            }
        post.attachments.append(item)
    content = view.select_one(".board_view_content")
    if content is not None:
        _fill_body(post, content, board.root(base_url))
    post.has_attachment = post.has_attachment or bool(post.attachments)
    post.detail_loaded = True
    return post


def parse_seminar_list(html: str, board: Board) -> dict[str, Event]:
    """세미나 게시판 목록 → {글 키: 행사}. 일시·장소가 본문·피드에는 없고 이 목록에만 있습니다."""
    body = make_soup(html).select_one("div.type_seminar ul.body")
    if body is None:
        raise ParseError(f"[{board.key}] 세미나 목록(div.type_seminar)을 찾을 수 없습니다")
    events: dict[str, Event] = {}
    for row in body.find_all("li", recursive=False):
        link = row.select_one("a.subject")
        number = (
            re.search(r"go_board_view\('(\d+)'", str(link.get("onclick") or "")) if link else None
        )
        month_el, day_el = row.select_one(".thumb_date em"), row.select_one(".thumb_date strong")
        if number is None or month_el is None or day_el is None:
            continue
        day = parse_date(f"{normalize_ws(month_el.get_text())}.{normalize_ws(day_el.get_text())}")
        if day is None:
            continue
        time_el, spot_el = row.select_one(".seminar_time"), row.select_one(".seminar_spot")
        start, end, _ = parse_time_span(normalize_ws(time_el.get_text()) if time_el else "")
        if start is not None and end is not None and end <= start:
            end = None
        midnight = datetime(day.year, day.month, day.day, tzinfo=KST)
        events[board.post_key(number.group(1))] = Event(
            start=midnight.replace(hour=start.hour, minute=start.minute) if start else midnight,
            end=midnight.replace(hour=end.hour, minute=end.minute) if start and end else None,
            all_day=start is None,
            place=clean_place(spot_el.get_text()) if spot_el else "",
        )
    return events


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


_KBOARD_DOWNLOAD = re.compile(r"location\.href\s*=\s*'([^']+)'")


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
                target = _KBOARD_DOWNLOAD.search(str(link.get("onclick") or ""))
                path = target.group(1) if target else str(link.get("href") or "")
                url = urljoin(board.root(base_url) + "/", html_lib.unescape(path))
                usable = "kboard_file_download" in path
                attachments.append(
                    Attachment(name=name, url=post.url, download=url if usable else None)
                )
        attach.decompose()
    post.attachments = attachments
    if attachments:
        post.has_attachment = True

    content = view.select_one(".kboard-content .content-view") or view.select_one(".kboard-content")
    if content is not None:
        _fill_body(post, content, board.root(base_url))
    post.detail_loaded = True
    return post


# ---------------------------------------------------------------------- 첨부 문서
MAX_DOCUMENT_BYTES = 10_000_000
MAX_DOCUMENTS_PER_POST = 2
MAX_DOCUMENTS_PER_RUN = 12
MAX_DOCUMENT_SECONDS = 240.0  # 첫 내려받기부터 잰 시간. 실행 제한 시간(15분) 안에 끝나도록
# 신청자가 채우는 서식·설명서에는 이 공지의 일정이 없습니다 (예시 날짜만 있어 오탐이 됨).
_FORM_NAME = re.compile(
    r"양식|서식|서약|확약|동의서|추천서|계획서|확인서|이력서|신청서|매뉴얼|manual|(?<![a-z])forms?(?![a-z])",
    re.I,
)
_NOTICE_NAME = re.compile(r"안내|공고|공지|일정|계획|모집|요강|시행")


class DocumentRefused(ScrapeError):
    """다시 시도해도 받지 않을 파일 (너무 큼, 다른 사이트)."""


def rank_documents(attachments: Iterable[Attachment]) -> list[Attachment]:
    """읽어 볼 첨부를 가능성이 큰 순서로: 안내문·공고문 먼저, 영문판은 나중에."""

    def rank(item: Attachment) -> tuple[bool, bool]:
        return not _NOTICE_NAME.search(item.name), not re.search(r"[가-힣]", item.name)

    readable = [
        item
        for item in attachments
        if item.download
        # 본문 링크는 글자가 '포스터' 처럼 확장자가 없기도 합니다
        and (SUPPORTED.search(item.name) or SUPPORTED.search(urlparse(item.download).path))
        and (not _FORM_NAME.search(item.name) or re.search(r"안내|공고|요강", item.name))
    ]
    return sorted(readable, key=rank)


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
        self._seminars: dict[str, dict[str, Event]] = {}
        self._document_budget = MAX_DOCUMENTS_PER_RUN
        self._documents_until: float | None = None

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

    def _download(self, item: Attachment, board: Board) -> bytes:
        """첨부파일 내용. 그 게시판 사이트의 https 주소만, 정해진 크기까지만 받습니다."""
        root = urlparse(board.root(self.settings.base_url))
        target = urlparse(item.download or "")
        if target.scheme != "https" or target.netloc != root.netloc:
            raise DocumentRefused(f"다른 사이트의 파일은 받지 않습니다: {item.download}")
        if self.request_count and self.settings.request_delay:
            self._sleep(self.settings.request_delay)
        self.request_count += 1
        method = "POST" if item.form else "GET"
        try:
            with self.session.request(
                method,
                item.download,
                data=item.form,
                timeout=self.settings.timeout,
                headers={"Referer": board.home_url(self.settings.base_url)},
                stream=True,
            ) as response:
                if response.status_code != 200:
                    raise ScrapeError(
                        f"HTTP {response.status_code}: 첨부 {item.name}",
                        status=response.status_code,
                    )
                final = urlparse(response.url or "")
                if (final.scheme, final.netloc) != (target.scheme, target.netloc):
                    raise DocumentRefused(f"다른 사이트로 넘어가는 파일입니다: {item.name}")
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data += chunk
                    if len(data) > MAX_DOCUMENT_BYTES:
                        raise DocumentRefused(f"첨부가 너무 큽니다: {item.name}")
                    if self._documents_until and time.monotonic() > self._documents_until:
                        raise ScrapeError(f"첨부를 받는 데 너무 오래 걸립니다: {item.name}")
        except requests.RequestException as exc:
            raise ScrapeError(f"첨부 요청 실패: {item.name} ({exc.__class__.__name__})") from exc
        if re.match(rb"\s*<(?!\?xml)", data):  # 200 으로 오는 오류·로그인 화면
            raise ScrapeError(f"첨부 대신 웹페이지를 받았습니다: {item.name}")
        return bytes(data)

    def documents(self, post: Post) -> Iterator[tuple[Attachment, str]]:
        """일정이 들어 있을 만한 첨부 문서의 본문을 차례로 읽습니다.

        내려받지 못했거나 실행당 한도를 넘으면 post.deadlines_unknown 을 켜서 다음 실행이 다시
        시도하게 합니다. 받았지만 읽을 수 없는 문서(암호, 그림뿐인 PDF)는 그냥 건너뜁니다.
        """
        board = BOARDS[post.board]
        for item in rank_documents(post.attachments)[:MAX_DOCUMENTS_PER_POST]:
            if self._documents_until is None:
                self._documents_until = time.monotonic() + MAX_DOCUMENT_SECONDS
            if self._document_budget <= 0 or time.monotonic() > self._documents_until:
                post.deadlines_unknown = True
                return
            self._document_budget -= 1
            try:
                data = self._download(item, board)
            except DocumentRefused as exc:
                log.info("%s", exc)
                continue
            except ScrapeError as exc:
                log.warning("첨부를 받지 못했습니다: %s", exc)
                if exc.status not in {404, 410}:  # 파일이 없는 것은 다시 받아도 같습니다
                    post.deadlines_unknown = True
                continue
            try:
                text = read_document(data)
            except DocumentInterrupted as exc:
                log.warning("문서 읽기 중단: %s (%s)", item.name, exc)
                post.deadlines_unknown = True
                continue
            if text:
                yield item, text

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

    def seminar_event(self, post: Post) -> Event | None:
        """세미나 목록에서 이 글의 일시·장소를 찾습니다. 목록은 실행당 한 번만 읽습니다."""
        board = BOARDS[post.board]
        if board.seminar_list is None:
            return None
        if board.key not in self._seminars:
            self._seminars[board.key] = {}  # 실패해도 이번 실행에서는 다시 요청하지 않음
            try:
                html = self._get(f"{board.root(self.settings.base_url)}{board.seminar_list}")
                self._seminars[board.key] = parse_seminar_list(html, board)
            except ScrapeError as exc:
                log.warning("세미나 일정 목록을 읽지 못했습니다: %s", exc)
        return self._seminars[board.key].get(post.bbsidx)

    def enrich(self, post: Post) -> Post:
        """상세 페이지 정보 추가. 실패해도 목록 정보만으로 알림이 가도록 예외를 삼킵니다."""
        if post.detail_loaded:
            return post
        board = BOARDS[post.board]
        try:
            html = self._get(
                board.view_url(self.settings.base_url, post.bbsidx),
                referer=board.home_url(self.settings.base_url),
            )
            parse_detail(html, post, self.settings.base_url)
        except ScrapeError as exc:
            log.warning("상세 페이지를 가져오지 못해 목록 정보만 사용합니다: %s", exc)
            post.missing = isinstance(exc, ParseError) or exc.status in {404, 410}
            if post.body_text:  # 피드에서 받은 본문이 있으면 그것으로 마감·행사를 기록합니다
                post.detail_loaded = True
                post.deadlines_unknown = True  # 첨부는 보지 못함 → 기록된 일정을 두고 다시 읽음
        return post

    def fetch_post(self, board_key: str, bbsidx: str) -> Post:
        """ID 로 게시글 1건을 직접 가져옵니다 (테스트 전송용)."""
        board = BOARDS[board_key]
        key = bbsidx if bbsidx.startswith(board.site_info.id_prefix) else board.post_key(bbsidx)
        url = board.view_url(self.settings.base_url, key)
        post = Post(board=board_key, bbsidx=key, title=f"#{board.raw_id(key)}", url=url)
        parse_detail(
            self._get(
                board.view_url(self.settings.base_url, key),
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
