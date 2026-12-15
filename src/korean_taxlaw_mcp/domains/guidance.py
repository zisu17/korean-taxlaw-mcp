"""국세청 행정 해석기준: 기본통칙 · 세법집행기준 · 고시 · 훈령.

세무 상담에서는 법조문과 과세관청의 집행기준을 함께 확인해야 한다. 이 자료는 법규가
아니므로 모든 결과에 ``authorityLevel: "nts_guidance"``를 붙여 층위를 구분한다.

액션 구조(실측)::

    ASISTD001MR01 {}                                 → 기본통칙 보유 법령 15개
    ASISTD001MR03 {ntstBscId}                        → 기본통칙 개정연도 목록
    ASISTD001MR02 {ntstBscId, rgtYr}                 → 기본통칙 조항 + 본문
    ASISTE001MR03 {ntstBscId, ntstPlcnBkId}          → 집행기준 연도 목록
    ASISTE001MR02 {ntstBscId, rgtYr}                 → 집행기준 조항 목차
    ASISTF001MR01 {ntarClCd, ntstSjtClCd:"All", …}   → 고시(01)·훈령(03)

기본통칙은 조항 본문(``ntstTextCntn``)이 함께 오지만 집행기준은 목차만 온다
(실측: 483건 전부 ``ntstTextCntn`` 공백). 집행기준 본문은 연도별 PDF 로만 배포된다.
목차 행의 ``srtOrdr`` 가 그 PDF 의 쪽 번호이고 연도 행에 PDF 식별자(``fleId``·``fleSn``)가
있으므로, 조항 본문은 :mod:`~korean_taxlaw_mcp.domains.execution_text` 가 해당 쪽에서
발췌한다. 이 모듈은 목차·조항번호·쪽·PDF 주소까지만 책임진다.

조항 수는 원본이 한 번에 전량 준다(실측: 법인세법 기본통칙 551건, 소득세법 381건).
여기서 임의로 잘라내지 않고 ``page``·``limit`` 으로 끝까지 넘길 수 있게 한다.
"""

from __future__ import annotations

import re
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from .. import olta_client
from ..action_client import call_action, get_client
from ..cache import TTL, cache
from ..config import NTS, NTS_ORIGIN, OLTA_ORIGIN
from ..errors import ErrorCode, NtsError, not_found, upstream
from ..olta_parse import parse_board_article, parse_board_rows, parse_total
from ..html_text import html_to_text, truncate
from ..model import AUTHORITY_LABEL, AuthorityLevel
from ..query import format_date
from ..rate_limit import upstream_limiter
from . import execution_text
from .special import attachment_url

GUIDANCE_LABEL: dict[str, str] = {
    "basic_ruling": "국세 기본통칙",
    "execution_standard": "세법집행기준",
    "notice": "국세청 고시",
    "directive": "국세청 훈령",
    "summary_table": "국세청 세목별 요약표",
    "local_standard_price": "지방세 시가표준액 자료",
}

_URL: dict[str, str] = {
    "basic_ruling": f"{NTS_ORIGIN}/st/USESTD001M.do",
    "execution_standard": f"{NTS_ORIGIN}/st/USESTE002M.do",
    "notice": f"{NTS_ORIGIN}/st/USESTF001M.do",
    "directive": f"{NTS_ORIGIN}/st/USESTG001M.do",
    "summary_table": f"{NTS_ORIGIN}/bg/USEBGG001M.do",
    "local_standard_price": (
        f"{OLTA_ORIGIN}/cop/bbs/selectBoardList.do?"
        "bbsId=BBSMSTR_000000000214&menuNo=12090100&upperMenuId=12090000"
    ),
}

#: 통칙·집행기준·고시·훈령과 성격이 다른 자료의 권위 설명.
_NOTE: dict[str, str] = {
    "summary_table": "국세청 세목별 요약표 (안내용 요약 — 법규 아님. 갱신일을 보고 법령·고시 원문과 대조)",
    "local_standard_price": (
        "한국지방세연구원 게시 자료 (행정안전부 고시문·일람표·업무요령 — 내용은 첨부 원문에 있음)"
    ),
}

#: 요약표·고시·훈령 본문의 기본 글자 한도. 가산세 요약표는 4만 자, 사무처리규정은 7만 자다.
DETAIL_TEXT_LIMIT = 6_000

EXECUTION_STANDARD_UNAVAILABLE = (
    "세법집행기준 목록에는 조항 본문이 없습니다(연도별 PDF 로만 배포). 조항 본문은 "
    "get_tax_guidance(kind='execution_standard') 로 1건씩 조회하세요. 본문을 추측하지 마세요."
)

