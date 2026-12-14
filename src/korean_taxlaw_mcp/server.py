"""FastMCP 도구 등록.

자료 종류마다 도구를 만들면 20~30개까지 늘어나 모델의 선택 정확도가 떨어진다.
관련 기능을 도메인 파라미터 기반 통합 도구로 묶었다(국세 10개 + 지방세 3개).

상세 조회는 사이트 액션이 문서 종류와 무관하게 하나(``ASIQTB002PR01``)이므로
``get_tax_document`` 하나로 합쳤다. 사용자가 '적부'가 결정례인지 해석례인지 구분하지
않아도 된다(권장안의 get_tax_interpretation / get_tax_decision 을 대체한다).
"""

from __future__ import annotations

import asyncio
import functools
import json
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from pydantic import Field

from . import SERVER_NAME, __version__
from .config import DEFAULT_GUIDANCE_LIMIT, DEFAULT_SEARCH_LIMIT
from .payload import prune
from .citations import MAX_CITATIONS, verify_citations
from .codes import DECISION_RESULT, TAX_TYPE, TAX_TYPE_ALIAS
from .doc_number import looks_like_document_number
from .domains import execution_text, maintenance
from .domains.documents import (
    DECISION_CLASSES,
    INTERPRETATION_CLASSES,
    get_document,
    search_documents,
)
from .domains.forms import search_forms
from .domains.guidance import (
    get_basic_rulings,
    get_execution_standards,
    normalize_item_number,
    printed_alias,
    search_guidance,
)
from .domains.local_tax import (
    DECISION_KINDS as LOCAL_DECISION_KINDS,
    INTERPRETATION_KINDS as LOCAL_INTERPRETATION_KINDS,
    get_local_document,
    lookup_local_by_document_number,
    resolve_tax_codes as resolve_local_tax_codes,
    search_local_documents,
)
from .domains.lookup import external_source_hint, lookup_by_document_number, tribunal_coverage
from .domains.special import (
    ATTACHMENT_STORAGE_GAP_DETECTED_ON,
    ATTACHMENT_STORAGE_GAP_MEASURED,
    ATTACHMENT_STORAGE_GAP_NOTE,
    AUDIT_APPEAL,
    CURATED_ISSUE,
    TAXPAYER_PROTECTION,
    search_special_documents,
)
from .domains.special import attachment_status as resolve_attachment_status
from .errors import ErrorCode, NtsError, not_found
from .html_text import truncate
from .research import tax_research as run_tax_research
from .routing import route_query

mcp = FastMCP(
    name=SERVER_NAME,
    version=__version__,
    instructions=(
        "한국 세법 자료를 출처 원본에서 직접 조회하는 서버입니다. 두 층을 담당합니다.\n"
        "· 국세 — 국세청 국세법령정보시스템(taxlaw.nts.go.kr): 예규·불복결정례·기본통칙·"
        "집행기준·고시·훈령·서식. 도구는 search_tax_* / lookup_tax_document.\n"
        "· 지방세 — 한국지방세연구원 지방세 법령정보시스템(olta.re.kr): 행정안전부 유권해석, "
        "조세심판원·감사원·법원·헌재 결정례. 도구는 search_local_tax_* / lookup_local_tax_document.\n"
        "취득세·재산세·자동차세·주민세·지방소득세·등록면허세 등은 **지방세**이므로 "
        "search_local_tax_* 를 쓰고, 양도소득세·법인세·부가가치세·상속증여세 등은 국세 도구를 씁니다.\n"
        "법률·시행령·시행규칙 본문과 부칙·시행일·연혁은 다루지 않습니다(법제처 기반 "
        "korean-law-mcp 사용). 문서번호를 알고 있으면 항상 lookup 도구를 먼저 쓰세요.\n"
        "예규를 인용하기 전에 응답의 maintenance(세법해석정비)를 확인하세요 — deleted 는 "
        "삭제된 해석이며, not_listed 는 '목록에 없음'일 뿐 유효성 보증이 아닙니다. "
        "여러 인용을 한꺼번에 대조하려면 verify_tax_citations 를 쓰세요.\n"
        "조세심판원 결정은 국세청 수록이 결정일보다 늦습니다. 찾지 못하면 응답의 "
        "alternateSource 대로 korean-law-mcp 에서 다시 찾으세요. "
        "조회 결과에 없는 내용은 절대 추측·생성하지 마세요."
    ),
)

# ─────────────────────────────────────────────────────────────────────────────
# 응답 포장
# ─────────────────────────────────────────────────────────────────────────────

_INTERPRETATION_TYPE_CODE = {
    "advance": "01",        # 사전답변
    "written": "02",        # 질의회신(서면질의)
    "advisory": "03",       # 과세기준자문
    "notice_written": "04", # 고시서면질의
}

_DECISION_TYPE_CODE = {
    "pre_assessment": "05",  # 과세적부
    "objection": "06",       # 이의신청
    "review": "07",          # 심사청구
    "tribunal": "08",        # 심판청구
    "court": "09",           # 판례
    "constitutional": "10",  # 헌재
}

#: 공용 검색 액션(``ASIPDI002PR01``)을 쓰지 않는 문서구분 — ``domains/special.py`` 담당.
#: type="all" 의 범위는 건드리지 않는다. 기존 결과 집합이 바뀌면 안 되기 때문이다.
_SPECIAL_INTERPRETATION_TYPE_CODE = {
    "curated_issue": CURATED_ISSUE,  # 13 자주찾는 쟁점별 사례
}

_SPECIAL_DECISION_TYPE_CODE = {
    "audit_appeal": AUDIT_APPEAL,                # 11 감사원 심사청구
    "taxpayer_protection": TAXPAYER_PROTECTION,  # 14 납세자보호위원회 심의사례
}

#: detail="compact" 에서 걷어내는 본문 절 필드. 요지(summary)·회신(answer)·
#: 결론(conclusion)·관련법령 이름·메타데이터·출처는 남긴다 — "무엇을 어떻게 판단했나"의
#: 결론부만 필요할 때 사실관계·주장·이유 절의 토큰을 아낀다.
_COMPACT_DROP = frozenset({
    "facts", "question", "claimantView", "agencyView", "relatedLawsText", "issue",
    "reasoning", "preamble", "body", "keywords", "relatedDocuments",
    "fullText", "fullTextTruncated", "fullTextOriginalLength",
})


def _compact_document(doc: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in doc.items() if k not in _COMPACT_DROP}


def _ok(payload: dict[str, Any]) -> str:
    """성공 응답.

    첫 줄에 ``[OK]`` 같은 대괄호 라벨을 두는 것은 기계 독자를 향한 계약이다 —
    모델은 산문 속 완곡한 유보는 흘려보내지만 첫 토큰의 라벨은 놓치지 않는다.

    JSON 은 들여쓰기 없이 직렬화한다 — 응답은 사람이 아니라 LLM 이 읽으며,
    들여쓰기 공백도 전부 컨텍스트 토큰으로 계산된다.
    """
    return "[OK]\n" + json.dumps(prune(payload), ensure_ascii=False, separators=(",", ":"))


def _envelope_errors(fn):
    """``NtsError`` 를 **구조화된 본문**으로 되돌린다.

    예외를 그대로 올리면 FastMCP 가 ``ToolError`` 로 감싸면서 메시지 문자열만 남기고
    ``detail`` 을 버린다. 그런데 이 서버에서 가장 중요한 정보가 바로 그 detail 안에 있다 —
    ``similarDocuments``(정답이 아닌 유사 문서)와 ``guardrail``(본문을 지어내지 말라는 지시).
    그것들이 클라이언트에 닿지 않으면 환각 방지 설계가 무력해진다.

    그래서 오류도 첫 토큰이 ``[NOT_FOUND]`` 같은 라벨인 정상 본문으로 돌려준다.
    라벨이 곧 기계 독자와의 계약이므로 상태 표시로 충분하다.
    """

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> str:
        try:
            return await fn(*args, **kwargs)
        except NtsError as exc:
            return f"[{exc.code}]\n" + json.dumps(
                exc.envelope(), ensure_ascii=False, separators=(",", ":")
            )

    return wrapper


def _check_page(result: dict[str, Any]) -> None:
    if not result.get("items") and result.get("total", 0) > 0:
        raise not_found(
            f"전체 {result['total']}건 중 {result['page']}쪽은 조회 범위를 벗어났습니다.",
            ["page 또는 limit을 줄여 조회하세요."],
            total=result["total"], page=result["page"], limit=result["limit"],
        )


def _resolve_tax_types(value: str | list[str] | None) -> tuple[list[str], list[str]]:
    """세목 입력(이름·별칭·코드) → 코드 목록. 못 알아본 값은 조용히 버리지 않고 알린다."""
    if not value:
        return [], []
    raw_list = [value] if isinstance(value, str) else list(value)
    codes: list[str] = []
    unresolved: list[str] = []
    for raw in raw_list:
        s = str(raw).strip()
        if not s:
            continue
        if s in TAX_TYPE:
            codes.append(s)
            continue
        alias = TAX_TYPE_ALIAS.get(s) or TAX_TYPE_ALIAS.get(s.replace(" ", ""))
        if alias:
            codes.append(alias)
            continue
        by_name = next((c for c, n in TAX_TYPE.items() if n == s or s in n), None)
        if by_name:
            codes.append(by_name)
            continue
        unresolved.append(s)
    return list(dict.fromkeys(codes)), unresolved


