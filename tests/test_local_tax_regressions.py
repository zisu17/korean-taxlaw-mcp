"""지방세 조회의 오답 방지 회귀 테스트."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from korean_taxlaw_mcp.domains import local_tax
from korean_taxlaw_mcp.errors import ErrorCode, NtsError
from korean_taxlaw_mcp.olta_client import detail_url


async def test_search_fetches_enough_result_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    offsets: list[int] = []

    async def fake_search_html(kind: str, **kwargs: object) -> str:
        offset = int(kwargs["offset"])
        offsets.append(offset)
        return str(offset)

    def fake_rows(html: str) -> list[dict[str, str]]:
        offset = int(html)
        return [
            {"num": str(offset + i), "documentNumber": f"지방세제과-{offset + i}", "title": "t"}
            for i in range(10)
        ]

    monkeypatch.setattr(local_tax, "search_html", fake_search_html)
    monkeypatch.setattr(local_tax, "parse_rows", fake_rows)
    monkeypatch.setattr(local_tax, "parse_total", lambda _html: 35)

    result = await local_tax.search_local_documents(
        kinds=["interpretation"], query="924", limit=30, doc_number_mode=True
    )

    assert offsets == [0, 10, 20]
    assert len(result["items"]) == 30


async def test_lookup_propagates_upstream_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(**_kwargs: object) -> dict[str, object]:
        raise NtsError(ErrorCode.TIMEOUT, "upstream timed out")

    monkeypatch.setattr(local_tax, "search_local_documents", fail)

    with pytest.raises(NtsError) as raised:
        await local_tax.lookup_local_by_document_number("부동산세제과-1794")
    assert raised.value.code == ErrorCode.TIMEOUT


@pytest.mark.parametrize("value", ["not-a-date", "2026-02-30", "20261301"])
async def test_invalid_local_search_dates_are_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    async def should_not_call(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("잘못된 날짜로 upstream을 호출하면 안 된다")

    monkeypatch.setattr(local_tax, "search_html", should_not_call)
    with pytest.raises(NtsError) as raised:
        await local_tax.search_local_documents(
            kinds=["interpretation"], query="신탁", date_to=value
        )
    assert raised.value.code == ErrorCode.INVALID_INPUT


def test_court_source_url_contains_required_parameters() -> None:
    parsed = urlparse(detail_url("court", "20002922", "60099210"))
    query = parse_qs(parsed.query, keep_blank_values=True)
    assert query == {
        "num": ["20002922"],
        "relationshipNum": ["60099210"],
        "srchWrd": [""],
        "menuNo": ["90010100"],
        "upperMenuId": ["90010000"],
    }


# ─── 국세 쪽 기능 추가가 지방세 도구에 번지지 않았는지 ────────────────────────
#
# 세법해석정비·대체 원천 안내·생산/등록일자 구분은 국세청 원천에만 있는 정보다.
# 지방세 원천이 주지 않는 값을 지방세 응답에 추정해 붙이면 안 된다.

#: 기존 파라미터는 이름도 필수 여부도 그대로다. `sort` 만 선택 파라미터로 더해졌다.
LOCAL_TOOL_PARAMETERS = {
    "search_local_tax_interpretations": {
        "date_from", "date_to", "document_number", "limit", "page", "query", "sort", "tax_type",
        "type",
    },
    "search_local_tax_decisions": {
        "case_number", "date_from", "date_to", "limit", "page", "query", "sort", "tax_type", "type",
    },
    "lookup_local_tax_document": {
        "body_limit", "detail", "document_id", "document_number", "include_full_text", "kind",
        "relationship_num",
    },
}
#: 국세청 원천에서만 나오는 응답 필드
NATIONAL_ONLY_FIELDS = {
    "maintenance", "maintenanceStatus", "maintenanceCheck", "alternateSource", "coverage",
    "postedDate", "productionDate", "dateBasis",
}


def _keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


async def _call(name: str, args: dict) -> tuple[str, dict]:
    import json

    from fastmcp import Client

    from korean_taxlaw_mcp.server import mcp

    async with Client(mcp) as client:
        result = await client.call_tool(name, args)
    text = result.content[0].text
    return text.split("]")[0].lstrip("["), json.loads(text[text.index("\n") + 1:])


@pytest.fixture
def olta(monkeypatch: pytest.MonkeyPatch, html_fixture):
    """지방세 사이트를 저장된 실제 HTML 로 대신한다."""
    requests: list[tuple[str, str, dict]] = []

    async def fake_search_html(kind: str, **kwargs: object) -> str:
        requests.append(("search", kind, dict(kwargs)))
        if kwargs.get("doc_number_mode"):
            exact = kind == "interpretation" and kwargs.get("query") == "1794"
            return html_fixture("olta_docnumber_exact" if exact else "olta_docnumber_partial")
        return html_fixture(f"olta_search_{kind}")

    async def fake_detail_html(kind: str, num: str, **kwargs: object) -> str:
        requests.append(("detail", kind, {"num": num, **kwargs}))
        return html_fixture(f"olta_detail_{kind}")

    monkeypatch.setattr(local_tax, "search_html", fake_search_html)
    monkeypatch.setattr(local_tax, "detail_html", fake_detail_html)
    return requests


async def test_local_tool_parameters_are_unchanged() -> None:
    from fastmcp import Client

    from korean_taxlaw_mcp.server import mcp

    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}

    for name, expected in LOCAL_TOOL_PARAMETERS.items():
        schema = tools[name].inputSchema
        assert set(schema["properties"]) == expected, name
        assert schema.get("required", []) == [], name


async def test_local_search_carries_no_national_only_fields(olta) -> None:
    from korean_taxlaw_mcp.domains import maintenance

    label, data = await _call("search_local_tax_interpretations", {"query": "취득세"})

    assert label == "OK"
    assert len(data["items"]) == 10
    assert all(item["documentNumber"] and item["documentId"] for item in data["items"])
    assert not NATIONAL_ONLY_FIELDS & _keys(data)
    assert maintenance._index is None  # 국세청 정비 목록을 받지도 않는다


async def test_local_lookup_by_document_number_still_requires_an_exact_match(olta) -> None:
    label, data = await _call("lookup_local_tax_document", {"document_number": "부동산세제과-1794"})

    assert label == "OK"
    assert data["exactMatch"] is True and data["kind"] == "interpretation"
    assert data["document"]["taxLevel"] == "local"
    assert data["document"]["question"] and data["document"]["answer"]
    assert not NATIONAL_ONLY_FIELDS & _keys(data)
    # 문서번호 검색 모드로 일련번호를 찾고, 일치한 문서의 상세만 연다
    assert olta[0][0] == "search" and olta[0][2]["doc_number_mode"] is True
    assert [kind for action, kind, _ in olta if action == "detail"] == ["interpretation"]


async def test_local_partial_number_matches_are_not_promoted_to_the_answer(olta) -> None:
    """사이트의 문서번호 검색은 부분일치다. 비슷한 번호를 정답으로 내놓지 않는다."""
    label, data = await _call("lookup_local_tax_document", {"document_number": "가상세제과-924"})

    assert label == "NOT_FOUND"
    assert not NATIONAL_ONLY_FIELDS & _keys(data)
    assert all(action == "search" for action, _kind, _ in olta)  # 상세를 열지 않는다


async def test_local_decision_search_parses_every_source(olta) -> None:
    label, data = await _call("search_local_tax_decisions", {"query": "취득세", "limit": 5})

    assert label == "OK"
    assert data["items"]
    assert not NATIONAL_ONLY_FIELDS & _keys(data)


async def test_maintenance_status_is_never_attached_to_a_local_document() -> None:
    """지방세 유권해석도 domain 이 interpretation 이다. 국세청 정비 목록과 대조하면
    부서-일련번호가 우연히 같은 국세 예규의 상태가 붙을 수 있다."""
    from korean_taxlaw_mcp.domains import maintenance

    document = {
        "taxLevel": "local", "domain": "interpretation", "kind": "interpretation",
        "documentNumber": "부동산세제과-1794(2026.6.9.)호", "documentId": "30001",
    }

    assert await maintenance.attach(document) == document
    assert maintenance._index is None


# ─── 지방세 정렬 ──────────────────────────────────────────────────────────────
#
# 지방세 사이트의 정렬 선택 상자는 정확도순(RANK)과 최신순(DATE) 두 가지다(실측).
# 원천이 주는 두 값만 노출하고, 기본값은 이전과 같은 정확도순이다.

async def test_local_search_defaults_to_relevance_as_before(olta) -> None:
    label, data = await _call("search_local_tax_interpretations", {"query": "취득세", "type": "mois"})

    assert label == "OK"
    assert data["sort"] == "relevance"
    assert [request[2]["sort"] for request in olta] == ["RANK"]


async def test_local_latest_sort_is_passed_to_the_site(olta) -> None:
    label, data = await _call(
        "search_local_tax_decisions", {"query": "취득세", "type": "tribunal", "sort": "latest"}
    )

    assert label == "OK"
    assert data["sort"] == "latest"
    assert [request[2]["sort"] for request in olta] == ["DATE"]


async def test_local_latest_sort_merges_kinds_by_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """종류별로 받은 최신순을 그대로 이어 붙이면 앞 종류가 건수를 다 채워, 뒤 종류의 더
    최근 문서가 밀린다."""
    rows = {
        "interpretation": [("101", "2026-03-01"), ("102", "2026-01-01")],
        "moleg": [("201", "2026-06-01"), ("202", "2026-02-01")],
    }

    async def fake_search_html(kind: str, **_kwargs: object) -> str:
        return kind

    def fake_rows(html: str) -> list[dict[str, str]]:
        return [
            {"num": num, "documentNumber": f"문서-{num}", "title": "t", "registrationDate": day}
            for num, day in rows[html]
        ]

    monkeypatch.setattr(local_tax, "search_html", fake_search_html)
    monkeypatch.setattr(local_tax, "parse_rows", fake_rows)
    monkeypatch.setattr(local_tax, "parse_total", lambda html: len(rows[html]))

    latest = await local_tax.search_local_documents(
        kinds=["interpretation", "moleg"], query="취득세", sort="latest", limit=3
    )
    relevance = await local_tax.search_local_documents(
        kinds=["interpretation", "moleg"], query="취득세", limit=3
    )

    assert [item["documentId"] for item in latest["items"]] == ["201", "101", "202"]
    assert [item["documentId"] for item in relevance["items"]] == ["101", "102", "201"]  # 이전과 같다
    assert latest["total"] == relevance["total"] == 4


async def test_unknown_local_sort_is_rejected() -> None:
    with pytest.raises(NtsError) as raised:
        await local_tax.search_local_documents(kinds=["interpretation"], query="취득세", sort="oldest")
    assert raised.value.code == ErrorCode.INVALID_INPUT