#: 세법집행기준 대상 목록.
#:
#: 사이트는 이 목록을 정적 스크립트(``/js/common/common_st.js`` 의 ``exeBaseStttList``)에
#: 박아두고 있어 조회 액션이 없다. 그래서 실측값을 상수로 옮겨왔다.
#: ``ntstPlcnBkId`` 는 연도 목록 조회에 반드시 필요하다.
#:
#: 이 값은 사이트가 바꾼다(실측: 조세특례제한법의 ``ntstPlcnBkId`` 가 바뀌어 연도 목록이
#: 0건으로 왔다). 그래서 연도 목록이 비면 :func:`_refresh_books` 가 스크립트를 다시 읽는다.
EXECUTION_STANDARD_BOOKS: list[dict[str, str]] = [
    {"ntstBscId": "100000000000001586", "ntstPlcnBkId": "511100000000000001", "ntstNm": "국세기본법 집행기준"},
    {"ntstBscId": "100000000000001585", "ntstPlcnBkId": "511100000000000002", "ntstNm": "국세징수법 집행기준"},
    {"ntstBscId": "100000000000001563", "ntstPlcnBkId": "511100000000000003", "ntstNm": "법인세 집행기준"},
    {"ntstBscId": "100000000000000603", "ntstPlcnBkId": "511100000000000004", "ntstNm": "국제조세 집행기준"},
    {"ntstBscId": "100000000000001565", "ntstPlcnBkId": "511100000000000005", "ntstNm": "종합소득세 집행기준"},
    {"ntstBscId": "200000000000001565", "ntstPlcnBkId": "511100000000000006", "ntstNm": "양도소득세 집행기준"},
    {"ntstBscId": "100000000000009873", "ntstPlcnBkId": "511100000000000007", "ntstNm": "종합부동산세 집행기준"},
    {"ntstBscId": "100000000000001561", "ntstPlcnBkId": "511100000000000008", "ntstNm": "상속증여세 집행기준"},
    {"ntstBscId": "100000000000001570", "ntstPlcnBkId": "511100000000000009", "ntstNm": "개별소비세 집행기준"},
    {"ntstBscId": "100000000000001568", "ntstPlcnBkId": "511100000000000009", "ntstNm": "인지세 집행기준"},
    {"ntstBscId": "100000000000001566", "ntstPlcnBkId": "511100000000000009", "ntstNm": "주세 집행기준"},
    {"ntstBscId": "100000000000013931", "ntstPlcnBkId": "511100000000000009", "ntstNm": "주류면허법 집행기준"},
    {"ntstBscId": "100000000000000621", "ntstPlcnBkId": "511100000000000010", "ntstNm": "증권거래세 집행기준"},
    {"ntstBscId": "100000000000001571", "ntstPlcnBkId": "510000000000000448", "ntstNm": "부가가치세 집행기준"},
    {"ntstBscId": "100000000000001584", "ntstPlcnBkId": "510000000000000823", "ntstNm": "조세특례제한법 집행기준"},
]


def _norm(s: str) -> str:
    return re.sub(r"[\s「」]|및|의", "", s)


def _header(kind: str) -> dict[str, Any]:
    """모든 항목에 공통인 값은 응답 최상위에 **한 번만** 싣는다.

    이전에는 kind·authorityLevel·sourceUrl·citation 을 항목마다 반복해서
    40건 조회면 같은 문장이 40번 컨텍스트에 실렸다.
    """
    return {
        "kind": kind,
        "kindLabel": GUIDANCE_LABEL[kind],
        "authorityLevel": str(AuthorityLevel.NTS_GUIDANCE),
        "authorityNote": _NOTE.get(kind) or AUTHORITY_LABEL[AuthorityLevel.NTS_GUIDANCE],
        "sourceUrl": _URL[kind],
    }


async def list_basic_ruling_laws() -> list[dict[str, str]]:
    """기본통칙을 가진 법령 목록."""
    payload = await call_action("ASISTD001MR01", {}, ttl=TTL.STATIC)
    return [
        {"ntstBscId": str(r.get("ntstBscId")), "ntstNm": str(r.get("ntstNm") or "").strip()}
        for r in (payload or {}).get("bscExrDVOList") or []
    ]


def _pick(pool: list[dict[str, str]], law_name: str) -> dict[str, str]:
    """법령명으로 대상을 고른다. 별칭·부분일치를 허용한다."""
    needle = _norm(law_name)
    exact = next((x for x in pool if _norm(x["ntstNm"]) == needle), None)
    if exact:
        return exact
    partial = [
        x for x in pool if needle and (needle in _norm(x["ntstNm"]) or _norm(x["ntstNm"]) in needle)
    ]
    if partial:
        return partial[0]
    raise not_found(
        f"'{law_name}' 에 해당하는 대상을 찾지 못했습니다.",
        [f"조회 가능한 대상: {', '.join(x['ntstNm'] for x in pool)}"],
    )


