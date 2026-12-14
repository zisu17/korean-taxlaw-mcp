"""기본통칙·세법집행기준의 조항 탐색과 집행기준 본문 발췌.

여기서 지키는 계약:

1. 조항 목록을 임의로 자르지 않는다 — 전체 건수를 밝히고 끝까지 넘길 수 있다
   (법인세법 기본통칙은 551건이라 앞의 300건만 보면 뒤 조항은 '없음'이 된다).
2. 조항번호·법 조문으로 찾을 수 있다.
3. 집행기준 본문은 PDF 의 해당 조항만 발췌한다. 발췌하지 못하면 사유를 밝히고
   본문을 만들지 않는다 — 옆 조항의 문장을 섞어 내놓지 않는다.
"""

from __future__ import annotations

from copy import deepcopy

import httpx
import pytest
import respx

from korean_taxlaw_mcp.config import NTS_ORIGIN
from korean_taxlaw_mcp.domains import execution_text, guidance
from korean_taxlaw_mcp.domains.execution_text import _reflow, slice_item
from korean_taxlaw_mcp.domains.guidance import (
    _parse_items,
    normalize_article,
    normalize_item_number,
    resolve_execution_book,
)
from korean_taxlaw_mcp.errors import ErrorCode, NtsError

from .conftest import load, requires_fixtures
from .test_tools import call, upstream  # noqa: F401 — upstream 은 pytest fixture

pytestmark = requires_fixtures

EXEC_BOOK = "상속증여세 집행기준"
FLE_ID, FLE_SN = "300000000001103854", "953420"


# ─── 조항번호 ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("written", "normalized"),
    [
        ("94-0…2", "94-0-2"),
        ("94-0...2", "94-0-2"),
        ("94-0-2", "94-0-2"),
        (" 2-0-1 ", "2-0-1"),
        ("59의2-119의2…1", "59의2-119의2-1"),
        ("75∼75의9-0-1", "75~75의9-0-1"),
        ("1-1·1", "1-1-1"),
    ],
)
def test_item_numbers_compare_equal_across_notations(written: str, normalized: str) -> None:
    assert normalize_item_number(written) == normalized


@pytest.mark.parametrize(("written", "article"), [("제59조의2", "59의2"), ("59의2", "59의2"), ("제 94 조", "94")])
def test_article_is_the_first_segment_of_an_item_number(written: str, article: str) -> None:
    assert normalize_article(written) == article


def test_numbered_items_carry_a_number_and_headings_do_not() -> None:
    items = _parse_items(load("guidance_basic_ruling_items")["bscExrDVOList"])

    heading = next(i for i in items if i["title"].startswith("제1장"))
    assert "number" not in heading
    first = next(i for i in items if i["title"].startswith("1-1…1"))
    assert first["number"] == "1-1-1"


# ─── 기본통칙: 300건 너머 ─────────────────────────────────────────────────────

def _large_basic_ruling_payload(copies: int = 3) -> dict:
    """실제 fixture 행(156건)을 조문번호만 바꿔 이어 붙인다 — 300건을 넘는 법령의 재현.

    둘째 묶음부터 조문번호에 200·400 을 더해 번호가 겹치지 않게 한다.
    """
    base = load("guidance_basic_ruling_items")
    payload = deepcopy(base)
    rows: list[dict] = []
    for copy in range(copies):
        for row in base["bscExrDVOList"]:
            clone = dict(row)
            if copy:
                head, _, tail = str(row["ntstTextNm"]).partition("-")
                if head.strip().isdigit():
                    clone["ntstTextNm"] = f"{int(head) + 200 * copy}-{tail}"
                clone["ntstExrBaseSn"] = f"{row.get('ntstExrBaseSn')}{copy}"
            rows.append(clone)
    payload["bscExrDVOList"] = rows
    return payload


async def test_basic_rulings_page_past_the_first_300(upstream) -> None:
    upstream.action_payload["ASISTD001MR02"] = _large_basic_ruling_payload()
    args = {"kind": "basic_ruling", "law_name": "상속세 및 증여세법", "limit": 50}

    label, seventh = await call("search_tax_guidance", {**args, "page": 7})

    assert label == "OK"
    assert seventh["total"] == 468
    assert (seventh["page"], seventh["limit"], seventh["hasMore"]) == (7, 50, True)
    assert len(seventh["items"]) == 50

    _, first = await call("search_tax_guidance", {**args, "page": 1})
    assert {i["itemId"] for i in first["items"]}.isdisjoint(i["itemId"] for i in seventh["items"])

    _, last = await call("search_tax_guidance", {**args, "page": 10})
    assert len(last["items"]) == 18 and last["hasMore"] is False

    label, beyond = await call("search_tax_guidance", {**args, "page": 11})
    assert label == "NOT_FOUND"
    assert "468" in beyond["error"]["message"]


