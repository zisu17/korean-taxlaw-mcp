"""문서번호 exact lookup.

이 서버의 핵심 기능이다. 사이트가 돌려준 문서번호가 입력과 정확히 같을 때만
``found``로 처리한다.

사이트 검색은 부분일치 결과도 돌려준다. ``법규재산-0119`` 를 넣으면
``서면-2026-법규재산-0119`` 와 ``기준-2023-법규부가-0044`` 와 ``서면-2015-징세-0119``
가 함께 온다(실측). 이 중 첫 건을 정답처럼 반환하면 세무 상담에서 곧바로 오답이 된다.
그래서 비슷한 건은 ``similarDocuments`` 로 따로 담고 ``exactMatch: false`` 를 명시한다.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Literal

from ..action_client import detail_url
from ..codes import collection_for
from ..config import DEFAULT_SIMILAR_LIMIT
from ..errors import ErrorCode, NtsError, upstream
from ..payload import slim
from ..doc_number import is_same_doc_number, lookup_candidates, parse_doc_number
from . import maintenance
from .documents import DECISION_CLASSES, INTERPRETATION_CLASSES, get_document, search_documents

_CLASSES: dict[str, list[str]] = {
    "interpretation": list(INTERPRETATION_CLASSES),
    "decision": list(DECISION_CLASSES),
}


def _domain_order(raw: str) -> list[str]:
    """문서번호 모양에서 어느 영역을 먼저 볼지 정한다. 틀려도 나머지를 순차로 본다."""
    parsed = parse_doc_number(raw)
    if parsed.inferred_doc_class:
        if collection_for(parsed.inferred_doc_class).startswith("question"):
            return ["interpretation", "decision"]
        return ["decision", "interpretation"]
    return ["interpretation", "decision"]


#: 유사문서는 '이런 별개 문서가 있다'는 신호만 주면 된다 — 식별 필드만 남긴다.
_SIMILAR_KEYS = ("documentType", "documentNumber", "title", "registrationDate", "ntstDcmId")

# 공개 원본에 한 조회가 무제한 요청을 보내지 않도록 검색어별 최대 10페이지를 확인한다.
_MAX_SEARCH_PAGES = 10


async def _search_pages(
    domain: str, query: str, limit: int, *, date_from: str | None = None
) -> AsyncIterator[dict[str, Any]]:
    """유일성 판정에 쓰는 검색은 마지막 페이지까지 확인해야 한다."""
    seen: set[str] = set()
    for page in range(1, _MAX_SEARCH_PAGES + 1):
        result = await search_documents(
            doc_classes=_CLASSES[domain], query=query, match="all",
            limit=limit, sort="relevance", page=page, date_from=date_from,
        )
        items = result["items"]
        ids = {item["ntstDcmId"] for item in items if item.get("ntstDcmId")}
        if result["total"] > (page - 1) * limit and (not ids or (page > 1 and ids <= seen)):
            raise upstream("문서번호 검색의 다음 페이지가 비어 있거나 반복되어 후보를 확인하지 못했습니다.",
                           query=query, page=page)
        seen.update(ids)
        yield result
        if page * limit >= result["total"]:
            return
    raise NtsError(
        ErrorCode.LOOKUP_INCOMPLETE,
        "문서번호 검색 결과가 조회 한도를 넘어 전체 후보를 확인하지 못했습니다.",
        hints=["search_tax_interpretations 또는 search_tax_decisions로 검색한 뒤 ntstDcmId를 지정하세요."],
        detail={"query": query, "pagesChecked": _MAX_SEARCH_PAGES, "total": result["total"]},
    )


async def lookup_by_document_number(
    raw: str,
    *,
    context_query: str | None = None,
    include_full_text: bool = True,
    body_limit: int | None = None,
    similar_limit: int = DEFAULT_SIMILAR_LIMIT,
    metadata_only: bool = False,
    domains: list[str] | None = None,
    maintenance_candidates: Literal["all", "if_unique", "skip"] = "skip",
) -> dict[str, Any]:
    """문서번호로 문서를 찾는다.

    후보 검색어를 순서대로 던지고, 각 응답에서 문서번호가 정확히 일치하는 건만
    exact 로 인정한다. 어느 후보에서도 exact 가 없으면 그동안 모은 부분일치 건을
    유사문서로 돌려준다.

    ``metadata_only=True`` 면 상세 조회를 생략하고 검색 요약만 돌려준다 —
    통합검색처럼 존재 확인이 목적일 때 본문 왕복과 컨텍스트를 아낀다.

    ``domains`` 로 볼 영역(``interpretation``·``decision``)을 좁힐 수 있다. 번호의 종류가
    분명한 여러 건을 한꺼번에 볼 때 원본 요청을 절반으로 줄인다.
    """
    parsed = parse_doc_number(raw)
    candidates = lookup_candidates(raw)
    similar: dict[str, dict[str, Any]] = {}
    exact: dict[str, tuple[str, dict[str, Any]]] = {}
    tried: list[str] = []
    searched: list[str] = []

    for domain in domains or _domain_order(raw):
        searched.append(domain)
        domain_has_exact = False
        for candidate in candidates:
            tried.append(f"{domain}:{candidate}")

            def collect(result: dict[str, Any], domain: str = domain) -> bool:
                hit = False
                for item in result["items"]:
                    number = item.get("documentNumber", "")
                    if not item.get("ntstDcmId"):
                        continue
                    if is_same_doc_number(number, parsed.canonical) or is_same_doc_number(number, raw):
                        exact.setdefault(item["ntstDcmId"], (domain, item))
                        hit = True
                    elif number:
                        similar.setdefault(item["ntstDcmId"], item)
                return hit

            # 후보 하나라도 조회에 실패하면 부존재를 확정할 수 없다. 장애를 삼키고
            # NOT_FOUND 로 내리면 실재하는 문서를 없다고 답하게 되므로 그대로 전파한다.
            try:
                async for result in _search_pages(domain, candidate, limit=30):
                    domain_has_exact = collect(result) or domain_has_exact
            except NtsError as exc:
                if exc.code != ErrorCode.LOOKUP_INCOMPLETE or not (parsed.structured and parsed.year):
                    raise
                # 사건번호의 낱말(연도·일련번호)이 다른 문서의 귀속연도·본문에 걸려 수백 건이
                # 잡히는 경우다(실측: 미수록 사건 "조심2026서2019" → 521건). 번호의 연도보다
                # 먼저 생산된 문서는 그 번호일 수 없으므로 생산일자로 좁혀 끝까지 확인한다.
                since = f"{parsed.year}-01-01"
                tried.append(f"{domain}:{candidate} (생산일자 {since} 이후)")
                async for result in _search_pages(domain, candidate, limit=30, date_from=since):
                    domain_has_exact = collect(result) or domain_has_exact

            # 해당 검색어의 모든 페이지를 확인한 뒤 표기 변형 검색을 끝낸다.
            if domain_has_exact:
                break

        # 문서번호 모양으로 먼저 고른 영역에서 exact 를 찾았으면 반대 영역까지
        # 조회하지 않는다. 기존 라우팅 계약을 유지하면서 같은 영역의 중복만 잡는다.
        if domain_has_exact:
            break

    # 부서-일련번호는 해마다 재사용된다. 삭제 문서가 검색에서 빠져도
    # 같은 번호의 다른 해 문서 하나만으로 유일성을 확정하지 않는다.
    flags: dict[str, Any] = {}
    check_history = not parsed.year and any(d == "interpretation" for d, _ in exact.values())
    # 통합검색에서 이미 중복인 번호는 즉시 후보를 반환한다. 날짜 대조는 정비 이력도 조회한다.
    merge = (not metadata_only or maintenance_candidates == "all"
             or (maintenance_candidates == "if_unique" and (len(exact) == 1 or context_query)))
    if check_history and not merge:
        flags["maintenanceListChecked"] = False
    elif check_history:
        index, _ = await maintenance.try_index()
        if index is None or index.stale or index.incomplete:
            flags["maintenanceListChecked"] = False
        if index is not None:
            # 검색 자체가 중복일 때는 검색 후보 수와 별도로 정비 목록에서만 찾은
            # 문서를 알린다. 인용 검증에서는 두 집합을 합쳐 날짜로 좁힌다.
            separate = len(exact) > 1 and maintenance_candidates != "all"
            additional = []
            for case in maintenance.find_document_ids(index, raw):
                uid = case.get("ntstDcmId")
                if not uid or uid in exact:
                    continue
                extra = {
                    "documentNumber": case["documentNumber"], "ntstDcmId": uid,
                    "registrationDate": case.get("date"), "sourceUrl": detail_url(uid, "question"),
                }
                if separate:
                    additional.append(extra)
                else:
                    exact[uid] = ("interpretation", extra)
            if additional:
                flags.update(maintenanceCandidates=additional, totalCandidateCount=len(exact) + len(additional))

    selected_id: str | None = next(iter(exact)) if len(exact) == 1 else None
    resolved_by_context = False

    if len(exact) > 1 and context_query and context_query.strip():
        narrowed: set[str] = set()
        for domain in {domain for domain, _item in exact.values()}:
            async for result in _search_pages(
                domain, f"{parsed.canonical} {context_query.strip()}", limit=100
            ):
                for item in result["items"]:
                    doc_id = item.get("ntstDcmId")
                    if doc_id in exact and (
                        is_same_doc_number(item.get("documentNumber", ""), parsed.canonical)
                        or is_same_doc_number(item.get("documentNumber", ""), raw)
                    ):
                        narrowed.add(doc_id)
        if len(narrowed) == 1:
            selected_id = next(iter(narrowed))
            resolved_by_context = True

    if selected_id:
        domain, item = exact[selected_id]
        if metadata_only:
            # 검색 요약에는 URL 이 없으므로(응답 최상위 템플릿으로 대체됨)
            # 단건 반환에는 sourceUrl 을 붙여 준다.
            kind = "question" if domain == "interpretation" else "precedent"
            document = {**item, "sourceUrl": detail_url(item["ntstDcmId"], kind)}
        else:
            document = await get_document(
                item["ntstDcmId"],
                include_full_text=include_full_text,
                body_limit=body_limit,
            )
        if document.get("idMismatch") or document.get("ntstDcmId") != selected_id:
            raise NtsError(ErrorCode.PARSE_ERROR, "검색한 문서와 상세 응답의 ID가 다릅니다.")
        if not metadata_only and not is_same_doc_number(item["documentNumber"], document.get("documentNumber")):
            raise NtsError(ErrorCode.PARSE_ERROR, "검색한 문서와 상세 응답의 문서번호가 다릅니다.")
        out: dict[str, Any] = {
            "found": True,
            "exactMatch": True,
            "domain": domain,
            "document": document,
            **flags,
        }
        if resolved_by_context:
            out["resolvedBy"] = "document_number_and_context"
            out["candidateCount"] = len(exact)
        return out

    if exact:
        exact_documents = [slim(item, (*_SIMILAR_KEYS, "sourceUrl")) for _domain, item in exact.values()]
        return {
            "found": False,
            "exactMatch": False,
            "ambiguous": True,
            "normalizedDocumentNumber": parsed.canonical,
            "candidateCount": len(exact_documents),
            "candidates": exact_documents,
            **flags,
            "triedQueries": tried,
            "searchedDomains": searched,
            "note": (
                "동일한 문서번호를 가진 자료가 여러 건입니다. 문서 주제나 ntstDcmId로 "
                "대상을 구분하세요."
            ),
        }

    # 정비로 삭제된 해석사례는 검색 색인에서 빠진다(실측). 검색으로 못 찾았으면
    # 세법해석정비 목록에서 문서 ID 를 찾아 직접 연다.
    is_decision = parsed.inferred_doc_class in DECISION_CLASSES or domains == ["decision"]
    via_maintenance = {} if is_decision else await _resolve_via_maintenance(
        raw, parsed.canonical,
        include_full_text=include_full_text, body_limit=body_limit, metadata_only=metadata_only,
    )
    if via_maintenance.get("found") or via_maintenance.get("ambiguous"):
        return {
            **via_maintenance,
            "normalizedDocumentNumber": parsed.canonical,
            "triedQueries": tried,
            "searchedDomains": searched,
        } if via_maintenance.get("ambiguous") else via_maintenance

    similar_documents = [slim(s, _SIMILAR_KEYS) for s in list(similar.values())[:similar_limit]]
    note = (
        "입력한 문서번호와 정확히 일치하는 문서가 없습니다. similarDocuments 는 문서번호 "
        "일부가 겹치는 별개의 문서이며, 요청한 문서가 아닙니다. 이 중 하나를 정답으로 "
        "제시하지 마세요."
        if similar_documents
        else "입력한 문서번호와 정확히 일치하는 문서도, 부분적으로 겹치는 문서도 찾지 못했습니다."
    )

    out: dict[str, Any] = {
        "found": False,
        "exactMatch": False,
        "normalizedDocumentNumber": parsed.canonical,
        "inputInterpretation": parsed.interpretation(),
        "triedQueries": tried,
        "searchedDomains": searched,
        "note": note,
    }
    if similar_documents:
        out["similarDocuments"] = similar_documents
    out.update(via_maintenance)
    return out


#: 검색 요약과 같은 범위의 필드 — 상세 응답에서 본문을 뺀 것.
_SUMMARY_FIELDS = (
    "domain", "documentType", "documentNumber", "title", "taxType", "issuingAgency",
    "registrationDate", "summary", "disclosure", "ntstDcmId", "sourceUrl", "materialStatusCode",
)


async def _resolve_via_maintenance(
    raw: str,
    canonical: str,
    *,
    include_full_text: bool,
    body_limit: int | None,
    metadata_only: bool,
) -> dict[str, Any]:
    """검색에 없는 번호를 세법해석정비 목록에서 찾는다.

    돌려주는 dict 는 조회 결과에 그대로 합쳐진다. 목록을 받지 못했으면
    ``maintenanceListChecked: False`` 만 남긴다 — 이 경우 '없음'은 정비 삭제 가능성을
    배제하지 못한 채 내린 결론이다.
    """
    index, _error = await maintenance.try_index()
    if index is None:
        return {"maintenanceListChecked": False}

    listed: dict[str, dict[str, str]] = {}
    for number in dict.fromkeys((raw, canonical)):
        for case in maintenance.find_document_ids(index, number):
            listed.setdefault(case.get("ntstDcmId") or f"#{case['documentNumber']}", case)
    if not listed:
        miss: dict[str, Any] = {}
        if index.incomplete or index.stale:
            miss["maintenanceListChecked"] = False
        parsed = parse_doc_number(raw)
        if parsed.layout == "C" and parsed.agency and parsed.category and parsed.serial:
            # 기관을 뺀 비교는 불일치 안내에만 사용한다.
            alternatives = maintenance.find_document_ids(index, f"{parsed.category}-{parsed.serial}")
            different = [case for case in alternatives
                         if parse_doc_number(case["documentNumber"]).agency not in (None, parsed.agency)]
            if different:
                miss["agencyMismatch"] = True
                miss["similarDocuments"] = different[:DEFAULT_SIMILAR_LIMIT]
        return miss

    with_id = [case for case in listed.values() if case.get("ntstDcmId")]
    if len(with_id) == 1 and len(listed) == 1:
        case = with_id[0]
        # 검색 색인에 없는 문서라 검색 요약이 없다. 요약만 필요해도 상세를 열어야
        # 제목·요지를 얻는다 — 번호와 ID 만 돌려주면 무슨 문서인지 알 수 없다.
        document = await get_document(
            case["ntstDcmId"], include_full_text=include_full_text, body_limit=body_limit
        )
        if (document.get("ntstDcmId") != case["ntstDcmId"]
                or not is_same_doc_number(case["documentNumber"], document.get("documentNumber"))):
            raise NtsError(ErrorCode.PARSE_ERROR, "정비 목록과 상세 원문의 문서번호 또는 ID가 다릅니다.")
        if metadata_only:
            document = {k: v for k, v in document.items() if k in _SUMMARY_FIELDS}
        return {
            "found": True,
            "exactMatch": True,
            "domain": "interpretation",
            "resolvedBy": "maintenance_list",
            "document": document,
        }

    if len(with_id) > 1:
        return {
            "found": False,
            "exactMatch": False,
            "ambiguous": True,
            "candidateCount": len(with_id),
            "candidates": [
                {k: case[k] for k in ("documentNumber", "date", "ntstDcmId") if case.get(k)}
                for case in with_id
            ],
            "note": (
                "세법해석정비 목록에 같은 번호의 해석사례가 여러 건 있습니다. "
                "ntstDcmId 로 대상을 지정하세요."
            ),
        }

    # 목록에는 있지만 문서 ID 가 공개되지 않은 사례 — 존재는 확인되나 원문은 열 수 없다.
    info = maintenance.describe(index, number=raw)
    return {"maintenance": info} if info["status"] != "not_listed" else {}


#: 조세심판원 사건번호 머리. 국세청 수록이 결정일보다 늦으므로 대체 조회처를 안내한다.
_TRIBUNAL_TYPES = {"조심", "국심", "심판"}


def external_source_hint(raw: str) -> dict[str, Any] | None:
    """국세청에서 찾지 못한 결정·판례를 다시 찾아볼 곳.

    이 서버는 법제처 자료를 직접 조회하지 않는다(법령 MCP 와 기능이 겹친다).
    대신 그쪽 도구에 그대로 넣을 수 있는 인수를 돌려준다.
    """
    parsed = parse_doc_number(raw)
    if not parsed.structured:
        return None
    if parsed.type in _TRIBUNAL_TYPES and parsed.year and parsed.category and parsed.serial_number:
        prefix = f"{parsed.type} {parsed.year}{parsed.category}"
        serial = parsed.serial or str(parsed.serial_number)
        case_number = prefix + serial
        variants = list(dict.fromkeys([case_number, prefix + str(parsed.serial_number).zfill(4)]))
        return {
            "provider": "korean-law-mcp",
            "tool": "search_decisions",
            "arguments": {"domain": "tax_tribunal", "query": case_number},
            **({"queryVariants": variants} if len(variants) > 1 else {}),
            "then": "get_decision_text(domain='tax_tribunal', id=<검색 결과의 일련번호>)",
            "reason": (
                "청구번호 전체를 대조하고 전문은 full=true로 조회하세요. 두 원천의 수록 시점이 "
                "다를 수 있습니다. 법제처에서 찾으면 출처를 법제처로 표기하세요."
            ),
        }
    if parsed.inferred_doc_class in ("09", "10") and parsed.year and parsed.category and parsed.serial:
        domain = "constitutional" if parsed.inferred_doc_class == "10" else "precedent"
        return {
            "provider": "korean-law-mcp",
            "tool": "search_decisions",
            # 사건번호 검색은 options.caseNumber 로 한다(실측) — query 는 판례명 검색이다
            "arguments": {
                "domain": domain,
                "options": {"caseNumber": f"{parsed.year}{parsed.category}{parsed.serial}"},
            },
            "then": f"get_decision_text(domain='{domain}', id=<검색 결과의 일련번호>)",
            "reason": (
                "국세청은 세무 관련 판례 일부만 수록합니다. 법제처에도 없으면 미수록 판결일 수 "
                "있으니 없는 판례로 단정하지 마세요."
            ),
        }
    return None


async def tribunal_coverage() -> dict[str, Any] | None:
    """국세청에 수록된 심판청구 결정 중 가장 최근 생산일자.

    '없음'의 의미를 좁혀 준다 — 이 날짜보다 뒤에 결정된 사건은 아직 수록되지 않았을
    가능성이 크다. 확인에 실패하면 None(추정값을 만들지 않는다).
    """
    try:
        latest = await search_documents(doc_classes=["08"], sort="latest", limit=1)
    except NtsError:
        return None
    items = latest.get("items") or []
    if not items or not items[0].get("registrationDate"):
        return None
    return {
        "documentType": "심판청구",
        "latestProductionDate": items[0]["registrationDate"],
        "note": "국세법령정보시스템에 수록된 심판청구 결정의 최신 생산일자(결정일)입니다.",
    }
