"""세법집행기준 조항 본문 — 연도별 PDF 에서 해당 조항만 발췌한다.

국세법령정보시스템은 집행기준 본문을 조항 단위로 주지 않는다. 대신 목차 행이 PDF 의
쪽 번호(``srtOrdr``)를, 연도 행이 PDF 파일 식별자를 준다(실측). PDF 안에서 각 조항은
같은 틀로 시작한다::

    집행기준
     21-0-2
     벌과금 등의 손금불산입
    다음의 벌과금 등은 …

그래서 "쪽 번호 근처에서 조항번호 표지를 찾아 다음 표지 앞까지"가 조항 본문이다
(법인세 2026년판 484개 조항 전부에서 표지 수 = 목차 수, 실측).

원칙:

* **표지를 찾지 못하면 본문을 돌려주지 않는다.** 쪽 전체를 본문이라고 내놓으면 옆
  조항의 문장이 섞인다. 그때는 PDF 주소와 쪽 번호만 준다.
* PDF 는 서버가 부분 요청을 받지 않아 통째로 받는다(법인세판 약 8MB). 판(연도)마다
  한 번만 받아 메모리에 두고, ``TAXLAW_CACHE_DIR`` 을 주면 디스크에도 둔다.
* ``pypdf`` 가 없으면 기능만 빠지고 서버는 그대로 돈다.
"""

from __future__ import annotations

import asyncio
import io
import os
import re
import tempfile
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..action_client import get_client
from ..cache import TTL
from ..config import NTS_ORIGIN
from ..errors import ErrorCode, NtsError, upstream
from ..rate_limit import upstream_limiter

try:  # pragma: no cover - 설치 여부에 따라 갈린다
    from pypdf import PdfReader
except ImportError:  # pragma: no cover
    PdfReader = None  # type: ignore[assignment]

#: 받아들일 PDF 최대 크기. 가장 큰 판이 10MB 안쪽이라 넉넉히 잡았다.
MAX_PDF_BYTES = 80 * 1024 * 1024
_DOWNLOAD_TIMEOUT_SECONDS = 90.0
#: 메모리에 두는 PDF 수. 한 상담에서 넘나드는 세목은 많아야 두셋이다.
_MAX_BOOKS_IN_MEMORY = 3
#: 목차 쪽 번호가 실제와 어긋날 때(실측: 484건 중 4건) 앞뒤로 더 보는 쪽 수.
_PAGE_SLACK = 2
#: 다음 조항을 알 수 없는 마지막 조항에서 더 읽는 쪽 수.
_TAIL_PAGES = 3

PDF_MISSING = (
    "PDF 본문 추출 구성요소(pypdf)가 설치되어 있지 않아 조항 본문을 발췌하지 못했습니다. "
    "pdf.url 의 pdfPage 쪽에서 원문을 확인하세요. 본문을 추측하지 마세요."
)
MARKER_MISSING = (
    "PDF 의 해당 쪽 근처에서 이 조항의 표지를 찾지 못해 본문을 발췌하지 않았습니다"
    "(다른 조항의 문장이 섞이는 것을 막기 위함). pdf.url 의 pdfPage 쪽에서 원문을 확인하세요."
)
EXTRACTION_NOTE = (
    "PDF 에서 기계 추출한 본문입니다. 표·수식·각주는 배열이 흐트러질 수 있으니 "
    "인용 전 pdf.url 의 해당 쪽을 확인하세요."
)

