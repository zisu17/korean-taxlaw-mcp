"""세법해석정비 — 저장된 실제 목록 발췌(``maintenance_list``) 기반.

여기서 지키는 계약:

1. 정비로 삭제된 해석은 문서 ID·문서번호 어느 쪽으로 물어도 ``deleted`` 다.
2. 검색 색인에서 빠진 삭제사례도 정비 목록을 거쳐 원문까지 연다.
3. **목록에 없음(not_listed)과 목록 확인 실패(unknown)를 섞지 않는다.** 둘 다
   '유효함'이 아니다.
4. 번호만 같은 다른 문서에 정비 상태를 붙이지 않는다.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from korean_taxlaw_mcp.domains import maintenance
from korean_taxlaw_mcp.errors import ErrorCode, NtsError

from .conftest import load, requires_fixtures
from .test_tools import call, upstream  # noqa: F401 — upstream 은 pytest fixture

pytestmark = requires_fixtures

DELETED_NUMBER = "서면-2021-법령해석법인-1922"
DELETED_ID = "010000000000514814"
MAINTAINED_NUMBER = "기획재정부 조세정책과-1837"
MAINTAINED_ID = "010000000000575089"
WRITTEN_ID = "200000000000022584"  # detail_written — 정비 목록에 없는 해석례
TRIBUNAL_ID = "200000000000022509"  # detail_tribunal


@pytest.fixture
def index() -> maintenance.MaintenanceIndex:
    payload = load("maintenance_list")
    return maintenance.build_index(payload["itlMntcDVOList"], total=payload["recordCount"])


# ─── 색인 대조 (네트워크 없음) ────────────────────────────────────────────────

def test_deleted_case_is_reported_with_its_replacement(index) -> None:
    info = maintenance.describe(index, doc_id=DELETED_ID)

    assert info["status"] == "deleted"
    assert "삭제" in info["note"]
    record = info["records"][0]
    assert record["reason"] == "재정경제부에서 종전해석을 변경하는 경우"
    assert record["maintainedCases"] == [
        {"documentNumber": MAINTAINED_NUMBER, "ntstDcmId": MAINTAINED_ID, "date": "2023-09-05"}
    ]
    assert info["sourceUrl"].endswith("/qt/USEQTE001M.do")


@pytest.mark.parametrize(
    "number",
    [
        "서면-2021-법령해석법인-1922",
        "서면2021법령해석법인1922",
        "서면 2021 법령해석법인 1922",
        "서면-2021-법령해석법인-01922",  # 0 패딩 차이
        "[서면]서면-2021-법령해석법인-1922",  # 목록 화면의 라벨이 붙은 채 복사된 번호
    ],
)
def test_deleted_case_matches_any_notation_of_its_number(index, number: str) -> None:
    assert maintenance.describe(index, number=number)["status"] == "deleted"


@pytest.mark.parametrize("number", [MAINTAINED_NUMBER, "조세정책과-1837"])
def test_maintained_case_points_back_to_the_deleted_one(index, number: str) -> None:
    """유지사례는 기관명을 빼고 부서-일련만 적어도 찾는다."""
    info = maintenance.describe(index, number=number)

    assert info["status"] == "maintained"
    assert info["records"][0]["deletedCases"][0]["documentNumber"] == DELETED_NUMBER
    # 유지사례라는 사실이 법령상 유효성을 보증하지는 않는다
    assert "보증하지는 않습니다" in info["note"]


@pytest.mark.parametrize("number", ["서면-2018-법인-2044", "기준-2017-법령해석재산-0160"])
def test_scheduled_maintenance_is_not_reported_as_deleted(index, number: str) -> None:
    """정비 예정은 아직 삭제된 것이 아니다. 문서 ID 가 빈 사례도 번호로 찾는다."""
    assert maintenance.describe(index, number=number)["status"] == "deletion_scheduled"


def test_not_listed_is_not_a_validity_guarantee(index) -> None:
    info = maintenance.describe(index, doc_id=WRITTEN_ID, number="서면-2026-법규재산-0119")

    assert info["status"] == "not_listed"
    assert "유효성 보증이 아닙니다" in info["note"]
    assert "records" not in info


def test_same_legacy_number_of_another_document_is_not_matched(index) -> None:
    """옛 문서번호는 해마다 다시 쓰였다. 문서 ID 가 다르면 다른 문서다."""
    assert maintenance.describe(index, number="재산46014-1548")["status"] == "deleted"
    other = maintenance.describe(index, doc_id="010000000000999999", number="재산46014-1548")
    assert other["status"] == "not_listed"


def test_idless_legacy_case_needs_the_date_to_match(index) -> None:
    """목록의 사례에 문서 ID 가 없으면 생산일자까지 같아야 같은 문서로 본다."""
    number = "부가가치세과-1657"  # 목록에 문서 ID 없이 등재, 생산일자 2010-12-14
    assert maintenance.describe(index, doc_id="1", number=number)["status"] == "not_listed"
    assert (
        maintenance.describe(index, doc_id="1", number=number, date="2010-12-14")["status"]
        == "deleted"
    )
    # 연도가 든 번호는 번호만으로 문서가 특정된다
    assert (
        maintenance.describe(index, doc_id="1", number="서면-2021-부가-1274")["status"] == "deleted"
    )


def test_severest_status_wins_for_search_marks(index) -> None:
    assert maintenance.status_only(index, doc_id=DELETED_ID, number=None) == "deleted"
    assert maintenance.status_only(index, doc_id=MAINTAINED_ID, number=None) == "maintained"
    assert maintenance.status_only(index, doc_id=WRITTEN_ID, number="서면-2026-법규재산-0119") is None


def test_case_ids_are_not_attached_when_counts_disagree() -> None:
    """사례와 문서 ID 는 위치로 짝지어진다. 개수가 어긋나면 엉뚱한 ID 를 붙이지 않는다."""
    cases = maintenance._split_cases("[서면]부가가치세과-567, 부가46015-2224", "111", "20200101, 20200102")
    assert [c["documentNumber"] for c in cases] == ["부가가치세과-567", "부가46015-2224"]
    assert all("ntstDcmId" not in c for c in cases)
    assert [c["date"] for c in cases] == ["2020-01-01", "2020-01-02"]

    blank_ids = maintenance._split_cases("가-1, 나-2", " ,  ", "")
    assert all("ntstDcmId" not in c for c in blank_ids)


def test_incomplete_list_is_flagged(index) -> None:
    rows = load("maintenance_list")["itlMntcDVOList"]
    partial = maintenance.build_index(rows, total=len(rows) + 5)
    assert partial.incomplete is True
    assert maintenance.describe(partial, number="없는-번호-1")["listIncomplete"] is True
    assert "listIncomplete" not in maintenance.describe(index, number="없는-번호-1")


# ─── 목록 검색 ────────────────────────────────────────────────────────────────

def test_search_matches_title_reason_and_case_numbers(index) -> None:
    by_title = maintenance.search(index, query="상시근로자 법인전환")
    assert [i["maintenanceId"] for i in by_title["items"]] == ["200000000000000149"]
    assert by_title["items"][0]["deletedCases"][0]["ntstDcmId"] == DELETED_ID

    by_number = maintenance.search(index, query="서면2021법령해석법인1922")
    assert [i["maintenanceId"] for i in by_number["items"]] == ["200000000000000149"]

    assert maintenance.search(index, query="상시근로자 과점주주")["total"] == 0
    assert maintenance.search(index, query="상시근로자 과점주주", match="any")["total"] == 2


def test_search_filters_and_paging(index) -> None:
    everything = maintenance.search(index, limit=3)
    assert everything["total"] == everything["listTotal"] == 10
    assert everything["hasMore"] is True
    dates = [i["registeredDate"] for i in everything["items"]]
    assert dates == sorted(dates, reverse=True)
    assert everything["dateBasis"] == "maintenanceRegistered"

    oldest = maintenance.search(index, sort="oldest", limit=1)["items"][0]
    assert oldest["registeredDate"] == "2024-11-26"

    special = maintenance.search(index, tax_type_codes=["309"])
    assert {i["taxType"] for i in special["items"]} == {"조세특례"}

    recent = maintenance.search(index, date_from="2026-11-01")
    assert all(i["registeredDate"] >= "2026-11-01" for i in recent["items"])
    assert recent["total"] < everything["total"]

    scheduled = [i for i in maintenance.search(index, limit=100)["items"] if i["state"] == "scheduled"]
    assert len(scheduled) == 2

    with pytest.raises(NtsError) as raised:
        maintenance.search(index, date_from="2026-13-40")
    assert raised.value.code == ErrorCode.INVALID_INPUT


# ─── 적재 실패 ────────────────────────────────────────────────────────────────

async def test_list_failure_is_unknown_not_not_listed(upstream) -> None:
    """목록 응답이 깨지면 '확인 실패'다. 빈 목록으로 받아들이면 모든 예규가 not_listed 가 된다."""
    upstream.action_payload[maintenance.ACTION] = {}
    upstream.detail_by_id[WRITTEN_ID] = "detail_written"

    label, data = await call("get_tax_document", {"ntst_dcm_id": WRITTEN_ID})

    assert label == "OK"
    status = data["document"]["maintenance"]
    assert status["status"] == "unknown"
    assert "확인하지 못했습니다" in status["note"]


async def test_stale_list_keeps_serving_and_says_so(upstream) -> None:
    fresh = await maintenance.get_index()
    assert fresh.stale is False

    # 유효 시간이 지난 뒤 갱신이 실패한 상황
    maintenance._index.loaded_at = 0
    upstream.action_payload[maintenance.ACTION] = {"unexpected": True}
    stale = await maintenance.get_index()

    assert stale.stale is True
    info = maintenance.describe(stale, doc_id=DELETED_ID)
    assert info["status"] == "deleted" and info["listStale"] is True


async def test_list_is_fetched_once_for_many_documents(upstream) -> None:
    upstream.detail_by_id[WRITTEN_ID] = "detail_written"
    upstream.detail_by_id[DELETED_ID] = "detail_deleted_ruling"

    _, unlisted = await call("get_tax_document", {"ntst_dcm_id": WRITTEN_ID})
    _, deleted = await call("get_tax_document", {"ntst_dcm_id": DELETED_ID})

    assert unlisted["document"]["maintenance"]["status"] == "not_listed"
    assert deleted["document"]["maintenance"]["status"] == "deleted"
    assert "materialStatusCode" not in deleted["document"]
    assert [a for a, _ in upstream.calls].count(maintenance.ACTION) == 1


# ─── 도구 ─────────────────────────────────────────────────────────────────────

async def test_lookup_opens_a_deleted_ruling_through_the_list(upstream) -> None:
    """삭제사례는 검색에 없다(0건). 정비 목록의 문서 ID 로 원문을 연다."""
    upstream.detail_by_id[DELETED_ID] = "detail_deleted_ruling"

    label, data = await call("lookup_tax_document", {"document_number": DELETED_NUMBER})

    assert label == "OK"
    assert data["resolvedBy"] == "maintenance_list"
    document = data["document"]
    assert document["documentNumber"] == DELETED_NUMBER
    assert document["maintenance"]["status"] == "deleted"
    kept = document["maintenance"]["records"][0]["maintainedCases"][0]
    assert kept["documentNumber"] == MAINTAINED_NUMBER
    # 내부 판정용 코드는 응답에 남기지 않는다
    assert "materialStatusCode" not in document


async def test_lookup_reports_listed_case_without_public_original(upstream) -> None:
    """목록에는 있으나 문서 ID 가 공개되지 않은 사례 — 원문은 못 열어도 정비 사실은 알린다."""
    label, data = await call("lookup_tax_document", {"document_number": "기준-2020-법령해석부가-0309"})

    assert label == "NOT_FOUND"
    detail = data["error"]["detail"]
    assert detail["maintenance"]["status"] == "deleted"
    assert any("세법해석정비 목록에는 등재" in h for h in data["error"]["hints"])


async def test_lookup_of_unlisted_number_stays_not_found(upstream) -> None:
    label, data = await call("lookup_tax_document", {"document_number": "서면-2099-법인-9999"})

    assert label == "NOT_FOUND"
    assert "maintenance" not in data["error"]["detail"]
    assert "maintenanceListChecked" not in data["error"]["detail"]


async def test_not_found_says_when_the_list_could_not_be_checked(upstream) -> None:
    """목록을 못 본 채 내린 '없음'은 정비 삭제 가능성을 배제하지 못한 결론이다."""
    upstream.action_payload[maintenance.ACTION] = {}

    label, data = await call("lookup_tax_document", {"document_number": DELETED_NUMBER})

    assert label == "NOT_FOUND"
    assert data["error"]["detail"]["maintenanceListChecked"] is False


async def test_decisions_carry_no_maintenance_status(upstream) -> None:
    """정비 목록은 해석례만 다룬다. 심판례에 상태를 지어 붙이지 않는다."""
    upstream.detail_by_id[TRIBUNAL_ID] = "detail_tribunal"

    label, data = await call("get_tax_document", {"ntst_dcm_id": TRIBUNAL_ID})

    assert label == "OK"
    assert data["document"]["documentType"] == "심판청구"
    assert "maintenance" not in data["document"]
    assert maintenance.ACTION not in [a for a, _ in upstream.calls]


async def test_maintenance_list_is_searchable_as_an_interpretation_type(upstream) -> None:
    label, data = await call(
        "search_tax_interpretations", {"type": "maintenance", "query": "상시근로자"}
    )

    assert label == "OK"
    assert data["documentType"] == "세법해석정비"
    assert data["items"][0]["maintainedCases"][0]["documentNumber"] == MAINTAINED_NUMBER
    assert upstream.searches() == []  # 통합검색을 두드리지 않는다


async def test_empty_maintenance_search_does_not_imply_validity(upstream) -> None:
    label, data = await call(
        "search_tax_interpretations", {"type": "maintenance", "query": "존재하지않는쟁점어"}
    )

    assert label == "NOT_FOUND"
    assert any("유효하다는 뜻이 아닙니다" in h for h in data["error"]["hints"])


async def test_maintenance_search_rejects_unsupported_sort(upstream) -> None:
    label, _ = await call(
        "search_tax_interpretations", {"type": "maintenance", "query": "상시근로자", "sort": "relevance"}
    )
    assert label == "INVALID_INPUT"


def _search_with_maintained_ruling() -> dict:
    """검색 fixture 의 첫 행을 유지사례 문서로 바꾼다."""
    payload = deepcopy(load("search_written"))
    payload["body"][0]["dcm"].update(
        DOC_ID=MAINTAINED_ID, NTST_DCM_DSCM_CNTN=MAINTAINED_NUMBER,
        NTST_DCM_RGT_DT="20230905000000", DCM_RGT_DTM_S="20230905",
    )
    return payload


async def test_search_marks_only_listed_items(upstream) -> None:
    upstream.search_payload["상시근로자"] = _search_with_maintained_ruling()

    label, data = await call("search_tax_interpretations", {"query": "상시근로자"})

    assert label == "OK"
    first, second = data["items"][:2]
    assert first["maintenanceStatus"] == "maintained"
    assert "maintenanceStatus" not in second  # 표시 없음 = 목록에 없음(유효 보증 아님)
    assert data["maintenanceCheck"]["checked"] is True
    assert data["maintenanceCheck"]["listUpdated"] == "2026-12-14"


async def test_search_says_when_marks_are_missing_because_the_list_failed(upstream) -> None:
    upstream.action_payload[maintenance.ACTION] = {}
    upstream.search_payload["상시근로자"] = _search_with_maintained_ruling()

    label, data = await call("search_tax_interpretations", {"query": "상시근로자"})

    assert label == "OK"
    assert data["maintenanceCheck"]["checked"] is False
    assert all("maintenanceStatus" not in item for item in data["items"])
