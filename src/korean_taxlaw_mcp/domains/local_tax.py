"""지방세 조회 계층 — 한국지방세연구원(KILF) 지방세 법령정보시스템.

국세청(국세)과 나란히 놓이는 지방세 층이다. 담당 자료:

===============  ===================================  ==========================
kind             자료                                 권위 층위
===============  ===================================  ==========================
interpretation   행정안전부 유권해석 (지방세 예규)      local_ruling
moleg            법제처 유권해석                      local_ruling
tribunal         조세심판원 심판결정례                 adjudication
audit            감사원 심사결정례                    adjudication
court            법원 판례                            court_case
constitutional   헌법재판소 결정례                     court_case
local_gov        자치단체 질의회신 (1987~2021.1.)      local_ruling
===============  ===================================  ==========================

자치단체 질의회신은 다른 종류와 화면이 다르다(세목별검색). 2021년 1월 이후 새 글이
없고 발신 자치단체 이름도 싣지 않는다. 그래서 ``type='all'`` 에는 넣지 않고 따로
고를 때만 찾으며, 번호 대조에서는 유권해석 다음 순서로 본다.

사이트의 문서번호 검색(``searchType=2``)은 일련번호 부분일치다. `924`를 넣으면
`부동산세제과-924`뿐 아니라 `지방세운영-4924`, `지방세정팀-2924`도 함께 온다(실측).
반환된 문서번호가 입력과 정확히 같을 때만 exact로 인정하고 나머지는 유사문서로
분리한다.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from ..codes import LOCAL_TAX_TYPE
from ..config import DEFAULT_SIMILAR_LIMIT, OLTA
from ..errors import ErrorCode, NtsError, not_found
from ..html_text import attach_full_text, truncate
from ..doc_number import parse_doc_number
from ..local_doc_number import is_same_local_doc_number, parse_local_doc_number
from ..model import AUTHORITY_LABEL, AuthorityLevel
from ..payload import drop_empty, slim
from ..olta_client import SOURCES, detail_html, detail_url, search_html
from ..olta_parse import DETAIL_SECTION_NAMES, parse_detail, parse_rows, parse_total
from ..cache import TTL

#: kind → 권위 층위. 유권해석은 국세청 예규와 같은 성격이므로 별도 층으로 둔다.
_AUTHORITY: dict[str, AuthorityLevel] = {
    "interpretation": AuthorityLevel.LOCAL_RULING,
    "moleg": AuthorityLevel.LOCAL_RULING,
    "tribunal": AuthorityLevel.ADJUDICATION,
    "audit": AuthorityLevel.ADJUDICATION,
    "court": AuthorityLevel.COURT_CASE,
    "constitutional": AuthorityLevel.COURT_CASE,
    "local_gov": AuthorityLevel.LOCAL_RULING,
}

INTERPRETATION_KINDS = ("interpretation", "moleg")
DECISION_KINDS = ("tribunal", "audit", "court", "constitutional")
#: 번호 대조·원문 조회에서 해석례로 다루는 종류. 검색의 'all' 범위(INTERPRETATION_KINDS)는
#: 바꾸지 않는다 — 기존 결과 집합이 달라지면 안 된다.
LOOKUP_INTERPRETATION_KINDS = (*INTERPRETATION_KINDS, "local_gov")

LOCAL_GOV_NOTE = (
    "자치단체 질의회신 (지방자치단체 세무부서의 회신 — 행정안전부 유권해석보다 약하고 "
    "다른 자치단체·법원을 구속하지 않음. 발신 자치단체명은 원천에 없음)"
)
LOCAL_GOV_COVERAGE = "원천 수록 범위 1987-02 ~ 2021-01. 이후 회신은 실려 있지 않습니다."

def _site_date(value: str | None, *, default: str, field: str) -> str:
    """YYYY-MM-DD / YYYYMMDD → 사이트가 받는 YYYY.MM.DD."""
    if not value:
        return default
    raw = str(value).strip()
    matched = re.fullmatch(r"(\d{4})(?:[.-]?(\d{2})(?:[.-]?(\d{2}))?)?", raw)
    if not matched:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"{field} 형식이 올바르지 않습니다: {value}",
            hints=["YYYY, YYYY-MM, YYYY-MM-DD 또는 구분자 없는 숫자 형식을 사용하세요."],
        )
    year, month, day = matched.group(1), matched.group(2) or "01", matched.group(3) or "01"
    try:
        date(int(year), int(month), int(day))
    except ValueError as exc:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"{field} 형식이 올바르지 않습니다: {value}",
            hints=["실제 달력에 존재하는 날짜를 사용하세요."],
        ) from exc
    return f"{year}.{month}.{day}"


def resolve_tax_codes(value: str | list[str] | None) -> tuple[list[str], list[str]]:
    """세목 입력(이름·별칭·코드) → 코드 목록과 인식 실패 목록."""
    from ..codes import LOCAL_TAX_TYPE_ALIAS

    if not value:
        return [], []
    raw = [value] if isinstance(value, str) else list(value)
    codes: list[str] = []
    unresolved: list[str] = []
    for item in raw:
        s = str(item).strip()
        if not s:
            continue
        if s in LOCAL_TAX_TYPE:
            codes.append(s)
            continue
        alias = LOCAL_TAX_TYPE_ALIAS.get(s) or LOCAL_TAX_TYPE_ALIAS.get(s.replace(" ", ""))
        if alias:
            codes.append(alias)
            continue
        by_name = next((c for c, n in LOCAL_TAX_TYPE.items() if n == s or s in n), None)
        if by_name:
            codes.append(by_name)
            continue
        unresolved.append(s)
    return list(dict.fromkeys(codes)), unresolved


#: 사이트의 정렬 선택 상자가 주는 두 값(실측). 다른 값은 보내지 않는다.
LOCAL_SORT = {"relevance": "RANK", "latest": "DATE"}


def _summary(kind: str, row: dict[str, str]) -> dict[str, Any]:
    """목록 행 → 요약. 응답 최상위와 겹치는 상수 필드(source·taxLevel 등)는
    항목마다 반복하지 않는다. kind 는 상세 조회 입력이므로 남긴다."""
    out: dict[str, Any] = {
        "kind": kind,
        "documentType": SOURCES[kind].label,
        "documentNumber": row.get("documentNumber", ""),
        "title": row.get("title", ""),
        "taxType": row.get("taxType"),
        "registrationDate": row.get("registrationDate"),
        "summary": row.get("gist"),
        "documentId": row["num"],
        # 법원 판례는 상세 조회에 둘째 인수가 필요하다.
        "relationshipNum": row.get("relationshipNum"),
        "decisionResult": row.get("decisionResult"),
        "sourceUrl": detail_url(kind, row["num"], row.get("relationshipNum")),
    }
    return drop_empty(out)


async def search_local_documents(
    *,
    kinds: list[str],
    query: str | None = None,
    tax_type_codes: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = 1,
    limit: int = 10,
    doc_number_mode: bool = False,
    sort: str = "relevance",
) -> dict[str, Any]:
    """자료 종류별 검색.

    사이트는 한 화면에 한 종류만 담으므로, 여러 종류를 요청하면 순차로 조회해 합친다.
    ``startCount`` 는 **오프셋**이라 페이지 번호에서 변환해 보낸다(국세청은 페이지 번호).

    정렬은 사이트가 종류별로 해 준다. 최신순으로 여러 종류를 함께 찾으면 종류마다 받은
    결과를 일자로 다시 합친다 — 그러지 않으면 앞 종류가 건수를 다 채워 뒤 종류의 더 최근
    문서가 밀린다.
    """
    if sort not in LOCAL_SORT:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"지원하지 않는 지방세 정렬: {sort}",
            hints=[f"가능한 값: {', '.join(LOCAL_SORT)}"],
        )
    unknown = [k for k in kinds if k not in SOURCES]
    if unknown:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"지원하지 않는 지방세 자료 종류: {', '.join(unknown)}",
            hints=[f"가능한 값: {', '.join(SOURCES)}"],
        )
    if not kinds:
        raise NtsError(ErrorCode.INVALID_INPUT, "조회할 지방세 자료 종류가 없습니다.")
    if "local_gov" in kinds:
        if len(tax_type_codes or []) > 1:
            raise NtsError(
                ErrorCode.INVALID_INPUT, "자치단체 질의회신은 세목을 하나만 지정할 수 있습니다."
            )
        # 원천이 일자순만 준다. 실제로 적용된 정렬을 응답에 싣는다.
        sort = "latest"

    page = max(1, page)
    limit = min(50, max(1, limit))
    # 원천은 10건 고정이며 도구의 page는 limit 단위다. 여러 종류의 최신순은
    # 각 종류의 앞부분을 합친 뒤에만 전역 페이지 경계를 결정할 수 있다.
    start = (page - 1) * limit
    end = start + limit
    merge_dates = sort == "latest" and len(kinds) > 1

    start_date = _site_date(date_from, default="1970.01.01", field="date_from")
    end_date = _site_date(date_to, default="", field="date_to")

    per_kind: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    total = 0
    for kind in kinds:
        rows: list[dict[str, str]] = []
        # 정확도순은 원천 종류별로 이어 붙인다. 지나간 종류도 총계는 필요하다.
        first = 0 if merge_dates else max(0, start - total)
        stop = end if merge_dates else max(0, end - total)
        offset = first // 10 * 10
        next_offset = offset
        while True:
            html = await search_html(
                kind, query=query or "", tax_codes=tax_type_codes, offset=next_offset,
                date_from=start_date, date_to=end_date, doc_number_mode=doc_number_mode,
                sort=LOCAL_SORT[sort], ttl=TTL.SEARCH,
            )
            count = parse_total(html)
            page_rows = parse_rows(html)
            if count == 0 and page_rows:
                raise NtsError(ErrorCode.PARSE_ERROR, "지방세 총 건수와 목록이 일치하지 않습니다.")
            if count > next_offset and not page_rows:
                raise NtsError(ErrorCode.PARSE_ERROR, "지방세 목록 페이지를 읽지 못했습니다.")
            rows.extend(page_rows)
            next_offset += 10
            if next_offset >= min(count, stop):
                break

        total += count
        per_kind.append({"kind": kind, "label": SOURCES[kind].label, "count": count})
        window = rows[first - offset:stop - offset]
        items.extend(_summary(kind, r) for r in window)

    if merge_dates:
        # 안정 정렬 — 같은 날짜는 종류 순서와 사이트가 준 순서를 지킨다.
        items.sort(key=lambda item: item.get("registrationDate") or "", reverse=True)
        items = items[start:end]

    return {
        "total": total,
        "countsByKind": per_kind,
        "page": page,
        "limit": limit,
        "sort": sort,
        "items": items[:limit],
    }


async def get_local_document(
    kind: str,
    document_id: str,
    *,
    relationship_num: str | None = None,
    fallback_document_number: str | None = None,
    include_full_text: bool = True,
    body_limit: int | None = None,
) -> dict[str, Any]:
    """상세 조회. ``document_id`` 는 목록 결과의 ``documentId``(사이트 내부 num)다."""
    if kind not in SOURCES:
        raise NtsError(ErrorCode.INVALID_INPUT, f"지원하지 않는 지방세 자료 종류: {kind}")
    doc_id = str(document_id or "").strip()
    if not doc_id.isdigit():
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"documentId 형식이 아닙니다: {document_id}",
            hints=["documentId 는 검색 결과의 documentId 값(숫자)입니다."],
        )

    html = await detail_html(kind, doc_id, relationship_num=relationship_num, ttl=TTL.DETAIL)
    parsed = parse_detail(html)
    if not parsed or not (parsed.get("title") or parsed.get("fullText")):
        raise not_found(
            f"지방세 문서 {doc_id} 의 상세 내용을 가져오지 못했습니다.",
            ["documentId 가 검색 결과에서 가져온 값인지 확인하세요."],
        )

    limit = body_limit if body_limit is not None else OLTA.body_limit
    level = _AUTHORITY[kind]
    url = detail_url(kind, doc_id, relationship_num)
    # 법원 판례 상세 화면은 머리글에 문서번호를 싣지 않는다. 목록에서 읽은 값으로
    # 보완해야 출처 표기가 비지 않는다.
    document_number = str(parsed.get("documentNumber") or fallback_document_number or "")

    def cut(value: object) -> str | None:
        text = str(value or "").strip()
        return truncate(text, limit).text if text else None

    related = str(parsed.get("relatedLaws") or "").strip()
    related_list = [x.strip() for x in re.split(r"[,;\n]", related) if x.strip()] if related else []

    out: dict[str, Any] = {
        "taxLevel": "local",
        "domain": "interpretation" if kind in LOOKUP_INTERPRETATION_KINDS else "decision",
        "kind": kind,
        "documentType": SOURCES[kind].label,
        "documentNumber": document_number,
        "title": str(parsed.get("title") or ""),
        "taxType": parsed.get("taxType"),
        "registrationDate": parsed.get("registrationDate"),
        "summary": cut(parsed.get("gist")),
        "question": cut(parsed.get("question")),
        "answer": cut(parsed.get("answer")),
        "reasoning": cut(parsed.get("reasoning")),
        "body": cut(parsed.get("body")),
        "preamble": cut(parsed.get("unsectioned")),
        "relatedLaws": related_list,
        "authorityLevel": str(level),
        "authorityNote": LOCAL_GOV_NOTE if kind == "local_gov" else AUTHORITY_LABEL[level],
        "documentId": doc_id,
        "sourceUrl": url,
    }

    # 절 분해가 됐으면 fullText 를 싣지 않는다 — 절(+preamble)이 본문 전체를 담고
    # 있어서, 전문을 함께 실으면 같은 본문이 두 번 전달된다.
    full_text = str(parsed.get("fullText") or "")
    has_sections = any(parsed.get(name) for name in DETAIL_SECTION_NAMES)
    if include_full_text and full_text and not has_sections:
        attach_full_text(out, full_text, limit)

    return drop_empty(out)


def _has_citation_metadata(item: dict[str, Any], cited_date: str | None) -> bool:
    """목록에 일자가 없거나 인용과 다를 때는 상세를 확인한다."""
    if not all(item.get(k) for k in ("documentId", "documentNumber", "title", "sourceUrl")):
        return False
    try:
        registered = date.fromisoformat(item.get("registrationDate") or "").isoformat()
    except ValueError:
        return False
    return not cited_date or registered == cited_date


#: relationshipNum 은 법원 판례 상세 조회의 필수 둘째 인수라 빼면 후속 조회가 막힌다.
_SIMILAR_KEYS = (
    "kind", "documentType", "documentNumber", "title",
    "registrationDate", "documentId", "relationshipNum",
)


def _iso(dotted: str | None) -> str | None:
    """문서번호에 붙은 날짜(2026.6.9.) → ISO. 없으면 None, 달력에 없으면 입력 오류."""
    if not dotted:
        return None
    try:
        return date(*map(int, dotted.strip(".").split("."))).isoformat()
    except (ValueError, TypeError):
        raise NtsError(ErrorCode.INVALID_INPUT, "문서번호에 포함된 날짜가 잘못되었습니다.")


async def _matched(
    kind: str, item: dict[str, Any], parsed: Any, *, metadata_only: bool, cited_date: str | None,
    include_full_text: bool, body_limit: int | None,
) -> dict[str, Any]:
    """번호가 정확히 일치한 목록 행 → 조회 결과."""
    # 인용 대조에서는 번호가 일치하고 출처와 일자까지 제공된 행만 바로 쓴다.
    if metadata_only and not parsed.date and _has_citation_metadata(item, cited_date):
        return {"found": True, "exactMatch": True, "kind": kind,
                "document": item, "resolvedBy": "olta_list"}
    document = await get_local_document(
        kind, item["documentId"],
        relationship_num=item.get("relationshipNum"),
        fallback_document_number=item.get("documentNumber"),
        include_full_text=include_full_text, body_limit=body_limit,
    )
    cited = _iso(parsed.date)
    if cited and document.get("registrationDate") != cited:
        document = {**document, "dateCheck": "mismatch", "citedDate": cited}
    # 진단 메타데이터(triedQueries 등)는 NOT_FOUND 전용 — 성공에는 싣지 않는다.
    return {"found": True, "exactMatch": True, "kind": kind, "document": document}


async def _lookup_local_gov(
    raw: str, parsed: Any, similar: dict[str, dict[str, Any]], tried: list[str], *,
    metadata_only: bool, cited_date: str | None, include_full_text: bool, body_limit: int | None,
) -> dict[str, Any] | None:
    """자치단체 질의회신에서 번호를 찾는다. 없으면 None.

    이 화면은 문서번호 검색 모드가 없고 번호 앞부분 일치로 찾는다(`세제과-844` →
    `세제과-8440` 도 함께 온다). 날짜·'호' 를 뗀 번호를 한 번만 보내고 정확 일치만 인정한다.
    """
    query = f"{parsed.department}-{parsed.serial}" if parsed.structured else parsed.canonical
    tried.append(f"local_gov:{query}")
    # ponytail: 앞부분 일치가 30건을 넘는 짧은 번호는 뒤쪽 정확 일치를 놓친다.
    # 그런 번호가 실제로 나오면 일자 범위로 좁혀 더 받게 한다.
    result = await search_local_documents(kinds=["local_gov"], query=query, limit=30)
    exact = [i for i in result["items"] if is_same_local_doc_number(i.get("documentNumber", ""), raw)]
    for item in result["items"]:
        if item not in exact and item.get("documentNumber"):
            similar.setdefault(item["documentId"], item)
    if len(exact) > 1:
        # 부서명(세제과·세정과)이 자치단체마다 같아 번호가 겹칠 수 있다. 일자로만 좁힌다.
        wanted = cited_date or _iso(parsed.date)
        exact = [i for i in exact if wanted and i.get("registrationDate") == wanted] or exact
    if len(exact) > 1:
        return {
            "found": False, "exactMatch": False, "ambiguous": True, "kind": "local_gov",
            "normalizedDocumentNumber": parsed.canonical,
            "candidates": [slim(i, _SIMILAR_KEYS) for i in exact],
        }
    if not exact:
        return None
    return await _matched(
        "local_gov", exact[0], parsed, metadata_only=metadata_only, cited_date=cited_date,
        include_full_text=include_full_text, body_limit=body_limit,
    )


async def lookup_local_by_document_number(
    raw: str,
    *,
    kinds: list[str] | None = None,
    include_full_text: bool = True,
    body_limit: int | None = None,
    similar_limit: int = DEFAULT_SIMILAR_LIMIT,
    metadata_only: bool = False,
    cited_date: str | None = None,
) -> dict[str, Any]:
    """문서번호로 지방세 문서를 찾는다. **정확히 일치할 때만** found.

    사이트의 문서번호 검색은 일련번호 부분일치라서(`924` → `4924`·`2924` 도 매칭)
    반환값을 그대로 믿으면 다른 문서를 정답으로 내놓게 된다.
    """
    parsed = parse_local_doc_number(raw)
    targets = kinds or [*LOOKUP_INTERPRETATION_KINDS, *DECISION_KINDS]
    similar: dict[str, dict[str, Any]] = {}
    tried: list[str] = []

    # 일련번호가 잡히면 문서번호 검색 모드, 아니면 통합검색으로 폴백한다.
    candidates: list[tuple[str, bool]] = []
    if parsed.serial:
        candidates.append((parsed.serial, True))
    case = parse_doc_number(raw)
    if case.type in ("조심", "국심") and case.year and case.category and case.serial:
        prefix = f"{case.type}{case.year}{case.category}"
        candidates.extend([(prefix + case.serial, False), (prefix + case.serial.zfill(4), False)])
    candidates.append((parsed.canonical, False))
    candidates = list(dict.fromkeys(candidates))

    # 자치단체 회신 번호는 '부서명-일련' 꼴이다. 종류를 정하지 않은 조회에서 사건번호
    # (조심·대법원·헌재)까지 그 화면에 물으면 원천 요청만 늘어난다.
    skip_local_gov = not kinds and (case.structured or not re.match(r"[가-힣][^-]*-", parsed.canonical))
    # '서울세제'·'서울세무' 는 서울시 회신에만 쓰는 부서명이다(실측 표본의 절반). 유권해석
    # 화면 네 번을 헛돌지 않게 먼저 본다. '세정' 처럼 옛 내무부도 쓰던 이름(세정13407-118)은 순서를 바꾸지 않는다.
    if not kinds and (parsed.department or "").startswith("서울"):
        targets = ["local_gov", *(k for k in targets if k != "local_gov")]

    for kind in targets:
        if kind == "local_gov":
            if skip_local_gov:
                continue
            outcome = await _lookup_local_gov(
                raw, parsed, similar, tried, metadata_only=metadata_only, cited_date=cited_date,
                include_full_text=include_full_text, body_limit=body_limit,
            )
            if outcome:
                return outcome
            continue
        for candidate, doc_mode in candidates:
            tried.append(f"{kind}:{candidate}{'(문서번호)' if doc_mode else ''}")
            # 사이트는 10건/페이지 — 30을 요청하면 순차 3회 왕복이 된다.
            # exact 일치는 문서번호 검색 모드의 첫 페이지에 올라온다.
            result = await search_local_documents(
                kinds=[kind], query=candidate, limit=10, doc_number_mode=doc_mode
            )
            for item in result["items"]:
                if is_same_local_doc_number(item.get("documentNumber", ""), raw) or (
                    case.type in ("조심", "국심")
                    and is_same_local_doc_number(item.get("documentNumber", ""), candidate)
                ):
                    return await _matched(
                        kind, item, parsed, metadata_only=metadata_only, cited_date=cited_date,
                        include_full_text=include_full_text, body_limit=body_limit,
                    )
                if item.get("documentNumber"):
                    similar.setdefault(item["documentId"], item)

    similar_documents = [slim(s, _SIMILAR_KEYS) for s in list(similar.values())[:similar_limit]]
    out: dict[str, Any] = {
        "found": False,
        "exactMatch": False,
        "normalizedDocumentNumber": parsed.canonical,
        "inputInterpretation": parsed.interpretation(),
        "triedQueries": tried,
        "note": (
            "입력한 문서번호와 정확히 일치하는 지방세 문서가 없습니다. similarDocuments 는 "
            "일련번호가 부분적으로 겹치는 별개의 문서이며, 요청한 문서가 아닙니다. "
            "이 중 하나를 정답으로 제시하지 마세요."
            if similar_documents
            else "입력한 문서번호와 정확히 일치하는 지방세 문서도, 부분적으로 겹치는 문서도 찾지 못했습니다."
        ),
    }
    if similar_documents:
        out["similarDocuments"] = similar_documents
    return out
