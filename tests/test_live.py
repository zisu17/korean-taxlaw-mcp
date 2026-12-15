"""실제 국세법령정보시스템 대상 통합 테스트.

`NTS_LIVE=1 pytest --live` 로만 돈다. 두 가지를 확인한다.

요구 사양의 검증 케이스가 실제 데이터에서 통과하는지 확인한다. fixture만으로는 알 수
없는 사이트 응답 구조의 변경도 여기서 잡는다.
"""

from __future__ import annotations

import json

import pytest

from korean_taxlaw_mcp.action_client import close_client
from korean_taxlaw_mcp.codes import DECISION_RESULT, DOC_CLASS, ISSUING_AGENCY, TAX_TYPE
from korean_taxlaw_mcp.domains.documents import (
    DECISION_CLASSES,
    INTERPRETATION_CLASSES,
    search_documents,
)
from korean_taxlaw_mcp.query import SORT
from korean_taxlaw_mcp.server import mcp


@pytest.fixture(autouse=True)
async def _close():
    yield
    await close_client()


async def call(name: str, args: dict) -> tuple[str, dict | None]:
    from fastmcp import Client

    async with Client(mcp) as client:
        result = await client.call_tool(name, args)
    text = result.content[0].text
    label = text.split("]")[0].lstrip("[")
    try:
        return label, json.loads(text[text.index("\n") + 1 :])
    except ValueError:
        return label, None


# ─── 요구 사양의 검증 케이스 ───────────────────────────────────────────────────

@pytest.mark.parametrize(
    "document_number,expected_type,expected_domain",
    [
        ("서면-2026-법규재산-0119", "질의회신", "interpretation"),
        ("서면-2026-법규재산-0109", "질의회신", "interpretation"),
        ("적부-국세청-2026-0119", "과세적부", "decision"),
    ],
)
async def test_required_exact_lookups(document_number, expected_type, expected_domain) -> None:
    label, data = await call(
        "lookup_tax_document", {"document_number": document_number, "body_limit": 2000}
    )
    assert label == "OK", data
    assert data["found"] is True and data["exactMatch"] is True
    assert data["domain"] == expected_domain
    doc = data["document"]
    assert doc["documentNumber"] == document_number
    assert doc["documentType"] == expected_type
    assert doc["title"]
    assert doc["sourceUrl"].startswith("https://taxlaw.nts.go.kr/")
    # 본문이 실제로 붙어 있어야 한다 — 이게 korean-law-mcp 로 안 되는 부분이다.
    # 절 분해가 되면 본문은 절 필드로, 안 되면 fullText 로 온다(중복 전송 없음).
    body_fields = ("fullText", "facts", "question", "reasoning", "conclusion",
                   "claimantView", "agencyView", "relatedLawsText", "answer", "preamble")
    assert any(doc.get(f) for f in body_fields), "본문이 비었다"


async def test_required_variants_resolve_to_same_document() -> None:
    """표기 편차를 실제 서버 조회로 확인한다."""
    seen = set()
    for raw in [
        "서면-2026-법규재산-0119",
        "서면 2026 법규재산 0119",
        "서면2026법규재산0119",
        "질의회신 서면-2026-법규재산-0119",
        "국세청 서면-2026-법규재산-0119",
    ]:
        label, data = await call("lookup_tax_document", {"document_number": raw, "body_limit": 600})
        assert label == "OK", (raw, data)
        seen.add(data["document"]["ntstDcmId"])
    assert len(seen) == 1, f"같은 문서로 수렴하지 않았다: {seen}"


async def test_partial_number_is_never_answered_as_exact() -> None:
    """'법규재산-0119' — 사이트는 여러 건을 주지만 exact 는 없다."""
    label, data = await call("lookup_tax_document", {"document_number": "법규재산-0119"})
    assert label == "NOT_FOUND"
    detail = data["error"]["detail"]
    assert detail["exactMatch"] is False
    assert "document" not in detail
    assert detail["similarDocuments"], "유사문서가 있어야 한다(사이트가 부분일치를 준다)"