def _resolve_decision_results(names: list[str] | None) -> tuple[list[str], list[str]]:
    if not names:
        return [], []
    by_label = {label: code for code, label in DECISION_RESULT.items()}
    codes = [by_label[name] for name in names if name in by_label]
    unresolved = [name for name in names if name not in by_label]
    return list(dict.fromkeys(codes)), list(dict.fromkeys(unresolved))


def _merge_law(query: str | None, law: str | None, article: str | None) -> str | None:
    """law/article 을 키워드에 합친다. 사이트는 관련법령을 본문 색인으로도 잡는다."""
    parts = [p.strip() for p in (query, law, article) if p and p.strip()]
    return " ".join(parts) if parts else None


def _ambiguous_document_number(document_number: str, outcome: dict[str, Any]) -> NtsError:
    """두 진입점이 같은 후보 목록과 오류 계약을 전달한다."""
    return NtsError(
        ErrorCode.AMBIGUOUS_DOCUMENT_NUMBER,
        f"문서번호 '{document_number}' 와 정확히 일치하는 문서가 여러 건입니다.",
        hints=[
            "lookup_tax_document의 context_query에 문서 주제의 핵심어를 넣어 다시 조회하세요.",
            "후보의 ntstDcmId를 get_tax_document에 주면 문서를 직접 지정할 수 있습니다.",
        ],
        detail={
            "normalizedDocumentNumber": outcome["normalizedDocumentNumber"],
            "exactMatch": False,
            "candidateCount": outcome["candidateCount"],
            "candidates": outcome["candidates"],
            **{k: outcome[k] for k in ("maintenanceListChecked", "maintenanceCandidates", "totalCandidateCount")
               if k in outcome},
            "triedQueries": outcome["triedQueries"],
            "searchedDomains": outcome["searchedDomains"],
        },
    )


def _check_special_search_filters(*, match: str, exclude: list[str] | None,
                                  sort: str | None, law: str | None = None,
                                  article: str | None = None) -> None:
    unsupported = [name for name, supplied in (
        ("match=any", match != "all"), ("exclude", bool(exclude)),
        ("sort", sort is not None), ("law", bool(law)), ("article", bool(article)),
    ) if supplied]
    if unsupported:
        raise NtsError(ErrorCode.INVALID_INPUT,
                       "이 문서구분에서 지원하지 않는 검색 조건입니다: " + ", ".join(unsupported),
                       hints=["지원 조건으로 다시 조회하세요. 조건을 조용히 무시하지 않습니다."])


async def _run_special_search(
    *,
    doc_class: str,
    domain: str,
    query: str | None,
    tax_type_codes: list[str],
    date_from: str | None,
    date_to: str | None,
    page: int,
    limit: int,
    unresolved: list[str],
    attachment_status_on: bool = False,
) -> str:
    """공용 액션을 쓰지 않는 문서구분(11·13·14) 검색.

    응답 형태는 공용 검색과 맞추되, ``11`` 은 본문이 없다는 사실과 첨부 스토리지 공백을
    숨기지 않는다 — 조회 실패·파일 공백을 "자료 없음"으로 바꾸지 않는 이 서버의 규칙을 따른다.
    """
    result = await search_special_documents(
        doc_class=doc_class,
        query=query,
        tax_type_codes=tax_type_codes,
        date_from=date_from,
        date_to=date_to,
        page=page,
        limit=limit,
    )
    _check_page(result)
    if not result["items"]:
        raise not_found(
            f"{result['documentType']} 검색 결과가 없습니다 (query={query!r}).",
            [
                "키워드를 줄이세요.",
                *([f"인식하지 못한 세목: {', '.join(unresolved)}"] if unresolved else []),
            ],
        )

    if attachment_status_on and doc_class == AUDIT_APPEAL:
        checked: list[dict[str, Any]] = []
        for item in result["items"]:
            attachment = item.get("attachment") or {}
            if not attachment.get("fleId"):
                checked.append(item)
                continue
            status = await resolve_attachment_status(
                str(attachment["fleId"]),
                str(attachment["fleSn"]) if attachment.get("fleSn") is not None else "",
            )
            checked.append({**item, "attachment": {**attachment, **status}})
        result = {
            **result,
            "items": checked,
            "attachmentGapNote": ATTACHMENT_STORAGE_GAP_NOTE,
            "attachmentGapMeasured": ATTACHMENT_STORAGE_GAP_MEASURED,
            "attachmentCheckedOn": datetime.now(timezone.utc).date().isoformat(),
            "attachmentGapMeasuredOn": ATTACHMENT_STORAGE_GAP_DETECTED_ON,
        }

    payload: dict[str, Any] = {"domain": domain, **result}
    if unresolved:
        payload["unresolvedTaxTypes"] = unresolved
    return _ok(payload)


# ─────────────────────────────────────────────────────────────────────────────
# 1. lookup_tax_document
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool(
    name="lookup_tax_document",
    description=(
        "문서번호로 국세청 문서(해석례·판례·결정례 자동 판별)를 **정확히 일치할 때만** "
        "본문까지 반환한다. 표기 편차('서면 2026 법규재산 0119' 등)는 자동 정규화한다. "
        "동일 번호가 여러 건이면 context_query로 주제를 구분하며, 확정할 수 없으면 "
        "AMBIGUOUS_DOCUMENT_NUMBER를 반환한다. "
        "없으면 NOT_FOUND — similarDocuments 는 번호가 일부 겹치는 별개 문서이며 정답이 아니다. "
        "해석례에는 maintenance(세법해석정비 상태: deleted=삭제된 해석 | deletion_scheduled | "
        "maintained | not_listed=목록에 없음, 유효성 보증 아님 | unknown=확인 실패)가 붙는다. "
        "정비로 삭제돼 검색에서 빠진 예규도 정비 목록을 통해 연다(resolvedBy='maintenance_list'). "
        "조세심판원 결정을 찾지 못하면 alternateSource 에 법제처 재조회 인수를 준다. "
        "문서번호를 아는 경우 검색 대신 항상 이 도구를 먼저 쓸 것."
    ),
)
@_envelope_errors
async def lookup_tax_document(
    document_number: Annotated[
        str, Field(min_length=2, description="문서번호. 표기 편차 자동 정규화.")
    ],
    context_query: Annotated[
        str | None,
        Field(description="중복 문서번호를 구분할 주제 키워드. 중복일 때만 사용."),
    ] = None,
    include_full_text: Annotated[bool, Field(description="본문 포함 여부")] = True,
    body_limit: Annotated[
        int | None, Field(ge=500, le=200_000, description="본문 최대 글자수(기본 30000)")
    ] = None,
    detail: Annotated[
        Literal["full", "compact"],
        Field(description="full(기본)=절 전체 | compact=요지·회신·결론만(사실관계·주장·이유 절 생략)"),
    ] = "full",
) -> str:
    outcome = await lookup_by_document_number(
        document_number,
        context_query=context_query,
        include_full_text=include_full_text,
        body_limit=body_limit,
    )
    if outcome["found"]:
        document = await maintenance.attach(outcome["document"])
        if detail == "compact":
            document = _compact_document(document)
        return _ok({**outcome, "document": document})

    if outcome.get("ambiguous"):
        raise _ambiguous_document_number(document_number, outcome)

    # 찾지 못한 이유를 좁힌다: 정비 목록에만 남은 해석인지, 아직 수록되지 않은 결정인지.
    alternate = external_source_hint(document_number)
    coverage = (
        await tribunal_coverage()
        if alternate and alternate["arguments"].get("domain") == "tax_tribunal"
        else None
    )
    raise NtsError(
        ErrorCode.NOT_FOUND,
        f"문서번호 '{document_number}' 와 정확히 일치하는 문서를 "
        "국세법령정보시스템에서 찾지 못했습니다.",
        hints=[
            *(["정비 목록의 같은 부서·번호는 발행기관이 다릅니다."] if outcome.get("agencyMismatch") else []),
            "문서번호 표기를 원문 그대로 다시 확인하세요.",
            "연도·일련번호를 바꿔가며 확인하려면 search_tax_interpretations 또는 "
            "search_tax_decisions 를 쓰세요.",
            *(
                ["아래 similarDocuments 는 번호 일부가 겹치는 별개 문서이며 요청한 문서가 아닙니다."]
                if outcome.get("similarDocuments")
                else []
            ),
            *(
                [
                    "국세청에 없다고 결정이 없는 것은 아닙니다. alternateSource 의 도구·인수로 "
                    "법제처 자료를 확인하세요."
                ]
                if alternate
                else []
            ),
            *(
                ["세법해석정비 목록에는 등재된 번호입니다(maintenance 참고). 원문은 공개되지 않았습니다."]
                if outcome.get("maintenance")
                else []
            ),
        ],
        detail={
            "normalizedDocumentNumber": outcome["normalizedDocumentNumber"],
            "inputInterpretation": outcome["inputInterpretation"],
            "exactMatch": False,
            "similarDocuments": outcome.get("similarDocuments", []),
            **({"agencyMismatch": True} if outcome.get("agencyMismatch") else {}),
            "triedQueries": outcome["triedQueries"],
            "searchedDomains": outcome["searchedDomains"],
            **({"maintenance": outcome["maintenance"]} if outcome.get("maintenance") else {}),
            **(
                {"maintenanceListChecked": False}
                if outcome.get("maintenanceListChecked") is False
                else {}
            ),
            **({"alternateSource": alternate} if alternate else {}),
            **({"coverage": coverage} if coverage else {}),
        },
    )


