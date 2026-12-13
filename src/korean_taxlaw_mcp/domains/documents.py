"""세법해석례·판례결정례 공용 조회 계층.

사이트는 두 영역을 같은 액션으로 처리한다 — 검색은 ``ASIPDI002PR01``, 상세는
``ASIQTB002PR01`` 하나뿐이고 문서구분(``dcmClCdCtl``)과 컬렉션(``collectionName``)만
갈린다. 그래서 여기도 한 구현으로 묶고, 도구 층에서만 해석례/결정례로 나눈다.
"""

from __future__ import annotations

import re
from typing import Any

from ..action_client import call_action, detail_url
from ..cache import TTL
from ..codes import (
    CASE_KIND,
    DECISION_RESULT,
    DISCLOSURE,
    DOC_CLASS,
    ISSUING_AGENCY,
    TAX_TYPE,
    collection_for,
    decode_or_none,
    is_blank_code,
)
from ..config import NTS_ORIGIN
from ..errors import ErrorCode, NtsError, not_found, upstream
from .special import FILE_INFO_ACTION, attachment_url
from ..html_text import attach_full_text, parse_body_html, strip_highlight, truncate
from ..model import AUTHORITY_LABEL, authority_for_doc_class
from ..payload import drop_empty
from ..query import SORT, build_vocab, format_date, to_site_date

SEARCH_ACTION = "ASIPDI002PR01"
DETAIL_ACTION = "ASIQTB002PR01"

#: 해석례 문서구분(01~04)과 결정례 문서구분(05~10).
INTERPRETATION_CLASSES = ("01", "02", "03", "04")
DECISION_CLASSES = ("05", "06", "07", "08", "09", "10")

#: 사이트가 공용 검색 액션(``ASIPDI002PR01``)을 쓰지 않는 문서구분.
#: 검색은 :mod:`~korean_taxlaw_mcp.domains.special` 이 담당하고, 이 모듈은 **상세**만
#: 다룬다 — 13·14 의 상세는 공용 상세 액션(``ASIQTB002PR01``)을 그대로 쓴다(실측).
SPECIAL_DOC_CLASSES = ("11", "13", "14")

_DECISION_SET = set(DECISION_CLASSES)

#: 불복·심의 결정으로 분류되는 문서구분. ``DECISION_CLASSES``(= 도구의 type="all" 검색
#: 범위)와 일부러 분리한다 — 11·14 를 더한다고 기존 검색 범위가 넓어지면 안 된다.
_ADJUDICATION_SET = _DECISION_SET | {"11", "14"}

#: 상세 화면 경로 키. 14 는 납세자보호위원회 전용 팝업을 쓴다.
_DETAIL_KIND = {"11": "audit_appeal", "13": "question", "14": "taxpayer_protection"}

#: 결정례의 회신 필드에 들어 있는 상수 문구. 본문은 붙임(HWP→HTML 변환본)에 있다.
_SEE_ATTACHMENT = re.compile(r"^\s*(결정|회신|답변)?\s*내용은\s*붙임(과|\s*내용과)?\s*같(습니다|음)\.?\s*$")

#: 날짜 기준. 사이트 화면의 이름을 그대로 쓴다.
#:   production — 생산일자(회신·결정·선고일). 필드 ``DCM_RGT_DTM``.
#:   posted     — 등록일자(시스템 수록일). 필드 ``FRS_RGT_DTM``.
#: ``registration``·``firstRegistration`` 은 이전 이름이며 같은 뜻으로 받는다.
_POSTED_BASIS = {"posted", "firstRegistration"}


def _to_dcm_cl_cd_ctl(classes: list[str]) -> list[str]:
    """문서구분 → dcmClCdCtl 값. ``002_01`` 은 세법해석정비 계열이다."""
    return ["002_01" if c == "31" else f"001_{c}" for c in classes]


def _domain_for(doc_class: str) -> str:
    return "decision" if doc_class in _ADJUDICATION_SET else "interpretation"