async def test_duplicate_document_number_requires_context() -> None:
    """구형 문서번호는 연도 없이 재사용돼 번호만으로 한 건을 확정할 수 없다."""
    label, data = await call(
        "lookup_tax_document",
        {"document_number": "법인46012-1784", "include_full_text": False},
    )
    assert label == "AMBIGUOUS_DOCUMENT_NUMBER", data
    candidates = data["error"]["detail"]["candidates"]
    assert {item["ntstDcmId"] for item in candidates} == {
        "010000000000091224",
        "010000000000062896",
    }

    label, data = await call(
        "lookup_tax_document",
        {
            "document_number": "법인46012-1784",
            "context_query": "퇴직금",
            "include_full_text": False,
        },
    )
    assert label == "OK", data
    assert data["resolvedBy"] == "document_number_and_context"
    assert data["candidateCount"] == 2
    assert data["document"]["ntstDcmId"] == "010000000000062896"


async def test_duplicate_document_number_via_unified_search() -> None:
    label, data = await call("search_taxlaw", {"query": "법인46012-1784"})
    assert label == "AMBIGUOUS_DOCUMENT_NUMBER", data
    assert data["error"]["detail"]["candidateCount"] == 2
    label, data = await call("search_taxlaw", {"query": "법인46012-1784 퇴직금"})
    assert label == "OK", data
    assert data["resolvedBy"] == "document_number_and_context"
    assert data["document"]["ntstDcmId"] == "010000000000062896"


async def test_required_keyword_searches() -> None:
    for query in ["법규재산", "상속 공동상속주택"]:
        label, data = await call("search_tax_interpretations", {"query": query, "limit": 5})
        assert label == "OK", (query, data)
        assert data["total"] > 0
        assert data["items"]


# ─── 검색 문법이 사이트에서 실제로 그 의미인지 ─────────────────────────────────

async def test_and_or_not_set_algebra_holds_upstream() -> None:
    """AND/OR/NOT 이 집합 연산과 정확히 맞아야 한다.

    OR 를 broken bar(¦)로 잘못 구현하면 AND 와 같은 값이 나와 이 검증이 깨진다.
    """
    classes = list(INTERPRETATION_CLASSES)

    async def total(**kwargs) -> int:
        return (await search_documents(doc_classes=classes, limit=1, **kwargs))["total"]

    a = await total(query="상속")
    b = await total(query="증여")
    both_and = await total(query="상속 증여", match="all")
    both_or = await total(query="상속 증여", match="any")
    a_not_b = await total(query="상속", exclude=["증여"])

    assert both_and < min(a, b), "AND 가 교집합이 아니다"
    assert both_or == a + b - both_and, f"OR 가 합집합이 아니다: {both_or} != {a}+{b}-{both_and}"
    assert a_not_b == a - both_and, f"NOT 이 차집합이 아니다: {a_not_b} != {a}-{both_and}"


@pytest.mark.parametrize("sort_name", sorted(SORT))
async def test_all_sort_tokens_still_return_rows(sort_name: str) -> None:
    """허용되지 않는 정렬 필드는 오류가 아니라 조용한 0건을 낳는다."""
    result = await search_documents(
        doc_classes=list(INTERPRETATION_CLASSES), query="상속", sort=sort_name, limit=3
    )
    assert result["total"] > 0, f"sort={sort_name} 에서 0건 — 정렬 토큰이 무효해졌다"
    assert result["items"]


async def test_pagination_returns_distinct_pages() -> None:
    """startCount 는 페이지 번호다. 오프셋으로 오해하면 같은 결과가 반복된다."""
    first = await search_documents(doc_classes=["02"], page=1, limit=5, sort="latest")
    second = await search_documents(doc_classes=["02"], page=2, limit=5, sort="latest")
    ids1 = {i["ntstDcmId"] for i in first["items"]}
    ids2 = {i["ntstDcmId"] for i in second["items"]}
    assert ids1 and ids2
    assert not (ids1 & ids2), "1·2 페이지가 겹친다"


# ─── 모든 문서구분이 여전히 조회되는지 ─────────────────────────────────────────

@pytest.mark.parametrize("doc_class", list(INTERPRETATION_CLASSES) + list(DECISION_CLASSES))
async def test_every_document_class_is_reachable(doc_class: str) -> None:
    result = await search_documents(doc_classes=[doc_class], limit=2, sort="latest")
    assert result["total"] > 0, f"{doc_class}({DOC_CLASS[doc_class]}) 0건"
    assert result["items"]
    assert result["items"][0]["documentNumber"]


async def test_mixing_collections_is_rejected() -> None:
    """해석례와 결정례는 컬렉션이 달라 한 요청에 섞을 수 없다."""
    from korean_taxlaw_mcp.errors import ErrorCode, NtsError

    with pytest.raises(NtsError) as exc:
        await search_documents(doc_classes=["02", "08"], query="상속")
    assert exc.value.code == ErrorCode.INVALID_INPUT


