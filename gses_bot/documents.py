"""첨부 문서(HWP · HWPX · PDF) → 줄 단위 평문.

본문이 '붙임과 같이 안내드립니다' 한 줄뿐이고 일정은 첨부에만 있는 공지가 있습니다
(#6343 '등록, 복학, 재입학 및 휴학 일정 안내', #6356 '창업학점제 신청 안내').

외부에서 받은 파일이라 봇과 같은 프로세스에서 열지 않습니다. read_document() 는 별도 프로세스에서
시간·메모리 제한을 두고 읽으며, 환경 변수(Webhook 등 비밀값)도 넘기지 않습니다.

    python -m gses_bot.documents < 안내문.hwp      # 추출 결과 확인용
"""

from __future__ import annotations

import io
import logging
import os
import re
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from pathlib import Path

log = logging.getLogger(__name__)

SUPPORTED = re.compile(r"\.(?:hwpx?|pdf)$", re.I)
MAX_TEXT = 60_000  # 글자. 수십 쪽짜리 규정집은 앞부분만 봅니다
MAX_LINE = 2_000  # 날짜 추출은 긴 한 줄에서 제곱으로 느려집니다
MAX_PDF_PAGES = 12
MAX_UNPACKED = 30_000_000  # 압축을 푼 크기 상한 (압축 폭탄 방지)
READ_TIMEOUT = 20.0
_MEMORY_LIMIT = 1024 * 1024 * 1024


class DocumentError(ValueError):
    """읽을 수 없는 문서 (암호·배포용 문서, 손상, 지원하지 않는 형식)."""


class DocumentInterrupted(Exception):
    """끝까지 읽지 못함 (시간 초과 등) — 문서에 일정이 없다는 뜻이 아닙니다."""


def extract_text(data: bytes) -> str:
    """파일 내용으로 형식을 판별해 본문을 돌려줍니다 (확장자는 믿지 않음)."""
    if data.startswith(b"%PDF"):
        lines = _pdf_lines(data)
    elif data.startswith(b"\xd0\xcf\x11\xe0"):
        lines = _hwp_lines(data)
    elif data.startswith(b"PK"):
        lines = _hwpx_lines(data)
    else:
        raise DocumentError("지원하지 않는 형식입니다")
    out: list[str] = []
    size = 0
    for raw in lines:
        for part in raw.splitlines():
            line = " ".join(part.split())[:MAX_LINE]
            if not line:
                continue
            out.append(line)
            size += len(line)
            if size >= MAX_TEXT:
                return "\n".join(out)
    return "\n".join(out)


# ---------------------------------------------------------------------- PDF
def _pdf_lines(data: bytes) -> Iterator[str]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    for number, page in enumerate(reader.pages):
        if number >= MAX_PDF_PAGES:
            return
        yield page.extract_text() or ""


# ---------------------------------------------------------------------- 표 (HWP · HWPX 공통)
def _join_rows(cells: Iterable[tuple[int, list[str]]]) -> Iterator[str]:
    """(행 번호, 셀의 줄들) → 줄. 한 줄짜리 셀이 이어진 행은 '신청 기간 2026. 12. 22.(화) ~ …'
    처럼 한 줄로 합칩니다. 여러 줄이 든 셀은 줄을 그대로 둡니다."""
    row, buffer = None, []
    for number, lines in cells:
        if number != row or len(lines) > 1:
            if buffer:
                yield " ".join(buffer)
            row, buffer = number, []
        if len(lines) > 1:
            yield from lines
        else:
            buffer.extend(lines)
    if buffer:
        yield " ".join(buffer)


# ---------------------------------------------------------------------- HWP 5.0 (OLE 복합 문서)
_TAG_PARA_TEXT = 67
_TAG_LIST_HEADER = 72
_COMPRESSED, _PASSWORD, _DISTRIBUTED = 1, 2, 4


def _hwp_records(raw: bytes) -> Iterator[tuple[int, int, bytes]]:
    position = 0
    while position + 4 <= len(raw):
        (header,) = struct.unpack_from("<I", raw, position)
        tag, level, size = header & 0x3FF, (header >> 10) & 0x3FF, header >> 20
        position += 4
        if size == 0xFFF:
            if position + 4 > len(raw):
                return
            (size,) = struct.unpack_from("<I", raw, position)
            position += 4
        yield tag, level, raw[position : position + size]
        position += size


def _hwp_text(raw: bytes) -> str:
    """문단 텍스트. 32 미만은 제어 문자이고, 그중 일부는 8칸(16바이트)을 차지합니다."""
    count = len(raw) // 2
    units = struct.unpack(f"<{count}H", raw[: count * 2])
    out: list[int] = []
    position = 0
    while position < count:
        unit = units[position]
        if unit >= 32:
            out.append(unit)
            position += 1
        elif unit in (0, 10, 13) or unit >= 24:
            out.append(32 if unit in (24, 30, 31) else 10)  # 묶음 빈칸·하이픈 / 줄바꿈
            position += 1
        else:
            if unit == 9:
                out.append(32)
            position += 8
    return struct.pack(f"<{len(out)}H", *out).decode("utf-16-le", "replace").strip()


