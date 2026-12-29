"""첨부 문서(HWP · HWPX · PDF) 읽기. 문서는 형식 명세대로 여기서 직접 만듭니다."""

from __future__ import annotations

import io
import struct
import subprocess
import zipfile
import zlib
from datetime import date
from itertools import pairwise

import pytest

from gses_bot import documents
from gses_bot.deadlines import extract_deadlines, fmt_deadline
from gses_bot.documents import (
    DocumentError,
    DocumentInterrupted,
    extract_text,
    read_document,
)


# ---------------------------------------------------------------------- 문서 만들기
def record(tag: int, level: int, body: bytes) -> bytes:
    size = min(len(body), 0xFFF)
    head = struct.pack("<I", tag | level << 10 | size << 20)
    return head + (struct.pack("<I", len(body)) if size == 0xFFF else b"") + body


def paragraph(text: str, level: int = 1) -> bytes:
    # 앞의 구역 정의(확장 제어 문자, 8칸)와 끝의 문단 기호까지 실제 문서처럼
    control = struct.pack("<8H", 2, 0, 0, 0, 0, 0, 0, 2)
    return record(67, level, control + text.encode("utf-16-le") + struct.pack("<H", 13))


def cell(column: int, row: int, *lines: str) -> bytes:
    head = record(72, 2, struct.pack("<IIHHHH", 1, 0, column, row, 1, 1) + b"\0" * 20)
    return head + b"".join(paragraph(line, level=3) for line in lines)


