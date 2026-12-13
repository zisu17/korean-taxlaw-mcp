"""세법해석정비 목록 — 삭제·유지된 해석사례 색인.

국세청은 서로 충돌하거나 상급 해석으로 바뀐 예규를 정리해 「세법해석정비」 목록으로
공개한다(``/qt/USEQTE001M.do``). 한 행이 정비 1건이고, 그 안에 **삭제사례**(더 이상
쓰지 않는 해석)와 **유지사례**(그 대신 남기는 해석)가 문서번호·문서 ID 로 짝지어 있다.

이 목록을 따로 색인하는 이유는 두 가지다(실측).

* 삭제사례는 일반 검색 색인에서 빠진다. ``서면-2021-법령해석법인-1922`` 는 문서번호
  검색으로는 0건이지만 문서 ID 로는 본문까지 열린다. 목록이 없으면 "없는 문서"와
  "정비로 삭제된 문서"를 구분할 수 없다.
* 삭제사례의 상세 응답에는 정비 사실이 명시돼 있지 않다. 본문만 보고 인용하면
  이미 폐기된 해석을 현행 근거로 쓰게 된다.

액션(실측)::

    ASIQTF001MR01 {ntstItrpMntcClCd:"01", stttInfpClCdList:["01","06"],
                   recordCountPerPage, pageIndex, …}
        → {recordCount, itlMntcDVOList:[{ntstItrpMntcTtl, ntstItrpMntcCntn,
           dltCase, dltCaseDcmId, mntnCase, mntnCaseDcmId, frsRgtDtm, …}]}

목록 전체가 1천여 건이라 한 번에 받아 메모리에 둔다. 서버측 필터는 일부 필드에만
먹으므로(사유 본문·키워드는 무시된다) 검색은 받아 둔 색인 위에서 한다.

**목록에 없다는 것은 유효하다는 뜻이 아니다.** 목록은 국세청이 정비해 공개한 건만
담는다. 법령 개정으로 효력을 잃었지만 정비되지 않은 예규는 여기 나타나지 않는다.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any

from ..action_client import call_action
from ..cache import TTL
from ..config import NTS_ORIGIN
from ..doc_number import comparison_key, parse_doc_number
from ..errors import ErrorCode, NtsError
from ..payload import drop_empty
from ..query import format_date, to_site_date, tokenize_query

ACTION = "ASIQTF001MR01"
SOURCE_URL = f"{NTS_ORIGIN}/qt/USEQTE001M.do"

#: 한 번에 받는 행 수. 목록 전체(실측 1,004건)가 한 요청에 들어온다.
_PAGE_SIZE = 2000
#: 목록이 커졌을 때의 안전판 — 이 이상은 받지 않고 색인을 불완전으로 표시한다.
_MAX_PAGES = 5
#: 색인 유효 시간. 정비 등록은 월 단위로 드물게 일어난다.
_TTL_SECONDS = TTL.GUIDANCE
#: 한 번도 받지 못한 상태에서 실패했을 때 다시 시도하기까지의 간격.
_RETRY_AFTER_SECONDS = 120
#: 문서 조회에 얹혀 도는 색인 적재가 본 조회를 붙잡지 않게 하는 상한.
_ATTACH_TIMEOUT_SECONDS = 12.0

#: 사례 문자열 앞에 붙는 화면 라벨("[서면]부가가치세과-567").
_BRACKET_LABEL = re.compile(r"^\s*\[[^\]]*\]\s*")
#: 문서번호 앞에 붙는 생산기관. 사용자는 대개 기관명을 빼고 부서-일련만 적는다.
_AGENCIES = ("기획재정부", "재정경제부", "국세청", "법제처")

NOT_LISTED_NOTE = (
    "세법해석정비 목록에 없습니다. 목록은 국세청이 정비해 공개한 건만 담으므로 "
    "유효성 보증이 아닙니다 — 근거 법령의 개정 여부는 별도로 확인하세요."
)
UNKNOWN_NOTE = (
    "세법해석정비 목록을 확인하지 못했습니다. 정비·삭제 여부는 미확인 상태이며 "
    "'정비되지 않았다'는 뜻이 아닙니다."
)
_STATUS_NOTE = {
    "deleted": (
        "세법해석정비로 삭제된 해석사례입니다. 현행 근거로 인용하지 말고 "
        "유지사례(maintainedCases)를 확인하세요."
    ),
    "deletion_scheduled": (
        "세법해석정비 예정(삭제 대상)으로 공개된 해석사례입니다. 인용 전에 "
        "유지사례(maintainedCases)를 확인하세요."
    ),
    "maintained": (
        "세법해석정비에서 유지사례로 지정된 해석입니다(같은 쟁점의 종전 해석이 삭제됨). "
        "유지사례 지정이 근거 법령의 현행 유효성을 보증하지는 않습니다."
    ),
}
#: 여러 정비 건에 걸친 문서는 가장 무거운 상태를 대표로 싣는다.
_SEVERITY = {"deleted": 3, "deletion_scheduled": 2, "maintained": 1}


def number_key(number: str | None) -> str:
    """정비 목록 대조용 문서번호 키.

    구조가 잡히는 번호는 일련번호를 수치로 접어 0 패딩 차이를 흡수하고, 그렇지 않은
    옛 표기(``부가46015-2224``)는 구분자만 걷어낸 비교키를 쓴다.
    """
    cleaned = _BRACKET_LABEL.sub("", str(number or "")).strip()
    if not cleaned:
        return ""
    parsed = parse_doc_number(cleaned)
    if parsed.structured and parsed.serial_number is not None and not parsed.extra_serials:
        # 레이아웃 C 는 기관과 부서를 모두 넣는다 — 부서-일련만 같고 기관이 다른 회신이 있다
        middle = (parsed.agency or "") + (parsed.category or "")
        return "|".join(
            (parsed.layout, parsed.type or "", parsed.year or "", comparison_key(middle),
             str(parsed.serial_number))
        )
    return comparison_key(cleaned)


def _number_keys(number: str) -> set[str]:
    """색인에 넣을 키들 — 기관명을 뗀 형태도 함께 넣는다."""
    cleaned = _BRACKET_LABEL.sub("", number).strip()
    keys = {number_key(cleaned), comparison_key(cleaned)}
    for agency in _AGENCIES:
        if cleaned.startswith(agency):
            rest = cleaned[len(agency):].strip(" -")
            if rest:
                keys.add(number_key(rest))
    keys.discard("")
    return keys


def _split_cases(numbers: Any, ids: Any, dates: Any) -> list[dict[str, str]]:
    """쉼표로 이어진 사례 문자열을 사례 목록으로 푼다.

    문서 ID·일자는 사례와 **위치로** 짝지어져 있고 빈 ID 는 공백으로 온다. 개수가
    어긋나면 짝을 지을 근거가 없으므로 ID·일자를 붙이지 않는다 — 엉뚱한 문서 ID 를
    붙이는 것보다 비워 두는 편이 안전하다.
    """
    names = [_BRACKET_LABEL.sub("", x).strip() for x in str(numbers or "").split(",")]
    names = [x for x in names if x]
    if not names:
        return []
    id_list = [x.strip() for x in str(ids or "").split(",")]
    date_list = [x.strip() for x in str(dates or "").split(",")]
    aligned_ids = id_list[: len(names)] if len(id_list) >= len(names) else []
    aligned_dates = date_list[: len(names)] if len(date_list) >= len(names) else []
    # 뒤에 남는 조각이 실제 값이면 개수가 어긋난 것이다
    if any(x for x in id_list[len(names):]):
        aligned_ids = []
    if any(x for x in date_list[len(names):]):
        aligned_dates = []

    cases: list[dict[str, str]] = []
    for index, name in enumerate(names):
        case: dict[str, str] = {"documentNumber": name}
        doc_id = aligned_ids[index] if index < len(aligned_ids) else ""
        if doc_id.isdigit():
            case["ntstDcmId"] = doc_id
        produced = format_date(aligned_dates[index]) if index < len(aligned_dates) else None
        if produced:
            case["date"] = produced
        cases.append(case)
    return cases


def _record(row: dict[str, Any]) -> dict[str, Any]:
    scheduled = str(row.get("ntstItrpMntcNdYn") or "").strip().upper() == "Y"
    return {
        "maintenanceId": str(row.get("ntstItrpMntcId") or "").strip(),
        "state": "scheduled" if scheduled else "completed",
        "taxType": str(row.get("ntstTlawClNm") or "").strip(),
        "taxTypeCode": str(row.get("ntstTlawClCd") or "").strip(),
        "title": re.sub(r"\s+", " ", str(row.get("ntstItrpMntcTtl") or "")).strip(),
        "reason": re.sub(r"\s+", " ", str(row.get("ntstItrpMntcCntn") or "")).strip(),
        "registeredDate": format_date(row.get("frsRgtDtm")),
        "deletedCases": _split_cases(
            row.get("dltCase"), row.get("dltCaseDcmId"), row.get("dltCaseDcmDtm")
        ),
        "maintainedCases": _split_cases(
            row.get("mntnCase"), row.get("mntnCaseDcmId"), row.get("mntnCaseDcmDtm")
        ),
    }


@dataclass(slots=True)
class MaintenanceIndex:
    records: list[dict[str, Any]]
    #: 문서 ID → [(행 위치, 역할)]. 역할은 "deleted" | "maintained".
    by_doc_id: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    #: 문서번호 키 → [(행 위치, 역할, 사례 위치)]
    by_key: dict[str, list[tuple[int, str, int]]] = field(default_factory=dict)
    loaded_at: float = 0.0
    #: 목록에서 가장 최근 정비 등록일 — 색인이 어느 시점까지 담는지의 근거.
    latest_registered: str | None = None
    #: 원본이 알려준 전체 건수와 다르면 True.
    incomplete: bool = False
    #: 갱신에 실패해 이전 색인을 그대로 쓰는 중이면 True.
    stale: bool = False


def build_index(rows: list[dict[str, Any]], *, total: int | None = None) -> MaintenanceIndex:
    records = [_record(row) for row in rows]
    index = MaintenanceIndex(records=records, loaded_at=time.time())
    for position, record in enumerate(records):
        for role, cases in (("deleted", record["deletedCases"]),
                            ("maintained", record["maintainedCases"])):
            for case_position, case in enumerate(cases):
                if case.get("ntstDcmId"):
                    index.by_doc_id.setdefault(case["ntstDcmId"], []).append((position, role))
                for key in _number_keys(case["documentNumber"]):
                    index.by_key.setdefault(key, []).append((position, role, case_position))
    dates = [r["registeredDate"] for r in records if r["registeredDate"]]
    index.latest_registered = max(dates) if dates else None
    index.incomplete = total is not None and len(records) != total
    return index


# ─── 적재 ────────────────────────────────────────────────────────────────────

_index: MaintenanceIndex | None = None
_lock = asyncio.Lock()
_retry_at: float = 0.0
_last_error: str | None = None


def reset() -> None:
    """모듈 상태 초기화 — 테스트 격리용."""
    global _index, _retry_at, _last_error, _lock
    _lock = asyncio.Lock()
    _index = None
    _retry_at = 0.0
    _last_error = None


async def _fetch() -> MaintenanceIndex:
    rows: list[dict[str, Any]] = []
    total: int | None = None
    seen: set[str] = set()
    for page in range(1, _MAX_PAGES + 1):
        payload = await call_action(
            ACTION,
            {
                "ntstTlawClCd": "", "ntstItrpMntcNdYn": "", "ntstItrpMntcRsnClCd": "",
                "ntstItrpMntcCntn": "", "ntstItrpMntcClCd": "01",
                "bltnStrtDt": "", "bltnEndDt": "", "cntsPrtsNo": "",
                "stttInfpClCdList": ["01", "06"],
                "recordCountPerPage": _PAGE_SIZE, "pageIndex": page,
            },
            referer=SOURCE_URL,
        )
        batch = (payload or {}).get("itlMntcDVOList") if isinstance(payload, dict) else None
        if not isinstance(batch, list):
            # 키가 없으면 '0건'이 아니라 응답 구조가 달라진 것이다. 빈 색인으로 받아들이면
            # 모든 예규가 '정비 목록에 없음'으로 표시된다.
            raise NtsError(
                ErrorCode.PARSE_ERROR,
                "세법해석정비 목록 응답에서 목록(itlMntcDVOList)을 찾지 못했습니다.",
                detail={"actionId": ACTION},
            )
        count = str(payload.get("recordCount", ""))
        if not count.isdecimal() or not int(count) or (total is not None and int(count) != total):
            raise NtsError(ErrorCode.PARSE_ERROR, "정비 목록의 전체 건수가 누락되거나 변경되었습니다.")
        total = int(count)
        for row in batch:
            if not isinstance(row, dict):
                raise NtsError(ErrorCode.PARSE_ERROR, "정비 목록의 행 형식이 잘못되었습니다.")
            uid = str(row.get("ntstItrpMntcId") or "").strip()
            if (not uid or uid in seen or not str(row.get("dltCase") or "").strip()
                    or row.get("ntstItrpMntcNdYn") not in ("N", "Y")
                    or not format_date(row.get("frsRgtDtm"))):
                raise NtsError(ErrorCode.PARSE_ERROR, "정비 목록에 중복 ID 또는 필수 값 누락이 있습니다.")
            seen.add(uid)
            rows.append(row)
        if len(rows) >= total or not batch:
            break
    if len(rows) != total:
        raise NtsError(ErrorCode.PARSE_ERROR, f"정비 목록 일부만 수신했습니다({len(rows)}/{total}).")
    return build_index(rows, total=total)


async def get_index() -> MaintenanceIndex:
    """색인을 돌려준다. 갱신에 실패하면 이전 색인을 ``stale`` 로 표시해 계속 쓴다.

    한 번도 받지 못했으면 예외를 올린다 — 호출자는 이를 '정비 없음'이 아니라
    '확인 불가'로 다뤄야 한다.
    """
    global _index, _retry_at, _last_error
    # 실패한 갱신을 기다리던 요청도 잠금 안에서 재시도 대기 시간을 확인한다.
    async with _lock:
        now = time.time()
        if _index is not None and now - _index.loaded_at < _TTL_SECONDS:
            return _index
        if now < _retry_at:
            if _index is not None:
                return _index
            raise NtsError(ErrorCode.UPSTREAM_ERROR, f"세법해석정비 갱신 실패: {_last_error}")
        try:
            candidate = await _fetch()
            if candidate.incomplete or not candidate.records:
                raise NtsError(ErrorCode.PARSE_ERROR, "정비 목록이 비어 있거나 일부만 수신했습니다.")
            _index = candidate
            _last_error = None
            return _index
        except NtsError as exc:
            _last_error = exc.message
            _retry_at = time.time() + _RETRY_AFTER_SECONDS
            if _index is not None:
                _index.stale = True
                return _index
            raise


async def try_index() -> tuple[MaintenanceIndex | None, str | None]:
    """예외 없이 ``(색인, 실패사유)``. 본 조회에 얹어 쓰는 경로용."""
    try:
        return await asyncio.wait_for(get_index(), timeout=_ATTACH_TIMEOUT_SECONDS), None
    except asyncio.TimeoutError:
        return None, "세법해석정비 목록 응답이 지연되었습니다."
    except NtsError as exc:
        return None, exc.message


# ─── 대조 ────────────────────────────────────────────────────────────────────

def _is_unique_number(number: str) -> bool:
    """연도가 든 번호인지. 옛 번호(``재산세과-123``)는 해마다 다시 쓰여 번호만으로는
    문서를 특정하지 못한다."""
    parsed = parse_doc_number(_BRACKET_LABEL.sub("", number))
    return bool(parsed.structured and parsed.year)


def _hits(
    index: MaintenanceIndex, *, doc_id: str | None, number: str | None, date: str | None = None
) -> list[tuple[int, str]]:
    """문서 ID 를 우선 대조하고, 없으면 문서번호로 대조한다.

    특정 문서(``doc_id``)의 상태를 볼 때는 번호만 같은 다른 문서를 끌어오지 않는다.
    목록의 사례에 ID 가 없으면 연도가 든 번호이거나 생산일자까지 같을 때만 같은 문서로 본다.
    """
    if doc_id and doc_id in index.by_doc_id:
        return list(dict.fromkeys(index.by_doc_id[doc_id]))
    if not number:
        return []
    found: list[tuple[int, str]] = []
    for key in {number_key(number), comparison_key(number)}:
        for position, role, case_position in index.by_key.get(key, []):
            case = index.records[position][f"{role}Cases"][case_position]
            if doc_id:
                if case.get("ntstDcmId"):
                    if case["ntstDcmId"] != doc_id:
                        continue
                elif not _is_unique_number(number) and not (date and case.get("date") == date):
                    continue
            found.append((position, role))
    return list(dict.fromkeys(found))


def _status_of(record: dict[str, Any], role: str) -> str:
    if role == "maintained":
        return "maintained"
    return "deletion_scheduled" if record["state"] == "scheduled" else "deleted"


def _cases_brief(cases: list[dict[str, str]], limit: int = 5) -> dict[str, Any]:
    out: dict[str, Any] = {"cases": cases[:limit]}
    if len(cases) > limit:
        out["more"] = len(cases) - limit
    return out


def list_warnings(index: MaintenanceIndex) -> dict[str, Any]:
    """검색·상세·인용 모두 마지막으로 신뢰할 수 있는 목록의 시점을 전달한다."""
    warnings: dict[str, Any] = {}
    if index.stale:
        warnings.update(listStale=True, lastSuccessfulFetch=index.loaded_at, refreshError=_last_error)
    if index.incomplete:
        warnings["listIncomplete"] = True
    return warnings


def describe(
    index: MaintenanceIndex, *, doc_id: str | None = None, number: str | None = None,
    date: str | None = None,
) -> dict[str, Any]:
    """문서 1건의 정비 상태. 목록에 없으면 ``not_listed``."""
    hits = _hits(index, doc_id=doc_id, number=number, date=date)
    base: dict[str, Any] = {"listUpdated": index.latest_registered, "sourceUrl": SOURCE_URL}
    base.update(list_warnings(index))
    if not hits:
        if index.stale or index.incomplete:
            return drop_empty({"status": "unknown", "note": UNKNOWN_NOTE, **base})
        return drop_empty({"status": "not_listed", "note": NOT_LISTED_NOTE, **base})

    entries: list[dict[str, Any]] = []
    for position, role in hits:
        record = index.records[position]
        status = _status_of(record, role)
        entry: dict[str, Any] = {
            "status": status,
            "maintenanceId": record["maintenanceId"],
            "title": record["title"],
            "reason": record["reason"],
            "registeredDate": record["registeredDate"],
        }
        if role == "deleted":
            brief = _cases_brief(record["maintainedCases"])
            entry["maintainedCases"] = brief["cases"]
            entry["moreMaintainedCases"] = brief.get("more")
        else:
            brief = _cases_brief(record["deletedCases"])
            entry["deletedCases"] = brief["cases"]
            entry["moreDeletedCases"] = brief.get("more")
        entries.append(drop_empty(entry))

    entries.sort(key=lambda e: (-_SEVERITY[e["status"]], e.get("registeredDate") or ""))
    status = entries[0]["status"]
    return drop_empty({"status": status, "note": _STATUS_NOTE[status], "records": entries, **base})


def status_only(
    index: MaintenanceIndex, *, doc_id: str | None, number: str | None, date: str | None = None
) -> str | None:
    """목록에 있을 때만 상태 문자열 — 검색 결과 항목 표시에 쓴다."""
    hits = _hits(index, doc_id=doc_id, number=number, date=date)
    if not hits:
        return None
    return max((_status_of(index.records[p], role) for p, role in hits), key=_SEVERITY.__getitem__)


def find_document_ids(index: MaintenanceIndex, number: str) -> list[dict[str, str]]:
    """문서번호 → 목록에 등재된 사례들(문서 ID 가 있는 것과 없는 것 모두).

    검색 색인에서 빠진 삭제사례를 문서 ID 로 여는 데 쓴다.
    """
    seen: dict[str, dict[str, str]] = {}
    for key in {number_key(number), comparison_key(number)}:
        for position, role, case_position in index.by_key.get(key, []):
            case = index.records[position][f"{role}Cases"][case_position]
            marker = case.get("ntstDcmId") or f"#{case['documentNumber']}:{case.get('date')}"
            seen.setdefault(marker, {**case, "role": role})
    return list(seen.values())


async def attach(document: dict[str, Any]) -> dict[str, Any]:
    """해석례 문서에 ``maintenance`` 를 붙여 돌려준다.

    불복 결정례·판례는 정비 목록의 대상이 아니므로 건드리지 않는다. 목록을 받지 못하면
    ``status: "unknown"`` 으로 남긴다 — 필드를 조용히 빼면 '확인했는데 없음'과
    구분되지 않는다.
    """
    out = dict(document)
    flagged = out.pop("materialStatusCode", None)
    # 지방세 유권해석도 domain 이 interpretation 이지만 국세청 정비 목록의 대상이 아니다
    if out.get("domain") != "interpretation" or out.get("taxLevel") == "local":
        return out
    index, error = await try_index()
    if index is None:
        out["maintenance"] = {"status": "unknown", "note": UNKNOWN_NOTE, "reason": error}
        return out
    info = describe(
        index, doc_id=out.get("ntstDcmId"), number=out.get("documentNumber"),
        date=out.get("registrationDate"),
    )
    if info["status"] == "not_listed" and flagged == "03":
        # 원본 상세의 자료상태 코드. 삭제사례에서 주로 관측되지만 공식 의미는 확인하지
        # 못했으므로 판정에 쓰지 않고 신호로만 남긴다.
        info["sourceStatusFlag"] = (
            "원본 자료상태 코드가 '03'입니다(정비 삭제 문서에서 주로 관측, 공식 의미 미확인). "
            "현행 유효성을 원문 화면에서 확인하세요."
        )
    out["maintenance"] = info
    return out


# ─── 목록 검색 ───────────────────────────────────────────────────────────────

def _haystack(record: dict[str, Any]) -> str:
    cases = " ".join(
        c["documentNumber"] for c in (*record["deletedCases"], *record["maintainedCases"])
    )
    return f"{record['title']} {record['reason']} {cases}".lower()


def search(
    index: MaintenanceIndex,
    *,
    query: str | None = None,
    match: str = "all",
    exclude: list[str] | None = None,
    tax_type_codes: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    sort: str | None = None,
    page: int = 1,
    limit: int = 10,
) -> dict[str, Any]:
    """받아 둔 목록에서 정비 건을 찾는다. 일자는 **정비 등록일** 기준이다."""
    terms = [t.lower() for t in tokenize_query(query)] if query else []
    compact_terms = [comparison_key(t) for t in terms]
    excluded = [x.strip().lower() for x in (exclude or []) if x and x.strip()]
    start = format_date(to_site_date(date_from)) if date_from else None
    end = format_date(to_site_date(date_to)) if date_to else None
    if date_from and not start:
        raise NtsError(ErrorCode.INVALID_INPUT, f"date_from 형식이 올바르지 않습니다: {date_from}")
    if date_to and not end:
        raise NtsError(ErrorCode.INVALID_INPUT, f"date_to 형식이 올바르지 않습니다: {date_to}")
    wanted_types = set(tax_type_codes or [])

    def matches(record: dict[str, Any]) -> bool:
        if wanted_types and record["taxTypeCode"] not in wanted_types:
            return False
        registered = record["registeredDate"] or ""
        if start and registered < start:
            return False
        if end and registered > end:
            return False
        text = _haystack(record)
        # 문서번호는 하이픈·공백 표기가 제각각이라 구분자를 걷어낸 형태로도 대조한다
        squeezed = comparison_key(text)
        if any(x in text for x in excluded):
            return False
        if not terms:
            return True
        found = [t in text or (c and c in squeezed) for t, c in zip(terms, compact_terms)]
        return any(found) if match == "any" else all(found)

    rows = [r for r in index.records if matches(r)]
    rows.sort(key=lambda r: r["registeredDate"] or "", reverse=(sort or "latest") != "oldest")
    page = max(1, page)
    limit = min(100, max(1, limit))
    window = rows[(page - 1) * limit: page * limit]

    def render(record: dict[str, Any]) -> dict[str, Any]:
        deleted = _cases_brief(record["deletedCases"], limit=10)
        kept = _cases_brief(record["maintainedCases"], limit=10)
        return drop_empty({
            "maintenanceId": record["maintenanceId"],
            "state": record["state"],
            "taxType": record["taxType"],
            "title": record["title"],
            "reason": record["reason"],
            "registeredDate": record["registeredDate"],
            "deletedCases": deleted["cases"],
            "moreDeletedCases": deleted.get("more"),
            "maintainedCases": kept["cases"],
            "moreMaintainedCases": kept.get("more"),
        })

    return drop_empty({
        "documentType": "세법해석정비",
        "total": len(rows),
        "page": page,
        "limit": limit,
        "hasMore": page * limit < len(rows),
        "listTotal": len(index.records),
        "listUpdated": index.latest_registered,
        **list_warnings(index),
        "sort": "oldest" if sort == "oldest" else "latest",
        "dateBasis": "maintenanceRegistered",
        "sourceUrl": SOURCE_URL,
        "note": (
            "state=completed 는 정비 완료, scheduled 는 정비 예정입니다. deletedCases 는 "
            "삭제(대상) 해석, maintainedCases 는 대신 유지되는 해석입니다. 사례의 ntstDcmId 를 "
            "get_tax_document 에 주면 삭제사례 원문도 열 수 있습니다."
        ),
        "items": [render(r) for r in window],
    })


async def mark_items(result: dict[str, Any]) -> dict[str, Any]:
    """해석례 검색 결과에 정비 상태를 표시한다.

    목록에 있는 항목에만 ``maintenanceStatus`` 를 붙이고, 목록을 확인했는지는 응답에
    한 번만 싣는다. 표시가 없는 항목은 '목록에 없음'이지 '유효함'이 아니다.
    """
    index, error = await try_index()
    if index is None:
        return {**result, "maintenanceCheck": {"checked": False, "reason": error}}
    items = []
    for item in result.get("items") or []:
        status = status_only(
            index, doc_id=item.get("ntstDcmId"), number=item.get("documentNumber"),
            date=item.get("registrationDate"),
        )
        items.append({**item, "maintenanceStatus": status} if status else item)
    check = {"checked": not (index.stale or index.incomplete), "listUpdated": index.latest_registered,
             **list_warnings(index)}
    return {**result, "items": items, "maintenanceCheck": check}