# ─────────────────────────────────────────────────────────────────────────────
# 2. search_tax_interpretations
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool(
    name="search_tax_interpretations",
    description=(
        "국세청 세법해석례(예규: 사전답변·질의회신·과세기준자문·고시서면질의)를 검색한다. "
        "type='curated_issue' 는 같은 해석례를 쟁점별로 다시 묶은 자주찾는 쟁점별 사례(13)다. "
        "13은 일반 텍스트 query와 단일 세목만 지원하며 OR·제외어·정렬·법령/조문·날짜 필터는 지원하지 않는다. "
        "type='maintenance' 는 세법해석정비 목록(삭제사례·유지사례·정비사유)을 검색한다 — "
        "쟁점이나 문서번호로 '이 해석이 정비됐는지'를 찾을 때 쓴다. "
        "결과는 요지까지만 담은 후보 목록이며 본문은 포함하지 않는다 — 필요한 문서만 "
        "get_tax_document 로 상세 조회할 것. 공백 구분 낱말은 AND, match='any' 는 OR, "
        "exclude 는 NOT. 정렬 기본값은 검색어가 있으면 적합도순, 없으면 생산일자 최신순이며 "
        "적용된 정렬은 응답의 sort 에 적힌다. 항목의 registrationDate 는 생산일자(회신일)다. "
        "정비 목록에 있는 항목에는 maintenanceStatus 가 붙는다(표시 없음 ≠ 유효). "
        "문서번호를 알면 lookup_tax_document 를 쓸 것."
    ),
)
@_envelope_errors
async def search_tax_interpretations(
    query: Annotated[str | None, Field(description="검색 키워드. 공백 구분은 AND.")] = None,
    document_number: Annotated[str | None, Field(description="문서번호를 주면 exact lookup 수행.")] = None,
    type: Annotated[
        Literal["all", "advance", "written", "advisory", "notice_written", "curated_issue", "maintenance"],
        Field(description="all(기본) | advance(사전답변) | written(질의회신) | advisory(과세기준자문) | notice_written(고시서면질의) | curated_issue(13 자주찾는 쟁점별 사례) | maintenance(세법해석정비 목록)"),
    ] = "all",
    tax_type: Annotated[str | list[str] | None, Field(description="세목. 이름·별칭·코드 허용.")] = None,
    law: Annotated[str | None, Field(description="관련 법령명")] = None,
    article: Annotated[str | None, Field(description="관련 조문(예: '제35조')")] = None,
    match: Annotated[Literal["all", "any"], Field(description="all=AND(기본), any=OR")] = "all",
    exclude: Annotated[list[str] | None, Field(description="제외할 낱말(NOT)")] = None,
    date_from: Annotated[str | None, Field(description="기간 시작 (YYYY-MM-DD). 기준은 date_basis.")] = None,
    date_to: Annotated[str | None, Field(description="기간 종료 (YYYY-MM-DD). 기준은 date_basis.")] = None,
    date_basis: Annotated[
        Literal["production", "posted"],
        Field(description="기간 기준. production(기본)=생산일자(회신일) | posted=등록일자(시스템 수록일)"),
    ] = "production",
    sort: Annotated[
        Literal["latest", "oldest", "relevance", "recently_posted"] | None,
        Field(description="relevance=적합도 | latest/oldest=생산일자 | recently_posted=최근 수록순. 생략하면 검색어가 있을 때 relevance, 없을 때 latest."),
    ] = None,
    page: Annotated[int, Field(ge=1, description="페이지 번호(1부터)")] = 1,
    limit: Annotated[int, Field(ge=1, le=100, description="페이지 크기. 명시 요청 없이는 늘리지 말 것.")] = DEFAULT_SEARCH_LIMIT,
) -> str:
    # 문서번호가 주어지면 키워드 검색이 아니라 exact lookup 이 먼저다.
    if document_number and document_number.strip():
        return await lookup_tax_document(document_number=document_number, context_query=query)

    # 세법해석정비 목록 — 받아 둔 목록 위에서 찾는다(domains/maintenance.py).
    if type == "maintenance":
        if sort in ("relevance", "recently_posted") or date_basis != "production":
            raise NtsError(
                ErrorCode.INVALID_INPUT,
                "세법해석정비 목록은 정비 등록일 기준의 latest/oldest 정렬만 지원합니다.",
                hints=["sort 는 latest 또는 oldest, date_basis 는 생략하세요."],
            )
        codes, unresolved = _resolve_tax_types(tax_type)
        merged = _merge_law(query, law, article)
        index = await maintenance.get_index()
        found = maintenance.search(
            index, query=merged, match=match, exclude=exclude, tax_type_codes=codes,
            date_from=date_from, date_to=date_to, sort=sort, page=page, limit=limit,
        )
        if not found.get("items") and (index.stale or index.incomplete):
            raise NtsError(ErrorCode.UPSTREAM_ERROR, "최신 정비 목록이 없어 미등재 여부를 확인하지 못했습니다.",
                           detail=maintenance.list_warnings(index))
        _check_page(found)
        if not found.get("items"):
            raise not_found(
                f"세법해석정비 목록에서 조건에 맞는 정비 건을 찾지 못했습니다 (query={merged!r}).",
                [
                    "정비 목록에 없다는 것은 해당 해석이 유효하다는 뜻이 아닙니다.",
                    "문서번호의 정비 여부는 lookup_tax_document 의 maintenance 로도 확인할 수 있습니다.",
                    *([f"인식하지 못한 세목: {', '.join(unresolved)}"] if unresolved else []),
                ],
                listTotal=found.get("listTotal"), listUpdated=found.get("listUpdated"),
            )
        payload = {"domain": "interpretation", **found}
        if unresolved:
            payload["unresolvedTaxTypes"] = unresolved
        return _ok(payload)

    # 13(자주찾는 쟁점별 사례)은 공용 검색 액션을 쓰지 않는다 — domains/special.py 담당.
    if type == "curated_issue":
        _check_special_search_filters(match=match, exclude=exclude, sort=sort,
                                      law=law, article=article)
        if date_from or date_to or date_basis != "production":
            raise NtsError(
                ErrorCode.INVALID_INPUT,
                "자주찾는 쟁점별 사례(13)는 원본이 등록일 필터를 제공하지 않습니다.",
            )
        codes, unresolved = _resolve_tax_types(tax_type)
        if len(codes) > 1:
            raise NtsError(ErrorCode.INVALID_INPUT, "자주찾는 쟁점별 사례는 한 번에 세목 하나만 검색할 수 있습니다.")
        if not query and not codes:
            raise NtsError(
                ErrorCode.INVALID_INPUT,
                "query 또는 tax_type 중 최소 하나는 필요합니다.",
            )
        return await _run_special_search(
            doc_class=CURATED_ISSUE, domain="interpretation", query=query,
            tax_type_codes=codes, date_from=None, date_to=None,
            page=page, limit=limit, unresolved=unresolved,
        )

    codes, unresolved = _resolve_tax_types(tax_type)
    merged = _merge_law(query, law, article)
    if not merged and not codes and not date_from and not date_to:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            "query, tax_type, date_from/date_to 중 최소 하나는 필요합니다.",
            hints=["문서번호로 찾으려면 document_number 또는 lookup_tax_document 를 쓰세요."],
        )

    classes = list(INTERPRETATION_CLASSES) if type == "all" else [_INTERPRETATION_TYPE_CODE[type]]
    result = await search_documents(
        doc_classes=classes, query=merged, match=match, exclude=exclude,
        tax_type_codes=codes, date_from=date_from, date_to=date_to, date_basis=date_basis,
        sort=sort, page=page, limit=limit,
    )
    _check_page(result)
    if not result["items"]:
        raise not_found(
            f"세법해석례 검색 결과가 없습니다 (query={merged!r}).",
            [
                "키워드를 줄이세요 — 공백으로 구분된 낱말은 AND 조건입니다.",
                "match='any' 로 바꾸면 낱말 중 하나만 포함된 문서도 찾습니다.",
                "정비로 삭제된 해석은 검색에 나오지 않습니다 — type='maintenance' 로 찾을 수 있습니다.",
                *([f"인식하지 못한 세목: {', '.join(unresolved)}"] if unresolved else []),
            ],
        )
    result = await maintenance.mark_items(result)
    payload: dict[str, Any] = {"domain": "interpretation", **result}
    if unresolved:
        payload["unresolvedTaxTypes"] = unresolved
    return _ok(payload)


