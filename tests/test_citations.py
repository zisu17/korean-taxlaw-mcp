"""인용 대조(verify_tax_citations).

여기서 지키는 계약:

1. 번호가 실재한다는 사실과 인용이 옳다는 판단을 섞지 않는다 — 내용 대조는 언제나
   ``not_checked`` 이고, 전체를 뭉뚱그린 '검증 완료' 값은 없다.
2. 조회 실패(unverified)를 부존재(not_found)로 바꾸지 않는다.
3. 번호 모양에 맞는 원천에서만 찾는다 — 지방세 번호를 국세청에서, 국세 예규를
   지방세에서 찾지 않는다.
4. 지방세 원천이 주지 않는 정비 상태를 추정해 붙이지 않는다.
"""

from __future__ import annotations

import pytest

from korean_taxlaw_mcp import citations
from korean_taxlaw_mcp.citations import Citation, extract_citations, extract_law_citations
from korean_taxlaw_mcp.errors import ErrorCode, NtsError

from .conftest import requires_fixtures
from .test_tools import call, upstream  # noqa: F401 — upstream 은 pytest fixture

pytestmark = requires_fixtures

PARAGRAPH = """개인사업자가 법인전환한 경우 상시근로자 수는 서면-2021-법령해석법인-1922(2021.6.16.)에 따른다.
같은 취지로 기획재정부 조세정책과-1837, 2023.9.5. 및 조심 2026중1304, 2026.11.24. 참조.
대법원 2024. 5. 30. 선고 2024두55396 판결, 서면인터넷방문상담4팀-1114, 부가46015-2224,
적부-국세청-2026-0119, 헌재 2019헌바107 도 같다. 서면-2021-법령해석법인-1922 를 다시 인용한다.
「소득세법」 제59조의2 제1항 및 조세특례제한법 제29조의7 참조."""


# ─── 번호 추출 (네트워크 없음) ────────────────────────────────────────────────

def test_citations_are_extracted_with_their_dates() -> None:
    found = {c.number: c for c in extract_citations(PARAGRAPH)}

    assert list(found) == [
        "서면-2021-법령해석법인-1922",
        "기획재정부 조세정책과-1837",
        "조심-2026-중-1304",
        "대법원-2024-두-55396",
        "서면인터넷방문상담4팀-1114",
        "부가46015-2224",
        "적부-국세청-2026-0119",
        "헌법재판소-2019-헌바-107",
    ]  # 같은 번호의 두 번째 인용은 한 번만 센다
    assert found["서면-2021-법령해석법인-1922"].cited_date == "2021-06-16"
    assert found["기획재정부 조세정책과-1837"].cited_date == "2023-09-05"
    assert found["기획재정부 조세정책과-1837"].agency == "기획재정부"
    assert found["조심-2026-중-1304"].cited_date == "2026-11-24"
    assert found["부가46015-2224"].cited_date is None
    assert found["대법원-2024-두-55396"].kind == "court"


def test_a_structured_number_is_not_split_into_a_department_number() -> None:
    """'서면-2021-법령해석법인-1922' 의 뒷부분을 부서-일련 번호로 또 잡으면 안 된다."""
    assert [c.number for c in extract_citations("서면-2021-법령해석법인-1922 참조")] == [
        "서면-2021-법령해석법인-1922"
    ]


def test_impossible_dates_are_not_taken_as_cited_dates() -> None:
    (only,) = extract_citations("조세정책과-1837 (2023.13.45.)")
    assert only.cited_date is None


def test_law_articles_are_listed_but_not_treated_as_documents() -> None:
    assert extract_law_citations(PARAGRAPH) == ["소득세법 제59조의2제1항", "조세특례제한법 제29조의7"]
    assert not any("제59조" in c.number for c in extract_citations(PARAGRAPH))


@pytest.mark.parametrize(
    ("number", "kind", "expected"),
    [
        ("조심-2026-지-3070", "tribunal", [("local", ["tribunal"])]),
        ("조심-2026-중-1304", "tribunal", [("national", None)]),
        ("서면-2021-법령해석법인-1922", "ruling", [("national", None)]),
        ("적부-국세청-2026-0119", "review", [("national", None)]),
        (
            "대법원-2025-두-35102", "court",
            [("national", None), ("local", ["court", "constitutional"])],
        ),
        ("부동산세제과-1794", "department", [("local", ["interpretation", "moleg", "local_gov"]), ("national", None)]),
        ("지방세운영과-123", "department", [("local", ["interpretation", "moleg", "local_gov"]), ("national", None)]),
        ("재산세과-200", "department", [("national", None), ("local", ["interpretation", "moleg", "local_gov"])]),
        ("부가46015-2224", "legacy", [("national", None), ("local", ["interpretation", "moleg", "local_gov"])]),
        # 자치단체 회신 부서명은 지방세 원천을 먼저 본다
        ("서울세제-4822", "department", [("local", ["interpretation", "moleg", "local_gov"]), ("national", None)]),
        ("세제과-1574", "department", [("local", ["interpretation", "moleg", "local_gov"]), ("national", None)]),
        # 기획재정부 재산세제과는 국세다 — '세제과' 가 들어 있다고 지방세로 보내지 않는다
        ("재산세제과-123", "department", [("national", None), ("local", ["interpretation", "moleg", "local_gov"])]),
    ],
)
def test_number_shape_decides_where_to_look(number: str, kind: str, expected: list) -> None:
    assert citations._route(Citation(number, number, kind)) == expected


