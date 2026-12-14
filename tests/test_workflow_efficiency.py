"""선택 응답은 검색·원문·검증 상태를 바꾸지 않고 필요한 원천만 조회한다."""
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client

from korean_taxlaw_mcp import citations, research, server
from korean_taxlaw_mcp.domains import local_tax
from korean_taxlaw_mcp.errors import ErrorCode, NtsError

from .test_tools import call, upstream  # noqa: F401

NUMBER = "서면-2026-법규재산-0119"
DOC_ID = "200000000000022584"


async def test_catalog_stays_concise_and_describes_new_options():
    async with Client(server.mcp) as client:
        tools = {t.name: t for t in await client.list_tools()}
    assert len(tools) == 13
    assert sum(len(t.description) for t in tools.values()) < 1500
    for name in ("search_tax_decisions", "search_tax_interpretations", "search_tax_guidance", "verify_tax_citations"):
        assert tools[name].inputSchema["properties"]["brief"]["default"] is False
    assert "sections" in tools["lookup_tax_document"].inputSchema["properties"]
    assert "sources" in tools["tax_research"].inputSchema["properties"]


@pytest.mark.parametrize("tool,args", [
    ("lookup_tax_document", {"document_number": NUMBER}),
    ("get_tax_document", {"document_number": NUMBER}),
    ("get_tax_document", {"ntst_dcm_id": DOC_ID}),
])
async def test_selected_sections_keep_the_answer_and_evidence(upstream, tool, args):
    upstream.default_search = "search_docnumber_exact"
    upstream.detail_by_id[DOC_ID] = "detail_written"
    label, selected = await call(tool, {**args, "sections": ["facts", "issue"]})
    assert label == "OK"
    count = len(upstream.calls)
    _, full = await call(tool, args)
    assert len(upstream.calls) == count
    doc = selected["document"]
    for name in ("documentNumber", "ntstDcmId", "sourceUrl", "facts", "answer", "maintenance"):
        assert doc[name] == full["document"][name]
    assert "relatedLawsText" not in doc and "question" not in doc
    assert doc["missingSections"] == ["issue"] and "full" in doc["sectionNote"]
    assert full["document"]["question"] and full["document"]["relatedLawsText"]


@pytest.mark.parametrize("name, fixture", [
    ("search_tax_interpretations", "search_written"), ("search_tax_decisions", "search_tribunal"),
])
async def test_brief_list_preserves_order_ids_and_does_not_mutate_cache(upstream, name, fixture):
    upstream.default_search = fixture
    args = {"query": "분양권", "limit": 2}
    label, short = await call(name, {**args, "brief": True})
    assert label == "OK"
    count = len(upstream.calls)
    _, full = await call(name, args)
    assert len(upstream.calls) == count
    assert short.pop("brief") is True
    assert any(i.get("summary") for i in full["items"])
    for item in full["items"]:
        item.pop("summary", None)
    assert full == short


async def test_guidance_index_still_searches_the_body_and_reuses_the_edition(upstream):
    args = {"kind": "basic_ruling", "law_name": "상속세 및 증여세법", "query": "상속재산"}
    _, short = await call("search_tax_guidance", {**args, "brief": True})
    count = len(upstream.calls)
    _, full = await call("search_tax_guidance", args)
    assert [i["itemId"] for i in short["items"]] == [i["itemId"] for i in full["items"]]
    assert all("text" not in item for item in short["items"])
    item = next(i for i in full["items"] if i.get("text"))
    _, detail = await call("get_tax_guidance", {
        "kind": args["kind"], "law_name": args["law_name"],
        "revision_year": short["revisionYear"], "item_id": item["itemId"],
    })
    assert detail["item"]["text"] == item["text"]
    assert len(upstream.calls) == count


async def test_brief_citations_preserve_maintenance_and_individual_dates(upstream):
    upstream.default_search = "search_docnumber_exact"
    args = {"citations": [NUMBER + "(2026.8.11.)", NUMBER + "(2025.8.11.)", "조심-2025-서-021559"]}
    _, short = await call("verify_tax_citations", {**args, "brief": True})
    _, full = await call("verify_tax_citations", args)
    for item in full["items"]:
        if item["existence"] == "confirmed":
            assert item["document"].pop("summary")
    assert short == full
    assert [i.get("dateCheck") for i in short["items"]] == ["match", "mismatch", None]
    assert short["items"][-1]["existence"] == "unverified"
    assert len(upstream.searches()) == 1


@pytest.mark.parametrize("registered, brief, expected_calls", [
    ("2026-11-19", True, 0), ("2026-11-19", False, 1), (None, True, 1),
    ("2026-11-18", True, 1), ("2026-13-42", True, 1),
])
async def test_olta_checks_detail_if_necessary(monkeypatch, registered, brief, expected_calls):
    row = {"documentId": "60099436", "documentNumber": "조심2026지0370", "kind": "tribunal",
           "registrationDate": registered, "title": "목록 제목", "sourceUrl": "https://www.olta.re.kr/"}
    search = AsyncMock(return_value={"items": [row]})
    detail = AsyncMock(return_value={**row, "registrationDate": "2026-11-19"})
    monkeypatch.setattr(local_tax, "search_local_documents", search)
    monkeypatch.setattr(local_tax, "get_local_document", detail)
    result = await citations.verify_citations(text="조심2026지0370(2026.11.19.)", brief=brief)
    item = result["items"][0]
    assert item["dateCheck"] == "match" and item["contentCheck"] == "not_checked"
    assert item["document"]["sourceUrl"] == row["sourceUrl"]
    assert detail.await_count == expected_calls
    assert (item.get("resolvedBy") == "olta_list") == (expected_calls == 0)


async def test_research_only_calls_requested_collections_once(monkeypatch):
    search = AsyncMock(return_value={"total": 0, "items": []})
    laws = AsyncMock()
    monkeypatch.setattr(research, "search_documents", search)
    monkeypatch.setattr(research, "list_basic_ruling_laws", laws)
    label, result = await call("tax_research", {
        "question": "명의신탁", "sources": ["decision", "decision", "court"], "relax": False,
    })
    assert label == "OK"
    laws.assert_not_awaited()
    assert search.await_count == 2
    assert {tuple(c.kwargs["doc_classes"]) for c in search.await_args_list} == {
        ("05", "06", "07", "08"), ("09", "10"),
    }
    assert result["extracted"]["sources"] == ["decision", "court"]
    assert result["layers"][0]["status"] == "not_covered"


async def test_guidance_outage_is_not_a_missing_law(monkeypatch):
    monkeypatch.setattr(research, "list_basic_ruling_laws",
                        AsyncMock(side_effect=NtsError(ErrorCode.TIMEOUT, "시간 초과")))
    monkeypatch.setattr(research, "search_documents", AsyncMock(return_value={"total": 0, "items": []}))
    data = await research.tax_research(question="자료 조회", law="테스트법", sources=["decision"])
    basic = next(l for l in data["layers"] if l["layer"] == "기본통칙")
    assert basic["status"] == "error" and "시간 초과" in basic["message"]


async def test_unified_search_deduplicates_repeated_domains(monkeypatch):
    search = AsyncMock(return_value={"total": 1, "items": [{"title": "명의신탁"}]})
    monkeypatch.setattr(server, "search_documents", search)
    label, result = await call("search_taxlaw", {"query": "명의신탁", "domains": ["decision", "decision"]})
    assert label == "OK" and result["domainsSearched"] == ["decision"]
    search.assert_awaited_once()