# ─── 상세 조회 · 절 분해가 실제 데이터에서 유지되는지 ──────────────────────────

@pytest.mark.parametrize(
    "document_number,required_sections",
    [
        ("서면-2026-법규재산-0119", {"facts", "question"}),
        ("적부-국세청-2026-0119", {"facts", "claimantView", "agencyView", "reasoning", "conclusion"}),
        ("조심-2025-인-4460", {"facts", "reasoning", "conclusion"}),
    ],
)
async def test_section_split_survives_on_live_data(document_number, required_sections) -> None:
    label, data = await call(
        "lookup_tax_document", {"document_number": document_number, "body_limit": 60_000}
    )
    assert label == "OK", data
    doc = data["document"]
    missing = {s for s in required_sections if not doc.get(s)}
    assert not missing, f"{document_number}: 절 누락 {missing}"


# ─── 행정 해석기준 · 서식 ──────────────────────────────────────────────────────

@pytest.mark.smoke
async def test_basic_ruling_live() -> None:
    label, data = await call(
        "search_tax_guidance",
        {"kind": "basic_ruling", "law_name": "상속세 및 증여세법", "query": "상속재산", "limit": 5},
    )
    assert label == "OK", data
    assert data["items"]
    assert any(i.get("text") for i in data["items"]), "기본통칙 본문이 사라졌다"


async def test_execution_standard_live_still_lacks_body() -> None:
    """원본이 본문을 주기 시작하면 안내 문구를 고쳐야 한다."""
    label, data = await call(
        "search_tax_guidance",
        {"kind": "execution_standard", "law_name": "상속증여세 집행기준", "limit": 5},
    )
    assert label == "OK", data
    assert data["items"]
    assert all("text" not in i for i in data["items"])


@pytest.mark.parametrize("kind", ["notice", "directive"])
async def test_notice_directive_live(kind: str) -> None:
    label, data = await call("search_tax_guidance", {"kind": kind, "limit": 5})
    assert label == "OK", data
    assert data["total"] > 0
    assert data["items"]


@pytest.mark.smoke
async def test_forms_live() -> None:
    label, data = await call("search_tax_forms", {"query": "상속세", "limit": 5})
    assert label == "OK", data
    assert data["items"]
    assert data["items"][0]["formName"]


# ─── 코드표가 원본과 여전히 일치하는지 ─────────────────────────────────────────

async def test_code_tables_still_match_upstream() -> None:
    """코드표를 상수로 고정했으므로 원본이 바뀌면 즉시 알아야 한다."""
    from korean_taxlaw_mcp.action_client import call_action

    groups_raw = await call_action(
        "ACMCMA001MR01",
        {"cmCodeDVOList": [{"cmnClsfCd": c} for c in ("19378", "19387", "19425", "19375")]},
    )
    groups = {g["cmnClsfCd"]: g["cmCodeDVOList"] for g in groups_raw if g}
    for group_id, table in (
        ("19378", DOC_CLASS), ("19425", ISSUING_AGENCY), ("19375", DECISION_RESULT),
    ):
        live_codes = {c["cdVval"]: c["cdVvalKrnNm"] for c in groups[group_id]}
        for code, label in table.items():
            assert live_codes.get(code) == label, f"{group_id}/{code}: 상수={label} 원본={live_codes.get(code)}"
    live_tax = {c["cdVval"]: c["cdVvalKrnNm"] for c in groups["19387"]}
    for code, label in TAX_TYPE.items():
        if code == "999":
            continue
        assert live_tax.get(code) == label, f"세목 {code}: 상수={label} 원본={live_tax.get(code)}"


# ─── 층별 근거 수집 ────────────────────────────────────────────────────────────

async def test_tax_research_live() -> None:
    label, data = await call(
        "tax_research",
        {"question": "부모가 자녀에게 시가보다 낮은 가격으로 아파트를 양도하면 증여세가 발생하는지",
         "limit_per_layer": 3},
    )
    assert label == "OK", data
    layers = {L["layer"]: L for L in data["layers"]}
    # 법령 층(법률·시행령·시행규칙은 한 층으로 병합)은 범위 밖임을 명시해야 한다
    statute = layers["법률·시행령·시행규칙"]
    assert statute["status"] == "not_covered"
    assert "korean-law-mcp" in statute["message"]
    # 국세청 자료 층은 실제로 결과가 있어야 한다
    assert layers["국세청 해석례"]["status"] == "found"
    assert layers["국세청 해석례"]["total"] > 0
    # 판단을 만들지 않는다는 경고가 실려야 한다
    assert "법률적 판단" in data["disclaimer"]