# ─────────────────────────────────────────────────────────────────────────────
# 3. search_tax_decisions
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool(
    name="search_tax_decisions",
    description=(
        "국세청·조세심판원·법원의 판례·결정례(과세적부·이의신청·심사청구·심판청구·판례·헌재)를 "
        "검색한다. type='audit_appeal'(11 감사원 심사청구)·'taxpayer_protection'(14 납세자보호위원회 "
        "심의사례)은 원본이 별도 모듈로 제공하는 문서구분이다 — 감사원 심사청구는 본문이 없고 "
        "첨부 PDF/HWP 로만 존재한다(attachment_status=true 로 파일 서명 앞부분 확인, 전체 파일 검증 아님). "
        "11·14는 일반 텍스트 query·날짜만 지원하며 OR·제외어·정렬·세목 필터는 지원하지 않는다. "
        "11의 결정번호는 query에 넣는다. 11·14에서는 case_number exact lookup을 지원하지 않는다. "
        "결과는 본문 없는 후보 목록 — 필요한 문서만 get_tax_document 로 조회할 것. "
        "결정결과(인용·기각·국승·국패 등)와 귀속연도 필터는 05~10 에만 적용된다. "
        "정렬 기본값은 검색어가 있으면 적합도순, 없으면 생산일자(결정·선고일) 최신순이며 응답의 "
        "sort 에 적힌다. 항목의 registrationDate 는 결정·선고일이다. 수록은 결정일보다 1~3개월 "
        "늦으므로 '최근 올라온 결정'은 sort='recently_posted' 로 본다. 국세청에 아직 없는 "
        "조세심판원 결정은 korean-law-mcp(search_decisions domain='tax_tribunal')에서 찾을 것. "
        "사건번호를 알면 case_number 로 exact lookup 이 수행된다."
    ),
)
@_envelope_errors
async def search_tax_decisions(
    query: Annotated[str | None, Field(description="검색 키워드")] = None,
    case_number: Annotated[str | None, Field(description="사건번호/문서번호. exact lookup 수행.")] = None,
    type: Annotated[
        Literal[
            "all", "pre_assessment", "objection", "review", "tribunal", "court", "constitutional",
            "audit_appeal", "taxpayer_protection",
        ],
        Field(description="all(기본, 05~10) | pre_assessment(과세적부) | objection(이의신청) | review(심사청구) | tribunal(심판청구) | court(판례) | constitutional(헌재) | audit_appeal(11 감사원 심사청구) | taxpayer_protection(14 납세자보호위원회 심의사례)"),
    ] = "all",
    tax_type: Annotated[str | list[str] | None, Field(description="세목")] = None,
    result: Annotated[list[str] | None, Field(description="결정 결과 필터(인용/기각/각하/경정/국승/국패 등)")] = None,
    attribution_year: Annotated[str | None, Field(pattern=r"^\d{4}$", description="귀속연도(4자리)")] = None,
    law: Annotated[str | None, Field(description="관련 법령명")] = None,
    article: Annotated[str | None, Field(description="관련 조문")] = None,
    match: Annotated[Literal["all", "any"], Field(description="all=AND(기본), any=OR")] = "all",
    exclude: Annotated[list[str] | None, Field(description="제외할 낱말(NOT)")] = None,
    date_from: Annotated[str | None, Field(description="기간 시작 (YYYY-MM-DD). 기준은 date_basis.")] = None,
    date_to: Annotated[str | None, Field(description="기간 종료 (YYYY-MM-DD). 기준은 date_basis.")] = None,
    date_basis: Annotated[
        Literal["production", "posted"],
        Field(description="기간 기준. production(기본)=생산일자(결정·선고일) | posted=등록일자(시스템 수록일)"),
    ] = "production",
    sort: Annotated[
        Literal["latest", "oldest", "relevance", "recently_posted"] | None,
        Field(description="relevance=적합도 | latest/oldest=생산일자 | recently_posted=최근 수록순. 생략하면 검색어가 있을 때 relevance, 없을 때 latest."),
    ] = None,
    page: Annotated[int, Field(ge=1)] = 1,
    limit: Annotated[int, Field(ge=1, le=100, description="페이지 크기. 명시 요청 없이는 늘리지 말 것.")] = DEFAULT_SEARCH_LIMIT,
    attachment_status: Annotated[
        bool,
        Field(description="audit_appeal(11) 전용. 행당 메타데이터 및 최대 4 KiB 파일 서명 요청으로 확인한다. 전체 파일 무결성은 검증하지 않는다."),
    ] = False,
) -> str:
    if attachment_status and type != "audit_appeal":
        raise NtsError(ErrorCode.INVALID_INPUT, "attachment_status는 audit_appeal 전용입니다.")
    if type in _SPECIAL_DECISION_TYPE_CODE:
        _check_special_search_filters(match=match, exclude=exclude, sort=sort)
        if date_basis != "production":
            raise NtsError(ErrorCode.INVALID_INPUT, "11·14는 date_basis 를 지원하지 않습니다.")
        if tax_type or case_number:
            raise NtsError(ErrorCode.INVALID_INPUT,
                           "11·14는 tax_type 및 case_number를 지원하지 않습니다.",
                           hints=["감사원 결정번호는 type='audit_appeal'과 query로 검색하세요."])
    if case_number and case_number.strip():
        return await lookup_tax_document(document_number=case_number, context_query=query)

    codes, unresolved = _resolve_tax_types(tax_type)
    result_codes, unresolved_results = _resolve_decision_results(result)
    if unresolved_results:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"인식하지 못한 결정 결과: {', '.join(unresolved_results)}",
            hints=[f"사용 가능한 값: {', '.join(dict.fromkeys(DECISION_RESULT.values()))}"],
        )
    merged = _merge_law(query, law, article)
    # 11 감사원 심사청구·14 납세자보호위원회는 원본 화면이 전체 목록 열람을 허용한다.
    # 다른 문서구분은 키워드 없이 전량 조회를 막지만, 이 둘은 조건 없이도 조회되게 둔다.
    if (
        type not in _SPECIAL_DECISION_TYPE_CODE
        and not merged
        and not codes
        and not result_codes
        and not date_from
        and not date_to
        and not attribution_year
    ):
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            "query, tax_type, result, attribution_year, date_from/date_to 중 최소 하나는 필요합니다.",
        )

    if type in _SPECIAL_DECISION_TYPE_CODE:
        if result_codes or attribution_year:
            raise NtsError(
                ErrorCode.INVALID_INPUT,
                "감사원 심사청구(11)·납세자보호위원회 심의사례(14)는 원본이 결정결과·"
                "귀속연도 필터를 제공하지 않습니다.",
            )
        return await _run_special_search(
            doc_class=_SPECIAL_DECISION_TYPE_CODE[type], domain="decision", query=merged,
            tax_type_codes=codes, date_from=date_from, date_to=date_to,
            page=page, limit=limit, unresolved=unresolved,
            attachment_status_on=attachment_status,
        )

    classes = list(DECISION_CLASSES) if type == "all" else [_DECISION_TYPE_CODE[type]]
    found = await search_documents(
        doc_classes=classes, query=merged, match=match, exclude=exclude,
        tax_type_codes=codes, decision_result_codes=result_codes,
        attribution_year=attribution_year, date_from=date_from, date_to=date_to,
        date_basis=date_basis, sort=sort, page=page, limit=limit,
    )
    _check_page(found)
    if not found["items"]:
        raise not_found(
            f"판례·결정례 검색 결과가 없습니다 (query={merged!r}).",
            [
                "키워드를 줄이거나 match='any' 를 시도하세요.",
                *([f"인식하지 못한 세목: {', '.join(unresolved)}"] if unresolved else []),
            ],
        )
    payload: dict[str, Any] = {"domain": "decision", **found}
    if unresolved:
        payload["unresolvedTaxTypes"] = unresolved
    return _ok(payload)


