"""자치단체 질의회신·요약표·고시 연혁·시가표준액 — 저장한 실제 응답 기반 회귀 테스트.

여기서 지키는 것:

* 자치단체 회신은 따로 고를 때만 검색되고(`all` 범위 불변), 번호는 정확 일치만 인정한다.
* 요약표·고시·시가표준액은 출처·갱신일·첨부 주소를 싣고, 긴 본문은 한도 안에서만 준다.
* 원천 장애는 '자료 없음'으로 바뀌지 않는다.
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from korean_taxlaw_mcp import olta_client
from korean_taxlaw_mcp.action_client import ACTION_URL
from korean_taxlaw_mcp.config import NTS_ORIGIN, OLTA_ORIGIN
from korean_taxlaw_mcp.domains import guidance, local_tax
from korean_taxlaw_mcp.errors import ErrorCode, NtsError
from korean_taxlaw_mcp.olta_parse import parse_board_article, parse_board_rows, parse_detail, parse_rows, parse_total
from korean_taxlaw_mcp.routing import local_tax_hint

from .conftest import load, load_html, requires_fixtures
from .test_tools import call

pytestmark = requires_fixtures

GOV_LIST = f"{OLTA_ORIGIN}/itemInfo/taxItemInfoList.do"


# ─── 자치단체 질의회신 ───────────────────────────────────────────────────────

def test_local_gov_rows_take_the_second_popup_argument_and_second_label() -> None:
    rows = parse_rows(load_html("olta_local_gov_tax_type"))
    assert len(rows) == 10 and parse_total(load_html("olta_local_gov_tax_type")) == 1926
    first = rows[0]
    # openPop('80000', '60087144', …) — 첫 인수(자료 구분)를 문서 번호로 잡으면 안 된다
    assert first["num"] == "60087144"
    assert first["documentNumber"] == "세제과-844" and first["registrationDate"] == "2021-01-18"
    # 첫 칸 '자치' 는 구분이다. 세목은 둘째 칸이다
    assert first["taxType"] == "취득세"
    assert all("taxType" not in r for r in parse_rows(load_html("olta_search_local_gov")))


def test_local_gov_detail_carries_number_date_and_answer() -> None:
    parsed = parse_detail(load_html("olta_detail_local_gov"))
    assert parsed["documentNumber"] == "세제과-1574" and parsed["registrationDate"] == "2021-01-28"
    assert parsed["taxType"] == "재산세" and parsed.get("answer")


@respx.mock
async def test_local_gov_search_is_opt_in_and_reports_the_real_sort() -> None:
    route = respx.get(GOV_LIST).mock(return_value=httpx.Response(200, text=load_html("olta_local_gov_tax_type")))
    label, data = await call("search_local_tax_interpretations", {
        "type": "local_gov", "query": "감면", "tax_type": "취득세", "date_from": "2020-01-01",
    })
    assert label == "OK"
    sent = dict(route.calls[0].request.url.params)
    assert sent["lawItem"] == "80000" and sent["taxNo"] == "11100" and sent["srchWrd"] == "감면"
    assert sent["sdate"] == "20200101" and sent["pageIndex"] == "1"
    # 원천이 일자순만 준다. 기본값 relevance 를 그대로 되돌려 주면 거짓말이 된다
    assert data["sort"] == "latest" and "2021-01" in data["coverageNote"]
    assert data["items"][0]["kind"] == "local_gov"
    assert "authoInterpretationLocalDetail.do?num=60087144" in data["items"][0]["sourceUrl"]
    assert "local_gov" not in local_tax.INTERPRETATION_KINDS  # type='all' 범위는 그대로다


async def test_local_gov_takes_one_tax_type_only() -> None:
    label, data = await call("search_local_tax_interpretations", {
        "type": "local_gov", "tax_type": ["취득세", "재산세"],
    })
    assert label == "INVALID_INPUT"


@respx.mock
async def test_local_gov_number_must_match_exactly() -> None:
    """원천은 번호 앞부분 일치다 — '세제과-844' 에 '세제과-8440' 도 온다."""
    respx.get(GOV_LIST).mock(return_value=httpx.Response(200, text=load_html("olta_local_gov_number_prefix")))
    found = await local_tax.lookup_local_by_document_number(
        "세제과-844", kinds=["local_gov"], metadata_only=True, cited_date="2021-01-18"
    )
    assert found["found"] and found["document"]["documentNumber"] == "세제과-844"

    missing = await local_tax.lookup_local_by_document_number("세제과-84", kinds=["local_gov"])
    assert not missing["found"]
    assert {d["documentNumber"] for d in missing["similarDocuments"]} == {"세제과-844", "세제과-8440"}


async def test_same_number_from_two_governments_is_not_guessed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def two(**_kwargs: object) -> dict[str, object]:
        return {"items": [
            {"kind": "local_gov", "documentNumber": "세정과-100", "documentId": "1", "title": "가",
             "sourceUrl": "u1", "registrationDate": "2012-10-04"},
            {"kind": "local_gov", "documentNumber": "세정과-100", "documentId": "2", "title": "나",
             "sourceUrl": "u2", "registrationDate": "2009-11-06"},
        ]}

    monkeypatch.setattr(local_tax, "search_local_documents", two)
    outcome = await local_tax.lookup_local_by_document_number("세정과-100", kinds=["local_gov"])
    assert outcome["ambiguous"] and len(outcome["candidates"]) == 2
    # 인용에 일자가 있으면 그 한 건으로 좁혀진다
    dated = await local_tax.lookup_local_by_document_number(
        "세정과-100", kinds=["local_gov"], metadata_only=True, cited_date="2009-11-06"
    )
    assert dated["found"] and dated["document"]["documentId"] == "2"


async def test_case_numbers_do_not_query_the_local_gov_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    async def record(*, kinds: list[str], **_kwargs: object) -> dict[str, object]:
        asked.extend(kinds)
        return {"items": []}

    monkeypatch.setattr(local_tax, "search_local_documents", record)
    await local_tax.lookup_local_by_document_number("조심2026지0263")
    assert "local_gov" not in asked
    asked.clear()
    await local_tax.lookup_local_by_document_number("서울세제-4822")
    assert asked[0] == "local_gov" and asked.count("local_gov") == 1  # 서울시 번호는 그 화면부터
    asked.clear()
    await local_tax.lookup_local_by_document_number("세정과-100")
    assert asked.index("interpretation") < asked.index("local_gov") < asked.index("tribunal")


@respx.mock
async def test_local_gov_outage_is_not_reported_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(olta_client.OLTA.__class__, "retries", property(lambda _self: 0))
    respx.get(GOV_LIST).mock(return_value=httpx.Response(503))
    label, data = await call("lookup_local_tax_document", {"document_number": "서울세제-4822", "kind": "local_gov"})
    assert label == "UPSTREAM_ERROR"


# ─── 국세 도구에 지방세 세목이 들어왔을 때 ───────────────────────────────────

def test_local_tax_words_get_a_pointer_and_national_ones_do_not() -> None:
    hint = local_tax_hint("과점주주 간주취득세 판례")["localTax"]
    assert hint["taxTypes"] == ["취득세"] and "search_local_tax_decisions" in hint["tools"]
    assert local_tax_hint("법인세 접대비 한도") == {}
    # 종합부동산세·농어촌특별세는 지방세 시스템에도 실리지만 국세다
    assert local_tax_hint("종합부동산세 합산배제") == {}


# ─── 세목별 요약표 ───────────────────────────────────────────────────────────

def _summary_routes() -> respx.Route:
    respx.get(f"{NTS_ORIGIN}/bg/USEBGG001M.do").mock(
        return_value=httpx.Response(200, text=load_html("nts_summary_index")))
    return respx.get(f"{NTS_ORIGIN}/html/U_0107.html").mock(return_value=httpx.Response(
        200, text=load_html("nts_summary_0107"), headers={"last-modified": "Thu, 02 Apr 2026 09:27:24 GMT"}))


@respx.mock
async def test_summary_tables_are_listed_and_filtered_without_extra_requests() -> None:
    _summary_routes()
    label, data = await call("search_tax_guidance", {"kind": "summary_table", "limit": 100})
    assert label == "OK" and data["total"] == 39
    label, data = await call("search_tax_guidance", {"kind": "summary_table", "query": "고시이자율"})
    assert data["total"] == 10 and {"itemId": "0107", "group": "고시이자율", "title": "부당행위계산부인 당좌대출"} in data["items"]
    assert len(respx.calls) == 1  # 목록 화면은 한 번만 받는다


@respx.mock
async def test_summary_table_keeps_rows_readable_and_dated() -> None:
    table = _summary_routes()
    label, data = await call("get_tax_guidance", {"kind": "summary_table", "title": "당좌대출"})
    assert label == "OK" and table.called
    assert data["item"]["itemId"] == "0107" and data["lastModified"] == "2026-04-02"
    assert data["tableUrl"].endswith("/html/U_0107.html")
    lines = data["text"].split("\n")
    assert "고시번호(고시일) | 이자율 | 적용시기" in lines
    assert any(line.endswith("| 연4.6% | 2016. 3. 7.이후 개시하는 사업연도분부터 적용") for line in lines)
    assert "스크롤" not in data["text"] and "법규 아님" in data["authorityNote"]


@respx.mock
async def test_summary_table_outage_and_unknown_code_are_told_apart() -> None:
    respx.get(f"{NTS_ORIGIN}/bg/USEBGG001M.do").mock(
        return_value=httpx.Response(200, text=load_html("nts_summary_index")))
    respx.get(f"{NTS_ORIGIN}/html/U_0107.html").mock(return_value=httpx.Response(500))
    assert (await call("get_tax_guidance", {"kind": "summary_table", "item_id": "9999"}))[0] == "NOT_FOUND"
    assert (await call("get_tax_guidance", {"kind": "summary_table", "item_id": "0107"}))[0] == "UPSTREAM_ERROR"


# ─── 고시·훈령 발령 연혁 ─────────────────────────────────────────────────────

def _notice_upstream(name: str) -> list[dict]:
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = dict(httpx.QueryParams(request.content.decode()))
        action, param = form["actionId"], json.loads(form["paramData"])
        sent.append({"action": action, **param})
        fixture = f"guidance_{name}_{'history' if action == 'ASISTA011PR03' else 'body'}"
        return httpx.Response(200, json={"status": "SUCCESS", "message": None, "data": {action: load(fixture)}})

    respx.post(ACTION_URL).mock(side_effect=handler)
    return sent


@respx.mock
async def test_notice_gives_history_and_points_at_the_attachment() -> None:
    sent = _notice_upstream("notice")
    label, data = await call("get_tax_guidance", {"kind": "notice", "item_id": "100000000000034097"})
    assert label == "OK" and data["title"] == "현금영수증가맹점이 지켜야 할 사항"
    assert len(data["history"]) == 9 and data["revision"] == data["history"][0]
    assert data["revision"]["promulgationDate"] == "2024-05-14"
    # 이 고시는 본문이 첨부에만 있다 — 빈 본문을 지어내지 않고 주소를 준다
    assert "text" not in data and "fleId=300000000000968349" in data["attachment"]["url"]
    assert "추측" in data["textNote"]
    assert [s["action"] for s in sent] == ["ASISTA011PR03", "ASISTA011PR02"]


@respx.mock
async def test_notice_revision_is_chosen_by_promulgation_date() -> None:
    sent = _notice_upstream("notice")
    history = load("guidance_notice_history")["ntarHsryInqrCtlDVOList"]
    oldest = min(history, key=lambda r: r["ntarPmgDt"])
    year = oldest["ntarPmgDt"][:4]
    label, data = await call("get_tax_guidance", {
        "kind": "notice", "item_id": "100000000000034097", "revision_year": year,
    })
    in_year = max((r for r in history if r["ntarPmgDt"][:4] <= year), key=lambda r: r["ntarPmgDt"])
    assert label == "OK" and sent[-1]["ntarBrkdId"] == in_year["ntarBrkdId"]
    # 첫 발령보다 앞선 날짜에는 적용된 판이 없다
    label, _ = await call("get_tax_guidance", {
        "kind": "notice", "item_id": "100000000000034097", "revision_year": "1900",
    })
    assert label == "NOT_FOUND"


@respx.mock
async def test_directive_articles_are_picked_by_number_and_long_text_becomes_a_contents_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _notice_upstream("directive")
    label, data = await call("get_tax_guidance", {
        "kind": "directive", "item_id": "100000000000021086", "number": "제2조",
    })
    assert label == "OK" and data["text"].startswith("제2조") and "제3조" not in data["text"]

    monkeypatch.setattr(guidance, "DETAIL_TEXT_LIMIT", 300)
    label, data = await call("get_tax_guidance", {"kind": "directive", "item_id": "100000000000021086"})
    assert "text" not in data and data["articles"][:2] == ["제1장 총칙", "제1조 목적"]
    assert data["textLength"] > 300 and len(data["history"]) == 15


@respx.mock
async def test_unknown_notice_is_not_found() -> None:
    respx.post(ACTION_URL).mock(return_value=httpx.Response(200, json={
        "status": "SUCCESS", "message": None, "data": {"ASISTA011PR03": {"ntarHsryInqrCtlDVOList": []}},
    }))
    assert (await call("get_tax_guidance", {"kind": "notice", "item_id": "1"}))[0] == "NOT_FOUND"


async def test_existing_guidance_calls_keep_their_contract() -> None:
    """law_name 을 선택값으로 바꿨어도 통칙·집행기준은 여전히 요구한다."""
    label, data = await call("get_tax_guidance", {"kind": "basic_ruling", "number": "1-0-1"})
    assert label == "INVALID_INPUT" and "law_name" in data["error"]["message"]
    label, _ = await call("get_tax_guidance", {"kind": "notice", "title": "현금영수증"})
    assert label == "INVALID_INPUT"


# ─── 지방세 시가표준액 ───────────────────────────────────────────────────────

def test_board_parsers_read_rows_and_files() -> None:
    rows = parse_board_rows(load_html("olta_board_standard_price"))
    assert len(rows) == 10 and rows[0]["itemId"] == "93214" and rows[0]["postedDate"] == "2026-07-29"
    article = parse_board_article(load_html("olta_board_article"))
    assert article["title"] == "2026년 건축물 시가표준액 일람표" and article["postedDate"] == "2026-01-05"
    assert article["files"] == [
        {"fileId": "FILE_000000000060388", "fileSn": "1", "name": "2026년 건축물 시가표준액 일람표.zip"}
    ]
    assert "일람표를 게시하오니" in article["text"] and "다음글" not in article["text"]


@respx.mock
async def test_standard_price_list_is_filtered_here_and_detail_links_the_file() -> None:
    listing = respx.get(f"{OLTA_ORIGIN}/cop/bbs/selectBoardList.do").mock(
        return_value=httpx.Response(200, text=load_html("olta_board_standard_price").replace(
            "<span>50</span>건", "<span>10</span>건")))
    respx.get(f"{OLTA_ORIGIN}/cop/bbs/selectBoardArticle.do").mock(
        return_value=httpx.Response(200, text=load_html("olta_board_article")))

    label, data = await call("search_tax_guidance", {"kind": "local_standard_price", "query": "2026년 오피스텔"})
    assert label == "OK" and [i["itemId"] for i in data["items"]] == ["93213", "85751"]
    await call("search_tax_guidance", {"kind": "local_standard_price", "query": "일람표"})
    assert listing.call_count == 1  # 두 번째 검색은 받아 둔 목록에서 거른다

    label, data = await call("get_tax_guidance", {"kind": "local_standard_price", "item_id": "85753"})
    assert label == "OK" and data["item"]["title"] == "2026년 건축물 시가표준액 일람표"
    assert data["attachments"][0]["url"].endswith("atchFileId=FILE_000000000060388&fileSn=1")
    assert "nttId=85753" in data["sourceUrl"] and "추측" in data["textNote"]