# ─────────────────────────────────────────────────────────────────────────────
# 지방세 (한국지방세연구원 지방세 법령정보시스템)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
async def _close_olta():
    yield
    from korean_taxlaw_mcp.olta_client import close_client as close_olta

    await close_olta()


LOCAL_KINDS = ["interpretation", "moleg", "local_gov", "tribunal", "audit", "court", "constitutional"]


@pytest.mark.parametrize("kind", LOCAL_KINDS)
async def test_local_every_source_is_reachable(kind: str) -> None:
    """7종 전부 검색이 되고 행이 파싱돼야 한다.

    menuNo 누락 시 법원 판례가 500 을 내는 등 종류별 함정이 있어 전부 확인한다.
    """
    from korean_taxlaw_mcp.domains.local_tax import search_local_documents

    result = await search_local_documents(kinds=[kind], query="취득세", limit=5)
    assert result["total"] > 0, f"{kind}: 0건"
    assert result["items"], f"{kind}: 행 파싱 실패"
    assert all(item["documentNumber"] for item in result["items"])


async def test_local_tax_filter_actually_filters() -> None:
    """세목 필터는 `taxTitleStr` 로만 걸린다. 체크박스 이름을 보내면 무동작이다.

    부분합이 합계와 맞는지로 필터가 실제로 동작하는지 확인한다.
    """
    from korean_taxlaw_mcp.domains.local_tax import search_local_documents

    async def total(codes: list[str] | None) -> int:
        result = await search_local_documents(
            kinds=["interpretation"], query="신탁", tax_type_codes=codes, limit=1
        )
        return result["total"]

    acquisition = await total(["11100"])   # 취득세
    property_tax = await total(["24000"])  # 재산세
    both = await total(["11100", "24000"])
    assert acquisition > 0 and property_tax > 0
    assert both == acquisition + property_tax, f"{both} != {acquisition}+{property_tax}"


async def test_local_search_operators_behave_as_documented() -> None:
    """공백=AND, `|`=OR, `!`=NOT. 문서와 어긋나면 검색이 조용히 틀린다."""
    from korean_taxlaw_mcp.domains.local_tax import search_local_documents

    async def total(query: str) -> int:
        result = await search_local_documents(kinds=["interpretation"], query=query, limit=1)
        return result["total"]

    a = await total("취득세")
    b = await total("신탁")
    both_and = await total("취득세 신탁")
    explicit_and = await total("취득세&신탁")
    both_or = await total("취득세|신탁")

    assert both_and == explicit_and, "공백이 AND 가 아니다"
    assert both_and < min(a, b), "AND 가 교집합이 아니다"
    assert both_or > max(a, b), "OR 가 합집합이 아니다"


async def test_local_exact_document_number_lookup() -> None:
    from korean_taxlaw_mcp.domains.local_tax import lookup_local_by_document_number

    for raw in ["부동산세제과-1794(2026.6.9.)호", "부동산세제과-1794", "부동산세제과 1794"]:
        outcome = await lookup_local_by_document_number(
            raw, kinds=["interpretation"], include_full_text=False, body_limit=1000
        )
        assert outcome["found"] is True, raw
        assert outcome["exactMatch"] is True, raw
        document = outcome["document"]
        assert document["documentNumber"].startswith("부동산세제과-1794")
        assert document["authorityLevel"] == "local_ruling"
        assert document["sourceUrl"].startswith("https://www.olta.re.kr/")


async def test_local_partial_serial_is_never_answered_as_exact() -> None:
    """`924` 는 사이트가 `4924`·`2924` 까지 준다. exact 로 답하면 오답이다."""
    from korean_taxlaw_mcp.domains.local_tax import lookup_local_by_document_number

    outcome = await lookup_local_by_document_number(
        "924", kinds=["interpretation"], include_full_text=False
    )
    assert outcome["found"] is False
    assert outcome["exactMatch"] is False
    assert "document" not in outcome
    assert outcome["similarDocuments"], "유사문서가 있어야 한다"