# ─────────────────────────────────────────────────────────────────────────────
# 4. get_tax_document
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool(
    name="get_tax_document",
    description=(
        "국세청 문서 1건의 본문을 가져온다. ntst_dcm_id(검색 결과의 ID) 또는 document_number 로 "
        "지정한다. 본문은 절(사실관계·질의·회신·주장·판단·결론 등)로 분해되며, 절 분해가 "
        "본문을 다 담지 못할 때만 fullText 가 추가된다. 없는 절은 생략된다. "
        "날짜: productionDate=생산일자(회신·결정·선고일), postedDate=시스템 수록일"
        "(registrationDate 는 생산일자와 같은 값의 이전 이름). "
        "해석례에는 maintenance(세법해석정비 상태)가 붙는다 — deleted 면 삭제된 해석이므로 "
        "현행 근거로 인용하지 말 것, not_listed 는 유효성 보증이 아니다. "
        "본문을 원본이 주지 않으면 DETAIL_NOT_AVAILABLE 로 알리고 본문을 생성하지 않는다."
    ),
)
@_envelope_errors
async def get_tax_document(
    ntst_dcm_id: Annotated[str | None, Field(description="국세법령정보시스템 문서 ID(숫자 18자리)")] = None,
    document_number: Annotated[str | None, Field(description="문서번호. ID 를 모를 때 사용.")] = None,
    include_full_text: Annotated[bool, Field(description="본문 포함 여부")] = True,
    body_limit: Annotated[int | None, Field(ge=500, le=200_000)] = None,
    detail: Annotated[
        Literal["full", "compact"],
        Field(description="full(기본)=절 전체 | compact=요지·회신·결론만(사실관계·주장·이유 절 생략)"),
    ] = "full",
) -> str:
    if not (ntst_dcm_id or document_number):
        raise NtsError(
            ErrorCode.INVALID_INPUT, "ntst_dcm_id 또는 document_number 중 하나는 필요합니다."
        )
    if ntst_dcm_id and ntst_dcm_id.strip():
        document = await maintenance.attach(await get_document(
            ntst_dcm_id.strip(), include_full_text=include_full_text, body_limit=body_limit
        ))
        if document.get("bodyUnavailable"):
            raise NtsError(
                ErrorCode.DETAIL_NOT_AVAILABLE,
                f"문서 {document.get('documentNumber') or ntst_dcm_id} 는 존재하지만 "
                "본문을 제공받지 못했습니다.",
                detail={"document": document},
            )
        if detail == "compact":
            document = _compact_document(document)
        return _ok({"document": document})
    return await lookup_tax_document(
        document_number=document_number or "",
        include_full_text=include_full_text,
        body_limit=body_limit,
        detail=detail,
    )


# ─────────────────────────────────────────────────────────────────────────────
# 5~6. 행정 해석기준
# ─────────────────────────────────────────────────────────────────────────────

_AUTHORITY_WARNING = (
    "기본통칙·집행기준·고시·훈령은 법규가 아닌 국세청 내부 집행기준입니다. "
    "인용 시 근거 법조문을 함께 확인하세요."
)


@mcp.tool(
    name="search_tax_guidance",
    description=(
        "국세청 행정 해석기준을 검색한다. kind: basic_ruling(기본통칙, 조항 본문 포함) | "
        "execution_standard(집행기준, 조항번호·조항명·PDF 쪽 목차 — 조항 본문은 "
        "get_tax_guidance 로 1건씩) | notice(고시) | directive(훈령). "
        "기본통칙·집행기준은 law_name 필수(예: '상속세 및 증여세법'). "
        "article 에 법 조문('제94조')을 주면 그 조문에 딸린 조항만, query 에 조항번호('94-0-2')를 "
        "주면 그 조항을 찾는다. total 이 전체 건수이고 hasMore 가 true 면 page 를 올려 이어 받는다"
        "(법인세법 기본통칙은 551건). 법규가 아닌 내부 집행기준이다."
    ),
)
@_envelope_errors
async def search_tax_guidance(
    kind: Annotated[
        Literal["basic_ruling", "execution_standard", "notice", "directive"],
        Field(description="조회할 기준 종류"),
    ],
    law_name: Annotated[str | None, Field(description="기본통칙·집행기준에는 필수")] = None,
    revision_year: Annotated[str | None, Field(pattern=r"^\d{4}$", description="개정연도. 생략하면 최신본")] = None,
    query: Annotated[str | None, Field(description="조항명·본문 키워드(공백 구분은 AND) 또는 조항번호('94-0-2')")] = None,
    article: Annotated[str | None, Field(description="법 조문으로 한정(예: '제94조', '59의2'). 기본통칙·집행기준 전용.")] = None,
    page: Annotated[int, Field(ge=1, description="페이지 번호(1부터)")] = 1,
    limit: Annotated[int, Field(ge=1, le=300, description="페이지당 조항 수")] = DEFAULT_GUIDANCE_LIMIT,
) -> str:
    if article and kind in ("notice", "directive"):
        raise NtsError(ErrorCode.INVALID_INPUT, "article 은 기본통칙·집행기준에만 쓸 수 있습니다.")
    result = await search_guidance(
        kind=kind, law_name=law_name, revision_year=revision_year,
        query=query, article=article, page=page, limit=limit,
    )
    if result.get("pdf"):
        result = {**result, "pdf": _public_pdf(result["pdf"])}
    _check_page(result)
    if not result.get("items"):
        raise not_found(
            f"{kind} 조회 결과가 없습니다.",
            [
                "query 를 줄이거나 생략하고 전체 목록을 받아 보세요.",
                *(["revision_year 를 생략하면 최신본을 조회합니다."] if revision_year else []),
            ],
        )
    return _ok({"domain": "guidance", "authorityWarning": _AUTHORITY_WARNING, **result})


def _public_pdf(pdf: dict[str, Any]) -> dict[str, Any]:
    """응답에 싣는 PDF 정보 — 내부 파일 식별자는 주소에 이미 들어 있으므로 뺀다."""
    return {k: v for k, v in pdf.items() if k in ("url", "publishedDate", "pageNote")}


@mcp.tool(
    name="get_tax_guidance",
    description=(
        "기본통칙 또는 세법집행기준의 특정 조항 1건을 **본문까지** 가져온다. "
        "조항번호(number, 예: 기본통칙 '94-0-2'·집행기준 '21-0-2'), search_tax_guidance 로 찾은 "
        "item_id, 또는 조항명 일부(title)로 지정한다. 집행기준 본문은 국세청이 배포한 연도별 "
        "PDF 의 해당 쪽에서 발췌하며 textSource 에 PDF 주소·쪽 번호·발행일을 싣는다 — 발췌하지 "
        "못하면 textUnavailableReason 으로 사유를 밝히고 본문을 만들지 않는다."
    ),
)
@_envelope_errors
async def get_tax_guidance(
    kind: Annotated[Literal["basic_ruling", "execution_standard"], Field(description="기준 종류")],
    law_name: Annotated[str, Field(description="대상 법령명")],
    revision_year: Annotated[str | None, Field(pattern=r"^\d{4}$")] = None,
    item_id: Annotated[str | None, Field(description="조항 식별자(search 결과의 itemId)")] = None,
    title: Annotated[str | None, Field(description="조항명 일부. item_id·number 를 모를 때 사용")] = None,
    number: Annotated[str | None, Field(description="조항번호(예: '94-0-2', '94-0…2', '21-0-2')")] = None,
    body_limit: Annotated[int | None, Field(ge=500, le=200_000, description="본문 최대 글자수(기본 30000)")] = None,
) -> str:
    if not (item_id or title or number):
        raise NtsError(ErrorCode.INVALID_INPUT, "item_id, number, title 중 하나는 필요합니다.")

    # 조항 1건을 고르는 호출이므로 전체 목록을 받는다. 여기서 앞부분만 받으면
    # 뒤쪽 조항(법인세법 기본통칙 301번째 이후 등)은 존재해도 '없음'이 된다.
    if kind == "basic_ruling":
        result = await get_basic_rulings(law_name=law_name, revision_year=revision_year, limit=None)
    else:
        result = await get_execution_standards(
            law_name=law_name, revision_year=revision_year, limit=None,
            article_hint=normalize_item_number(number).split("-")[0] if number else None,
        )
    items = result["items"]
    others: list[str] = []
    if item_id:
        hit = next((i for i in items if i.get("itemId") == item_id), None)
    elif number:
        wanted = normalize_item_number(number)
        hit = next((i for i in items if i.get("number") == wanted), None)
        if not hit and kind == "execution_standard":
            hit = await printed_alias(items, result.get("pdf"), wanted)
    else:
        matches = [i for i in items if title and title in i["title"]]
        hit = matches[0] if matches else None
        # 조항명 일부로 찾으면 여러 건이 걸릴 수 있다. 첫 건을 주되 나머지가 있음을 알린다.
        others = [i["title"] for i in matches[1:6]]
    if not hit:
        label = "기본통칙" if kind == "basic_ruling" else "(세법집행기준)"
        target = (
            f"itemId '{item_id}'" if item_id
            else f"조항번호 '{number}'" if number
            else f"제목에 '{title}' 를 포함한 조항"
        )
        raise not_found(
            f"{result['lawName']} {result['revisionYear']}년판 {label} 에서 {target} 을 찾지 못했습니다."
            if kind == "execution_standard"
            else f"{law_name} {result['revisionYear']}년 {label} 에서 {target} 을 찾지 못했습니다.",
            [f"해당 연도 조항 수: {len(items)}. search_tax_guidance 로 조항명을 먼저 확인하세요."],
        )
    # 출처·권위 표기는 조항 1건 응답에도 유지한다 — 인용 근거가 없는 법문은 쓸 수 없다.
    item = dict(hit)
    if "text" in item and body_limit:
        item["text"] = truncate(item["text"], body_limit).text
    payload: dict[str, Any] = {
        "kind": result.get("kind"),
        "authorityLevel": result.get("authorityLevel"),
        "authorityNote": result.get("authorityNote"),
        "sourceUrl": result.get("sourceUrl"),
        "lawName": result["lawName"],
        "revisionYear": result["revisionYear"],
        "item": item,
    }
    if others:
        payload["otherMatches"] = others
    if kind == "execution_standard":
        payload.update(await _execution_standard_text(result, items, item, body_limit))
    return _ok(payload)


