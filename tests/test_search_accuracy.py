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


# ─── 사건번호 표기 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "written",
    ["조심 2026중1304", "조심2026중1304", "조심 2026중 1304", "조심 2026 중 1304", "조심-2026-중-1304"],
)
def test_case_number_spacing_variants_are_one_number(written: str) -> None:
    parsed = parse_doc_number(written)
    assert parsed.structured is True
    assert parsed.canonical == "조심-2026-중-1304"
    assert is_same_doc_number(written, "조심-2026-중-1304")


def test_zero_padded_serial_is_searched_in_the_site_notation() -> None:
    """사이트는 '조심2025서02155' 로는 0건, '조심-2025-서-2155' 로는 찾는다(실측)."""
    assert "조심-2025-서-2155" in lookup_candidates("조심2025서02155")
    assert is_same_doc_number("조심2025서02155", "조심-2025-서-2155")
    assert not is_same_doc_number("조심2025서02155", "조심-2025-서-2156")


@pytest.mark.parametrize(
    "sentence",
    ["감사원 심사청구 2025심사2038", "감사원 심사청구 2011감심200", "양도소득세 2024년 귀속 1세대1주택"],
)
def test_free_text_is_not_mistaken_for_a_document_number(sentence: str) -> None:
    """숫자와 한글이 붙은 낱말을 쪼개는 보정은 알려진 문서 종류로 시작할 때만 한다."""
    assert parse_doc_number(sentence).structured is False


@pytest.mark.parametrize("legacy", ["서면인터넷방문상담4팀-1114", "소득46011-123", "법인46012-1784"])
def test_legacy_numbers_keep_their_shape(legacy: str) -> None:
    assert parse_doc_number(legacy).structured is False


# ─── 후보가 너무 많은 사건번호 ────────────────────────────────────────────────

async def test_overflowing_candidates_are_narrowed_by_production_date(monkeypatch) -> None:
    """사건번호의 낱말이 다른 문서 수백 건에 걸리면(실측 521건) 번호의 연도 이후로 좁혀
    끝까지 확인한다 — 그 번호의 문서는 그 연도보다 먼저 생산될 수 없다."""
    calls: list[dict] = []
    target = {"ntstDcmId": "200000000000000001", "documentNumber": "조심-2026-서-2019", "title": "t"}

    async def fake_search(**kwargs):
        calls.append(kwargs)
        if kwargs.get("date_from"):
            return {"total": 1, "items": [target]}
        page = kwargs["page"]
        items = [
            {"ntstDcmId": f"1{page:02d}{n:03d}", "documentNumber": f"조심-2019-서-{page}{n:03d}", "title": "x"}
            for n in range(30)
        ]
        return {"total": 521, "items": items}

    monkeypatch.setattr(lookup, "search_documents", fake_search)

    outcome = await lookup.lookup_by_document_number(
        "조심2026서2019", metadata_only=True, domains=["decision"]
    )

    assert outcome["found"] is True
    assert outcome["document"]["ntstDcmId"] == target["ntstDcmId"]
    narrowed = [c for c in calls if c.get("date_from")]
    assert narrowed and all(c["date_from"] == "2026-01-01" for c in narrowed)


async def test_still_overflowing_lookup_is_reported_as_incomplete(monkeypatch) -> None:
    async def always_many(**kwargs):
        page = kwargs["page"]
        return {
            "total": 5000,
            "items": [
                {"ntstDcmId": f"{page:02d}{n:03d}", "documentNumber": f"조심-2026-서-{page}{n:03d}", "title": "x"}
                for n in range(30)
            ],
        }

    monkeypatch.setattr(lookup, "search_documents", always_many)

    with pytest.raises(NtsError) as raised:
        await lookup.lookup_by_document_number("조심2026서2019", metadata_only=True, domains=["decision"])
    assert raised.value.code == ErrorCode.LOOKUP_INCOMPLETE  # '없음'으로 바꾸지 않는다


# ─── 미수록 결정 안내 ─────────────────────────────────────────────────────────

async def test_missing_tribunal_decision_carries_a_ready_to_use_follow_up(upstream) -> None:
    upstream.search_by_query[""] = "search_tribunal"

    label, data = await call("lookup_tax_document", {"document_number": "조심 2026중 1304"})

    assert label == "NOT_FOUND"
    detail = data["error"]["detail"]
    assert detail["normalizedDocumentNumber"] == "조심-2026-중-1304"
    assert detail["alternateSource"] == {
        "provider": "korean-law-mcp",
        "tool": "search_decisions",
        "arguments": {"domain": "tax_tribunal", "query": "조심 2026중1304"},
        "then": "get_decision_text(domain='tax_tribunal', id=<검색 결과의 일련번호>)",
        "reason": detail["alternateSource"]["reason"],
    }
    assert "출처를 법제처로 표기" in detail["alternateSource"]["reason"]
    # '없음'의 범위: 국세청이 어디까지 수록했는지
    assert detail["coverage"]["latestProductionDate"]
    assert any("alternateSource" in hint for hint in data["error"]["hints"])