@pytest.mark.parametrize("kind", LOCAL_KINDS)
async def test_local_list_to_detail_round_trip(kind: str) -> None:
    """목록에서 얻은 ID 로 상세가 실제로 열려야 한다.

    법원 판례는 `relationshipNum` 과 `srchWrd` 가 함께 가야 열린다(없으면 500).
    """
    from korean_taxlaw_mcp.domains.local_tax import get_local_document, search_local_documents

    result = await search_local_documents(kinds=[kind], query="취득세", limit=1)
    assert result["items"], kind
    row = result["items"][0]
    document = await get_local_document(
        kind,
        row["documentId"],
        relationship_num=row.get("relationshipNum"),
        fallback_document_number=row.get("documentNumber"),
        body_limit=2000,
    )
    assert document["documentNumber"], kind
    # 절 분해가 되면 본문은 절 필드로, 안 되면 fullText 로 온다(중복 전송 없음).
    body_fields = ("fullText", "summary", "question", "answer", "reasoning", "body", "preamble")
    assert any(document.get(f) for f in body_fields), f"{kind}: 본문 없음"
    assert document["sourceUrl"].startswith("https://www.olta.re.kr/")


async def test_local_tools_via_mcp_client() -> None:
    """지방세 도구가 MCP 경로로 동작하는지."""
    label, data = await call(
        "search_local_tax_interpretations", {"query": "신탁", "tax_type": "취득세", "limit": 3}
    )
    assert label == "OK", data
    assert data["taxLevel"] == "local"
    assert data["items"]
    # 검색 요약은 후보 목록 — 본문·상수 boilerplate 를 싣지 않는다
    assert all("fullText" not in item and item.get("kind") for item in data["items"])

    label, data = await call("lookup_local_tax_document", {"document_number": "924"})
    assert label == "NOT_FOUND"
    assert data["error"]["detail"]["exactMatch"] is False
    assert data["error"]["detail"]["similarDocuments"]
    assert "추측" in data["guardrail"]


# Special document types have separate source actions and must work through MCP.
@pytest.mark.parametrize("query,domain,doc_class", [
    ("감사원 심사청구 법인세", "decision", "11"),
    ("자주 찾는 쟁점별 사례 상속", "interpretation", "13"),
    ("납세자 보호 위원회 심의 사례 세무조사", "decision", "14"),
])
async def test_special_live_unified_search(query, domain, doc_class):
    label, result = await call("search_taxlaw", {"query": query, "limit_per_domain": 2})
    assert label == "OK", result
    source = result["results"][domain]
    assert source["docClass"] == doc_class
    assert 0 < len(source["items"]) <= 2


@pytest.mark.parametrize("tool,kind,query", [
    ("search_tax_interpretations", "curated_issue", "상속"),
    ("search_tax_decisions", "taxpayer_protection", "세무조사"),
])
async def test_special_live_search_to_body(tool, kind, query):
    label, result = await call(tool, {"type": kind, "query": query, "limit": 2})
    assert label == "OK", result
    assert 0 < len(result["items"]) <= 2
    document_id = result["items"][0]["ntstDcmId"]
    label, detail = await call("get_tax_document", {
        "ntst_dcm_id": document_id, "detail": "full", "body_limit": 5000,
    })
    assert label == "OK", detail
    assert detail["document"]["ntstDcmId"] == document_id
    body_fields = ("fullText", "facts", "question", "answer", "reasoning",
                   "conclusion", "claimantView", "agencyView", "preamble")
    assert any(detail["document"].get(field) for field in body_fields)


async def test_special_live_audit_attachment():
    label, result = await call("search_tax_decisions", {
        "type": "audit_appeal", "query": "2024심사636",
        "attachment_status": True, "limit": 1,
    })
    assert label == "OK", result
    assert len(result["items"]) == 1
    assert result["items"][0]["documentNumber"] == "2024심사636"
    attachment = result["items"][0]["attachment"]
    assert attachment.get("available") is True, attachment
    assert attachment["availabilityCheck"] == "file_signature_prefix_only"


@pytest.mark.parametrize("tool,kind,query", [
    ("search_tax_interpretations", "curated_issue", "상속"),
    ("search_tax_decisions", "audit_appeal", "법인세"),
    ("search_tax_decisions", "taxpayer_protection", "세무조사"),
])
async def test_special_live_pages_do_not_repeat(tool, kind, query):
    pages = []
    for page in (1, 2):
        label, result = await call(tool, {
            "type": kind, "query": query, "page": page, "limit": 2,
        })
        assert label == "OK", result
        assert 0 < len(result["items"]) <= 2
        pages.append({item.get("ntstDcmId") or item["documentNumber"] for item in result["items"]})
    assert pages[0].isdisjoint(pages[1]), (kind, pages)