async def test_an_item_past_the_300th_is_reachable_by_number(upstream) -> None:
    """앞의 300건만 받던 때에는 뒤 조항을 '없음'으로 답했다."""
    upstream.action_payload["ASISTD001MR02"] = _large_basic_ruling_payload()
    items = _parse_items(upstream.action_payload["ASISTD001MR02"]["bscExrDVOList"])
    # 401번째 이후에서 조문번호가 숫자뿐인(= 묶음마다 번호가 달라진) 조항을 고른다
    target = next(i for i in items[400:] if i.get("number", "").split("-")[0].isdigit())
    assert items.index(target) >= 400

    label, data = await call(
        "get_tax_guidance",
        {"kind": "basic_ruling", "law_name": "상속세 및 증여세법", "number": target["number"]},
    )

    assert label == "OK"
    assert data["item"]["itemId"] == target["itemId"]
    assert data["item"]["text"]
    assert data["authorityLevel"] == "nts_guidance"


async def test_basic_rulings_filter_by_article_number_and_words(upstream) -> None:
    base = {"kind": "basic_ruling", "law_name": "상속세 및 증여세법"}

    _, by_article = await call("search_tax_guidance", {**base, "article": "제2조"})
    assert by_article["items"]
    assert all(i["number"].split("-")[0] == "2" for i in by_article["items"])

    _, by_number = await call("search_tax_guidance", {**base, "query": "2-0…1"})
    assert [i["number"] for i in by_number["items"]] == ["2-0-1"]

    # 공백으로 나눈 낱말은 모두 들어 있어야 한다
    _, both = await call("search_tax_guidance", {**base, "query": "상속재산 범위"})
    assert both["items"]
    assert all("상속재산" in i["title"] + i.get("text", "") for i in both["items"])
    assert all("범위" in i["title"] + i.get("text", "") for i in both["items"])
    _, one = await call("search_tax_guidance", {**base, "query": "상속재산"})
    assert both["total"] < one["total"]


async def test_title_lookup_reports_other_matches(upstream) -> None:
    label, data = await call(
        "get_tax_guidance",
        {"kind": "basic_ruling", "law_name": "상속세 및 증여세법", "title": "상속재산"},
    )

    assert label == "OK"
    assert "상속재산" in data["item"]["title"]
    assert data["otherMatches"]  # 첫 건만 주되 더 있음을 알린다


async def test_article_filter_is_rejected_for_notices(upstream) -> None:
    label, _ = await call("search_tax_guidance", {"kind": "notice", "article": "제2조"})
    assert label == "INVALID_INPUT"


# ─── 집행기준: 발간물 고르기 ──────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("law", "article", "book"),
    [
        ("법인세법", None, "법인세 집행기준"),
        ("부가가치세법", None, "부가가치세 집행기준"),
        ("상속세 및 증여세법", None, "상속증여세 집행기준"),
        ("국제조세조정에 관한 법률", None, "국제조세 집행기준"),
        ("조세특례제한법", None, "조세특례제한법 집행기준"),
        ("국세기본법", None, "국세기본법 집행기준"),
        ("법인세 집행기준", None, "법인세 집행기준"),
        ("소득세법", "제59조의2", "종합소득세 집행기준"),
        ("소득세법", "제94조", "양도소득세 집행기준"),
        ("소득세법", "118의2", "양도소득세 집행기준"),
        ("소득세법", "제119조", "종합소득세 집행기준"),
    ],
)
def test_law_name_resolves_to_its_execution_standard_book(law: str, article: str | None, book: str) -> None:
    assert resolve_execution_book(law, article)["ntstNm"] == book


def test_income_tax_law_without_an_article_is_ambiguous() -> None:
    assert resolve_execution_book("소득세법") is None


async def test_ambiguous_income_tax_book_is_explained(upstream) -> None:
    label, data = await call(
        "search_tax_guidance", {"kind": "execution_standard", "law_name": "소득세법"}
    )

    assert label == "NOT_FOUND"
    assert "종합소득세 집행기준" in data["error"]["message"]
    assert "양도소득세 집행기준" in data["error"]["message"]


