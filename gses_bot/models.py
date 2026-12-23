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
    url: str
    size: str | None = None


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
    events_unknown: bool = False  # 세미나 목록에 없거나 못 읽음 → 기록된 행사를 지우지 않음
    ai: AISummary | None = None
    twins: list[Twin] = field(default_factory=list)  # 다른 사이트에 올라온 같은 제목의 공지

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