#: 법령명 → 집행기준 발간물. 집행기준은 법령이 아니라 세목 단위로 묶여 이름이 다르다
#: ("법인세법" 의 집행기준은 "법인세 집행기준"). 키는 :func:`_norm` 을 거친 형태다.
_EXECUTION_BOOK_BY_LAW = {
    "법인세법": "법인세 집행기준",
    "부가가치세법": "부가가치세 집행기준",
    "상속세증여세법": "상속증여세 집행기준",
    "국제조세조정에관한법률": "국제조세 집행기준",
    "종합부동산세법": "종합부동산세 집행기준",
    "개별소비세법": "개별소비세 집행기준",
    "인지세법": "인지세 집행기준",
    "주세법": "주세 집행기준",
    "증권거래세법": "증권거래세 집행기준",
    "주류면허등에관한법률": "주류면허법 집행기준",
}
#: 소득세법은 집행기준이 둘로 나뉜다. 양도소득세 집행기준이 제88조~제118조를 맡는다(실측).
_TRANSFER_INCOME_ARTICLES = range(88, 119)


def resolve_execution_book(law_name: str, article: str | None = None) -> dict[str, str] | None:
    """법령명(또는 발간물 이름)과 조문으로 집행기준 발간물을 고른다. 못 고르면 None."""
    needle = _norm(law_name)
    if needle in ("소득세법", "소득세"):
        leading = re.match(r"\d+", normalize_article(article))
        if not leading:
            return None
        name = (
            "양도소득세 집행기준" if int(leading.group()) in _TRANSFER_INCOME_ARTICLES
            else "종합소득세 집행기준"
        )
    else:
        name = _EXECUTION_BOOK_BY_LAW.get(needle, law_name)
    try:
        return _pick(EXECUTION_STANDARD_BOOKS, name)
    except NtsError:
        return None


def _pick_book(law_name: str, article: str | None) -> dict[str, str]:
    book = resolve_execution_book(law_name, article)
    if book:
        return book
    if _norm(law_name) in ("소득세법", "소득세"):
        raise not_found(
            "소득세법의 집행기준은 '종합소득세 집행기준'과 '양도소득세 집행기준'으로 나뉩니다.",
            ["law_name 에 둘 중 하나를 지정하거나, article(조문)·조항번호를 함께 주세요."],
        )
    return _pick(EXECUTION_STANDARD_BOOKS, law_name)  # 대상 목록을 담은 NOT_FOUND 를 올린다


def _years(rows: list[dict[str, Any]]) -> list[str]:
    seen = {str(r.get("rgtYr") or "").strip() for r in rows}
    return sorted((y for y in seen if y), key=lambda y: -int(y))


#: 조항번호. 기본통칙은 "94-0…2", 집행기준은 "55의2-92의2-1"·"75~75의9-0-1" 꼴이다.
_ITEM_NUMBER = re.compile(r"^(\d[\d의\-…·.~∼ㆍ]*\d)(?=\s|【|$)")


def normalize_item_number(value: str | None) -> str:
    """조항번호 비교형. 말줄임표·가운뎃점·마침표를 하이픈으로 접는다.

    기본통칙 원문은 "94-0…2" 로 쓰지만 사용자는 "94-0-2"·"94-0...2" 로 적는다.
    """
    s = re.sub(r"\s+", "", str(value or ""))
    s = re.sub(r"(?:…|\.{2,}|·|ㆍ|\.)", "-", s).replace("∼", "~")
    return re.sub(r"-{2,}", "-", s).strip("-")


def normalize_article(value: str | None) -> str:
    """법 조문 표기 → 조항번호의 첫 마디. "제59조의2" → "59의2"."""
    return re.sub(r"[제조\s]", "", str(value or ""))


def _parse_items(rows: list[dict[str, Any]], *, with_page: bool = False) -> list[dict[str, Any]]:
    """조항 행 → ``{title, number?, itemId, text?, pdfPage?}``. 캐시에 실리는 값이므로
    호출자는 이 목록과 항목 dict 를 **변경하지 않고** 필터·슬라이스로만 써야 한다."""
    items: list[dict[str, Any]] = []
    for r in rows:
        title = re.sub(r"\s+", " ", str(r.get("ntstTextNm") or "")).strip()
        text = html_to_text(str(r.get("ntstTextCntn") or ""))
        entry: dict[str, Any] = {"title": title}
        numbered = _ITEM_NUMBER.match(title)
        if numbered and "-" in normalize_item_number(numbered.group(1)):
            entry["number"] = normalize_item_number(numbered.group(1))
        if r.get("ntstExrBaseSn"):
            entry["itemId"] = str(r["ntstExrBaseSn"])
        if text:
            entry["text"] = truncate(text).text
        if with_page and str(r.get("srtOrdr") or "").strip().isdigit():
            # 집행기준 목차의 정렬순서는 연도별 PDF 의 쪽 번호다(실측)
            entry["pdfPage"] = int(r["srtOrdr"])
        items.append(entry)
    return items