async def test_stale_book_id_is_refreshed_from_the_site_script(monkeypatch) -> None:
    """발간물 식별자는 사이트가 바꾼다. 연도 목록이 비면 스크립트의 현재값으로 다시 본다."""
    years = load("guidance_exec_years")["exeBaseDVOList"]
    asked: list[str] = []

    async def year_rows(book: dict) -> list[dict]:
        asked.append(book["ntstPlcnBkId"])
        return years if book["ntstPlcnBkId"] == "NEW" else []

    async def refreshed() -> list[dict]:
        return [{"ntstBscId": "100000000000001561", "ntstPlcnBkId": "NEW", "ntstNm": EXEC_BOOK}]

    async def items(*_args, **_kwargs) -> dict:
        return load("guidance_exec_items")

    monkeypatch.setattr(guidance, "_year_rows", year_rows)
    monkeypatch.setattr(guidance, "_refresh_books", refreshed)
    monkeypatch.setattr(guidance, "call_action", items)

    result = await guidance.get_execution_standards(law_name=EXEC_BOOK, limit=3)

    assert asked == ["511100000000000008", "NEW"]
    assert result["revisionYear"] == "2024" and len(result["items"]) == 3


async def test_book_list_is_parsed_from_the_site_script() -> None:
    script = """var Biz = {};
    Biz.exeBaseStttList = [
        {ntstBscId : "100000000000001563", ntstPlcnBkId : '511100000000000003',  ntstNm : '법인세 집행기준'},
        {ntstBscId : "100000000000004920", ntstPlcnBkId : '510000000000000823',  ntstNm : '조세특례제한법 집행기준'}
    ];
    Biz.other = [{ntstBscId : "9", ntstPlcnBkId : '9', ntstNm : '다른 목록'}];"""
    with respx.mock(assert_all_called=True) as mock:
        mock.get(f"{NTS_ORIGIN}/js/common/common_st.js").mock(return_value=httpx.Response(200, text=script))
        books = await guidance._refresh_books()

    assert [b["ntstNm"] for b in books] == ["법인세 집행기준", "조세특례제한법 집행기준"]
    assert books[1]["ntstPlcnBkId"] == "510000000000000823"


async def test_unreachable_site_script_falls_back_to_constants() -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.get(f"{NTS_ORIGIN}/js/common/common_st.js").mock(return_value=httpx.Response(503))
        assert await guidance._refresh_books() == []


# ─── 집행기준: 목차 ───────────────────────────────────────────────────────────

async def test_execution_standard_list_points_into_the_pdf(upstream) -> None:
    label, data = await call(
        "search_tax_guidance",
        {"kind": "execution_standard", "law_name": "상속세 및 증여세법", "article": "2"},
    )

    assert label == "OK"
    assert data["lawName"] == EXEC_BOOK
    assert [i["number"] for i in data["items"]][:2] == ["2-0-1", "2-0-2"]
    assert data["items"][0]["pdfPage"] == 23
    assert data["pdf"]["url"].endswith(f"fleId={FLE_ID}&fleSn={FLE_SN}")
    assert data["pdf"]["publishedDate"] == "2024-10-31"
    assert set(data["pdf"]) == {"url", "publishedDate", "pageNote"}
    # 목록에는 본문이 없다 — 어디서 받는지 알려 준다
    assert "get_tax_guidance" in data["textUnavailableReason"]


# ─── 집행기준: PDF 본문 발췌 (순수 함수) ──────────────────────────────────────

def _pages(first: int, last: int) -> list[tuple[int, str]]:
    stored = load("guidance_exec_pdf_pages")["pages"]
    return [(n, stored[str(n)]) for n in range(first, last + 1) if str(n) in stored]


def test_item_text_is_cut_at_the_next_item_marker() -> None:
    got = slice_item(_pages(22, 25), "2-0-1", title="상속의 범위")

    assert got is not None
    assert got.text.startswith("① 상속：피상속인의 권리･의무를 상속인에게 포괄적으로 승계시키는 것")
    assert (got.start_page, got.end_page) == (23, 23)
    assert got.open_ended is False and got.printed_number is None
    # 조항명·표지·쪽 머리글은 본문이 아니다
    assert "상속의 범위" not in got.text.split("\n")[0]
    assert "집행기준" not in got.text
    assert "제1장 총칙" not in got.text
    # 다음 조항(2-0-2 상속개시일)의 문장이 섞이지 않는다
    assert "상속개시의 시기" not in got.text