#: 조항 표지: "집행기준" 한 줄 뒤에 조항번호 한 줄.
_MARKER = re.compile(r"^[ \t]*집행기준[ \t]*\n[ \t]*(\d[^\n]*?)[ \t]*$", re.MULTILINE)
#: 쪽 머리글. 짝수쪽 "40_ 법인세 집행기준", 홀수쪽 "제2장 … _41".
_PAGE_HEADER = re.compile(r"^(?:\d+_ ?\S.*|\S.*_ ?\d+)\s*$")
#: 조항 끝에 딸려 오는 다음 장·절 제목.
_HEADING_LINE = re.compile(r"^(?:제\s*\d+\s*[편장절관](?:의\s*\d+)?(?:\s.*)?|총\s*칙|부\s*칙)$")
#: 새 문단으로 보는 줄머리 — 번호·호·목·기호.
_BLOCK_START = re.compile(
    r"^\s*(?:[①-⑳㉑-㉟]|\d{1,2}[.)]|\(\d{1,2}\)|[가-하][.)]|[\-–•∙▪◦○●□■※*<〈\[【]|<|주\d*\))"
)
_SENTENCE_END = re.compile(r"[.。:;)\]】>〉]\s*$")
#: 책 끝의 부록. 마지막 조항이 여기까지 딸려 오지 않게 끊는다.
_APPENDIX = re.compile(r"^.*신\s*[･·ㆍ]?\s*구\s*조문\s*대비표.*$", re.MULTILINE)