def _select(
    items: list[dict[str, Any]], *, query: str | None, article: str | None, search_text: bool
) -> list[dict[str, Any]]:
    """조항 필터. 검색어는 공백으로 나눈 낱말이 **모두** 들어 있어야 한다.

    조항번호를 넣으면("94-0-2") 번호로 먼저 맞춘다.
    """
    out = items
    wanted_article = normalize_article(article)
    if wanted_article:
        out = [i for i in out if i.get("number", "").split("-")[0] == wanted_article]
    needle = (query or "").strip()
    if not needle:
        return out
    as_number = normalize_item_number(needle)
    if re.fullmatch(r"\d[\d의~\-]*", as_number) and "-" in as_number:
        by_number = [i for i in out if i.get("number") == as_number]
        if by_number:
            return by_number
    terms = needle.split()

    def hit(item: dict[str, Any]) -> bool:
        haystack = item["title"] + (" " + item.get("text", "") if search_text else "")
        return all(term in haystack for term in terms)

    return [i for i in out if hit(i)]


def _window(items: list[dict[str, Any]], page: int, limit: int | None) -> dict[str, Any]:
    """전체 건수와 이번에 반환한 범위를 함께 밝힌다 — 잘린 목록을 전부로 오해하지 않게."""
    total = len(items)
    if limit is None:
        return {"total": total, "items": items}
    page = max(1, page)
    limit = max(1, limit)
    window = items[(page - 1) * limit: page * limit]
    return {
        "total": total,
        "page": page,
        "limit": limit,
        "hasMore": page * limit < total,
        "items": window,
    }


async def get_basic_rulings(
    *,
    law_name: str,
    revision_year: str | None = None,
    query: str | None = None,
    article: str | None = None,
    page: int = 1,
    limit: int | None = 40,
) -> dict[str, Any]:
    """기본통칙 조회. 연도를 생략하면 가장 최근 개정연도를 쓴다.

    ``limit=None`` 이면 조건에 맞는 조항 전부를 돌려준다(조항 1건을 고르는 호출용).
    """
    law = _pick(await list_basic_ruling_laws(), law_name)

    years_payload = await call_action(
        "ASISTD001MR03", {"ntstBscId": law["ntstBscId"]}, ttl=TTL.GUIDANCE
    )
    available = _years((years_payload or {}).get("bscExrDVOList") or [])
    if not available:
        raise not_found(f"'{law['ntstNm']}' 의 기본통칙 개정연도 목록이 비어 있습니다.")
    if revision_year and revision_year not in available:
        raise not_found(
            f"'{law['ntstNm']}' 기본통칙에 {revision_year}년 개정본이 없습니다.",
            [f"가능한 연도: {', '.join(available)}"],
        )
    year = revision_year or available[0]

    # 조항 수백 건의 HTML→텍스트 변환은 싸지 않다. HTTP 응답은 call_action 이
    # 캐시하지만 파싱은 호출마다 반복됐으므로, **파싱 결과**를 같은 TTL 로 캐시한다.
    # get_tax_guidance 처럼 전체를 받아 1건만 고르는 호출이 반복돼도 재파싱하지 않는다.
    async def produce() -> list[dict[str, Any]]:
        payload = await call_action(
            "ASISTD001MR02", {"ntstBscId": law["ntstBscId"], "rgtYr": year}, ttl=TTL.GUIDANCE
        )
        return _parse_items((payload or {}).get("bscExrDVOList") or [])

    items = await cache.wrap(
        f"parsed:basic_ruling:{law['ntstBscId']}:{year}", TTL.GUIDANCE, produce
    )

    items = _select(items, query=query, article=article, search_text=True)

    return {
        **_header("basic_ruling"),
        "lawName": law["ntstNm"],
        "revisionYear": year,
        "availableYears": available,
        **_window(items, page, limit),
    }


_BOOK_ENTRY = re.compile(
    r"ntstBscId\s*:\s*[\"'](\d+)[\"']\s*,\s*ntstPlcnBkId\s*:\s*[\"'](\d+)[\"']\s*,"
    r"\s*ntstNm\s*:\s*[\"']([^\"']+)[\"']"
)


async def _refresh_books() -> list[dict[str, str]]:
    """사이트 스크립트에서 집행기준 대상 목록을 다시 읽는다. 실패하면 빈 목록."""

    async def produce() -> list[dict[str, str]]:
        if not upstream_limiter.take(1).ok:
            return []
        try:
            client = await get_client()
            response = await client.get(
                f"{NTS_ORIGIN}/js/common/common_st.js",
                headers={"referer": _URL["execution_standard"], "accept": "*/*"},
            )
            script = response.text if response.status_code == 200 else ""
        except Exception:  # noqa: BLE001 — 보조 경로다. 실패해도 상수로 계속 간다.
            return []
        start = script.find("exeBaseStttList")
        if start < 0:
            return []
        block = script[start: script.find("];", start) + 1 or None]
        return [
            {"ntstBscId": a, "ntstPlcnBkId": b, "ntstNm": name.strip()}
            for a, b, name in _BOOK_ENTRY.findall(block)
        ]

    return await cache.wrap("execution_standard:books", TTL.STATIC, produce)


