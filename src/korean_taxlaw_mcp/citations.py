"""인용 검증 — 문장이나 목록에 적힌 예규·결정례 번호를 원천과 대조한다.

검토서 한 편에는 예규·심판례 번호가 여럿 인용된다. 번호 하나하나를 조회 도구로
확인할 수도 있지만, 그러면 "찾았다"가 곧 "인용이 맞다"로 읽히기 쉽다. 이 모듈은
한 번의 호출로 여러 번호를 대조하되, 확인한 것과 확인하지 않은 것을 **항목별로
나눠** 돌려준다.

    existence     문서번호가 원천에 실재하는가           confirmed | not_found | ambiguous | unverified
    dateCheck     인용에 적힌 일자가 원천의 생산일자와 같은가   match | mismatch | not_cited
    maintenance   세법해석정비로 삭제·유지된 해석인가      deleted | deletion_scheduled | maintained | not_listed | unknown
    contentCheck  인용한 내용이 원문과 맞는가             항상 not_checked — 이 서버는 판단하지 않는다

문서가 실재한다고 인용이 옳은 것은 아니다. 번호는 맞는데 결론을 반대로 옮긴 인용,
정비로 삭제된 예규를 현행 근거로 든 인용이 실무에서 더 흔한 오류다. 그래서 전체를
뭉뚱그린 '검증 완료' 값은 만들지 않는다.

법령 조문 인용(「소득세법」 제59조의2 등)은 이 서버의 범위가 아니다. 문장에서 찾아
목록으로만 돌려주고 법령 MCP 로 넘긴다.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from .doc_number import comparison_key, parse_doc_number
from .domains import maintenance
from .domains.local_tax import LOOKUP_INTERPRETATION_KINDS, lookup_local_by_document_number
from .domains.lookup import external_source_hint, lookup_by_document_number, tribunal_coverage
from .errors import ErrorCode, NtsError
from .payload import drop_empty

#: 한 번에 대조하는 인용 수. 번호 하나가 원천 검색 여러 번으로 풀리므로 낮게 둔다.
MAX_CITATIONS = 10
#: 동시에 대조하는 인용 수. 원천 요청 한도(분당 60회) 안에서 응답 시간을 줄인다.
_CONCURRENCY = 3
#: 이 서버의 요청 한도에 걸린 인용을 다시 대조하기 전에 기다리는 최대 시간(초).
#: 못 찾는 번호가 많으면 한 번의 호출이 한도를 넘는다 — 그 인용을 '확인 실패'로 끝내기
#: 전에 한 번은 기다렸다 다시 본다.
_MAX_RATE_WAIT_SECONDS = 8
#: 번호 종류가 분명하면 그 영역만 본다(요청 수 절반).
_NATIONAL_DOMAINS = {
    "ruling": ["interpretation"],
    "tribunal": ["decision"],
    "review": ["decision"],
    "court": ["decision"],
}


async def _pause(seconds: float) -> None:
    await asyncio.sleep(seconds)

_YEAR = r"(?:19|20)\d{2}"
_COURT = r"(?:대법원|헌법재판소|[가-힣]{2,4}(?:고등|지방|행정|가정)법원|대법|헌재)"

#: 번호 모양. 위에서부터 먼저 맞는 것이 이긴다(겹치는 구간은 앞선 규칙이 가져간다).
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    # 대법원 2024두55396 / 대법원 2024. 5. 30. 선고 2024두55396 판결
    ("court", re.compile(
        rf"({_COURT})\s*-?\s*(?:{_YEAR}\.\s*\d{{1,2}}\.\s*\d{{1,2}}\.?\s*선고\s*)?"
        rf"({_YEAR})\s*-?\s*([가-힣]{{1,3}})\s*-?\s*(\d{{1,6}})"
    )),
    # 조심 2026중1304 / 조심-2026-중-1670 / 국심2005서1234
    ("tribunal", re.compile(rf"(조심|국심)\s*-?\s*({_YEAR})\s*-?\s*([가-힣]{{1,2}})\s*-?\s*(\d{{1,5}})")),
    # 적부-국세청-2026-0119 / 심사-부가-2026-0018
    ("review", re.compile(rf"(적부|이의|심사)\s*-?\s*([가-힣]{{2,6}})\s*-?\s*({_YEAR})\s*-?\s*(\d{{1,5}})")),
    # 서면-2021-법령해석법인-1922 / 사전2026법규소득0543
    ("ruling", re.compile(rf"(사전|서면|기준|고시)\s*-?\s*({_YEAR})\s*-?\s*([가-힣]{{2,10}})\s*-?\s*(\d{{1,5}})")),
    # 기획재정부 조세정책과-1837 / 부동산세제과-1794 / 서면인터넷방문상담4팀-1114
    ("moleg", re.compile(r"(법제처\s*\d{2})\s*-\s*(\d{1,6})")),
    ("department", re.compile(
        r"(?:(기획재정부|재정경제부|국세청|행정안전부|행정자치부|법제처)\s+)?"
        # 서울세제·서울세무는 '과' 없이 쓰는 자치단체 회신 번호다(실측 표본의 절반).
        r"([가-힣]{2,14}\d?(?:과|팀|담당관|실)|서울세제|서울세무)(?:\s*-\s*|\s+)(\d{1,6})"
    )),
    # 부가46015-2224 / 서삼46015-10310 (옛 문서번호)
    ("legacy", re.compile(r"(?<![가-힣])([가-힣]{2,4}\d{5})\s*-\s*(\d{1,6})")),
]

#: 번호 뒤에 붙는 일자 — "(2021.06.16.)", ", 2021. 6. 16."
_TRAILING_DATE = re.compile(rf"^[\s,(（]*({_YEAR})\s*[.\-/]\s*(\d{{1,2}})\s*[.\-/]\s*(\d{{1,2}})")

#: 법령 조문 인용. 검증하지 않고 넘길 대상만 뽑는다.
_LAW_CITATION = re.compile(
    r"(?:「([^」]{2,40})」|([가-힣]{2,20}(?:법|법률|특례제한법)(?:\s?시행령|\s?시행규칙)?))"
    r"\s*(제\s*\d+조(?:의\s*\d+)?(?:\s*제\s*\d+항)?(?:\s*제\s*\d+호)?)"
)

_COURT_FULL = {"대법": "대법원", "헌재": "헌법재판소"}
#: 지방세 유권해석을 내는 부서 이름에 들어가는 말. 국세·지방세 중 어디를 먼저 볼지 정한다.
_LOCAL_DEPARTMENT_HINT = ("지방", "부동산세제")
#: 자치단체 질의회신의 부서명(실측). 기획재정부 '재산세제과' 처럼 앞말이 붙은 국세 부서와
#: 섞이지 않게 통째로 같을 때만 지방세로 본다.
_LOCAL_GOV_DEPARTMENTS = ("세제과", "세정과", "서울세제", "서울세무")
_LOCAL_AGENCIES = ("행정안전부", "행정자치부")

CONTENT_NOTE = (
    "confirmed는 번호가 실재한다는 뜻입니다. 인용한 내용이 원문과 일치한다는 뜻이 아닙니다. 원문을 대조하세요."
)


@dataclass(slots=True)
class Citation:
    #: 입력에 적힌 그대로
    raw: str
    #: 조회에 쓸 번호
    number: str
    kind: str
    #: 인용에 적힌 일자(YYYY-MM-DD). 없으면 None.
    cited_date: str | None = None
    agency: str | None = None
    offset: int | None = None
    input_index: int | None = None


def _iso(year: str, month: str, day: str) -> str | None:
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def _build(kind: str, match: re.Match[str]) -> tuple[str, str | None]:
    """정규식 일치 → (조회용 번호, 기관)."""
    groups = match.groups()
    if kind == "court":
        court, year, case_kind, serial = groups
        return f"{_COURT_FULL.get(court, court)}-{year}-{case_kind}-{serial}", None
    if kind == "tribunal":
        head, year, region, serial = groups
        return f"{head}-{year}-{region}-{serial}", None
    if kind == "review":
        head, body, year, serial = groups
        return f"{head}-{body}-{year}-{serial}", None
    if kind == "ruling":
        head, year, category, serial = groups
        return f"{head}-{year}-{category}-{serial}", None
    if kind == "department":
        agency, department, serial = groups
        number = f"{department}-{serial}"
        return (f"{agency} {number}" if agency else number), agency
    code, serial = groups
    return f"{code.replace(' ', '')}-{serial}", None


def extract_citations(text: str, *, occurrences: bool = False) -> list[Citation]:
    """검증할 때는 각 위치를 유지한다. 기본 목록은 같은 날짜의 중복 표기를 합친다."""
    taken: list[tuple[int, int]] = []
    found: list[tuple[int, Citation]] = []
    for kind, pattern in _PATTERNS:
        for match in pattern.finditer(text):
            if any(match.start() < end and start < match.end() for start, end in taken):
                continue
            # 숫자가 더 이어지면 잘린 번호나 그 안의 부서명을 검증하지 않는다.
            end = match.end()
            if text[end:end + 1].isdigit():
                while end < len(text) and text[end].isdigit():
                    end += 1
                taken.append((match.start(), end))
                if occurrences:
                    raw = text[match.start():end]
                    found.append((match.start(), Citation(raw, raw, "invalid", offset=match.start())))
                continue
            taken.append(match.span())
            number, agency = _build(kind, match)
            trailing = _TRAILING_DATE.match(text[match.end(): match.end() + 40])
            cited = _iso(*trailing.groups()) if trailing else None
            found.append((match.start(), Citation(match.group(0).strip(), number, kind, cited, agency, match.start())))

    out: list[Citation] = []
    ordered = [citation for _, citation in sorted(found, key=lambda pair: pair[0])]
    if occurrences:
        return ordered
    seen: dict[str, set[str | None]] = {}
    for citation in ordered:
        number_key = comparison_key(citation.number)
        dates = seen.setdefault(number_key, set())
        if citation.cited_date in dates or (not citation.cited_date and dates):
            continue
        dates.add(citation.cited_date)
        out.append(citation)
    return out


def extract_law_citations(text: str) -> list[str]:
    out: list[str] = []
    for match in _LAW_CITATION.finditer(text):
        name = (match.group(1) or match.group(2) or "").strip()
        article = re.sub(r"\s+", "", match.group(3))
        label = f"{name} {article}"
        if name and label not in out:
            out.append(label)
    return out


def _from_entry(entry: str) -> Citation:
    """목록으로 받은 인용 1건. 모양을 알아보지 못하면 문자열 전체를 번호로 다룬다."""
    entry = entry.strip()
    extracted = extract_citations(entry, occurrences=True)
    if extracted:
        first = extracted[0]
        tail = entry[len(first.raw):]
        if (len(extracted) != 1 or first.offset != 0 or first.kind == "invalid"
                or not re.fullmatch(rf"(?:[\s,(（]*{_YEAR}\s*[.\-/]\s*\d{{1,2}}\s*[.\-/]\s*\d{{1,2}}\.?[)）]?)?\s*호?", tail)):
            return Citation(entry, entry, "invalid")
        first.offset = None
        return first
    trailing = re.search(rf"[\s,(（]+({_YEAR})\s*[.\-/]\s*(\d{{1,2}})\s*[.\-/]\s*(\d{{1,2}})\.?\)?\s*$", entry)
    number = entry[: trailing.start()].strip() if trailing else entry.strip()
    return Citation(entry.strip(), number, "unknown", _iso(*trailing.groups()) if trailing else None)


def _is_local_first(citation: Citation) -> bool:
    if citation.agency in _LOCAL_AGENCIES:
        return True
    if citation.kind != "department" or citation.agency:
        return False
    department = citation.number.split("-")[0]
    return department in _LOCAL_GOV_DEPARTMENTS or any(hint in department for hint in _LOCAL_DEPARTMENT_HINT)


def _brief(document: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "documentType", "documentNumber", "title", "taxType", "registrationDate",
        "decisionResult", "ntstDcmId", "documentId", "kind", "relationshipNum", "sourceUrl",
    )
    out = {k: document[k] for k in keep if document.get(k)}
    summary = str(document.get("summary") or "").strip()
    if summary:
        out["summary"] = summary if len(summary) <= 400 else summary[:400] + "…"
    return out


def _date_check(citation: Citation, document_date: str | None) -> dict[str, Any]:
    if not citation.cited_date:
        return {"dateCheck": "not_cited"}
    if not document_date:
        return {"dateCheck": "unverified", "citedDate": citation.cited_date}
    if citation.cited_date == document_date:
        return {"dateCheck": "match"}
    return {"dateCheck": "mismatch", "citedDate": citation.cited_date, "documentDate": document_date}


async def _check_national(citation: Citation) -> dict[str, Any]:
    outcome = await lookup_by_document_number(
        citation.number, metadata_only=True, domains=_NATIONAL_DOMAINS.get(citation.kind),
        maintenance_candidates="all",
    )
    if outcome["found"]:
        document = outcome["document"]
        result: dict[str, Any] = {
            "existence": "confirmed", "source": "nts", "document": _brief(document),
            **_date_check(citation, document.get("registrationDate")),
        }
        if outcome.get("resolvedBy") == "maintenance_list":
            result["resolvedBy"] = "maintenance_list"
        if outcome["domain"] == "interpretation":
            result["maintenance"] = await _maintenance(document)
        return result

    if outcome.get("ambiguous"):
        candidates = outcome.get("candidates", [])
        # 옛 문서번호는 해마다 같은 번호가 다시 쓰였다. 인용에 일자가 있으면 그 일자의
        # 문서 하나로 좁혀진다.
        dated = [c for c in candidates if citation.cited_date and
                 (c.get("registrationDate") or c.get("date")) == citation.cited_date]
        if len(dated) == 1 and outcome.get("maintenanceListChecked") is not False:
            document = dated[0]
            result = {
                "existence": "confirmed", "source": "nts", "resolvedBy": "document_number_and_date",
                "document": _brief(document), "dateCheck": "match",
            }
            result["maintenance"] = await _maintenance(document)
            return result
        return {
            "existence": "ambiguous", "source": "nts",
            "candidateCount": outcome.get("candidateCount"),
            "maintenanceListChecked": outcome.get("maintenanceListChecked"),
            "candidates": candidates[:5],
            "followUp": ["같은 번호의 문서가 여러 건입니다. 인용의 일자·주제로 대상을 특정하세요."],
        }

    result = {"existence": "not_found", "source": "nts"}
    if outcome.get("maintenanceListChecked") is False:
        result["maintenanceListChecked"] = False
    if outcome.get("agencyMismatch"):
        result.update(agencyMismatch=True, similarDocuments=outcome["similarDocuments"],
                      followUp=["같은 부서·번호로 등록된 문서의 발행기관이 인용과 다릅니다."])
    elif outcome.get("maintenance"):
        # 정비 목록에는 있으나 원문 ID 가 공개되지 않은 사례
        result = {"existence": "confirmed", "source": "nts_maintenance_list",
                  "maintenance": _slim_maintenance(outcome["maintenance"]),
                  "followUp": ["세법해석정비 목록에서만 확인되었습니다. 원문은 열람하지 못했습니다."]}
    elif outcome.get("maintenanceListChecked") is False:
        result["followUp"] = ["세법해석정비 목록을 확인하지 못했습니다. 정비 삭제 문서일 가능성을 배제하지 못했습니다."]
    return result


def _slim_maintenance(info: dict[str, Any]) -> dict[str, Any]:
    """인용 대조용 축약 — 상태와 유지·삭제사례 번호만."""
    out: dict[str, Any] = {"status": info["status"]}
    for field in ("listIncomplete", "listStale", "lastSuccessfulFetch", "refreshError"):
        if field in info:
            out[field] = info[field]
    record = (info.get("records") or [None])[0]
    if record:
        out["reason"] = record.get("reason")
        out["registeredDate"] = record.get("registeredDate")
        for field in ("maintainedCases", "deletedCases"):
            if record.get(field):
                out[field] = [c["documentNumber"] for c in record[field]]
    if info.get("sourceStatusFlag"):
        out["sourceStatusFlag"] = info["sourceStatusFlag"]
    return drop_empty(out)


async def _maintenance(document: dict[str, Any]) -> dict[str, Any]:
    index, error = await maintenance.try_index()
    if index is None:
        return drop_empty({"status": "unknown", "reason": error})
    info = maintenance.describe(
        index, doc_id=document.get("ntstDcmId"), number=document.get("documentNumber"),
        date=document.get("registrationDate"),
    )
    return _slim_maintenance(info)


def _route(citation: Citation) -> list[tuple[str, list[str] | None]]:
    """인용 종류별 조회 순서 ``[(원천, 지방세 자료 종류)]``.

    번호 모양이 원천을 가른다. 국세청 예규 번호(서면-2021-…)를 지방세에서, 지방세
    심판번호(조심 2026지…)를 국세청에서 찾는 것은 헛걸음이고 원천에도 부담이다.
    """
    parsed = parse_doc_number(citation.number)
    if citation.kind == "moleg":
        return [("local", ["moleg"])]
    if citation.kind == "tribunal":
        # 조세심판원의 지방세 사건은 '지' 부호를 쓰고 지방세 시스템에만 실린다
        if parsed.category == "지":
            return [("local", ["tribunal"])]
        return [("national", None)]
    if citation.kind == "court":
        return [("national", None), ("local", ["court", "constitutional"])]
    if citation.kind in ("review", "ruling"):
        return [("national", None)]
    local = ("local", list(LOOKUP_INTERPRETATION_KINDS))
    return [local, ("national", None)] if _is_local_first(citation) else [("national", None), local]


async def _check_local(citation: Citation, kinds: list[str] | None, *, brief: bool) -> dict[str, Any]:
    number = citation.number.replace("-", "") if citation.kind == "tribunal" else citation.number
    outcome = await lookup_local_by_document_number(
        number, kinds=kinds, include_full_text=False, body_limit=500,
        metadata_only=brief, cited_date=citation.cited_date,
    )
    if outcome.get("ambiguous"):
        return {
            "existence": "ambiguous", "source": "olta", "candidates": outcome["candidates"][:5],
            "followUp": ["같은 번호의 자치단체 질의회신이 여러 건입니다. 인용의 일자로 대상을 특정하세요."],
        }
    if not outcome["found"]:
        return {"existence": "not_found", "source": "olta"}
    document = outcome["document"]
    return {
        "existence": "confirmed", "source": "olta", "document": _brief(document),
        **({"resolvedBy": "olta_list"} if outcome.get("resolvedBy") == "olta_list" else {}),
        **_date_check(citation, document.get("registrationDate")),
        # 지방세 원천에는 유권해석 정비 목록이 없다. 추정하지 않는다.
        "maintenance": {"status": "not_applicable"},
    }


async def _check(citation: Citation, *, brief: bool = False) -> dict[str, Any]:
    if citation.kind == "invalid":
        return {"existence": "unverified", "followUp": ["번호 전체의 형식과 일련번호 자릿수를 확인하세요."]}
    last: dict[str, Any] = {"existence": "not_found"}
    errors: list[str] = []
    searched: list[str] = []
    retry_after = 0
    other_failure = False
    for where, kinds in _route(citation):
        searched.append("nts" if where == "national" else "olta")
        try:
            result = await (
                _check_national(citation) if where == "national" else _check_local(citation, kinds, brief=brief)
            )
        except NtsError as exc:
            # 조회 실패는 부존재가 아니다. 다른 원천을 마저 보되 실패 사실을 남긴다.
            # 한 건의 실패(입력 오류 포함)가 나머지 인용의 대조를 막아서도 안 된다.
            errors.append(f"{searched[-1]}: [{exc.code}] {exc.message}")
            if exc.code == ErrorCode.RATE_LIMITED:
                retry_after = max(retry_after, int((exc.detail or {}).get("retryAfterSec") or 1))
            else:
                other_failure = True
            continue
        if result["existence"] != "not_found":
            return {**result, "searched": searched, **({"errors": errors} if errors else {})}
        last = {**last, **result}

    if errors:
        out: dict[str, Any] = {
            "existence": "unverified", "searched": searched, "errors": errors,
            "followUp": ["원천 조회가 실패해 실재 여부를 확정하지 못했습니다. 없는 문서로 단정하지 마세요."],
        }
        if retry_after and not other_failure:
            # 요청 한도뿐이면 기다렸다 다시 볼 수 있다(verify_citations 가 한 번 재시도한다)
            out["_retryAfter"] = retry_after
            out["followUp"] = ["요청 한도로 확인하지 못했습니다. 잠시 뒤 이 인용만 다시 대조하세요."]
        return out
    out = {**last, "existence": "not_found", "searched": searched}
    out.pop("source", None)
    hint = external_source_hint(citation.number)
    if hint:
        out["alternateSource"] = hint
        if hint["arguments"].get("domain") == "tax_tribunal" and "nts" in searched:
            coverage = await tribunal_coverage()
            if coverage:
                out["coverage"] = coverage
    return out


async def verify_citations(
    *, citations: list[str] | None = None, text: str | None = None, brief: bool = False
) -> dict[str, Any]:
    targets = []
    for index, entry in enumerate(citations or []):
        if entry.strip():
            citation = _from_entry(entry)
            citation.input_index = index
            targets.append(citation)
    targets.extend(extract_citations(text or "", occurrences=True))

    if not targets:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            "대조할 예규·결정례 번호를 찾지 못했습니다.",
            hints=[
                "citations 에 문서번호 목록을 넣거나, text 에 번호가 적힌 문장을 넣으세요.",
                "법령 조문 인용은 korean-law-mcp 의 legal_analysis(mode='verify_citations') 로 확인하세요.",
            ],
        )

    checked, skipped = targets[:MAX_CITATIONS], targets[MAX_CITATIONS:]
    gate = asyncio.Semaphore(_CONCURRENCY)

    async def guarded(citation: Citation) -> dict[str, Any]:
        async with gate:
            try:
                return await _check(citation, brief=brief)
            except Exception as exc:  # noqa: BLE001 — 한 건의 예외로 전체를 잃지 않는다
                return {
                    "existence": "unverified",
                    "errors": [f"{type(exc).__name__}: {exc}"],
                    "followUp": ["대조 중 오류가 나 실재 여부를 확정하지 못했습니다."],
                }

    verdicts = list(await asyncio.gather(*(guarded(c) for c in checked)))
    limited = [i for i, verdict in enumerate(verdicts) if verdict.get("_retryAfter")]
    if limited:
        await _pause(min(_MAX_RATE_WAIT_SECONDS, max(verdicts[i]["_retryAfter"] for i in limited)))
        for i in limited:  # 한도가 막 풀린 참이라 차례로 다시 본다
            verdicts[i] = await guarded(checked[i])
    for verdict in verdicts:
        verdict.pop("_retryAfter", None)
    items: list[dict[str, Any]] = []
    for citation, verdict in zip(checked, verdicts, strict=True):
        follow_up = list(verdict.pop("followUp", []))
        if verdict.get("dateCheck") == "mismatch":
            follow_up.append("인용에 적힌 일자가 원천의 생산일자와 다릅니다. 다른 문서를 인용했는지 확인하세요.")
        status = (verdict.get("maintenance") or {}).get("status")
        if status in ("deleted", "deletion_scheduled"):
            follow_up.append("세법해석정비로 삭제(예정)된 해석입니다. 현행 근거로 쓰지 말고 유지사례를 확인하세요.")
        if brief and "document" in verdict:
            verdict["document"].pop("summary", None)
        if verdict["existence"] == "confirmed":
            verdict["contentCheck"] = "not_checked"
        items.append(drop_empty({
            "cited": citation.raw,
            "offset": citation.offset,
            "inputIndex": citation.input_index,
            "citedDate": citation.cited_date,
            # 찾은 문서의 번호는 document 에 있다. 못 찾았을 때만 어떤 번호로 찾았는지 남긴다.
            "searchedAs": (
                citation.number
                if citation.number != citation.raw and verdict["existence"] != "confirmed"
                else None
            ),
            **verdict,
            "followUp": follow_up,
        }))

    counts: dict[str, int] = {}
    for item in items:
        counts[item["existence"]] = counts.get(item["existence"], 0) + 1
    attention = sum(
        1 for item in items
        if item.get("dateCheck") == "mismatch"
        or (item.get("maintenance") or {}).get("status") in ("deleted", "deletion_scheduled")
    )

    law_citations = extract_law_citations(text or "")
    return drop_empty({
        "checked": len(items),
        "existenceCounts": counts,
        "needsAttention": attention or None,
        "note": CONTENT_NOTE,
        "items": items,
        "skipped": (
            {
                "count": len(skipped),
                "citations": [c.raw for c in skipped],
                "reason": f"한 번에 {MAX_CITATIONS}건까지 대조합니다. 남은 인용은 다시 호출하세요.",
            } if skipped else None
        ),
        "lawCitations": (
            {
                "citations": law_citations,
                "status": "not_checked",
                "delegateTo": "korean-law-mcp legal_analysis(mode='verify_citations')",
                "reason": "법령 조문의 실재·시행일·내용은 이 서버가 다루지 않습니다.",
            } if law_citations else None
        ),
    })


__all__ = [
    "MAX_CITATIONS", "Citation", "extract_citations", "extract_law_citations", "verify_citations",
]