async def _execution_standard_text(
    result: dict[str, Any], items: list[dict[str, Any]], item: dict[str, Any],
    body_limit: int | None,
) -> dict[str, Any]:
    """집행기준 조항 본문을 PDF 에서 발췌해 ``item`` 에 싣는다(제자리 수정).

    발췌하지 못하면 사유만 돌려준다. PDF 를 받지 못한 것은 본문이 없다는 뜻이 아니므로
    오류 봉투로 올리지 않고, 조항명·쪽 번호·PDF 주소는 그대로 준다.
    """
    pdf = result.get("pdf")
    extra: dict[str, Any] = {}
    if pdf:
        extra["pdf"] = _public_pdf(pdf)
    if not (pdf and item.get("number") and item.get("pdfPage")):
        extra["textUnavailableReason"] = (
            "이 판의 PDF 정보나 조항의 쪽 번호가 없어 본문을 발췌하지 못했습니다. "
            "본문을 추측하지 마세요."
        )
        return extra

    position = next(i for i, x in enumerate(items) if x.get("itemId") == item.get("itemId"))
    following = next(
        (x for x in items[position + 1:] if x.get("number") and x.get("pdfPage")), None
    )
    name = item["title"].split(" ", 1)[1] if " " in item["title"] else item["title"]
    try:
        got = await execution_text.fetch_item_text(
            fle_id=pdf["fleId"], fle_sn=pdf["fleSn"], number=item["number"],
            page=item["pdfPage"], next_page=following["pdfPage"] if following else None,
            title=name,
        )
    except NtsError as exc:
        extra["textUnavailableReason"] = (
            exc.message if exc.code == ErrorCode.DETAIL_NOT_AVAILABLE
            else f"집행기준 PDF 를 읽지 못했습니다([{exc.code}] {exc.message}). "
                 "본문이 없다는 뜻이 아닙니다 — pdf.url 의 pdfPage 쪽에서 확인하세요."
        )
        return extra
    if got is None:
        extra["textUnavailableReason"] = execution_text.MARKER_MISSING
        return extra

    if item.get("numberInPdf") and item["numberInPdf"] != got.printed_number:
        extra["textUnavailableReason"] = "원문의 조항번호를 재확인하지 못했습니다."
        return extra
    item["text"] = truncate(got.text, body_limit).text
    extra["textSource"] = {
        "from": "pdf",
        "pages": [got.start_page, got.end_page],
        "note": execution_text.EXTRACTION_NOTE,
        **({"numberInPdf": got.printed_number} if got.printed_number else {}),
        **({"mayIncludeFollowingText": True} if got.open_ended else {}),
    }
    return extra


# ─────────────────────────────────────────────────────────────────────────────
# 7. search_tax_forms
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool(
    name="search_tax_forms",
    description=(
        "국세 법령서식·별표를 검색한다. 서식명·관련법령·개정일을 반환한다. "
        "파일 실물은 제공하지 않고 조회 화면 URL 을 준다."
    ),
)
@_envelope_errors
async def search_tax_forms(
    query: Annotated[str | None, Field(description="서식명 키워드")] = None,
    law_name: Annotated[str | None, Field(description="관련 법령명으로 한정")] = None,
    page: Annotated[int, Field(ge=1)] = 1,
    limit: Annotated[int, Field(ge=1, le=100)] = DEFAULT_SEARCH_LIMIT,
) -> str:
    result = await search_forms(query=query, law_name=law_name, page=page, limit=limit)
    _check_page(result)
    if not result["items"]:
        raise not_found("서식 검색 결과가 없습니다.", ["서식명 일부만 넣어 보세요(예: '상속세', '증여')."])
    return _ok({"domain": "form", **result})


# ─────────────────────────────────────────────────────────────────────────────
# 8. search_taxlaw (영역 통합)
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool(
    name="search_taxlaw",
    description=(
        "국세청 자료 전 영역을 한 번에 검색한다(해석례·결정례·고시훈령·서식). "
        "질의에 문서번호가 섞여 있으면 exact lookup 을 최우선으로 시도한다. "
        "domains 를 생략하면 질의 표현('예규', '심판', '통칙', '적부' 등)을 보고 조회 영역을 "
        "자동 결정한다. 감사원 심사청구·납세자보호위원회·쟁점별 사례를 명시하면 전용 검색을 쓴다. "
        "중복 문서번호는 AMBIGUOUS_DOCUMENT_NUMBER를 반환한다. "
        "어느 영역을 봐야 할지 모를 때의 진입점으로 쓸 것."
    ),
)
@_envelope_errors
async def search_taxlaw(
    query: Annotated[str, Field(min_length=1, description="자연어 또는 키워드")],
    domains: Annotated[
        list[Literal["interpretation", "decision", "guidance", "form"]] | None,
        Field(description="조회할 영역. 생략하면 자동 결정."),
    ] = None,
    tax_type: Annotated[str | list[str] | None, Field(description="세목(명시하면 필터로 적용)")] = None,
    limit_per_domain: Annotated[int, Field(ge=1, le=50, description="영역 내 자료유형별 결과 수")] = 5,
) -> str:
    hint = route_query(query)
    targets = list(domains) if domains else (hint.domains or ["interpretation", "decision"])
    codes, _unresolved = _resolve_tax_types(tax_type)
    # 세목은 사용자가 명시했을 때만 필터로 쓴다. 추정 세목을 강제하면 거짓 부정이
    # 난다 — '상속 공동상속주택' 은 308 로 추정되지만 정작 맞는 예규는 307 로 분류돼 있다.
    search_query = hint.content_query or query

    missing_number: dict[str, Any] = {}
    # 문서번호가 섞여 있으면 exact lookup 이 최우선이다. 여기서는 존재 확인과 요약이
    # 목적이므로 본문 상세 조회는 생략한다(필요하면 get_tax_document 로 이어서 조회).
    if hint.document_number or looks_like_document_number(query):
        outcome = await lookup_by_document_number(
            hint.document_number or query.strip(),
            context_query=hint.content_query,
            metadata_only=True, maintenance_candidates="if_unique",
        )
        if outcome["found"]:
            found_document = outcome["document"]
            if outcome["domain"] == "interpretation":
                found_document = await maintenance.attach({**found_document, "domain": "interpretation"})
            return _ok({
                "resolvedBy": outcome.get("resolvedBy", "documentNumber"),
                **{k: outcome[k] for k in ("candidateCount", "maintenanceCandidates", "totalCandidateCount")
                   if k in outcome},
                "exactMatch": True,
                "document": found_document,
                "note": "본문은 get_tax_document(ntst_dcm_id)로 조회하세요.",
            })
        if outcome.get("ambiguous"):
            raise _ambiguous_document_number(hint.document_number or query.strip(), outcome)

        number = hint.document_number or query.strip()
        alternate = external_source_hint(number)
        if alternate:
            missing_number = {"exactMatch": False, "alternateSource": alternate}
            if alternate["arguments"].get("domain") == "tax_tribunal":
                coverage = await tribunal_coverage()
                if coverage:
                    missing_number["coverage"] = coverage
        for key in ("maintenanceListChecked", "maintenance", "agencyMismatch"):
            if key in outcome:
                missing_number[key] = outcome[key]

    special_types = {
        "interpretation": _SPECIAL_INTERPRETATION_TYPE_CODE,
        "decision": _SPECIAL_DECISION_TYPE_CODE,
    }
    requested_special = {
        code for domain in targets for code in special_types.get(domain, {}).values()
        if code in hint.doc_classes
    }
    # 입력 오류는 부분적인 원본 장애로 감싸거나 필터 없이 재조회하지 않는다.
    if tax_type and requested_special & {AUDIT_APPEAL, TAXPAYER_PROTECTION}:
        raise NtsError(ErrorCode.INVALID_INPUT, "감사원·납세자보호위원회 검색은 세목 필터를 지원하지 않습니다.")
    if CURATED_ISSUE in requested_special:
        if len(codes) > 1:
            raise NtsError(ErrorCode.INVALID_INPUT, "자주찾는 쟁점별 사례는 한 번에 세목 하나만 검색할 수 있습니다.")
        if not hint.content_query and not codes:
            raise NtsError(ErrorCode.INVALID_INPUT, "쟁점별 사례 검색에는 내용 키워드 또는 세목이 필요합니다.")

    results: dict[str, Any] = {}
    errors: dict[str, str] = {}

    async def one(domain: str) -> None:
        try:
            if domain in special_types:
                standard_classes = INTERPRETATION_CLASSES if domain == "interpretation" else DECISION_CLASSES
                classes = [c for c in hint.doc_classes if c in standard_classes]
                special = {name: code for name, code in special_types[domain].items()
                           if code in hint.doc_classes}
                if not classes and not special:
                    classes = list(standard_classes)
                searches = {}
                if classes:
                    searches["standard"] = search_documents(
                        doc_classes=classes, query=search_query, tax_type_codes=codes,
                        limit=limit_per_domain, sort="relevance",
                    )
                for name, code in special.items():
                    searches[name] = search_special_documents(
                        doc_class=code, query=hint.content_query or None,
                        tax_type_codes=codes, limit=limit_per_domain,
                    )
                found = await asyncio.gather(*searches.values(), return_exceptions=True)
                successful = {}
                for name, result in zip(searches, found, strict=True):
                    if isinstance(result, BaseException):
                        errors[f"{domain}.{name}"] = str(result)
                    else:
                        if domain == "interpretation" and name == "standard" and result.get("items"):
                            result = {**result, "maintenanceCheck": {
                                "checked": False, "followUp": "get_tax_document(ntst_dcm_id=…)",
                            }}
                        successful[name] = result
                # 서로 다른 출처의 링크·본문 제공 여부를 섞지 않는다.
                if successful:
                    results[domain] = next(iter(successful.values())) if len(searches) == 1 else successful
            elif domain == "guidance":
                # 통칙·집행기준은 법령명이 필요하므로 통합검색에서는 고시·훈령만 훑는다.
                notice, directive = await asyncio.gather(
                    search_guidance(kind="notice", query=search_query, limit=limit_per_domain),
                    search_guidance(kind="directive", query=search_query, limit=limit_per_domain),
                )
                results["guidance"] = {"notice": notice, "directive": directive}
            elif domain == "form":
                results["form"] = await search_forms(query=search_query, limit=limit_per_domain)
        except Exception as exc:  # noqa: BLE001 — 한 영역 실패가 전체를 무너뜨리지 않게
            errors[domain] = str(exc)

    await asyncio.gather(*(one(d) for d in targets))

    def has_hit(value: Any) -> bool:
        if isinstance(value, dict) and isinstance(value.get("items"), list):
            return bool(value["items"])
        if isinstance(value, dict):
            return any(has_hit(v) for v in value.values() if isinstance(v, dict))
        return False

    if not any(has_hit(v) for v in results.values()) and errors:
        raise NtsError(
            ErrorCode.UPSTREAM_ERROR,
            f"'{query}' 통합검색 중 하나 이상의 조회 영역이 실패했습니다.",
            detail={"partialErrors": errors, "domainsSearched": targets, **missing_number},
        )

    if not any(has_hit(v) for v in results.values()):
        raise not_found(
            f"'{query}' 에 대한 결과가 없습니다 (검색어 '{search_query}', 조회 영역: {', '.join(targets)}).",
            [
                "키워드를 줄이세요 — 공백 구분 낱말은 AND 조건입니다.",
                "영역을 domains 로 직접 지정해 보세요.",
            ],
            **missing_number,
        )

    # routing 근거·긴 안내문은 payload 에 싣지 않는다 — 검색어 변환 결과(searchQuery)와
    # 조회 영역만 있으면 모델이 다음 행동을 정할 수 있다.
    payload: dict[str, Any] = {
        "query": query,
        "searchQuery": search_query,
        "domainsSearched": targets,
        "results": results,
        **missing_number,
    }
    if codes:
        payload["taxTypeFilterApplied"] = codes
    if errors:
        payload["partialErrors"] = errors
    return _ok(payload)


