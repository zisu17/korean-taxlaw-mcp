"""검색 정확도 — 사건번호 표기, 날짜·정렬의 의미, 미수록 결정 안내, tax_research 검색어.

여기서 지키는 계약:

1. 공백·하이픈·0 채움이 달라도 같은 사건번호로 본다. 자유 문장을 번호로 오인하지 않는다.
2. 생산일자(회신·결정·선고일)와 등록일자(시스템 수록일)를 섞지 않는다. 적용된 정렬과
   날짜 기준을 응답에 밝힌다. 최신순을 강제하지 않는다.
3. 국세청에 아직 없는 결정을 '없는 결정'으로 끝내지 않고 다시 찾을 곳을 알려 준다.
4. tax_research 는 질문 뒤쪽의 쟁점어('시가')를 버리지 않고, 좁은 조건에서 못 찾으면
   조건을 풀되 무엇으로 찾았는지 남긴다.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from korean_taxlaw_mcp import research
from korean_taxlaw_mcp.doc_number import is_same_doc_number, lookup_candidates, parse_doc_number
from korean_taxlaw_mcp.domains import lookup
from korean_taxlaw_mcp.domains.documents import search_documents
from korean_taxlaw_mcp.errors import ErrorCode, NtsError

from .conftest import load, requires_fixtures
from .test_tools import call, upstream  # noqa: F401 — upstream 은 pytest fixture

pytestmark = requires_fixtures


# ─── 날짜 · 정렬 ──────────────────────────────────────────────────────────────

async def test_default_sort_depends_on_whether_there_is_a_query(upstream) -> None:
    upstream.default_search = "search_tribunal"

    browsing = await search_documents(doc_classes=["08"])
    searching = await search_documents(doc_classes=["08"], query="가산세")

    assert browsing["sort"] == "latest"
    assert searching["sort"] == "relevance"  # 최신순을 강제하지 않는다
    assert [p["sortField"] for p in upstream.searches()] == ["DCM_RGT_DTM/DESC", "SCORE/DESC"]


async def test_recently_posted_sorts_by_the_posting_date_and_shows_it(upstream) -> None:
    upstream.default_search = "search_tribunal"

    result = await search_documents(doc_classes=["08"], sort="recently_posted")

    assert upstream.searches()[0]["sortField"] == "FRS_RGT_DTM/DESC"
    assert result["sort"] == "recently_posted"
    row = load("search_tribunal")["body"][0]["dcm"]
    first = result["items"][0]
    assert first["postedDate"] == f"{row['FRS_RGT_DTM'][:4]}-{row['FRS_RGT_DTM'][4:6]}-{row['FRS_RGT_DTM'][6:8]}"
    assert first["registrationDate"] == f"{row['DCM_RGT_DTM_S'][:4]}-{row['DCM_RGT_DTM_S'][4:6]}-{row['DCM_RGT_DTM_S'][6:8]}"


async def test_date_filter_states_which_date_it_used(upstream) -> None:
    upstream.default_search = "search_tribunal"

    produced = await search_documents(doc_classes=["08"], date_from="2026-10-01")
    posted = await search_documents(doc_classes=["08"], date_from="2026-10-01", date_basis="posted")
    undated = await search_documents(doc_classes=["08"], query="가산세")

    by_basis = [p["schDtBase"] for p in upstream.searches()]
    assert by_basis[:2] == ["DCM_RGT_DTM", "FRS_RGT_DTM"]
    assert produced["dateBasis"] == "production" and "postedDate" not in produced["items"][0]
    assert posted["dateBasis"] == "posted" and posted["items"][0]["postedDate"]
    assert "dateBasis" not in {k for k, v in undated.items() if v is not None}


async def test_unknown_sort_is_rejected_instead_of_silently_returning_nothing(upstream) -> None:
    with pytest.raises(NtsError) as raised:
        await search_documents(doc_classes=["08"], sort="newest")
    assert raised.value.code == ErrorCode.INVALID_INPUT
    assert upstream.calls == []


async def test_search_tools_expose_the_date_basis_and_posting_sort(upstream) -> None:
    upstream.default_search = "search_tribunal"

    label, data = await call(
        "search_tax_decisions",
        {"type": "tribunal", "sort": "recently_posted", "date_from": "2026-10-01", "date_basis": "posted"},
    )

    assert label == "OK"
    assert data["sort"] == "recently_posted" and data["dateBasis"] == "posted"
    sent = upstream.searches()[0]
    assert (sent["sortField"], sent["schDtBase"]) == ("FRS_RGT_DTM/DESC", "FRS_RGT_DTM")


async def test_detail_separates_production_and_posting_dates(upstream) -> None:
    upstream.detail_by_id["010000000000514814"] = "detail_deleted_ruling"

    _, data = await call("get_tax_document", {"ntst_dcm_id": "010000000000514814"})

    document = data["document"]
    assert document["productionDate"] == "2021-06-16"  # 회신일
    assert document["registrationDate"] == "2021-06-16"  # 같은 값의 이전 이름
    assert document["postedDate"] == "2021-08-02"  # 시스템 수록일