def test_missing_court_case_uses_the_case_number_option() -> None:
    hint = lookup.external_source_hint("대법원 2025두35102")
    assert hint["arguments"] == {"domain": "precedent", "options": {"caseNumber": "2025두35102"}}
    assert lookup.external_source_hint("헌재 2019헌바107")["arguments"]["domain"] == "constitutional"


@pytest.mark.parametrize("number", ["서면-2099-법인-9999", "재산세과-200", "양도소득세 비과세"])
def test_rulings_have_no_alternate_source(number: str) -> None:
    """국세청 예규의 원천은 국세청이다. 다른 곳을 가리키지 않는다."""
    assert lookup.external_source_hint(number) is None


async def test_coverage_is_omitted_when_it_cannot_be_measured(monkeypatch) -> None:
    async def fail(**_kwargs):
        raise NtsError(ErrorCode.TIMEOUT, "timeout")

    monkeypatch.setattr(lookup, "search_documents", fail)
    assert await lookup.tribunal_coverage() is None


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


# ─── tax_research: 검색어 ─────────────────────────────────────────────────────

def test_issue_words_late_in_the_question_are_kept() -> None:
    """이전에는 앞의 3개만 썼고, '시가'는 조사('가')를 뗀 뒤 한 글자라 버려졌다."""
    words = research._keywords("특수관계인 간 부동산 저가양수 시 부당행위계산 부인의 시가 산정")

    assert words == ["특수관계인", "부동산", "저가양수", "부당행위계산", "부인", "시가"]


@pytest.mark.parametrize(
    ("word", "kept"),
    [
        ("시가", "시가"), ("시가를", "시가"), ("양도", "양도"), ("한도", "한도"), ("한도를", "한도"),
        ("초과", "초과"), ("대가", "대가"), ("평가", "평가"), ("근로", "근로"), ("결과가", "결과"),
        ("법인의", "법인"), ("부인의", "부인"), ("세액공제는", "세액공제"), ("과세", "과세"),
    ],
)
def test_particles_are_stripped_without_breaking_tax_terms(word: str, kept: str) -> None:
    assert research._strip_particle(word) == kept


def test_search_plan_relaxes_step_by_step() -> None:
    assert research._search_plan([]) == []
    assert [m for _q, m, _l in research._search_plan(["시가"])] == ["all"]
    assert [(q, m) for q, m, _l in research._search_plan(["저가양수", "시가"])] == [
        ("저가양수 시가", "all"), ("저가양수 시가", "any"),
    ]
    plan = research._search_plan(["특수관계인", "부동산", "저가양수", "부당행위계산", "시가"])
    assert [(q, m) for q, m, _l in plan] == [
        ("특수관계인 부동산 저가양수 부당행위계산 시가", "all"),
        ("특수관계인 부동산 저가양수", "all"),
        ("특수관계인 부동산 저가양수 부당행위계산 시가", "any"),
    ]


def test_items_naming_the_keywords_in_title_or_gist_come_first() -> None:
    assert research._keyword_hits({"title": "저가양수 시 시가", "summary": ""}, ["저가양수", "시가", "감정"]) == 2
    assert research._keyword_hits({"title": "무관", "summary": "감정가액"}, ["저가양수", "시가", "감정"]) == 1


def _layer(data: dict, name: str) -> dict:
    return next(layer for layer in data["layers"] if layer["layer"].startswith(name))


async def test_caller_keywords_replace_the_automatic_extraction(upstream) -> None:
    upstream.default_search = "search_written"

    label, data = await call(
        "tax_research",
        {"question": "아이 공제 몇 살부터 되나요", "keywords": ["자녀세액공제", " 연령 ", "자녀세액공제"],
         "include_guidance": False},
    )

    assert label == "OK"
    assert data["extracted"]["keywords"] == ["자녀세액공제", "연령"]
    assert data["extracted"]["keywordSource"] == "caller"
    assert upstream.searches()[0]["icldVcbCtl"] == ["자녀세액공제", "연령"]