def test_ministry_prefix_sends_a_number_to_local_tax_first() -> None:
    cited = Citation("행정안전부 지방세정책과-55", "행정안전부 지방세정책과-55", "department", agency="행정안전부")
    assert citations._route(cited)[0][0] == "local"


# ─── 대조 ─────────────────────────────────────────────────────────────────────

async def test_confirmed_citation_reports_date_and_maintenance_separately(upstream) -> None:
    upstream.default_search = "search_docnumber_exact"

    label, data = await call(
        "verify_tax_citations", {"citations": ["서면-2026-법규재산-0119, 2026.8.11."]}
    )

    assert label == "OK"
    (item,) = data["items"]
    assert item["existence"] == "confirmed"
    assert item["dateCheck"] == "match"
    assert item["maintenance"] == {"status": "not_listed"}
    assert item["contentCheck"] == "not_checked"
    assert item["document"]["title"] and item["document"]["summary"]
    assert "needsAttention" not in data
    # 뭉뚱그린 합격 판정은 없다
    assert not {"verified", "allVerified", "valid", "ok"} & set(data)
    assert "인용한 내용이 원문과 일치한다는 뜻이 아닙니다" in data["note"]


async def test_wrong_date_is_flagged_even_though_the_number_exists(upstream) -> None:
    upstream.default_search = "search_docnumber_exact"

    _, data = await call(
        "verify_tax_citations", {"citations": ["서면-2026-법규재산-0119 (2025.3.2.)"]}
    )

    (item,) = data["items"]
    assert item["existence"] == "confirmed"
    assert item["dateCheck"] == "mismatch"
    assert (item["citedDate"], item["documentDate"]) == ("2025-03-02", "2026-08-11")
    assert data["needsAttention"] == 1
    assert any("일자" in line for line in item["followUp"])


async def test_deleted_ruling_is_confirmed_but_flagged(upstream) -> None:
    """실재는 하지만 정비로 삭제된 예규 — 인용 오류의 전형."""
    upstream.detail_by_id["010000000000514814"] = "detail_deleted_ruling"

    _, data = await call(
        "verify_tax_citations", {"text": "서면-2021-법령해석법인-1922(2021.6.16.)에 따라 계산한다."}
    )

    (item,) = data["items"]
    assert item["existence"] == "confirmed"
    assert item["resolvedBy"] == "maintenance_list"
    assert item["dateCheck"] == "match"
    assert item["maintenance"]["status"] == "deleted"
    assert item["maintenance"]["maintainedCases"] == ["기획재정부 조세정책과-1837"]
    assert item["document"]["title"]  # 검색에 없는 문서도 무엇인지 알 수 있어야 한다
    assert data["needsAttention"] == 1


async def test_missing_tribunal_decision_points_to_the_other_source(upstream) -> None:
    upstream.search_by_query[""] = "search_tribunal"  # 수록 범위 확인용 최신 1건

    _, data = await call("verify_tax_citations", {"citations": ["조심 2026중 1304"]})

    (item,) = data["items"]
    assert item["existence"] == "not_found"
    assert item["searchedAs"] == "조심-2026-중-1304"
    assert item["searched"] == ["nts"]
    assert item["alternateSource"]["tool"] == "search_decisions"
    assert item["alternateSource"]["arguments"] == {"domain": "tax_tribunal", "query": "조심 2026중1304"}
    assert item["coverage"]["latestProductionDate"]
    assert "contentCheck" not in item


async def test_lookup_failure_is_unverified_not_missing(upstream, monkeypatch) -> None:
    async def fail(*_args, **_kwargs):
        raise NtsError(ErrorCode.UPSTREAM_ERROR, "국세법령정보시스템 응답 오류")

    monkeypatch.setattr(citations, "lookup_by_document_number", fail)

    _, data = await call("verify_tax_citations", {"citations": ["서면-2026-법규재산-0119"]})

    (item,) = data["items"]
    assert item["existence"] == "unverified"
    assert "UPSTREAM_ERROR" in item["errors"][0]
    assert data["existenceCounts"] == {"unverified": 1}