def _kind_for(doc_class: str) -> str:
    """상세 화면 경로 키.

    13(쟁점별 사례)의 상세는 원래 문서구분(01·02)이 그대로 남아 해석례 팝업을 쓴다.
    """
    return _DETAIL_KIND.get(doc_class) or (
        "precedent" if doc_class in _DECISION_SET else "question"
    )


def _row_to_summary(dcm: dict[str, Any], *, with_posted_date: bool = False) -> dict[str, Any]:
    """검색 행(대문자 스네이크 필드) → 요약 문서.

    ``registrationDate`` 는 이름과 달리 사이트의 **생산일자**(회신·결정·선고일)다.
    기존 클라이언트가 문서 일자로 쓰고 있어 이름을 유지한다. 시스템 수록일
    (``postedDate``)은 그 기준으로 정렬·필터할 때만 싣는다.

    검색 결과는 **후보 목록**이다 — 본문은 싣지 않고, 상수 boilerplate(source·domain)도
    항목마다 반복하지 않는다. LLM 이 후보를 고르는 데 필요한 것:
    문서번호·제목·세목·요지·날짜·상세조회 ID.
    """

    def get(key: str) -> str:
        return strip_highlight(dcm.get(key, "")).strip()

    doc_class = get("NTST_DCM_CL_CD") or (get("MAIN_ID").split("_")[-1] if "_" in get("MAIN_ID") else "")
    doc_id = get("DOC_ID")
    disclosure = get("STTT_INFR_CL_NM") or decode_or_none(DISCLOSURE, get("STTT_INFP_CL_CD"))

    out: dict[str, Any] = {
        "documentType": get("LBL1_TTL") or DOC_CLASS.get(doc_class) or get("NTST_DCM_CL_NM"),
        "documentNumber": get("NTST_DCM_DSCM_CNTN"),
        "title": get("TTL"),
        "taxType": get("NTST_TLAW_CL_NM") or decode_or_none(TAX_TYPE, get("NTST_TLAW_CL_CD")),
        "issuingAgency": decode_or_none(ISSUING_AGENCY, get("NTST_DCM_SRCS_ORGN_CL_CD")),
        "decisionResult": get("NTST_DCM_DCS_CL_NM")
        or decode_or_none(DECISION_RESULT, get("NTST_DCM_DCS_CL_CD")),
        "attributionYear": get("ATTR_YR") or None,
        "registrationDate": format_date(get("NTST_DCM_RGT_DT") or get("DCM_RGT_DTM_S")),
        "postedDate": format_date(get("FRS_RGT_DTM")) if with_posted_date else None,
        "summary": get("GIST_CNTN") or None,
        # '공개'가 기본이므로 비공개·부분공개일 때만 표시한다
        "disclosure": disclosure if disclosure and disclosure != "공개" else None,
        # 결정례 검색(05~10)은 불복 결정과 판례가 섞이므로 권위 층위를 항목에 남긴다.
        # 해석례(01~04)는 전부 nts_ruling 이라 생략한다.
        "authorityLevel": str(authority_for_doc_class(doc_class))
        if doc_class in _DECISION_SET
        else None,
        # sourceUrl 은 항목마다 싣지 않는다 — 검색 응답 최상위의 sourceUrlTemplate 에
        # ntstDcmId 를 끼우면 같은 주소가 나온다 (항목당 ~70자 절감).
        "ntstDcmId": doc_id,
    }
    return drop_empty(out)