async def test_narrow_search_is_relaxed_and_the_relaxation_is_disclosed(upstream) -> None:
    """전체 AND 가 0건이면 OR 로 다시 찾는다. 조건을 푼 결과임을 항목과 층에 남긴다."""
    upstream.search_payload["저가양수|시가"] = load("search_written")

    _, data = await call(
        "tax_research", {"question": "쟁점", "keywords": ["저가양수", "시가"], "include_guidance": False}
    )

    rulings = _layer(data, "국세청 해석례")
    assert rulings["status"] == "found"
    assert rulings["total"] == 0  # 좁은 조건의 건수
    assert rulings["relaxed"] is True
    assert [(s["query"], s["match"], s["total"] > 0) for s in rulings["searches"]] == [
        ("저가양수 시가", "all", False), ("저가양수 시가", "any", True),
    ]
    assert all(item["matchedBy"].startswith("검색어 중 하나 이상") for item in rulings["items"])


async def test_sufficient_narrow_search_is_not_relaxed(upstream) -> None:
    upstream.default_search = "search_written"  # 층별 요청 건수(2건)를 채운다

    _, data = await call(
        "tax_research",
        {"question": "쟁점", "keywords": ["저가양수", "시가"], "include_guidance": False,
         "limit_per_layer": 2},
    )

    rulings = _layer(data, "국세청 해석례")
    assert len(rulings["items"]) == 2
    assert "searches" not in rulings and "relaxed" not in rulings
    assert [p["icldVcbCtl"] for p in upstream.searches()] == [["저가양수", "시가"]] * 3  # 층마다 1회
    assert all("matchedBy" not in item for item in rulings["items"])
    assert len({item["ntstDcmId"] for item in rulings["items"]}) == len(rulings["items"])


async def test_relaxed_results_do_not_repeat_documents(upstream) -> None:
    narrow = deepcopy(load("search_written"))
    narrow["body"] = narrow["body"][:1]
    upstream.search_payload["저가양수 시가"] = narrow
    upstream.search_payload["저가양수|시가"] = load("search_written")  # 같은 문서 포함

    _, data = await call(
        "tax_research", {"question": "쟁점", "keywords": ["저가양수", "시가"], "include_guidance": False}
    )

    rulings = _layer(data, "국세청 해석례")
    ids = [item["ntstDcmId"] for item in rulings["items"]]
    assert len(ids) == len(set(ids)) == 2
    assert "matchedBy" not in rulings["items"][0] and "matchedBy" in rulings["items"][1]


async def test_statute_layer_hands_over_the_supplementary_provisions_check(upstream) -> None:
    """조문만 읽으면 과세기간별 특례를 놓친다(소득세법 제59조의2 의 연령 기준이 그 예).
    부칙은 이 서버의 범위가 아니므로 확인할 호출을 넘긴다."""
    _, data = await call(
        "tax_research",
        {"question": "자녀세액공제 2026 귀속 연령 기준", "law": "소득세법", "article": "제59조의2",
         "include_guidance": False},
    )

    statute = _layer(data, "법률")
    assert statute["status"] == "not_covered"
    assert "소득세법 제59조의2" in statute["message"]
    (follow_up,) = statute["followUp"]
    assert follow_up["provider"] == "korean-law-mcp" and follow_up["tool"] == "get_law_text"
    assert follow_up["arguments"] == {"lawName": "소득세법", "jo": "부칙"}
    assert "적용 시점을 단정하지 마세요" in follow_up["reason"]


async def test_guidance_layers_follow_the_cited_article(upstream) -> None:
    """법령명이 집행기준 발간물 이름과 달라도(상속세 및 증여세법 ↔ 상속증여세 집행기준)
    찾고, 조문이 있으면 그 조문에 딸린 조항을 고른다."""
    _, data = await call(
        "tax_research",
        {"question": "상속재산의 범위", "law": "상속세 및 증여세법", "article": "제2조"},
    )

    rulings = _layer(data, "기본통칙")
    standards = _layer(data, "세법집행기준")
    assert rulings["selectedBy"] == standards["selectedBy"] == "제2조 관련 조항"
    assert all(i["number"].startswith("2-") for i in rulings["items"] + standards["items"])
    assert standards["target"].startswith("상속증여세 집행기준")
    assert "get_tax_guidance" in standards["note"]  # 집행기준 본문은 1건씩 따로 받는다
    assert rulings["totalInSource"] == 156


async def test_guidance_layers_match_all_keywords_before_any(upstream) -> None:
    _, data = await call(
        "tax_research",
        {"question": "쟁점", "law": "상속세 및 증여세법", "keywords": ["상속재산", "범위"]},
    )

    rulings = _layer(data, "기본통칙")
    assert rulings["selectedBy"] == "전체 검색어 포함"
    assert all("상속재산" in i["title"] + i.get("text", "") and "범위" in i["title"] + i.get("text", "")
               for i in rulings["items"])
