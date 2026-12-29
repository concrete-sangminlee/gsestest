from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING

from gses_bot.boards import key_number

if TYPE_CHECKING:
    from gses_bot.deadlines import Deadline
    from gses_bot.events import Event


@dataclass
class Attachment:
    name: str
    url: str  # 사람이 여는 주소 (내려받기 링크가 곧 만료되는 사이트는 글 주소)
    size: str | None = None
    # 봇이 내용을 읽을 때 쓰는 내려받기 주소와 (POST 인 경우) 양식 값
    download: str | None = None
    form: dict[str, str] | None = None


@dataclass
class AISummary:
    summary: str
    audience: str | None = None
    action: str | None = None


@dataclass
class Post:
    """게시글 1건. 목록 페이지 정보 + (선택) 상세 페이지 정보."""

    board: str
    bbsidx: str
    title: str
    url: str
    category: str | None = None
    posted: date | None = None
    pinned: bool = False
    number: str | None = None
    has_attachment: bool = False
    # 상세 페이지에서 채워지는 값
    full_title: str | None = None
    views: int | None = None
    preview: str | None = None
    attachments: list[Attachment] = field(default_factory=list)
    image_url: str | None = None
    body_text: str | None = None
    detail_loaded: bool = False  # 상세를 읽음 → 마감·행사가 비어 있어도 '없음'으로 기록
    # 실행 중 계산되는 값
    highlight: str | None = None
    deadlines: list[Deadline] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    dates_from: str | None = None  # 일정을 읽은 첨부파일 이름 (본문에서 읽었으면 None)
    deadlines_unknown: bool = False  # 첨부를 받지 못함 → 기록된 마감을 지우지 않고 다시 시도
    events_unknown: bool = False  # 세미나 목록에 없거나 못 읽음 → 기록된 행사를 지우지 않음
    ai: AISummary | None = None
    twins: list[Twin] = field(default_factory=list)  # 같은 제목의 다른 글 (다른 사이트·이전 글)
    missing: bool = False  # 상세를 열었더니 글이 없음 (404 또는 빈 화면)
    duplicates: list[Post] = field(default_factory=list)  # 같은 실행에 함께 올라온 같은 제목의 글

    @property
    def display_title(self) -> str:
        return self.full_title or self.title

    @property
    def sort_key(self) -> tuple[date, int]:
        return (self.posted or date.min, key_number(self.bbsidx))

    def search_text(self) -> str:
        return " ".join(filter(None, (self.category, self.title, self.full_title)))


@dataclass
class TitleChange:
    post: Post
    old_title: str


@dataclass
class NoticeRef:
    """state 에 저장된 글을 다시 가리킬 때 쓰는 가벼운 참조 (리마인더/주간 브리핑용)."""

    board: str
    bbsidx: str
    title: str
    url: str
    category: str | None = None
    posted: date | None = None
    highlight: str | None = None
    # 같은 공지라서 이 항목에 합친 다른 사이트의 글
    also: list[NoticeRef] = field(default_factory=list)


@dataclass
class Twin:
    ref: NoticeRef
    deadline: Deadline | None = None  # 그 글에서 가장 가까운 남은 마감
    gone: bool = False  # 게시판에서 내려간 글 (링크를 걸지 않음)