async def _year_rows(book: dict[str, str]) -> list[dict[str, Any]]:
    payload = await call_action(
        "ASISTE001MR03",
        {"ntstBscId": book["ntstBscId"], "ntstPlcnBkId": book["ntstPlcnBkId"]},
        ttl=TTL.GUIDANCE,
    )
    return (payload or {}).get("exeBaseDVOList") or []


async def printed_alias(
    items: list[dict[str, Any]], pdf: dict[str, Any] | None, number: str,
) -> dict[str, Any] | None:
    """목차에서 ‘의’가 빠진 후보를 찾고 같은 판의 실제 표지와 제목으로 검증한다."""
    if not pdf or not re.fullmatch(r"[\d의~-]+-\d+의\d+", number):
        return None
    prefix, suffix = number.rsplit("-", 1)
    target = prefix + "-" + suffix.replace("의", "")
    candidates = [i for i in items if i.get("number") == target and i.get("pdfPage")]
    if len(candidates) != 1:
        return None
    item = candidates[0]
    page = item["pdfPage"]
    title = item["title"].partition(" ")[2].strip()
    if not title:
        return None
    # 목차 번호로 추출했을 때 제목으로만 보완된 경우 printed_number가 설정된다.
    got = await execution_text.fetch_item_text(
        fle_id=pdf["fleId"], fle_sn=pdf["fleSn"], page=page, next_page=page,
        number=target, title=title,
    )
    if got and got.start_page == page and got.printed_number == number:
        return {**item, "numberInPdf": number}
    return None


async def get_execution_standards(
    *,
    law_name: str,
    revision_year: str | None = None,
    query: str | None = None,
    article: str | None = None,
    article_hint: str | None = None,
    page: int = 1,
    limit: int | None = 60,
) -> dict[str, Any]:
    """세법집행기준 목차 조회. 조항 본문은 ``execution_text`` 가 PDF 에서 발췌한다.

    ``article_hint`` 는 목록을 거르지 않고 발간물을 고르는 데만 쓴다(소득세법 → 종합/양도).
    """
    # 조항번호로 찾는 경우 번호의 첫 마디가 조문이다 — 발간물을 고르는 단서로 쓴다
    numbered = re.match(r"\d[\d의]*(?=-)", normalize_item_number(query))
    book = _pick_book(
        law_name, article or article_hint or (numbered.group() if numbered else None)
    )

    year_rows = await _year_rows(book)
    if not _years(year_rows):
        # 상수의 발간물 식별자가 낡았을 수 있다. 사이트 스크립트의 현재값으로 한 번 더 본다.
        current = next(
            (b for b in await _refresh_books() if b["ntstBscId"] == book["ntstBscId"]), None
        )
        if current and current["ntstPlcnBkId"] != book["ntstPlcnBkId"]:
            book = current
            year_rows = await _year_rows(book)
    available = _years(year_rows)
    if not available:
        raise not_found(f"'{book['ntstNm']}' 의 개정연도 목록이 비어 있습니다.")
    if revision_year and revision_year not in available:
        raise not_found(
            f"'{book['ntstNm']}' 에 {revision_year}년 판이 없습니다.",
            [f"가능한 연도: {', '.join(available)}"],
        )
    year = revision_year or available[0]

    async def produce() -> list[dict[str, Any]]:
        payload = await call_action(
            "ASISTE001MR02", {"ntstBscId": book["ntstBscId"], "rgtYr": year}, ttl=TTL.GUIDANCE
        )
        return _parse_items((payload or {}).get("exeBaseDVOList") or [], with_page=True)

    all_items = await cache.wrap(
        f"parsed:execution_standard:{book['ntstBscId']}:{year}", TTL.GUIDANCE, produce
    )
    items = _select(all_items, query=query, article=article, search_text=False)
    window = _window(items, page, limit)

    out: dict[str, Any] = {
        **_header("execution_standard"),
        "lawName": book["ntstNm"],
        "revisionYear": year,
        "availableYears": available,
        **window,
    }
    # 해당 연도판 PDF. 조항 본문 발췌와 원문 확인의 출처다.
    edition = next((r for r in year_rows if str(r.get("rgtYr") or "").strip() == year), None)
    if edition and edition.get("fleId") and edition.get("fleSn") is not None:
        out["pdf"] = {
            "url": attachment_url(str(edition["fleId"]), str(edition["fleSn"])),
            "fleId": str(edition["fleId"]),
            "fleSn": str(edition["fleSn"]),
            "publishedDate": format_date(edition.get("plcnDt")),
            "pageNote": "items[].pdfPage 는 이 PDF 의 쪽 번호입니다.",
        }
    if not items and query and out.get("pdf"):
        alias = await printed_alias(all_items, out["pdf"], normalize_item_number(query))
        if alias and (not article or alias["number"].split("-")[0] == normalize_article(article)):
            window = _window([alias], page, limit)
            out.update(window)
    # 본문 부재 사유는 항목마다 반복하지 않고 응답에 한 번만 싣는다.
    # 최종 반환 items 기준으로 판단해야 '필터 결과가 전부 본문 없음' 인 경우를 놓치지 않는다.
    if any("text" not in i for i in window["items"]):
        out["textUnavailableReason"] = EXECUTION_STANDARD_UNAVAILABLE
    return out