# ─────────────────────────────────────────────────────────────────────────────
# 9. tax_research
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool(
    name="tax_research",
    description=(
        "세무 쟁점 하나의 근거를 층별로 모은다: 기본통칙→집행기준→해석례→불복 결정례→판례·헌재. "
        "각 층에 authorityLevel 을 붙인다. 법률적 판단은 하지 않으며 근거 수집만 한다. "
        "**keywords 에 쟁점을 법률용어로 옮긴 검색어 2~5개를 중요한 순서로 줄 것** — 주지 않으면 "
        "질문에서 낱말을 기계적으로 잘라 쓴다. 검색어 전체를 AND 로 찾고, 결과가 모자라면 "
        "기본적으로 조건을 완화한다(relax=false로 해제). 그 내역을 층의 searches 에 남긴다(조건을 푼 뒤 들어온 항목은 "
        "matchedBy 로 표시). 층마다 원본 적합도 상위 결과 안에서 검색어가 제목·요지에 그대로 든 "
        "문서를 앞에 둔다. article 을 주면 그 조문에 딸린 통칙·집행기준을 먼저 고르고, 법령 층의 "
        "followUp 에 부칙(적용례·과세기간별 특례) 확인 호출을 싣는다. "
        "법령 본문은 korean-law-mcp 를 쓸 것."
    ),
)
@_envelope_errors
async def tax_research(
    question: Annotated[str, Field(min_length=2, description="세무 쟁점 질문(자연어)")],
    tax_type: Annotated[str | None, Field(description="세목을 알면 지정(정확도 향상)")] = None,
    law: Annotated[str | None, Field(description="관련 법령명을 알면 지정")] = None,
    article: Annotated[str | None, Field(description="관련 조문을 알면 지정(예: '제59조의2')")] = None,
    keywords: Annotated[
        list[str] | None,
        Field(max_length=8, description="검색어(법률용어) 목록. 중요한 순서로 2~5개 권장. 주면 질문의 자동 추출을 대신한다."),
    ] = None,
    limit_per_layer: Annotated[int, Field(ge=1, le=20, description="층별 결과 수")] = 5,
    include_guidance: Annotated[bool, Field(description="기본통칙·집행기준 포함 여부")] = True,
    relax: Annotated[bool, Field(description="국세 해석례·결정례·판례 검색의 조건 완화 허용. false는 전체 키워드 AND만 사용")] = True,
) -> str:
    outcome = await run_tax_research(
        question=question, tax_type=tax_type, law=law, article=article, keywords=keywords,
        limit_per_layer=limit_per_layer, include_guidance=include_guidance, relax=relax,
    )
    return _ok(outcome)


# ─────────────────────────────────────────────────────────────────────────────
# 10. verify_tax_citations
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool(
    name="verify_tax_citations",
    description=(
        "검토서·답변에 인용한 예규·심판례·판례 번호 여러 건을 원천과 한 번에 대조한다"
        f"(국세+지방세, 호출당 {MAX_CITATIONS}건). citations 에 번호 목록을, 또는 text 에 인용이 "
        "적힌 문장을 넣는다(번호를 찾아낸다). 항목마다 따로 알려 준다: existence(실재: confirmed | "
        "not_found | ambiguous | unverified=형식 오류 또는 조회 실패) · dateCheck(인용 일자와 생산일자 일치) · "
        "maintenance(세법해석정비: deleted 면 삭제된 해석) · contentCheck(항상 not_checked). "
        "**번호가 실재한다는 것은 인용 내용이 맞다는 뜻이 아니다** — summary·원문과 인용 문장을 "
        "직접 대조할 것. 법령 조문 인용은 확인하지 않고 lawCitations 로 넘긴다"
        "(korean-law-mcp legal_analysis)."
    ),
)
@_envelope_errors
async def verify_tax_citations(
    citations: Annotated[
        list[str] | None,
        Field(description="문서번호·사건번호 목록. 일자를 붙여도 된다(예: '서면-2021-법령해석법인-1922, 2021.06.16.')."),
    ] = None,
    text: Annotated[
        str | None,
        Field(max_length=20_000, description="인용이 들어 있는 문장·문단. 번호를 추출해 대조한다."),
    ] = None,
) -> str:
    if not citations and not (text and text.strip()):
        raise NtsError(ErrorCode.INVALID_INPUT, "citations 또는 text 중 하나는 필요합니다.")
    return _ok(await verify_citations(citations=citations, text=text))


