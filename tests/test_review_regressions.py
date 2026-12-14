"""독립 리뷰에서 발견한 오인용·목록 누락·응답 손상 재현."""
import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from korean_taxlaw_mcp import action_client, citations, olta_client, research
from korean_taxlaw_mcp.domains import documents, execution_text, guidance, local_tax, lookup, maintenance
from korean_taxlaw_mcp.errors import ErrorCode, NtsError

from .test_tools import call

NUMBER = "부동산거래관리과-186"
KEPT = "기획재정부 조세정책과-1837"
ROW = {
    "ntstItrpMntcId": "200000000000000150", "ntstItrpMntcNdYn": "N", "frsRgtDtm": "20260101",
    "dltCase": NUMBER, "dltCaseDcmId": "010000000000147991", "dltCaseDcmDtm": "20120405",
    "mntnCase": KEPT, "mntnCaseDcmId": "010000000000575089", "mntnCaseDcmDtm": "20230905",
}


@pytest.fixture
def index(monkeypatch):
    idx = maintenance.build_index([ROW])
    monkeypatch.setattr(maintenance, "_index", idx)
    return idx


async def test_explicit_wrong_agency_is_only_a_suggestion(index, monkeypatch):
    assert maintenance.find_document_ids(index, "조세정책과-1837")
    monkeypatch.setattr(lookup, "search_documents", AsyncMock(return_value={"items": [], "total": 0}))
    outcome = await lookup.lookup_by_document_number("국세청 조세정책과-1837")
    assert not outcome["found"] and outcome["agencyMismatch"]
    assert outcome["similarDocuments"][0]["documentNumber"] == KEPT


async def test_overlong_serial_is_kept_without_looking_up_its_prefix(monkeypatch):
    search = AsyncMock()
    monkeypatch.setattr(citations, "lookup_by_document_number", search)
    a, b = "조심-2025-서-021559", "서면-2021-법령해석법인-019229"
    out = await citations.verify_citations(citations=[a], text=f"참조 {b}")
    assert [(i["cited"], i["existence"]) for i in out["items"]] == [(a, "unverified"), (b, "unverified")]
    assert out["items"][0]["inputIndex"] == 0 and out["items"][1]["offset"] == 3
    search.assert_not_awaited()


async def test_lookup_joins_deleted_case_before_selecting_by_date(index, monkeypatch):
    items = [{"documentNumber": NUMBER, "ntstDcmId": str(year), "registrationDate": f"{year}-04-05"}
             for year in (2010, 2011)]
    monkeypatch.setattr(lookup, "search_documents", AsyncMock(return_value={"total": 2, "items": items}))
    out = await citations.verify_citations(text=f"{NUMBER}(2012.4.5.) 및 {NUMBER}(2011.4.5.)")
    deleted, other = out["items"]
    assert deleted["maintenance"]["status"] == "deleted"
    assert deleted["document"]["ntstDcmId"] == ROW["dltCaseDcmId"]
    assert other["document"]["ntstDcmId"] == "2011"
    assert other["maintenance"]["status"] == "not_listed"
    assert deleted["offset"] == 0 < other["offset"]


async def test_repeated_number_independent_dates(index, monkeypatch):
    doc = {"documentNumber": KEPT, "ntstDcmId": ROW["mntnCaseDcmId"], "registrationDate": "2023-09-05"}
    monkeypatch.setattr(lookup, "search_documents", AsyncMock(return_value={"total": 1, "items": [doc]}))
    out = await citations.verify_citations(citations=[KEPT + "(2023.9.5.)", KEPT + "(2022.9.5.)"])
    assert [i["dateCheck"] for i in out["items"]] == ["match", "mismatch"]


@pytest.mark.parametrize("rows", [[], [ROW, ROW], [dict(ROW, dltCase="")]])
async def test_partial_refresh_keeps_last_good_index_and_warns(index, monkeypatch, rows):
    index.loaded_at = 1
    fetch = AsyncMock(return_value={"recordCount": 2, "itlMntcDVOList": rows})
    monkeypatch.setattr(maintenance, "call_action", fetch)
    info = await citations._maintenance({"documentNumber": NUMBER})
    assert info["status"] == "deleted" and info["listStale"] and info["refreshError"]
    assert info["lastSuccessfulFetch"] == 1
    assert maintenance.describe(index, number="다른과-1")["status"] == "unknown"
    assert await maintenance.get_index() is index
    fetch.assert_awaited_once()