async def get_notices_or_directives(
    *, kind: str, query: str | None = None, page: int = 1, limit: int = 20
) -> dict[str, Any]:
    """고시·훈령 목록. 키워드는 사이트가 서버측에서 처리한다."""
    page = max(1, page)
    limit = min(100, max(1, limit))

    payload = await call_action(
        "ASISTF001MR01",
        {
            "ntarClCd": "01" if kind == "notice" else "03",
            # 'All' 을 빼면 목록이 0건으로 온다(실측). 사이트가 초기화 시 넣는 값이다.
            "ntstSjtClCd": "All",
            "searchKeyword": query or "",
            "pageIndex": page,
            "recordCountPerPage": limit,
        },
        referer=_URL[kind],
        ttl=TTL.GUIDANCE,
    )

    items: list[dict[str, Any]] = []
    for r in (payload or {}).get("notcFeldDVOList") or []:
        entry: dict[str, Any] = {"title": str(r.get("ntarNm") or "").strip()}
        if r.get("ntarBscId"):
            entry["noticeId"] = str(r["ntarBscId"])
        promulgated = format_date(r.get("ntarPmgDt"))
        if promulgated:
            entry["promulgationDate"] = promulgated
        if r.get("ntstJrsdDnoNm"):
            entry["jurisdiction"] = str(r["ntstJrsdDnoNm"]).strip()
        if r.get("ntstSjtClNm"):
            entry["taxSubject"] = str(r["ntstSjtClNm"]).strip()
        items.append(entry)

    return {
        **_header(kind),
        "total": int((payload or {}).get("recordCount") or 0),
        "page": page,
        "limit": limit,
        "items": items,
    }


async def search_guidance(
    *,
    kind: str,
    law_name: str | None = None,
    revision_year: str | None = None,
    query: str | None = None,
    article: str | None = None,
    page: int = 1,
    limit: int | None = None,
) -> dict[str, Any]:
    """통합 진입점 — 도구 층이 kind 만 넘기면 알맞은 조회로 보낸다."""
    if kind in ("notice", "directive"):
        return await get_notices_or_directives(
            kind=kind, query=query, page=page, limit=limit or 20
        )
    if kind in _LISTS:
        pool = await _LISTS[kind]()
        terms = (query or "").split()
        hits = [i for i in pool if all(t in f"{i.get('group', '')} {i['title']}" for t in terms)]
        return {**_header(kind), **_window(hits, page, limit or 20)}
    if not law_name:
        pool = (
            await list_basic_ruling_laws()
            if kind == "basic_ruling"
            else EXECUTION_STANDARD_BOOKS
        )
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"{GUIDANCE_LABEL[kind]} 조회에는 lawName 이 필요합니다.",
            hints=[f"조회 가능한 대상: {', '.join(x['ntstNm'] for x in pool)}"],
        )
    if kind == "basic_ruling":
        return await get_basic_rulings(
            law_name=law_name, revision_year=revision_year, query=query, article=article,
            page=page, limit=limit or 40,
        )
    return await get_execution_standards(
        law_name=law_name, revision_year=revision_year, query=query, article=article,
        page=page, limit=limit or 60,
    )


# ─── 고시·훈령 1건: 발령 연혁과 본문 ─────────────────────────────────────────

def _as_of(value: str | None) -> str | None:
    """'2022' → '20221231', '2022-03-01' → '20220301'. 그 날짜까지 발령된 것 중 최신을 고른다."""
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    return digits + "1231" if len(digits) == 4 else digits