async def test_one_broken_citation_does_not_sink_the_rest(upstream, monkeypatch) -> None:
    real = citations.lookup_by_document_number

    async def flaky(number, **kwargs):
        if "9999" in number:
            raise RuntimeError("boom")
        return await real(number, **kwargs)

    monkeypatch.setattr(citations, "lookup_by_document_number", flaky)
    upstream.default_search = "search_docnumber_exact"

    _, data = await call(
        "verify_tax_citations", {"citations": ["서면-2026-법규재산-0119", "서면-2026-법인-9999"]}
    )

    assert [i["existence"] for i in data["items"]] == ["confirmed", "unverified"]


async def test_local_tax_number_is_checked_at_the_local_source_only(upstream, monkeypatch) -> None:
    asked: list[dict] = []

    async def local_lookup(number, **kwargs):
        asked.append({"number": number, **kwargs})
        return {
            "found": True, "exactMatch": True, "kind": "interpretation",
            "document": {
                "documentNumber": "부동산세제과-1794(2026.6.9.)호", "title": "분리과세 적용 질의 회신",
                "registrationDate": "2026-06-09", "documentId": "30001", "kind": "interpretation",
            },
        }

    async def national_must_not_run(*_args, **_kwargs):
        raise AssertionError("지방세에서 찾은 번호를 국세청에서 다시 찾으면 안 된다")

    monkeypatch.setattr(citations, "lookup_local_by_document_number", local_lookup)
    monkeypatch.setattr(citations, "lookup_by_document_number", national_must_not_run)

    _, data = await call("verify_tax_citations", {"citations": ["부동산세제과-1794, 2026.6.9."]})

    (item,) = data["items"]
    assert item["source"] == "olta"
    assert item["dateCheck"] == "match"
    # 지방세 원천에는 정비 목록이 없다 — 상태를 추정하지 않는다
    assert item["maintenance"] == {"status": "not_applicable"}
    assert asked[0]["kinds"] == ["interpretation", "moleg", "local_gov"]
    assert asked[0]["include_full_text"] is False


async def test_only_the_first_ten_are_checked_and_the_rest_are_named(upstream, monkeypatch) -> None:
    """못 찾는 번호 10건은 이 서버의 요청 한도(버스트 20)를 넘는다. 한도에 걸린 인용은
    기다렸다 한 번 더 보고, 그래도 '없음'으로 바꾸지는 않는다."""
    from korean_taxlaw_mcp.rate_limit import upstream_limiter

    waits: list[float] = []

    async def time_passes(seconds: float) -> None:
        waits.append(seconds)
        upstream_limiter.reset()

    monkeypatch.setattr(citations, "_pause", time_passes)
    numbers = [f"서면-2099-법인-{n:04d}" for n in range(1, 13)]

    _, data = await call("verify_tax_citations", {"citations": numbers})

    assert data["checked"] == 10
    assert data["skipped"]["count"] == 2
    assert data["skipped"]["citations"] == numbers[10:]
    assert data["existenceCounts"] == {"not_found": 10}
    assert len(waits) == 1 and 0 < waits[0] <= citations._MAX_RATE_WAIT_SECONDS
    # 종류가 분명한 번호는 해당 영역만 본다
    assert all(param["collectionName"].startswith("question") for param in upstream.searches())
    assert len(upstream.searches()) == 20  # 10건 × 표기 후보 2개 — 결정례 영역은 두드리지 않는다


async def test_rate_limited_citation_stays_unverified(upstream, monkeypatch) -> None:
    async def limited(*_args, **_kwargs):
        raise NtsError(ErrorCode.RATE_LIMITED, "요청 한도 초과", detail={"retryAfterSec": 30})

    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr(citations, "lookup_by_document_number", limited)
    monkeypatch.setattr(citations, "_pause", no_wait)

    _, data = await call("verify_tax_citations", {"citations": ["서면-2026-법규재산-0119"]})

    (item,) = data["items"]
    assert item["existence"] == "unverified"
    assert "_retryAfter" not in item
    assert any("요청 한도" in line for line in item["followUp"])


async def test_law_citations_are_handed_over_not_checked(upstream) -> None:
    upstream.default_search = "search_docnumber_exact"

    _, data = await call(
        "verify_tax_citations",
        {"text": "「소득세법」 제59조의2 및 서면-2026-법규재산-0119 에 따른다."},
    )

    assert data["lawCitations"]["citations"] == ["소득세법 제59조의2"]
    assert data["lawCitations"]["status"] == "not_checked"
    assert "korean-law-mcp" in data["lawCitations"]["delegateTo"]


@pytest.mark.parametrize("args", [{}, {"text": "인용 번호가 없는 문장입니다."}, {"citations": ["  "]}])
async def test_nothing_to_check_is_an_input_error(upstream, args: dict) -> None:
    label, _ = await call("verify_tax_citations", args)
    assert label == "INVALID_INPUT"
