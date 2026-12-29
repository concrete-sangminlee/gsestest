"""여러 사이트에 함께 올라온 같은 공지 찾기.

장학금·계절수업·강의평가처럼 본부에서 내려온 공지는 세 사이트에 며칠 간격으로 각각 올라옵니다
(실측 두 달에 8쌍 이상). 제목이 비슷해도 다른 공지가 있으므로('신입생 교내장학금' 12.23 마감 ↔
'교내장학금' 12.11 마감) 유사도가 아니라 '정리한 제목이 완전히 같을 때'만 같은 공지로 봅니다.

제목이 같아도 학과마다 내용이 다를 수 있어(학위논문 심사 계획 등) 글을 숨기는 데는 쓰지 않습니다.
서로 링크로 이어 주고, 마감 시각까지 같은 항목만 한 줄로 합칩니다.
"""

from __future__ import annotations

import re
from collections.abc import Hashable, Iterable
from datetime import date

from gses_bot.boards import key_site
from gses_bot.models import NoticeRef

MAX_GAP_DAYS = 30  # 학기마다 반복되는 공지와 섞이지 않게
REPOST_GAP_DAYS = 14  # 같은 게시판에 다시 올린 글로 보는 간격
MIN_KEY_LENGTH = 10  # '합격자 발표' 같은 짧은 제목은 학과마다 다른 공지

# 제목 끝에 덧붙인 기한·일정 표시: (~12/28), (12.11/18시까지), (26.12.03업데이트)
_DATE_NOTE = re.compile(r"[(\[（][^)\]）]*\d\s*[./월][^)\]）]*[)\]）]")
_SHORT_TERM = re.compile(r"(20\d\d)\s*-\s*([12])(?!\d)(?:\s*학기)?")
_FILLER_END = re.compile(r"(?:실시|안내|공고|공지|알림)+$")


def title_key(title: str) -> str | None:
    """비교용 제목. 너무 짧아 구별이 안 되면 None."""
    text = _DATE_NOTE.sub(" ", title)
    text = _SHORT_TERM.sub(r"\1학년도 \2학기", text)
    text = re.sub(r"[\W_]+", "", text).lower()
    text = _FILLER_END.sub("", text)
    return text if len(text) >= MIN_KEY_LENGTH else None


def _near(a: date | None, b: date | None, days: int = MAX_GAP_DAYS) -> bool:
    return a is not None and b is not None and abs((a - b).days) <= days


def _exact_key(title: str) -> str:
    return re.sub(r"[\W_]+", "", title).lower()


def is_repost(a: NoticeRef, b: NoticeRef) -> bool:
    """같은 사이트에 같은 제목으로 다시 올린 글인가.

    고치려고 지웠다 새로 올리는 경우입니다 (gsai 소속 변경 신청 안내가 하루에 세 번).
    학교 안에서는 회차·기한만 다른 공지가 흔하므로 제목 전체가 같아야 합니다.
    """
    if a.bbsidx == b.bbsidx or key_site(a.bbsidx) != key_site(b.bbsidx):
        return False
    key = _exact_key(a.title)
    return (
        len(key) >= MIN_KEY_LENGTH
        and key == _exact_key(b.title)
        and _near(a.posted, b.posted, REPOST_GAP_DAYS)
    )


def same_notice(a: NoticeRef, b: NoticeRef) -> bool:
    if key_site(a.bbsidx) == key_site(b.bbsidx):
        return is_repost(a, b)
    if not _near(a.posted, b.posted):
        return False
    key = title_key(a.title)
    return key is not None and key == title_key(b.title)


def fold(items: Iterable[tuple[NoticeRef, Hashable]]) -> list[tuple[int, list[int]]]:
    """(글, 비교값) 목록에서 같은 공지이면서 비교값(마감 시각 등)도 같은 항목을 묶습니다.

    반환: [(대표 항목 위치, [합쳐진 항목 위치…]), …] — 먼저 나온 항목이 대표.
    """
    entries = list(items)
    groups: list[tuple[int, list[int]]] = []
    for index, (ref, value) in enumerate(entries):
        for head, members in groups:
            head_ref, head_value = entries[head]
            if value == head_value and same_notice(head_ref, ref):
                members.append(index)
                break
        else:
            groups.append((index, []))
    return groups