async def get_notice(
    *, kind: str, notice_id: str, as_of: str | None = None,
    number: str | None = None, title: str | None = None, body_limit: int | None = None,
) -> dict[str, Any]:
    """고시·훈령 1건의 발령 연혁과 고른 발령본의 본문·첨부.

    고시는 본문이 대부분 첨부 고시문에만 있다(실측 표본 14건 전부 첨부, 글 200자 초과는 4건).
    훈령은 조문 단위 글이 길어(법인세 사무처리규정 249조각·7만 자) 한도를 넘으면 본문 대신
    조문 목차를 주고 ``number``·``title`` 로 조문을 고르게 한다.
    """
    history = (await call_action(
        "ASISTA011PR03",
        {"ntarBscId": notice_id, "ntarClCd": "01" if kind == "notice" else "03"},
        referer=_URL[kind], ttl=TTL.GUIDANCE,
    ) or {}).get("ntarHsryInqrCtlDVOList") or []
    history = sorted(history, key=lambda r: str(r.get("ntarPmgDt") or ""), reverse=True)
    if not history:
        raise not_found(
            f"{GUIDANCE_LABEL[kind]} '{notice_id}' 의 발령 연혁이 없습니다.",
            ["item_id 는 search_tax_guidance 결과의 noticeId 입니다. kind 가 맞는지도 확인하세요."],
        )
    cutoff = _as_of(as_of)
    chosen = next((r for r in history if not cutoff or str(r.get("ntarPmgDt") or "") <= cutoff), None)
    if not chosen:
        raise not_found(
            f"{as_of} 까지 발령된 판이 없습니다.",
            [f"가장 이른 발령일: {format_date(history[-1].get('ntarPmgDt'))}"],
        )

    rows = (await call_action(
        "ASISTA011PR02",
        {"ntarBscId": notice_id, "ntarBrkdId": chosen["ntarBrkdId"]},
        referer=_URL[kind], ttl=TTL.DETAIL,
    ) or {}).get("mndtAmstRuleDetailDVOList") or []

    def revision(r: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in {
            "promulgationNumber": str(r.get("ntarPmgNo") or "").strip(),
            "promulgationDate": format_date(r.get("ntarPmgDt")),
            "enforcementDate": format_date(r.get("ntarEnfrDt")),
        }.items() if v}

    out: dict[str, Any] = {
        **_header(kind),
        "noticeId": notice_id,
        "title": next((str(r["ntarNm"]).strip() for r in rows if r.get("ntarNm")), None),
        "revision": revision(chosen),
        "history": [revision(r) for r in history],
    }
    names = [str(r.get("ntarTextNm") or "").strip() for r in rows]
    wanted = [w.replace(" ", "") for w in (number, title) if w]
    picked = [r for r, name in zip(rows, names, strict=True)
              if all(w in name.replace(" ", "") for w in wanted)] if wanted else rows
    if wanted and not picked:
        raise not_found(
            f"'{number or title}' 에 맞는 조문이 없습니다.",
            ["number·title 없이 호출하면 조문 목차(articles)를 받습니다."],
        )
    text = "\n".join(filter(None, (html_to_text(r.get("ntarTextCntn")) for r in picked)))
    limit = body_limit or DETAIL_TEXT_LIMIT
    if text and (wanted or len(text) <= limit):
        cut = truncate(text, limit)
        out["text"] = cut.text
        if cut.truncated:
            out["textTruncated"] = True
    elif text:
        out["articles"] = [n for n in names if n]
        out["textLength"] = len(text)
        out["textNote"] = "본문이 길어 목차만 실었습니다. number(예: '제12조') 또는 title 로 조문을 고르세요."
    file = next((r for r in rows if r.get("fleId")), None)
    if file:
        out["attachment"] = {"url": attachment_url(str(file["fleId"]), file.get("fleSn") or 0)}
        if not text:
            out["textNote"] = "본문이 첨부 고시문에만 있습니다. 내용을 추측하지 말고 attachment.url 원문을 확인하세요."
    return {k: v for k, v in out.items() if v}


# ─── 세목별 요약표 (고시이자율·세율·가산세) ──────────────────────────────────

_SUMMARY_GROUP = re.compile(r"<option value=[\"'](\d{2}00)[\"'][^>]*>([^<]+)</option>")
_SUMMARY_OPTION = re.compile(r"\.val\('(\d{4})'\)\.text\('([^']+)'\)")
_CAPTION = re.compile(r"<caption\b.*?</caption>", re.S | re.I)
_SCROLL_HINT = "테이블을 가로로 스크롤 해주세요."
_ROW = re.compile(r"<tr\b.*?</tr>", re.S | re.I)
_BREAK = re.compile(r"\s*(?:<br\s*/?>|\n)\s*", re.I)


async def _nts_page(path: str) -> httpx.Response:
    """국세청 정적 화면 GET. 200 이 아니면 원천 오류다 — 자료가 없다는 뜻이 아니다."""
    verdict = upstream_limiter.take(1)
    if not verdict.ok:
        raise NtsError(
            ErrorCode.RATE_LIMITED, f"요청 한도 초과: {verdict.retry_after_sec}초 후 재시도하세요.",
            detail={"retryAfterSec": verdict.retry_after_sec},
        )
    try:
        client = await get_client()
        response = await client.get(
            f"{NTS_ORIGIN}{path}", headers={"referer": _URL["summary_table"], "accept": "text/html,*/*"}
        )
    except httpx.TimeoutException:
        raise NtsError(ErrorCode.TIMEOUT, f"국세법령정보시스템 시간 초과 ({NTS.timeout_seconds}s, {path}).")
    except httpx.HTTPError as exc:
        raise upstream(f"국세법령정보시스템 요청 실패 ({path}): {exc}", path=path)
    if response.status_code != 200 or not response.text.strip():
        raise upstream(f"국세법령정보시스템 HTTP {response.status_code}", path=path, status=response.status_code)
    return response