async def test_refresh_failure_cooldown_is_shared(monkeypatch):
    async def fail():
        await asyncio.sleep(0)
        raise NtsError(ErrorCode.TIMEOUT, "timeout")

    fetch = AsyncMock(side_effect=fail)
    monkeypatch.setattr(maintenance, "_fetch", fetch)
    results = await asyncio.gather(*(maintenance.try_index() for _ in range(4)))
    assert all(index is None and error for index, error in results)
    fetch.assert_awaited_once()


async def test_parse_error_does_not_cache_miss(monkeypatch):
    payloads = iter([{}, {"top": [{"categoryMap": {"SUB_ID_CATEGORY": []}}], "body": []}])

    async def post(action_id, *_):
        return {"status": "SUCCESS", "data": {action_id: next(payloads)}}

    monkeypatch.setattr(action_client, "_post_action", post)
    for label in ("PARSE_ERROR", "NOT_FOUND"):
        result, _ = await call("search_tax_decisions", {"query": "없는단어", "type": "tribunal"})
        assert result == label


async def test_olta_outage_cannot_be_cached_as_zero(monkeypatch):
    request = AsyncMock(return_value="<html>시스템 점검 중</html>")
    monkeypatch.setattr(olta_client, "_request", request)
    for _ in range(2):
        with pytest.raises(NtsError) as error:
            await local_tax.search_local_documents(kinds=["moleg"], query="취득세")
        assert error.value.code == ErrorCode.PARSE_ERROR
    assert request.await_count == 2


@pytest.mark.parametrize("sort", ["latest", "relevance"])
async def test_local_pages_use_global_offset(monkeypatch, sort):
    rows = {kind: [{"num": str(100 * group + i), "registrationDate": f"2026-11-{30-i:02d}"}
                   for i in range(13)] for group, kind in enumerate(["interpretation", "moleg"], 1)}

    async def fetch(kind, *, offset, **kwargs):
        return rows[kind][offset:offset + 10]

    monkeypatch.setattr(local_tax, "search_html", fetch)
    monkeypatch.setattr(local_tax, "parse_total", lambda _: 13)
    monkeypatch.setattr(local_tax, "parse_rows", lambda page: page)

    async def ids(page, limit):
        result = await local_tax.search_local_documents(kinds=list(rows), page=page, limit=limit, sort=sort)
        return [i["documentId"] for i in result["items"]]

    first, second, both = await ids(1, 9), await ids(2, 9), await ids(1, 18)
    assert first + second == both
    assert len(set(both)) == 18


def test_local_formats_and_external_padding():
    text = "법제처26-0394, 조심2026지0370, 부동산세제과 1794"
    assert [item.raw for item in citations.extract_citations(text)] == text.split(", ")
    assert lookup.external_source_hint("조심2026지0370")["arguments"]["query"] == "조심 2026지0370"
    assert "조심 2024지0063" in lookup.external_source_hint("조심 2024지63")["queryVariants"]


@pytest.mark.parametrize("page, printed, matches", [(146, "44-0-3의2", True), (147, "44-0-3의2", False),
                                                     (146, "44-0-3의3", False)])
async def test_printed_alias_must_match_page_and_marker(monkeypatch, page, printed, matches):
    text = execution_text.ItemText("본문", page, page, printed_number=printed)
    monkeypatch.setattr(execution_text, "fetch_item_text", AsyncMock(return_value=text))
    items = [{"number": "44-0-32", "title": "44-0-32 제목", "pdfPage": 146}]
    hit = await guidance.printed_alias(items, {"fleId": "1", "fleSn": "2"}, "44-0-3의2")
    assert bool(hit) == matches


async def test_empty_html_preserves_attachment_metadata(monkeypatch):
    uid, fid = "200000000000000001", "300000000000000001"
    doc = {"dcmDVO": {"ntstDcmId": uid, "ntstDcmClCd": "08", "fleId": fid},
           "dcmHwpEditorDVOList": [{"dcmFleTy": "html", "dcmFleByte": "<p>&nbsp;</p>"}]}
    files = [{"fleId": fid, "fleSn": "123", "fleXsnNm": "hwp", "fleSz": 42}]
    monkeypatch.setattr(documents, "call_action", AsyncMock(side_effect=[doc, files]))
    result = await documents.get_document(uid)
    assert result["bodyUnavailable"]
    assert result["attachments"][0]["availabilityCheck"] == "metadata_only"
    assert result["attachments"][0]["downloadUrl"].endswith(f"fleId={fid}&fleSn=123")