# ─────────────────────────────────────────────────────────────────────────────
# 지방세 (한국지방세연구원 지방세 법령정보시스템)
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool(
    name="search_local_tax_interpretations",
    description=(
        "지방세(취득세·재산세·자동차세·주민세·지방소득세·등록면허세 등) 유권해석을 검색한다 — "
        "행정안전부·법제처 해석. 결과는 본문 없는 후보 목록이며, 본문은 "
        "lookup_local_tax_document 로 조회할 것. 문서번호를 알면 document_number 로 exact lookup. "
        "국세는 search_tax_interpretations 를 쓸 것."
    ),
)
@_envelope_errors
async def search_local_tax_interpretations(
    query: Annotated[str | None, Field(description="검색 키워드. 연산자 지원: '&'(AND) '|'(OR) '!'(NOT) '[구문]'")] = None,
    document_number: Annotated[str | None, Field(description="문서번호. 주면 exact lookup 을 수행한다.")] = None,
    type: Annotated[
        Literal["all", "mois", "moleg"],
        Field(description="all(기본) | mois(행정안전부 유권해석) | moleg(법제처 유권해석)"),
    ] = "all",
    tax_type: Annotated[str | list[str] | None, Field(description="지방세 세목. 이름·별칭·코드 허용(취득세, 재산세, 11100 …)")] = None,
    date_from: Annotated[str | None, Field(description="등록일 시작 (YYYY-MM-DD)")] = None,
    date_to: Annotated[str | None, Field(description="등록일 종료 (YYYY-MM-DD)")] = None,
    sort: Annotated[
        Literal["relevance", "latest"],
        Field(description="relevance(기본, 정확도순) | latest(최신순)"),
    ] = "relevance",
    page: Annotated[int, Field(ge=1, description="페이지 번호(1부터). 페이지당 limit건.")] = 1,
    limit: Annotated[int, Field(ge=1, le=50, description="반환 개수")] = DEFAULT_SEARCH_LIMIT,
) -> str:
    if document_number and document_number.strip():
        return await lookup_local_tax_document(document_number=document_number)

    kinds = (
        list(LOCAL_INTERPRETATION_KINDS)
        if type == "all"
        else (["interpretation"] if type == "mois" else ["moleg"])
    )
    codes, unresolved = resolve_local_tax_codes(tax_type)
    if not query and not codes and not date_from and not date_to:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            "query, tax_type, date_from/date_to 중 최소 하나는 필요합니다.",
            hints=["문서번호로 찾으려면 document_number 를 쓰거나 lookup_local_tax_document 를 호출하세요."],
        )

    result = await search_local_documents(
        kinds=kinds, query=query, tax_type_codes=codes,
        date_from=date_from, date_to=date_to, page=page, limit=limit, sort=sort,
    )
    _check_page(result)
    if not result["items"]:
        raise not_found(
            f"지방세 유권해석 검색 결과가 없습니다 (query={query!r}).",
            [
                "키워드를 줄이세요.",
                "'검색어1|검색어2' 로 OR 검색을 할 수 있습니다.",
                *([f"인식하지 못한 세목: {', '.join(unresolved)}"] if unresolved else []),
            ],
        )
    payload: dict[str, Any] = {"taxLevel": "local", "domain": "interpretation", **result}
    if unresolved:
        payload["unresolvedTaxTypes"] = unresolved
    return _ok(payload)


@mcp.tool(
    name="search_local_tax_decisions",
    description=(
        "지방세 사안의 불복 결정례·판례(조세심판원·감사원·법원·헌재)를 검색한다. "
        "결과는 본문 없는 후보 목록 — 본문은 lookup_local_tax_document 로 조회할 것. "
        "국세 사안은 search_tax_decisions 를 쓸 것."
    ),
)
@_envelope_errors
async def search_local_tax_decisions(
    query: Annotated[str | None, Field(description="검색 키워드. 연산자 지원: '&' '|' '!' '[구문]'")] = None,
    case_number: Annotated[str | None, Field(description="사건번호/문서번호. 주면 exact lookup 을 수행한다.")] = None,
    type: Annotated[
        Literal["all", "tribunal", "audit", "court", "constitutional"],
        Field(description="all(기본) | tribunal(조세심판원) | audit(감사원) | court(법원 판례) | constitutional(헌재)"),
    ] = "all",
    tax_type: Annotated[str | list[str] | None, Field(description="지방세 세목")] = None,
    date_from: Annotated[str | None, Field(description="등록일 시작")] = None,
    date_to: Annotated[str | None, Field(description="등록일 종료")] = None,
    sort: Annotated[
        Literal["relevance", "latest"],
        Field(description="relevance(기본, 정확도순) | latest(최신순)"),
    ] = "relevance",
    page: Annotated[int, Field(ge=1)] = 1,
    limit: Annotated[int, Field(ge=1, le=50)] = DEFAULT_SEARCH_LIMIT,
) -> str:
    if case_number and case_number.strip():
        return await lookup_local_tax_document(document_number=case_number)

    kinds = list(LOCAL_DECISION_KINDS) if type == "all" else [type]
    codes, unresolved = resolve_local_tax_codes(tax_type)
    if not query and not codes and not date_from and not date_to:
        raise NtsError(
            ErrorCode.INVALID_INPUT, "query, tax_type, date_from/date_to 중 최소 하나는 필요합니다."
        )

    result = await search_local_documents(
        kinds=kinds, query=query, tax_type_codes=codes,
        date_from=date_from, date_to=date_to, page=page, limit=limit, sort=sort,
    )
    _check_page(result)
    if not result["items"]:
        raise not_found(
            f"지방세 판례·결정례 검색 결과가 없습니다 (query={query!r}).",
            [
                "키워드를 줄이거나 '검색어1|검색어2' 로 OR 검색을 시도하세요.",
                *([f"인식하지 못한 세목: {', '.join(unresolved)}"] if unresolved else []),
            ],
        )
    payload: dict[str, Any] = {"taxLevel": "local", "domain": "decision", **result}
    if unresolved:
        payload["unresolvedTaxTypes"] = unresolved
    return _ok(payload)


@mcp.tool(
    name="lookup_local_tax_document",
    description=(
        "지방세 문서를 문서번호 또는 문서 ID(+kind)로 조회해 본문까지 반환한다. "
        "문서번호 표기 편차('부동산세제과-1794(2026.6.9.)호' 등)는 자동 정규화하며, "
        "**정확히 일치할 때만** 반환한다(부서명+일련번호 모두 일치). "
        "없으면 NOT_FOUND — similarDocuments 는 일련번호가 겹치는 별개 문서이며 정답이 아니다."
    ),
)
@_envelope_errors
async def lookup_local_tax_document(
    document_number: Annotated[str | None, Field(description="지방세 문서번호(예: 부동산세제과-1794)")] = None,
    document_id: Annotated[str | None, Field(description="검색 결과의 documentId")] = None,
    relationship_num: Annotated[str | None, Field(description="법원 판례 전용 보조 ID(검색 결과의 relationshipNum)")] = None,
    kind: Annotated[
        Literal["interpretation", "moleg", "tribunal", "audit", "court", "constitutional"] | None,
        Field(description="자료 종류. document_id 를 줄 때는 필수."),
    ] = None,
    include_full_text: Annotated[bool, Field(description="본문 포함 여부")] = True,
    body_limit: Annotated[int | None, Field(ge=500, le=200_000)] = None,
    detail: Annotated[
        Literal["full", "compact"],
        Field(description="full(기본)=절 전체 | compact=요지·회신만(질의·이유·본문 절 생략)"),
    ] = "full",
) -> str:
    if document_id and document_id.strip():
        if not kind:
            raise NtsError(
                ErrorCode.INVALID_INPUT,
                "document_id 로 조회할 때는 kind 도 필요합니다.",
                hints=["검색 결과의 kind 값을 그대로 넘기세요."],
            )
        document = await get_local_document(
            kind, document_id.strip(), relationship_num=relationship_num,
            include_full_text=include_full_text, body_limit=body_limit,
        )
        if detail == "compact":
            document = _compact_document(document)
        return _ok({"document": document})

    if not (document_number and document_number.strip()):
        raise NtsError(ErrorCode.INVALID_INPUT, "document_number 또는 document_id 중 하나는 필요합니다.")

    outcome = await lookup_local_by_document_number(
        document_number,
        kinds=[kind] if kind else None,
        include_full_text=include_full_text,
        body_limit=body_limit,
    )
    if outcome["found"]:
        if detail == "compact":
            outcome = {**outcome, "document": _compact_document(outcome["document"])}
        return _ok(outcome)

    raise NtsError(
        ErrorCode.NOT_FOUND,
        f"문서번호 '{document_number}' 와 정확히 일치하는 지방세 문서를 찾지 못했습니다.",
        hints=[
            "문서번호 표기를 원문 그대로 다시 확인하세요(부서명 + 일련번호).",
            "키워드로 찾으려면 search_local_tax_interpretations 를 쓰세요.",
            *(
                ["아래 similarDocuments 는 일련번호가 겹치는 별개 문서이며 요청한 문서가 아닙니다."]
                if outcome.get("similarDocuments")
                else []
            ),
        ],
        detail={
            "normalizedDocumentNumber": outcome["normalizedDocumentNumber"],
            "inputInterpretation": outcome["inputInterpretation"],
            "exactMatch": False,
            "similarDocuments": outcome.get("similarDocuments", []),
            "triedQueries": outcome["triedQueries"],
        },
    )


TOOL_NAMES = [
    "lookup_tax_document",
    "search_tax_interpretations",
    "search_tax_decisions",
    "get_tax_document",
    "search_tax_guidance",
    "get_tax_guidance",
    "search_tax_forms",
    "search_taxlaw",
    "tax_research",
    "verify_tax_citations",
    "search_local_tax_interpretations",
    "search_local_tax_decisions",
    "lookup_local_tax_document",
]