def ole(streams: dict[str, bytes]) -> bytes:
    """최소한의 OLE 복합 문서 (512바이트 섹터, 미니 스트림 없음). 이름은 '저장소/스트림'."""
    free, end = 0xFFFFFFFF, 0xFFFFFFFE
    streams = {name: data.ljust(4096, b"\0") for name, data in streams.items()}  # 미니 스트림 회피
    storages = sorted({name.split("/")[0] for name in streams if "/" in name})
    entries = [("Root Entry", 5, b"")]
    entries += [(name, 1, b"") for name in storages]
    entries += [(name, 2, data) for name, data in streams.items()]
    index = {name: number for number, (name, _, _) in enumerate(entries)}
    top = [*storages, *(name for name in streams if "/" not in name)]
    children = {"Root Entry": top}
    children.update({s: [n for n in streams if n.startswith(f"{s}/")] for s in storages})
    sibling = {}
    for names in children.values():
        for left, right in pairwise(names):
            sibling[left] = index[right]

    directory_sectors = -(-len(entries) * 128 // 512)
    fat = [end if n == directory_sectors - 1 else n + 1 for n in range(directory_sectors)]
    body, starts = b"", {}
    for name, kind, data in entries:
        if kind != 2:
            continue
        starts[name] = len(fat)
        sectors = max(1, -(-len(data) // 512))
        fat += [len(fat) + n + 1 for n in range(sectors - 1)] + [end]
        body += data.ljust(sectors * 512, b"\0")
    fat_sector = len(fat)
    fat.append(0xFFFFFFFD)

    directory = b""
    for name, kind, data in entries:
        label = name.rsplit("/", 1)[-1].encode("utf-16-le") + b"\0\0"
        kids = children.get(name) or []
        directory += (
            label.ljust(64, b"\0")
            + struct.pack("<HBB", len(label), kind, 1)
            + struct.pack("<III", free, sibling.get(name, free), index[kids[0]] if kids else free)
            + b"\0" * 36
            + struct.pack("<IQ", starts.get(name, end if kind == 5 else 0), len(data))
        )
    directory = directory.ljust(directory_sectors * 512, b"\0")
    header = (
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        + b"\0" * 16
        + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6)
        + b"\0" * 6
        + struct.pack("<IIIIIIIII", 0, 1, 0, 0, 0, end, 0, end, 0)
        + struct.pack("<109I", fat_sector, *([free] * 108))
    )
    table = struct.pack(f"<{len(fat)}I", *fat).ljust(512, b"\xff")
    return header + directory + body + table


def hwp(section: bytes, flags: int = 1) -> bytes:
    head = b"HWP Document File".ljust(32, b"\0") + struct.pack("<II", 0x05000300, flags)
    if flags & 1:
        packer = zlib.compressobj(wbits=-15)
        section = packer.compress(section) + packer.flush()
    return ole({"FileHeader": head.ljust(256, b"\0"), "BodyText/Section0": section})


GUIDE = (
    paragraph("1. 신청 안내")
    + paragraph("")
    + cell(0, 0, "구분")
    + cell(1, 0, "내용")
    + cell(0, 1, "신청기간")
    + cell(1, 1, "2026. 12. 21.(월) ~ 2027. 1. 8.(금) 23:59까지")
    + cell(0, 2, "신청방법")
    + cell(1, 2, "○ 온라인 신청", "○ 방문 신청")
    + paragraph("2. 문의: 행정실")
)
GUIDE_TEXT = """1. 신청 안내
구분 내용
신청기간 2026. 12. 21.(월) ~ 2027. 1. 8.(금) 23:59까지
신청방법
○ 온라인 신청
○ 방문 신청
2. 문의: 행정실"""


def hwpx(body: str) -> bytes:
    xml = f'<hs:sec xmlns:hs="s" xmlns:hp="p">{body}</hs:sec>'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("Contents/section0.xml", xml)
    return buffer.getvalue()


def pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + (
        b"xref\n0 6\n0000000000 65535 f \n%strailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF"
        % (xref, len(out))
    )


# ---------------------------------------------------------------------- 읽기
@pytest.mark.parametrize("flags", [0, 1], ids=["원본", "압축"])
def test_hwp_text_and_table_rows(flags):
    text = extract_text(hwp(GUIDE, flags))
    assert text == GUIDE_TEXT
    (deadline,) = extract_deadlines(text, date(2026, 12, 18), "창업학점제 신청 안내")
    assert (fmt_deadline(deadline), deadline.label) == ("01.08 (금) 23:59", "신청기간")


@pytest.mark.parametrize("flags", [3, 5], ids=["암호", "배포용"])
def test_protected_hwp_is_refused(flags):
    with pytest.raises(DocumentError):
        extract_text(hwp(GUIDE, flags))


def test_hwpx_text_and_table_rows():
    def p(text: str) -> str:
        return f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>"

    def tc(*lines: str) -> str:
        return f"<hp:tc><hp:subList>{''.join(map(p, lines))}</hp:subList></hp:tc>"

    table = (
        f"<hp:tr>{tc('접수기간')}{tc('2026. 12. 28.(월)까지')}</hp:tr>"
        f"<hp:tr>{tc('제출서류')}{tc('신청서', '추천서')}</hp:tr>"
    )
    body = (
        p("모집<hp:tab/>안내") + f"<hp:p><hp:run><hp:tbl>{table}</hp:tbl></hp:run></hp:p>" + p("끝")
    )
    assert extract_text(hwpx(body)).splitlines() == [
        "모집 안내",
        "접수기간 2026. 12. 28.(월)까지",
        "제출서류",
        "신청서",
        "추천서",
        "끝",
    ]


def test_pdf_text():
    assert extract_text(pdf("Application deadline: January 8, 2027")) == (
        "Application deadline: January 8, 2027"
    )


def test_oversized_hwpx_is_refused(monkeypatch):
    monkeypatch.setattr(documents, "MAX_UNPACKED", 100)
    with pytest.raises(DocumentError):
        extract_text(hwpx("<hp:p/>" * 100))


def test_read_document_runs_in_a_separate_process_without_secrets(monkeypatch):
    seen = {}
    real = subprocess.run

    def spy(command, **kwargs):
        seen.update(kwargs["env"])
        return real(command, **kwargs)

    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.test/secret")
    monkeypatch.setattr(documents.subprocess, "run", spy)
    assert read_document(hwp(GUIDE)) == GUIDE_TEXT
    assert "SLACK_WEBHOOK_URL" not in seen


@pytest.mark.parametrize("data", [b"", b"hello", b"%PDF-1.4 broken", b"PK\x03\x04 broken"])
def test_unreadable_files_are_skipped(data):
    assert read_document(data) is None


def test_slow_document_is_abandoned():
    with pytest.raises(DocumentInterrupted):  # '일정 없음' 이 아니라 '다시 시도'
        read_document(hwp(GUIDE), timeout=0.001)
