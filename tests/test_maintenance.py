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