def _validate_search(payload: Any, wanted: set[str], page: int, limit: int) -> None:
    """결과가 비어 있는 응답에도 top과 body가 있다. 파싱 실패는 캐시하지 않는다."""
    try:
        top, rows = payload["top"], payload["body"]
        if not isinstance(top, list) or not isinstance(rows, list):
            raise ValueError
        categories = top[0]["categoryMap"]["SUB_ID_CATEGORY"] if top else []
        if not isinstance(categories, list) or (rows and not categories):
            raise ValueError
        if any(not c["name"] or not str(c["count"]).isdecimal() for c in categories):
            raise ValueError
        if any(not r["dcm"]["DOC_ID"] for r in rows):
            raise ValueError
        total = sum(int(c["count"]) for c in categories if c["name"] in wanted)
        if not rows and total > (page - 1) * limit:
            raise upstream("검색 건수와 달리 요청한 페이지에 문서가 없습니다.", page=page, total=total)
    except (KeyError, TypeError, ValueError) as exc:
        raise NtsError(ErrorCode.PARSE_ERROR, "국세청 검색 결과의 분류·건수·문서 구조가 잘못되었습니다.") from exc


async def search_documents(
    *,
    doc_classes: list[str],
    query: str | None = None,
    match: str | None = None,
    exclude: list[str] | None = None,
    tax_type_codes: list[str] | None = None,
    issuing_agency_codes: list[str] | None = None,
    decision_result_codes: list[str] | None = None,
    attribution_year: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    date_basis: str = "production",
    sort: str | None = None,
    page: int = 1,
    limit: int = 20,
) -> dict[str, Any]:
    """목록 검색.

    ``startCount`` 는 오프셋이 아니라 **1부터 시작하는 페이지 번호**다(실측:
    viewCount=5 로 startCount 1 과 2 를 부르면 서로 다른 5건이 온다). 오프셋으로
    오해하면 2페이지를 요청했는데 1페이지가 돌아온다.
    """
    classes = [c for c in doc_classes if c in DOC_CLASS]
    if not classes:
        raise NtsError(ErrorCode.INVALID_INPUT, "조회할 문서구분이 없습니다.")

    # 컬렉션이 갈리므로 해석례와 결정례를 한 요청에 섞을 수 없다.
    collections = {collection_for(c) for c in classes}
    if len(collections) > 1:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            "세법해석례(01~04)와 판례·결정례(05~10)는 사이트 검색 컬렉션이 달라 "
            "한 번에 조회할 수 없습니다. 도구를 나누어 호출하세요.",
        )

    page = max(1, page)
    limit = min(100, max(1, limit))
    include, excluded = build_vocab(query, match, exclude)
    sort_name = sort or ("relevance" if include else "latest")
    if sort_name not in SORT:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"지원하지 않는 정렬입니다: {sort_name}",
            hints=[f"사용 가능한 값: {', '.join(SORT)}"],
        )
    by_posted = date_basis in _POSTED_BASIS

    start_date = to_site_date(date_from)
    end_date = to_site_date(date_to)
    if date_from and not start_date:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"date_from 형식이 올바르지 않습니다: {date_from}",
            hints=["YYYY, YYYY-MM, YYYY-MM-DD 또는 구분자 없는 숫자 형식을 사용하세요."],
        )
    if date_to and not end_date:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"date_to 형식이 올바르지 않습니다: {date_to}",
            hints=["YYYY, YYYY-MM, YYYY-MM-DD 또는 구분자 없는 숫자 형식을 사용하세요."],
        )

    param: dict[str, Any] = {
        "startCount": page,
        "viewCount": limit,
        "schDtBase": "FRS_RGT_DTM" if by_posted else "DCM_RGT_DTM",
        "bltnStrtDt": start_date,
        "bltnEndDt": end_date,
        "collectionName": next(iter(collections)),
        "dcmClCdCtl": _to_dcm_cl_cd_ctl(classes),
        "icldVcbCtl": include,
        "exclVcbCtl": excluded,
        "ntstTlawClCdList": tax_type_codes or [],
        "sortField": SORT[sort_name],
    }
    if issuing_agency_codes:
        param["dcsThanPrdcOrgnClCtl"] = issuing_agency_codes
    if decision_result_codes:
        param["prtsDcsTypeClCtl_2"] = decision_result_codes
    if attribution_year:
        param["prtsAttrYrCtl"] = [attribution_year]

    wanted = set(_to_dcm_cl_cd_ctl(classes))
    payload = await call_action(
        SEARCH_ACTION,
        param,
        referer=f"{NTS_ORIGIN}/qt/USEQTA001M.do?ntstDcmClCd={classes[0]}",
        ttl=TTL.SEARCH, validate=lambda data: _validate_search(data, wanted, page, limit),
    )

    top = (payload or {}).get("top") or []
    category_map = (top[0].get("categoryMap") if top else None) or {}
    categories = category_map.get("SUB_ID_CATEGORY") or []

    counts: list[dict[str, Any]] = []
    total = 0
    for entry in categories:
        name = entry.get("name", "")
        if name not in wanted:
            continue
        code = name.split("_")[-1]
        count = int(entry.get("count") or 0)
        total += count
        # 0건인 문서구분은 항목으로 반복하지 않는다 — total 로 충분하다
        if count:
            counts.append({"code": code, "label": DOC_CLASS.get(code, code), "count": count})

    body = (payload or {}).get("body") or []
    with_posted = by_posted or sort_name == "recently_posted"
    items = [
        _row_to_summary(row["dcm"], with_posted_date=with_posted)
        for row in body if row.get("dcm")
    ]

    return {
        "total": total,
        "countsByDocClass": counts,
        "page": page,
        "limit": limit,
        # 적용된 정렬을 밝힌다 — 기본값이 검색어 유무에 따라 갈리므로(검색어 있으면
        # 적합도순, 없으면 생산일자 최신순) 호출자가 순서의 의미를 오해하지 않게 한다.
        "sort": sort_name,
        "dateBasis": ("posted" if by_posted else "production") if (start_date or end_date) else None,
        # 항목별 URL 대신 템플릿 1개 — 컬렉션이 단일 종류로 강제되므로 응답 내 동일하다
        "sourceUrlTemplate": detail_url("{ntstDcmId}", _kind_for(classes[0])),
        "items": items,
    }