def _hwp_lines(data: bytes) -> Iterator[str]:
    import olefile

    with olefile.OleFileIO(io.BytesIO(data)) as ole:
        if not ole.exists("FileHeader"):
            raise DocumentError("HWP 문서가 아닙니다")
        header = ole.openstream("FileHeader").read(64)
        if not header.startswith(b"HWP Document File") or len(header) < 40:
            raise DocumentError("HWP 5.0 문서가 아닙니다")
        (flags,) = struct.unpack_from("<I", header, 36)
        if flags & (_PASSWORD | _DISTRIBUTED):
            raise DocumentError("암호가 걸렸거나 배포용으로 저장된 HWP 문서입니다")
        sections = sorted(
            (
                entry
                for entry in ole.listdir()
                if entry[0] == "BodyText" and re.fullmatch(r"Section\d+", entry[-1])
            ),
            key=lambda entry: int(entry[-1][7:]),
        )
        for section in sections:
            raw = ole.openstream(section).read()
            if flags & _COMPRESSED:
                raw = zlib.decompressobj(-15).decompress(raw, MAX_UNPACKED)
            yield from _hwp_section(raw)


def _hwp_section(raw: bytes) -> Iterator[str]:
    cells: list[tuple[int, list[str]]] = []  # 지금 읽고 있는 표
    depth = -1  # 그 표의 셀 머리글(LIST_HEADER) 깊이
    for tag, level, body in _hwp_records(raw):
        if tag == _TAG_LIST_HEADER:
            row = struct.unpack_from("<H", body, 10)[0] if len(body) >= 16 else 0
            if level != depth or (cells and row < cells[-1][0]):
                yield from _join_rows(cells)
                cells, depth = [], level
            cells.append((row, []))
        elif tag == _TAG_PARA_TEXT:
            text = _hwp_text(body)
            if cells and level > depth:
                if text:
                    cells[-1][1].extend(text.splitlines())
                continue
            yield from _join_rows(cells)  # 표가 끝나고 본문으로 돌아옴
            cells, depth = [], -1
            yield text
    yield from _join_rows(cells)


# ---------------------------------------------------------------------- HWPX (압축된 XML)
def _hwpx_lines(data: bytes) -> Iterator[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        sections = sorted(
            (
                info
                for info in archive.infolist()
                if re.fullmatch(r"Contents/section\d+\.xml", info.filename)
            ),
            key=lambda info: int(re.sub(r"\D", "", info.filename)),
        )
        if not sections:
            raise DocumentError("HWPX 문서가 아닙니다")
        if sum(info.file_size for info in sections) > MAX_UNPACKED:
            raise DocumentError("문서가 너무 큽니다")
        for info in sections:
            yield from _hwpx_block(ET.fromstring(archive.read(info)))


def _local(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _hwpx_block(element: ET.Element) -> Iterator[str]:
    """문단·표를 문서 순서대로."""
    for child in element:
        name = _local(child)
        if name == "p":
            text = "".join(_hwpx_runs(child)).strip()
            if text:
                yield text
            for table in _nested(child):
                yield from _hwpx_table(table) if _local(table) == "tbl" else _hwpx_block(table)
        elif name == "tbl":
            yield from _hwpx_table(child)
        else:
            yield from _hwpx_block(child)


def _hwpx_runs(paragraph: ET.Element) -> Iterator[str]:
    for run in paragraph:
        if _local(run) != "run":
            continue
        for item in run:
            if _local(item) != "t":
                continue
            yield item.text or ""
            for mark in item:  # <hp:lineBreak/>, <hp:tab/>, <hp:nbSpace/> …
                yield "\n" if _local(mark) == "lineBreak" else " "
                yield mark.tail or ""


def _nested(paragraph: ET.Element) -> Iterator[ET.Element]:
    """문단 안의 표와 글상자."""
    for run in paragraph:
        if _local(run) == "run":
            for item in run:
                if _local(item) not in {"t", "secPr", "ctrl"}:
                    yield item


def _hwpx_table(table: ET.Element) -> Iterator[str]:
    cells = []
    for number, row in enumerate(child for child in table if _local(child) == "tr"):
        for cell in row:
            if _local(cell) == "tc":
                cells.append((number, [line for text in _hwpx_block(cell) for line in [text]]))
    yield from _join_rows(cells)


# ---------------------------------------------------------------------- 격리 실행
def read_document(data: bytes, *, timeout: float = READ_TIMEOUT) -> str | None:
    """별도 프로세스에서 읽은 본문. 읽을 수 없는 문서면 None.

    시간 안에 끝나지 않으면 DocumentInterrupted (다음 실행에서 다시 시도할 만함).
    """
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT") if key in os.environ}
    env["PYTHONPATH"] = os.pathsep.join(
        [str(Path(__file__).resolve().parent.parent), *filter(None, sys.path)]
    )
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        result = subprocess.run(
            [sys.executable, "-m", "gses_bot.documents"],
            input=data,
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise DocumentInterrupted(exc.__class__.__name__) from exc
    if result.returncode != 0:
        reason = result.stderr.decode("utf-8", "replace").strip().splitlines()
        log.info("문서를 읽지 못했습니다: %s", reason[-1][:200] if reason else result.returncode)
        return None
    return result.stdout.decode("utf-8", "replace")


def main() -> int:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (_MEMORY_LIMIT, _MEMORY_LIMIT))
    except (ImportError, ValueError, OSError):
        pass  # Windows 등
    logging.disable(logging.CRITICAL)  # pypdf 의 형식 경고
    try:
        text = extract_text(sys.stdin.buffer.read())
    except Exception as exc:  # 손상된 파일은 어떤 예외든 낼 수 있습니다
        print(f"{exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