async def test_strict_research_keeps_late_keyword_and_reports_omissions(monkeypatch):
    search = AsyncMock(return_value={"items": [], "total": 0})
    monkeypatch.setattr(research, "search_documents", search)
    out = await research.tax_research(question="법인 부동산 취득 매매 증여 양도 명의신탁",
                                      include_guidance=False, relax=False)
    assert "명의신탁" in out["extracted"]["keywords"]
    assert out["extracted"]["omittedKeywords"] and not out["extracted"]["allowRelaxation"]
    assert search.await_count == 3
    assert all(c.kwargs["match"] == "all" for c in search.await_args_list)


@pytest.mark.parametrize("source", ["nts", "olta"])
async def test_each_retry_spends_a_token(monkeypatch, source):
    client = AsyncMock()
    client.post.side_effect = httpx.ReadTimeout("timeout")
    module = action_client if source == "nts" else olta_client
    monkeypatch.setattr(module, "get_client", AsyncMock(return_value=client))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    if source == "nts":
        charge = Mock(wraps=action_client.upstream_limiter.take)
        monkeypatch.setattr(action_client.upstream_limiter, "take", charge)
        request = action_client._post_action("test", {}, "")
    else:
        charge = Mock(wraps=olta_client._check_limit)
        monkeypatch.setattr(olta_client, "_check_limit", charge)
        request = olta_client._request("POST", "/test")
    with pytest.raises(NtsError) as error:
        await request
    assert error.value.code == ErrorCode.TIMEOUT
    assert charge.call_count == client.post.await_count > 1


async def test_additional_deleted_case_is_visible_beside_search_candidates(index, monkeypatch):
    items = [{"documentNumber": NUMBER, "ntstDcmId": str(year)} for year in (2010, 2011)]
    monkeypatch.setattr(lookup, "search_documents", AsyncMock(return_value={"total": 2, "items": items}))
    label, result = await call("lookup_tax_document", {"document_number": NUMBER})
    assert label == "AMBIGUOUS_DOCUMENT_NUMBER"
    detail = result["error"]["detail"]
    assert detail["candidateCount"] == 2 and detail["totalCandidateCount"] == 3
    assert detail["maintenanceCandidates"][0]["ntstDcmId"] == ROW["dltCaseDcmId"]


async def test_unified_miss_keeps_coverage_and_followup(monkeypatch):
    from korean_taxlaw_mcp import server

    missing = AsyncMock(return_value={"found": False})
    monkeypatch.setattr(server, "lookup_by_document_number", missing)
    monkeypatch.setattr(server, "search_documents", AsyncMock(return_value={"total": 0, "items": []}))
    coverage = {"latestProductionDate": "2026-11-01"}
    monkeypatch.setattr(server, "tribunal_coverage", AsyncMock(return_value=coverage))
    label, result = await call("search_taxlaw", {"query": "조심 2026중1304"})
    assert label == "NOT_FOUND"
    detail = result["error"]["detail"]
    assert detail["coverage"] == coverage and detail["exactMatch"] is False
    assert detail["alternateSource"]["arguments"]["query"] == "조심 2026중1304"


async def test_out_of_range_page_is_not_an_empty_search(monkeypatch):
    from korean_taxlaw_mcp import server

    counts = {"total": 6548, "page": 67, "limit": 100}
    monkeypatch.setattr(server, "search_documents", AsyncMock(return_value={**counts, "items": []}))
    label, result = await call("search_tax_decisions", {"query": "명의신탁", "page": 67, "limit": 100})
    assert label == "NOT_FOUND"
    assert result["error"]["detail"] == counts
    assert "페이지" in result["guardrail"]


async def test_stale_search_does_not_claim_a_fresh_check(index):
    index.stale = True
    marked = await maintenance.mark_items({"items": [{"documentNumber": NUMBER}]})
    check = marked["maintenanceCheck"]
    assert not check["checked"] and check["listStale"]
    assert check["lastSuccessfulFetch"] == index.loaded_at
    label, result = await call("search_tax_interpretations", {"type": "maintenance", "query": "없는표현"})
    assert label == "UPSTREAM_ERROR"
    assert result["error"]["detail"]["lastSuccessfulFetch"] == index.loaded_at