async def _attachment_links(file_id: str) -> dict[str, Any]:
    """상세 HTML이 없는 문서만 공개 파일 목록을 확인한다. 파일 본문은 받지 않는다."""
    try:
        rows = await call_action(FILE_INFO_ACTION, {"fleId": file_id}, ttl=TTL.STATIC)
    except NtsError as exc:
        return {"attachmentError": str(exc.code)}
    files = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or str(row.get("fleId") or file_id) != file_id:
            continue
        serial = str(row.get("fleSn", ""))
        if not serial.isdigit():
            continue
        name = str(row.get("orcFleNm") or "").strip()
        ext = str(row.get("fleXsnNm") or "").strip()
        files.append(drop_empty({
            "fleId": file_id, "fleSn": serial, "downloadUrl": attachment_url(file_id, serial),
            "fileName": f"{name}.{ext}" if name and ext else name, "format": ext,
            "sizeBytes": row.get("fleSz"), "availabilityCheck": "metadata_only",
        }))
    return {"attachments": files} if files else {"attachmentError": "metadata_unavailable"}


async def get_document(
    ntst_dcm_id: str, *, include_full_text: bool = True, body_limit: int | None = None
) -> dict[str, Any]:
    """상세 조회. 문서 종류에 상관없이 액션 하나로 처리된다(01~10·13·14 실측 확인).

    본문이 없으면 ``bodyUnavailable`` 을 표시한다 — 절대 "자료 없음"으로 내리지
    않는다. 문서는 존재하는데 본문만 못 얻은 상황을 부존재로 번역하면 안 된다.
    """
    doc_id = str(ntst_dcm_id or "").strip()
    if not doc_id.isdigit() or len(doc_id) < 6:
        raise NtsError(
            ErrorCode.INVALID_INPUT,
            f"ntstDcmId 형식이 아닙니다: {ntst_dcm_id}",
            hints=["ntstDcmId 는 검색 결과의 ntstDcmId 필드 값(숫자 18자리)입니다."],
        )

    payload = await call_action(
        DETAIL_ACTION,
        {"dcmDVO": {"ntstDcmId": doc_id}},
        referer=f"{NTS_ORIGIN}/qt/USEQTA002P.do?ntstDcmId={doc_id}",
        ttl=TTL.DETAIL,
    )

    if not isinstance(payload, dict) or "dcmDVO" not in payload:
        raise NtsError(ErrorCode.PARSE_ERROR, "국세청 상세 응답에서 문서 정보를 찾지 못했습니다.")
    dvo = payload["dcmDVO"]
    if dvo is not None and not isinstance(dvo, dict):
        raise NtsError(ErrorCode.PARSE_ERROR, "국세청 상세 문서 형식을 확인하지 못했습니다.")
    if not dvo or not dvo.get("ntstDcmId"):
        raise not_found(
            f"ntstDcmId {doc_id} 에 해당하는 문서를 국세법령정보시스템에서 찾지 못했습니다.",
            ["ntstDcmId 가 검색 결과에서 가져온 값인지 확인하세요."],
        )

    requested_id = doc_id
    doc_id = str(dvo["ntstDcmId"])
    doc_class = str(dvo.get("ntstDcmClCd") or "").strip()
    kind = _kind_for(doc_class)
    document_number = strip_highlight(dvo.get("ntstDcmDscmCntn") or dvo.get("dsbdHpnnNo") or "")
    url = detail_url(doc_id, kind)

    # 본문: HWP 원본을 HTML 로 변환해둔 항목
    hwp_list = (payload or {}).get("dcmHwpEditorDVOList") or []
    if not isinstance(hwp_list, list) or any(not isinstance(row, dict) for row in hwp_list):
        raise NtsError(ErrorCode.PARSE_ERROR, "국세청 상세 본문 목록 형식이 잘못되었습니다.")
    html_part = next(
        (x for x in hwp_list if str(x.get("dcmFleTy", "")).lower() == "html"), None
    )
    raw_html = html_part.get("dcmFleByte") if html_part else None
    parsed = parse_body_html(raw_html) if isinstance(raw_html, str) and raw_html else None
    if parsed and (not parsed.text.strip() or re.fullmatch(
        r"(?:결정\s*내용은\s*)?(?:붙임|첨부|별첨)(?:\s*파일)?(?:과\s*같습니다|을?\s*참조|과\s*같음)?[.。]?",
        parsed.text.strip(),
    )):
        parsed = None
    sections = parsed.sections if parsed else {}

    related_laws = list(
        dict.fromkeys(
            name
            for r in (payload or {}).get("dcmRltnStttList") or []
            if (name := str(r.get("ntstTextNm") or "").strip())
        )
    )

    related_documents = [
        strip_highlight(r.get("ntstDcmDscmCntn"))
        for r in ((payload or {}).get("dcmRfrnPrtsList") or [])
        + ((payload or {}).get("dcmQutPrtsList") or [])
        if strip_highlight(r.get("ntstDcmDscmCntn"))
    ]

    matter = dvo.get("ntstDcmMatrCntn")
    keywords = (
        [w.strip() for w in str(matter).replace(",", ";").split(";") if w.strip()]
        if isinstance(matter, str) and matter.strip()
        else None
    )

    def cut(value: str | None) -> str | None:
        return truncate(value, body_limit).text if value else None

    gist = dvo.get("ntstDcmGistCntn")
    gist_text = gist.strip() if isinstance(gist, str) and gist.strip() else None
    answer = dvo.get("ntstDcmCntn")
    answer_text = cut(answer.strip()) if isinstance(answer, str) and answer.strip() else None
    # 결정례는 이 필드에 "결정 내용은 붙임과 같습니다." 만 온다(실측). 본문이 따로
    # 확보됐으면 회신처럼 보이는 상수 문구를 싣지 않는다.
    if answer_text and parsed and _SEE_ATTACHMENT.match(answer_text):
        answer_text = None

    level = authority_for_doc_class(doc_class)
    detail: dict[str, Any] = {
        "domain": _domain_for(doc_class),
        "documentType": DOC_CLASS.get(doc_class) or str(dvo.get("ntstDcmClNm") or ""),
        "documentNumber": document_number,
        "title": strip_highlight(dvo.get("ntstDcmTtl") or ""),
        "taxType": decode_or_none(TAX_TYPE, dvo.get("ntstTlawClCd")),
        "issuingAgency": decode_or_none(ISSUING_AGENCY, dvo.get("ntstDcmSrcsOrgnClCd")),
        "decisionResult": decode_or_none(DECISION_RESULT, dvo.get("ntstDcmDcsClCd")),
        "attributionYear": None if is_blank_code(dvo.get("attrYr")) else str(dvo.get("attrYr")),
        # 사이트 화면 이름 기준: ntstDcmRgtDt=생산일자(회신·결정·선고일), frsRgtDtm=등록일자
        # (시스템 수록일). registrationDate 는 이전부터 생산일자를 담아 온 이름이라 유지한다.
        "registrationDate": format_date(dvo.get("ntstDcmRgtDt")),
        "productionDate": format_date(dvo.get("ntstDcmRgtDt")),
        "postedDate": format_date(dvo.get("frsRgtDtm")),
        "caseKind": decode_or_none(CASE_KIND, dvo.get("ntstLwsClCd")),
        "lowerCaseNumber": None
        if is_blank_code(dvo.get("ntstPrdgHpnnNoCntn"))
        else strip_highlight(dvo.get("ntstPrdgHpnnNoCntn")),
        "disclosure": decode_or_none(DISCLOSURE, dvo.get("stttInfpClCd")),
        "keywords": keywords,
        "summary": gist_text,
        "answer": answer_text,
        "preamble": cut(parsed.preamble) if parsed else None,
        "relatedLaws": related_laws,
        "relatedDocuments": related_documents,
        "authorityLevel": str(level),
        "authorityNote": AUTHORITY_LABEL[level],
        "ntstDcmId": doc_id,
        "sourceUrl": url,
        **({"requestedId": requested_id, "idMismatch": True} if doc_id != requested_id else {}),
        # 자료상태 코드. 도구 층이 정비 상태 표기에 참고한 뒤 응답에서 걷어낸다.
        "materialStatusCode": "03" if str(dvo.get("mateStatClCd") or "").strip() == "03" else None,
    }

    # 파서가 인식한 절을 **전부** 응답에 싣는다. 절 이름을 여기서 다시 열거하면
    # 파서 어휘(_SECTION_PATTERNS)에 절이 추가될 때 응답에서 조용히 빠진다.
    for name, text in sections.items():
        key = "relatedLawsText" if name == "relatedLaws" else name
        detail[key] = cut(text)

    # 절이 하나라도 분해됐으면 fullText 를 싣지 않는다 — 절(+preamble)이 제목 줄을
    # 제외한 본문 전체를 담으므로, 전문을 함께 실으면 같은 본문이 두 번 전달된다.
    if parsed and include_full_text and not parsed.sections:
        attach_full_text(detail, parsed.text, body_limit)

    if not parsed:
        detail["bodyUnavailable"] = True
        fid = str(dvo.get("fleId") or "").strip()
        if fid.isdigit():
            detail["attachmentFileId"] = fid
            detail.update(await _attachment_links(fid))
        detail["bodyUnavailableReason"] = (
            "사용 가능한 HTML 본문이 없습니다. 첨부 정보가 있으면 해당 파일을 확인하세요. "
            "메타데이터만 확인된 상태이며, 본문은 sourceUrl 원문에서 확인해야 합니다."
        )

    return drop_empty(detail)