def test_wrapped_lines_are_rejoined_into_sentences() -> None:
    got = slice_item(_pages(22, 25), "2-0-1", title="상속의 범위")
    # PDF 는 "…수유자(상속인 아닌 자를 \n포함)에게" 처럼 문장 가운데서 줄을 바꾼다
    assert "수유자(상속인 아닌 자를 포함)에게" in got.text
    assert got.text.count("\n") < 8


def test_item_spanning_pages_drops_the_running_header() -> None:
    got = slice_item(_pages(22, 27), "2-0-5", title="상속재산에 포함되지 않는 경우")

    assert (got.start_page, got.end_page) == (24, 25)
    assert "집행기준" not in got.text
    assert "증여는 그 행위" not in got.text  # 다음 조항 2-0-6


def test_last_item_stops_before_the_appendix() -> None:
    got = slice_item(_pages(206, 210), "52-45-2", title="공익신탁의 범위")

    assert got is not None and got.open_ended is False
    assert "신구조문" not in got.text and "조문번호" not in got.text
    assert got.text.startswith("공익신탁재산에 대한 증여세 과세가액 불산입 규정")


def test_missing_marker_yields_nothing_rather_than_the_whole_page() -> None:
    assert slice_item(_pages(22, 25), "99-9-9", title="없는 조항") is None


def test_number_mismatch_between_list_and_pdf_is_resolved_by_title() -> None:
    """목차는 '44-0-32', PDF 는 '44-0-3의2' 로 적힌 조항이 있다(실측)."""
    page = (
        "집행기준\n 44-0-3\n 합병시 과세특례요건\n앞 조항 본문.\n"
        "집행기준\n 44-0-3의2\n 지분의 연속성 요건 중 주식교부비율 요건\n해당 조항 본문.\n"
        "집행기준\n 44-0-4\n 합병시 피합병법인에 대한 과세\n뒤 조항 본문."
    )
    got = slice_item([(146, page)], "44-0-32", title="지분의 연속성 요건 중 주식교부비율 요건")

    assert got.text == "해당 조항 본문."
    assert got.printed_number == "44-0-3의2"

    # 같은 조항명이 둘이면 어느 쪽인지 정할 근거가 없다
    twice = page.replace("합병시 과세특례요건", "지분의 연속성 요건 중 주식교부비율 요건")
    assert slice_item([(146, twice)], "44-0-32", title="지분의 연속성 요건 중 주식교부비율 요건") is None


def test_reflow_keeps_enumerations_apart() -> None:
    text = "다음의 벌과금 등은 손금에 산입하지 \n아니한다.\n1. 첫째 항목\n2. 둘째 항목은 길어서 \n다음 줄로 넘어간다."
    assert _reflow(text) == (
        "다음의 벌과금 등은 손금에 산입하지 아니한다.\n1. 첫째 항목\n2. 둘째 항목은 길어서 다음 줄로 넘어간다."
    )


# ─── 집행기준: 본문 조회 도구 ─────────────────────────────────────────────────

class _FixtureBook:
    """PDF 대신 저장된 쪽 텍스트로 답하는 책."""

    def __init__(self, pages: dict[str, str] | None = None) -> None:
        stored = load("guidance_exec_pdf_pages")
        self._pages = stored["pages"] if pages is None else pages
        self.page_count = stored["pageCount"]

    def pages(self, first: int, last: int) -> list[tuple[int, str]]:
        return [(n, self._pages.get(str(n), "")) for n in range(max(1, first), min(self.page_count, last) + 1)]


@pytest.fixture
def pdf_book(monkeypatch):
    opened: list[tuple[str, str]] = []

    async def book(fle_id: str, fle_sn: str) -> _FixtureBook:
        opened.append((fle_id, fle_sn))
        return _FixtureBook()

    monkeypatch.setattr(execution_text, "_book", book)
    return opened


async def test_execution_standard_item_returns_its_body_with_the_source(upstream, pdf_book) -> None:
    label, data = await call(
        "get_tax_guidance",
        {"kind": "execution_standard", "law_name": "상속세 및 증여세법", "number": "2-0-1"},
    )

    assert label == "OK"
    assert pdf_book == [(FLE_ID, FLE_SN)]
    assert data["lawName"] == EXEC_BOOK and data["revisionYear"] == "2024"
    item = data["item"]
    assert item["number"] == "2-0-1" and item["pdfPage"] == 23
    assert item["text"].startswith("① 상속：")
    assert "상속개시의 시기" not in item["text"]
    assert data["textSource"]["from"] == "pdf"
    assert data["textSource"]["pages"] == [23, 23]
    assert "기계 추출" in data["textSource"]["note"]
    assert data["pdf"]["url"].endswith(f"fleId={FLE_ID}&fleSn={FLE_SN}")
    assert "textUnavailableReason" not in data
    assert data["authorityLevel"] == "nts_guidance"