def _squeeze(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _normalize_number(value: str) -> str:
    s = re.sub(r"\s+", "", value)
    s = re.sub(r"(?:…|\.{2,}|·|ㆍ|\.)", "-", s).replace("∼", "~")
    return re.sub(r"-{2,}", "-", s).strip("-")


def _strip_header(page_text: str) -> str:
    """쪽 첫 줄이 머리글이면 뗀다. 본문 첫 줄을 잘못 떼지 않도록 첫 줄만 본다."""
    lines = page_text.split("\n")
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        if _PAGE_HEADER.match(line.strip()):
            del lines[index]
        break
    return "\n".join(lines)


def _reflow(text: str) -> str:
    """PDF 줄바꿈을 문단으로 되돌린다.

    PDF 는 문장 한가운데서 줄을 바꾼다("…다른 제2차 납세\\n의무자 등에게"). 낱말 사이에서
    끊긴 줄은 끝에 공백이 남아 있으므로 그대로 이어 붙이면 띄어쓰기가 원문과 같아진다.
    문장이 끝났거나 다음 줄이 번호·기호로 시작하면 문단을 유지한다.
    """
    out: list[str] = []
    for line in text.split("\n"):
        if not line.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        if out and out[-1] != "" and not _SENTENCE_END.search(out[-1]) and not _BLOCK_START.match(line):
            out[-1] = out[-1] + line.lstrip()
        else:
            out.append(line.rstrip() if _SENTENCE_END.search(line) else line)
    return "\n".join(part.rstrip() for part in out).strip()


@dataclass(slots=True)
class ItemText:
    text: str
    #: 조항이 시작·끝나는 PDF 쪽 번호(1부터).
    start_page: int
    end_page: int
    #: 다음 조항 표지를 찾지 못해 범위 끝에서 끊었으면 True.
    open_ended: bool = False
    #: PDF 에 인쇄된 조항번호. 목차의 번호와 다를 때가 있다(실측: 목차 "44-0-32",
    #: PDF "44-0-3의2").
    printed_number: str | None = None


def slice_item(pages: list[tuple[int, str]], number: str, *, title: str | None = None) -> ItemText | None:
    """쪽 텍스트 묶음에서 조항 1건을 잘라낸다. 표지가 없으면 None.

    ``pages`` 는 ``(쪽 번호, 그 쪽의 원문 텍스트)`` 를 쪽 순서대로 담는다.
    """
    wanted = _normalize_number(number)
    joined: list[str] = []
    offsets: list[tuple[int, int]] = []  # (합친 문자열에서의 시작 위치, 쪽 번호)
    cursor = 0
    for page_no, raw in pages:
        body = _strip_header(raw or "")
        offsets.append((cursor, page_no))
        joined.append(body)
        cursor += len(body) + 1
    blob = "\n".join(joined)

    def page_at(position: int) -> int:
        current = offsets[0][1]
        for start, page_no in offsets:
            if start > position:
                break
            current = page_no
        return current

    markers = list(_MARKER.finditer(blob))

    def title_line(marker: re.Match[str]) -> str:
        return blob[marker.end():].lstrip("\n").split("\n", 1)[0]

    target = next(
        (i for i, m in enumerate(markers) if _normalize_number(m.group(1)) == wanted), None
    )
    if target is None and title and _squeeze(title):
        # 목차와 PDF 의 번호 표기가 어긋난 조항은 조항명으로 맞춘다. 같은 이름의 표지가
        # 둘 이상이면 어느 쪽인지 정할 근거가 없으므로 고르지 않는다.
        same_title = [i for i, m in enumerate(markers) if _squeeze(title_line(m)) == _squeeze(title)]
        if len(same_title) == 1:
            target = same_title[0]
    if target is None:
        return None

    marker = markers[target]
    start = marker.end()
    following = markers[target + 1] if target + 1 < len(markers) else None
    end = following.start() if following else len(blob)
    if following is None:
        appendix = _APPENDIX.search(blob, start)
        if appendix:
            end = appendix.start()
    lines = blob[start:end].strip("\n").split("\n")
    # 다음 조항 앞에 놓인 장·절 제목은 이 조항의 본문이 아니다
    while lines and (not lines[-1].strip() or _HEADING_LINE.match(lines[-1].strip())):
        lines.pop()
    # 표지 바로 아래 줄은 조항명이다 — 목차의 조항명과 같으면 본문에서 뺀다
    if title and lines and _squeeze(lines[0]) and _squeeze(lines[0]) in _squeeze(title):
        lines = lines[1:]
    text = _reflow("\n".join(lines))
    if not text:
        return None
    printed = _normalize_number(marker.group(1))
    return ItemText(
        text=text,
        start_page=page_at(marker.start()),
        end_page=page_at(max(start, end - 1)),
        open_ended=following is None and not _APPENDIX.search(blob, start),
        printed_number=printed if printed != wanted else None,
    )


# ─── PDF 적재 ────────────────────────────────────────────────────────────────

class _Book:
    """내려받은 PDF 한 권. 쪽 텍스트는 처음 읽을 때 뽑아 둔다."""

    def __init__(self, data: bytes) -> None:
        self.loaded_at = time.monotonic()
        self._reader = PdfReader(io.BytesIO(data))
        self.page_count = len(self._reader.pages)
        self._texts: dict[int, str] = {}

    def page_text(self, page_no: int) -> str:
        if page_no not in self._texts:
            self._texts[page_no] = self._reader.pages[page_no - 1].extract_text() or ""
        return self._texts[page_no]

    def pages(self, first: int, last: int) -> list[tuple[int, str]]:
        first = max(1, first)
        last = min(self.page_count, last)
        return [(n, self.page_text(n)) for n in range(first, last + 1)]


_books: OrderedDict[tuple[str, str], _Book] = OrderedDict()
_locks: dict[tuple[str, str], asyncio.Lock] = {}


def reset() -> None:
    """모듈 상태 초기화 — 테스트 격리용."""
    _books.clear()
    _locks.clear()


def _cache_file(fle_id: str, fle_sn: str) -> Path | None:
    root = os.environ.get("TAXLAW_CACHE_DIR")
    if not root or not (fle_id.isdigit() and fle_sn.isdigit()):
        return None
    return Path(root).expanduser() / "execution-standards" / f"{fle_id}_{fle_sn}.pdf"


async def _download(fle_id: str, fle_sn: str) -> bytes:
    cached = _cache_file(fle_id, fle_sn)
    if cached:
        try:
            stat = cached.stat()
            if stat.st_size <= MAX_PDF_BYTES and time.time() - stat.st_mtime < TTL.GUIDANCE:
                data = await asyncio.to_thread(cached.read_bytes)
                if len(data) <= MAX_PDF_BYTES and data.startswith(b"%PDF-"):
                    return data
        except OSError:
            pass

    verdict = upstream_limiter.take(1)
    if not verdict.ok:
        raise NtsError(
            ErrorCode.RATE_LIMITED,
            f"요청 한도 초과: {verdict.retry_after_sec}초 후 재시도하세요.",
            detail={"retryAfterSec": verdict.retry_after_sec},
        )
    url = f"{NTS_ORIGIN}/downloadFile.do"
    client = await get_client()
    chunks = bytearray()
    try:
        async with client.stream(
            "GET", url, params={"fleId": fle_id, "fleSn": fle_sn},
            headers={"referer": f"{NTS_ORIGIN}/st/USESTE002M.do", "accept": "*/*"},
            timeout=httpx.Timeout(_DOWNLOAD_TIMEOUT_SECONDS),
        ) as response:
            if response.status_code != 200:
                raise upstream("집행기준 PDF 를 받지 못했습니다.", status=response.status_code)
            async for chunk in response.aiter_bytes():
                chunks.extend(chunk)
                if len(chunks) > MAX_PDF_BYTES:
                    raise upstream("집행기준 PDF 가 허용 크기를 넘어 받지 않았습니다.")
    except httpx.TimeoutException as exc:
        raise NtsError(ErrorCode.TIMEOUT, "집행기준 PDF 다운로드 시간 초과.") from exc
    except httpx.HTTPError as exc:
        raise upstream(f"집행기준 PDF 요청 실패: {exc}") from exc

    data = bytes(chunks)
    if not data.startswith(b"%PDF-"):
        # 파일 대신 오류 화면(HTML)이 온 경우다. 본문 없음으로 번역하지 않는다.
        raise upstream("집행기준 PDF 주소가 PDF 가 아닌 응답을 돌려주었습니다.")
    if cached:
        try:
            cached.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=cached.parent, delete=False) as tmp:
                try:
                    tmp.write(data)
                    tmp.close()
                    os.replace(tmp.name, cached)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
        except OSError:
            pass  # 디스크 캐시는 편의 기능이다
    return data