# ─── 세법해석정비 · 인용 대조 ──────────────────────────────────────────────────

async def test_maintenance_list_live_shape() -> None:
    """목록 액션의 응답 구조와 규모. 구조가 바뀌면 모든 예규가 '목록에 없음'이 된다."""
    from korean_taxlaw_mcp.domains import maintenance

    maintenance.reset()
    index = await maintenance.get_index()

    assert len(index.records) >= 1000, len(index.records)
    assert index.incomplete is False
    assert index.latest_registered and index.latest_registered >= "2026-01-01"
    assert sum(1 for r in index.records if r["deletedCases"]) > 900
    assert any(r["state"] == "scheduled" for r in index.records)
    # 문서 ID 가 사례와 위치로 짝지어져 있어야 한다
    assert sum(1 for r in index.records for c in r["deletedCases"] if c.get("ntstDcmId")) > 1000


async def test_deleted_ruling_live_is_opened_through_the_maintenance_list() -> None:
    """정비로 삭제된 예규는 검색에 없지만(0건) 실재한다 — '없는 문서'로 답하면 안 된다."""
    number = "서면-2021-법령해석법인-1922"
    searched = await search_documents(doc_classes=list(INTERPRETATION_CLASSES), query=number, limit=5)
    assert not any(i["documentNumber"] == number for i in searched["items"])

    label, data = await call("lookup_tax_document", {"document_number": number, "detail": "compact"})

    assert label == "OK", data
    assert data["resolvedBy"] == "maintenance_list"
    document = data["document"]
    assert document["documentNumber"] == number
    assert document["registrationDate"] == "2021-06-16"
    status = document["maintenance"]
    assert status["status"] == "deleted", status
    kept = status["records"][0]["maintainedCases"]
    assert kept[0]["documentNumber"] == "기획재정부 조세정책과-1837"


async def test_maintained_ruling_live_points_back_to_the_deleted_one() -> None:
    label, data = await call(
        "lookup_tax_document", {"document_number": "기획재정부 조세정책과-1837", "detail": "compact"}
    )

    assert label == "OK", data
    status = data["document"]["maintenance"]
    assert status["status"] == "maintained", status
    deleted = [c["documentNumber"] for r in status["records"] for c in r["deletedCases"]]
    assert "서면-2021-법령해석법인-1922" in deleted


async def test_unlisted_ruling_live_is_not_called_valid() -> None:
    label, data = await call(
        "lookup_tax_document", {"document_number": "서면-2026-법규재산-0119", "detail": "compact"}
    )

    assert label == "OK", data
    status = data["document"]["maintenance"]
    assert status["status"] == "not_listed"
    assert "유효성 보증이 아닙니다" in status["note"]


async def test_maintenance_search_live() -> None:
    label, data = await call(
        "search_tax_interpretations", {"type": "maintenance", "query": "상시근로자 법인전환"}
    )

    assert label == "OK", data
    assert data["listTotal"] >= 1000
    assert any(
        case["documentNumber"] == "서면-2021-법령해석법인-1922"
        for item in data["items"] for case in item["deletedCases"]
    )


async def test_verify_citations_live() -> None:
    label, data = await call("verify_tax_citations", {"text": (
        "서면-2021-법령해석법인-1922(2021.6.16.) 및 기획재정부 조세정책과-1837, 2023.9.5. 참조. "
        "서면-2099-법인-9999 도 같은 취지이다. 「조세특례제한법」 제29조의7."
    )})

    assert label == "OK", data
    by_number = {item["cited"]: item for item in data["items"]}
    deleted = by_number["서면-2021-법령해석법인-1922"]
    assert (deleted["existence"], deleted["dateCheck"]) == ("confirmed", "match")
    assert deleted["maintenance"]["status"] == "deleted"
    assert deleted["contentCheck"] == "not_checked"
    assert by_number["기획재정부 조세정책과-1837"]["maintenance"]["status"] == "maintained"
    assert by_number["서면-2099-법인-9999"]["existence"] == "not_found"
    assert data["lawCitations"]["status"] == "not_checked"