async def list_summary_tables() -> list[dict[str, Any]]:
    """요약표 목록. 화면이 스크립트에 박아 둔 선택지를 읽는다(실측 39종)."""

    async def produce() -> list[dict[str, Any]]:
        page = (await _nts_page("/bg/USEBGG001M.do")).text
        groups = dict(_SUMMARY_GROUP.findall(page))
        tables = dict(_SUMMARY_OPTION.findall(page))
        if not tables:
            raise NtsError(ErrorCode.PARSE_ERROR, "세목별 요약표 목록을 화면에서 읽지 못했습니다.")
        return [
            {"itemId": code, "group": groups.get(code[:2] + "00", "").strip(), "title": name.strip()}
            for code, name in sorted(tables.items())
        ]

    return await cache.wrap("summary_table:list", TTL.STATIC, produce)


async def get_summary_table(
    *, item_id: str | None = None, title: str | None = None, body_limit: int | None = None
) -> dict[str, Any]:
    tables = await list_summary_tables()
    wanted = (title or "").replace(" ", "")
    matches = [t for t in tables if t["itemId"] == item_id] if item_id else [
        t for t in tables if wanted in f"{t['group']}{t['title']}".replace(" ", "")
    ]
    if not matches:
        raise not_found(
            f"요약표 '{item_id or title}' 가 목록에 없습니다.",
            ["search_tax_guidance(kind='summary_table') 로 목록(39종)을 확인하세요."],
        )
    table = matches[0]
    path = f"/html/U_{table['itemId']}.html"

    async def produce() -> dict[str, Any]:
        response = await _nts_page(path)
        # 원문은 칸마다 줄을 바꿔 적는다. 한 행을 한 줄로 모아야 칸 구분이 살아남는다.
        rows = _ROW.sub(lambda m: _BREAK.sub(" ", m.group(0)), _CAPTION.sub("", response.text))
        text = html_to_text(rows, cell_sep=" | ")
        lines = [re.sub(r"\s*\|$", "", line) for line in text.split("\n") if line != _SCROLL_HINT]
        modified = response.headers.get("last-modified")
        return {
            "text": "\n".join(lines),
            "lastModified": parsedate_to_datetime(modified).date().isoformat() if modified else None,
        }

    got = await cache.wrap(f"summary_table:{table['itemId']}", TTL.GUIDANCE, produce)
    cut = truncate(got["text"], body_limit or DETAIL_TEXT_LIMIT)
    out: dict[str, Any] = {
        **_header("summary_table"),
        "item": table,
        "lastModified": got["lastModified"],
        "tableUrl": f"{NTS_ORIGIN}{path}",
        "text": cut.text,
    }
    if cut.truncated:
        out["textTruncated"] = True
    if len(matches) > 1:
        out["otherMatches"] = [f"{t['itemId']} {t['title']}" for t in matches[1:6]]
    return {k: v for k, v in out.items() if v}


# ─── 지방세 시가표준액 게시 자료 ─────────────────────────────────────────────

async def list_standard_prices() -> list[dict[str, Any]]:
    """게시판 전체 목록(실측 50건, 한 해 5건쯤 늘어난다). 검색·쪽 나눔은 받아 온 목록에서 한다.

    ponytail: 수백 건이 되면 원천 검색(searchWrd)으로 바꾼다. 지금은 2회 요청으로 전부 받는다.
    """

    async def produce() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for page in range(1, 11):
            html = await olta_client.board_list_html(page)
            total, got = parse_total(html), parse_board_rows(html)
            if total and not got and not rows:
                raise NtsError(ErrorCode.PARSE_ERROR, "시가표준액 게시판 목록을 읽지 못했습니다.")
            rows.extend(got)
            if not got or len(rows) >= total:
                break
        return rows

    return await cache.wrap("olta:board:all", TTL.GUIDANCE, produce)


async def get_standard_price(*, item_id: str, body_limit: int | None = None) -> dict[str, Any]:
    if not item_id.isdigit():
        raise NtsError(ErrorCode.INVALID_INPUT, f"item_id 형식이 아닙니다: {item_id}",
                       hints=["search_tax_guidance(kind='local_standard_price') 결과의 itemId 입니다."])
    article = parse_board_article(await olta_client.board_article_html(item_id, ttl=TTL.DETAIL))
    if not article:
        raise not_found(f"시가표준액 게시글 {item_id} 를 찾지 못했습니다.",
                        ["search_tax_guidance(kind='local_standard_price') 결과의 itemId 인지 확인하세요."])
    files = [
        {"name": f["name"], "url": olta_client.board_file_url(f["fileId"], f["fileSn"])}
        for f in article["files"]
    ]
    out = {
        **_header("local_standard_price"),
        "sourceUrl": olta_client.board_article_url(item_id),
        "item": {"itemId": item_id, "title": article["title"], "postedDate": article["postedDate"]},
        "text": truncate(str(article["text"]), body_limit or DETAIL_TEXT_LIMIT).text,
        "attachments": files,
        "textNote": "수치는 첨부 파일에 있습니다. 내용을 추측하지 말고 attachments 원문을 확인하세요." if files else None,
    }
    return {k: v for k, v in out.items() if v}


#: 한 번에 전부 받아 이 서버에서 거르는 목록형 자료.
_LISTS = {"summary_table": list_summary_tables, "local_standard_price": list_standard_prices}