async def test_body_limit_truncates_the_extracted_text(upstream, pdf_book) -> None:
    _, data = await call(
        "get_tax_guidance",
        {"kind": "execution_standard", "law_name": EXEC_BOOK, "number": "2-0-4", "body_limit": 500},
    )
    _, full = await call(
        "get_tax_guidance", {"kind": "execution_standard", "law_name": EXEC_BOOK, "number": "2-0-1"}
    )
    assert len(data["item"]["text"]) <= 520
    assert len(full["item"]["text"]) > 300


async def test_no_body_is_invented_when_the_marker_is_missing(upstream, monkeypatch) -> None:
    async def blank_book(*_args) -> _FixtureBook:
        return _FixtureBook(pages={})

    monkeypatch.setattr(execution_text, "_book", blank_book)

    label, data = await call(
        "get_tax_guidance", {"kind": "execution_standard", "law_name": EXEC_BOOK, "number": "2-0-1"}
    )

    assert label == "OK"
    assert "text" not in data["item"]
    assert data["textUnavailableReason"] == execution_text.MARKER_MISSING
    assert data["item"]["pdfPage"] == 23 and data["pdf"]["url"]  # 원문 위치는 그대로 준다
    assert "textSource" not in data


async def test_pdf_failure_is_not_reported_as_missing_body(upstream, monkeypatch) -> None:
    async def broken(*_args):
        raise NtsError(ErrorCode.UPSTREAM_ERROR, "집행기준 PDF 를 받지 못했습니다.")

    monkeypatch.setattr(execution_text, "_book", broken)

    label, data = await call(
        "get_tax_guidance", {"kind": "execution_standard", "law_name": EXEC_BOOK, "number": "2-0-1"}
    )

    assert label == "OK"
    assert "text" not in data["item"]
    assert "본문이 없다는 뜻이 아닙니다" in data["textUnavailableReason"]
    assert "UPSTREAM_ERROR" in data["textUnavailableReason"]


async def test_server_works_without_the_pdf_library(upstream, monkeypatch) -> None:
    monkeypatch.setattr(execution_text, "PdfReader", None)

    label, data = await call(
        "get_tax_guidance", {"kind": "execution_standard", "law_name": EXEC_BOOK, "number": "2-0-1"}
    )

    assert label == "OK"
    assert data["textUnavailableReason"] == execution_text.PDF_MISSING
    assert data["item"]["pdfPage"] == 23


async def test_unknown_item_number_names_the_book_that_was_searched(upstream, pdf_book) -> None:
    label, data = await call(
        "get_tax_guidance",
        {"kind": "execution_standard", "law_name": "상속세 및 증여세법", "number": "999-0-1"},
    )

    assert label == "NOT_FOUND"
    assert EXEC_BOOK in data["error"]["message"]
    assert pdf_book == []  # 목차에 없는 조항 때문에 PDF 를 받지 않는다


# ─── 집행기준: PDF 받기 ───────────────────────────────────────────────────────

async def test_non_pdf_response_is_an_error_not_an_empty_book() -> None:
    """파일 대신 오류 화면(HTML)이 오면 '본문 없음'이 아니라 조회 실패다."""
    with respx.mock(assert_all_called=True) as mock:
        mock.get(f"{NTS_ORIGIN}/downloadFile.do").mock(
            return_value=httpx.Response(200, text="<html>파일이 존재하지 않습니다</html>")
        )
        with pytest.raises(NtsError) as raised:
            await execution_text._download(FLE_ID, FLE_SN)
    assert raised.value.code == ErrorCode.UPSTREAM_ERROR


async def test_pdf_is_cached_on_disk_when_a_cache_dir_is_set(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TAXLAW_CACHE_DIR", str(tmp_path))
    body = b"%PDF-1.7 stub"
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get(f"{NTS_ORIGIN}/downloadFile.do").mock(return_value=httpx.Response(200, content=body))
        assert await execution_text._download(FLE_ID, FLE_SN) == body
        assert await execution_text._download(FLE_ID, FLE_SN) == body
        assert route.call_count == 1
    assert (tmp_path / "execution-standards" / f"{FLE_ID}_{FLE_SN}.pdf").read_bytes() == body