async def _book(fle_id: str, fle_sn: str) -> _Book:
    key = (fle_id, fle_sn)
    if key in _books and time.monotonic() - _books[key].loaded_at >= TTL.GUIDANCE:
        del _books[key]
    if key in _books:
        _books.move_to_end(key)
        return _books[key]
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        if key in _books:
            return _books[key]
        data = await _download(fle_id, fle_sn)
        try:
            book = await asyncio.to_thread(_Book, data)
        except Exception as exc:  # noqa: BLE001 — 손상된 PDF 는 해석 실패로 올린다
            cached = _cache_file(fle_id, fle_sn)
            if cached:
                try:
                    cached.unlink(missing_ok=True)
                except OSError:
                    pass
            raise NtsError(ErrorCode.PARSE_ERROR, f"집행기준 PDF 를 해석하지 못했습니다: {exc}") from exc
        _books[key] = book
        while len(_books) > _MAX_BOOKS_IN_MEMORY:
            _books.popitem(last=False)
        return book


async def fetch_item_text(
    *,
    fle_id: str,
    fle_sn: str,
    number: str,
    page: int,
    next_page: int | None,
    title: str | None = None,
) -> ItemText | None:
    """집행기준 조항 1건의 본문. 표지를 찾지 못하면 None.

    ``PdfReader`` 가 없으면 ``DETAIL_NOT_AVAILABLE`` 을 올린다 — 호출자는 PDF 주소와
    쪽 번호로 안내한다.
    """
    if PdfReader is None:
        raise NtsError(ErrorCode.DETAIL_NOT_AVAILABLE, PDF_MISSING)
    book = await _book(fle_id, fle_sn)
    last = (next_page if next_page and next_page >= page else page + _TAIL_PAGES) + 1
    for slack in (0, _PAGE_SLACK):
        first = page - slack
        try:
            pages = await asyncio.to_thread(book.pages, first, last + slack)
        except Exception as exc:
            raise NtsError(ErrorCode.PARSE_ERROR, "집행기준 PDF 쪽 텍스트를 추출하지 못했습니다.") from exc
        found = slice_item(pages, number, title=title)
        if found:
            return found
    return None