# ─── 심판례: 표기 변형과 미수록 결정 ───────────────────────────────────────────

@pytest.mark.parametrize(
    "written", ["조심-2025-서-2155", "조심2025서2155", "조심 2025서 2155", "조심2025서02155"]
)
async def test_tribunal_case_number_notations_live(written: str) -> None:
    label, data = await call("lookup_tax_document", {"document_number": written, "detail": "compact"})

    assert label == "OK", data
    assert data["document"]["documentNumber"] == "조심-2025-서-2155"


@pytest.mark.parametrize("written", ["조심 2026중1304", "조심 2026중 1304"])
async def test_unposted_tribunal_decision_live_is_redirected(written: str) -> None:
    """국세청 수록은 결정일보다 늦다. 수록 전에는 다시 찾을 곳을, 수록 뒤에는 문서를 준다."""
    label, data = await call("lookup_tax_document", {"document_number": written, "detail": "compact"})

    if label == "OK":  # 그사이 수록되었다
        assert data["document"]["documentNumber"] == "조심-2026-중-1304"
        return
    assert label == "NOT_FOUND", data
    detail = data["error"]["detail"]
    assert detail["normalizedDocumentNumber"] == "조심-2026-중-1304"
    assert detail["alternateSource"]["arguments"] == {
        "domain": "tax_tribunal", "query": "조심 2026중1304",
    }
    assert detail["coverage"]["latestProductionDate"] >= "2026-10-01"


# ─── 날짜 · 정렬 ───────────────────────────────────────────────────────────────

async def test_production_and_posting_dates_live_are_different_orders() -> None:
    by_decision = await search_documents(doc_classes=["08"], sort="latest", limit=10)
    by_posting = await search_documents(doc_classes=["08"], sort="recently_posted", limit=10)

    decided = [i["registrationDate"] for i in by_decision["items"]]
    posted = [i["postedDate"] for i in by_posting["items"]]
    assert decided == sorted(decided, reverse=True)
    assert posted == sorted(posted, reverse=True)
    assert by_decision["sort"] == "latest" and by_posting["sort"] == "recently_posted"
    # 수록일은 결정일보다 앞설 수 없다
    assert all(i["postedDate"] >= i["registrationDate"] for i in by_posting["items"])


async def test_posted_date_filter_live() -> None:
    recent = await search_documents(doc_classes=["08"], sort="recently_posted", limit=1)
    newest = recent["items"][0]["postedDate"]

    result = await search_documents(
        doc_classes=["08"], date_from=newest, date_basis="posted", sort="recently_posted", limit=5
    )

    assert result["dateBasis"] == "posted"
    assert result["items"] and all(i["postedDate"] >= newest for i in result["items"])


# ─── 기본통칙 · 집행기준 ───────────────────────────────────────────────────────

async def test_basic_rulings_live_past_the_300th() -> None:
    args = {"kind": "basic_ruling", "law_name": "법인세법", "limit": 50}
    label, page7 = await call("search_tax_guidance", {**args, "page": 7})

    assert label == "OK", page7
    assert page7["total"] > 300, page7["total"]
    assert len(page7["items"]) == 50
    numbered = next(i for i in page7["items"] if i.get("number"))

    label, one = await call(
        "get_tax_guidance", {"kind": "basic_ruling", "law_name": "법인세법", "number": numbered["number"]}
    )
    assert label == "OK", one
    assert one["item"]["itemId"] == numbered["itemId"]


async def test_every_execution_standard_book_live_has_editions() -> None:
    """발간물 식별자가 바뀌면 연도 목록이 0건이 된다(조세특례제한법에서 실제로 있었다)."""
    from korean_taxlaw_mcp.domains.guidance import EXECUTION_STANDARD_BOOKS, _year_rows, _years

    # 발간물마다 요청 1회 — 15건이라 기본 요청 한도(버스트 20) 안에서 끝난다
    for book in EXECUTION_STANDARD_BOOKS:
        rows = await _year_rows(book)
        assert _years(rows), f"{book['ntstNm']}: 연도 목록이 비었다(발간물 식별자 변경?)"
        newest = max(rows, key=lambda r: str(r.get("rgtYr") or ""))
        assert newest.get("fleId") and newest.get("fleSn") is not None, book["ntstNm"]


async def test_execution_standard_item_body_live() -> None:
    """PDF 에서 해당 조항만 발췌한다. PDF 틀이 바뀌면 여기서 먼저 깨진다."""
    label, data = await call(
        "get_tax_guidance",
        {"kind": "execution_standard", "law_name": "법인세법", "title": "벌과금 등의 손금불산입"},
    )

    assert label == "OK", data
    assert data["lawName"] == "법인세 집행기준"
    item = data["item"]
    assert "text" in item, data.get("textUnavailableReason")
    assert "벌과금" in item["text"] and "손금에 산입하지 아니한다" in item["text"]
    assert "집행기준" not in item["text"]  # 표지·머리글이 섞이지 않는다
    assert len(item["text"]) < 3000  # 옆 조항까지 끌려오지 않는다
    first, last = data["textSource"]["pages"]
    assert first <= item["pdfPage"] + 2 and last >= first
    assert "downloadFile.do?fleId=" in data["pdf"]["url"]


# ─── tax_research ──────────────────────────────────────────────────────────────

async def test_tax_research_live_keeps_the_issue_word() -> None:
    label, data = await call(
        "tax_research",
        {"question": "특수관계인 간 부동산 저가양수 시 부당행위계산 부인의 시가 산정",
         "law": "법인세법", "article": "제52조", "limit_per_layer": 3},
    )

    assert label == "OK", data
    keywords = data["extracted"]["keywords"]
    assert "시가" in keywords and len(keywords) >= 5, keywords
    layers = {L["layer"]: L for L in data["layers"]}
    assert layers["세법집행기준"]["target"].startswith("법인세 집행기준")
    assert all(i["number"].startswith("52-") for i in layers["세법집행기준"]["items"])
    assert layers["국세청 해석례"]["status"] == "found"


async def test_tax_research_live_hands_over_the_supplementary_provisions() -> None:
    label, data = await call(
        "tax_research",
        {"question": "자녀세액공제 2026 귀속 연령 기준", "law": "소득세법", "article": "제59조의2",
         "keywords": ["자녀세액공제"], "limit_per_layer": 3},
    )

    assert label == "OK", data
    statute = next(L for L in data["layers"] if L["layer"].startswith("법률"))
    assert statute["followUp"][0]["arguments"] == {"lawName": "소득세법", "jo": "부칙"}
    rulings = next(L for L in data["layers"] if L["layer"] == "국세청 해석례")
    assert any("자녀세액공제" in i["title"] + i.get("summary", "") for i in rulings["items"])


# ─── 지방세 정렬 ───────────────────────────────────────────────────────────────

@pytest.mark.smoke
async def test_local_latest_sort_live() -> None:
    """사이트의 정렬 선택값(DATE)이 그대로 먹는지. 같은 조건이면 건수는 정렬과 무관해야 한다."""
    args = {"query": "취득세 중과", "type": "mois", "limit": 10}
    label, by_rank = await call("search_local_tax_interpretations", args)
    assert label == "OK", by_rank
    label, by_date = await call("search_local_tax_interpretations", {**args, "sort": "latest"})
    assert label == "OK", by_date

    dates = [item["registrationDate"] for item in by_date["items"]]
    assert dates == sorted(dates, reverse=True)
    assert by_date["total"] == by_rank["total"]
    assert (by_rank["sort"], by_date["sort"]) == ("relevance", "latest")
    assert dates != [item["registrationDate"] for item in by_rank["items"]]


# ─── 자치단체 회신·요약표·고시 연혁·시가표준액 ────────────────────────────────

async def test_added_sources_live() -> None:
    """원천 화면 구조가 바뀌면 여기서 먼저 깨진다."""
    label, data = await call("lookup_local_tax_document", {"document_number": "서울세제-4822", "detail": "compact"})
    assert label == "OK" and data["document"]["registrationDate"] == "2020-03-25", data

    label, data = await call("get_tax_guidance", {"kind": "summary_table", "title": "당좌대출"})
    assert label == "OK" and "연4.6%" in data["text"] and data["lastModified"], data

    label, found = await call("search_tax_guidance", {"kind": "notice", "query": "현금영수증가맹점"})
    assert label == "OK", found
    label, data = await call("get_tax_guidance", {"kind": "notice", "item_id": found["items"][0]["noticeId"]})
    assert label == "OK" and len(data["history"]) >= 9 and data["attachment"]["url"], data

    label, data = await call("search_tax_guidance", {"kind": "local_standard_price", "limit": 100})
    assert label == "OK" and data["total"] >= 50 and len(data["items"]) == data["total"], data
