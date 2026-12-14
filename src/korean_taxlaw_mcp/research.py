"""tax_research — 세무 상담 근거를 층별로 모아 주는 체인 도구.

실무에서 하나의 쟁점을 검토할 때 보는 순서는 정해져 있다::

    세법 → 시행령 → 시행규칙 → 기본통칙 → 세법집행기준 → 국세청 해석례 → 불복·판례

이 도구는 **그 층들을 모아 오는 일만** 한다. 결론을 내지 않고, 층별로 원문 근거와
출처를 붙여 돌려준다. 법령 본문(법률·시행령·시행규칙)은 이 서버의 범위가 아니다 —
법제처 데이터를 쓰는 korean-law-mcp 가 이미 안정적으로 제공하므로 중복 구현하지
않고, 어떤 조문을 확인해야 하는지만 지목한다.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from .codes import TAX_TYPE, TAX_TYPE_ALIAS
from .domains.documents import INTERPRETATION_CLASSES, search_documents
from .domains.guidance import (
    EXECUTION_STANDARD_BOOKS,
    get_basic_rulings,
    get_execution_standards,
    list_basic_ruling_laws,
    normalize_article,
    resolve_execution_book,
)
from .model import AuthorityLevel
from .payload import drop_empty

DISCLAIMER = (
    "법률적 판단은 제공하지 않습니다. 원문·근거별 효력과 적용시점을 확인하세요."
)

#: 조사·어미를 걷어내고 핵심 낱말만 남긴다. 사이트 검색은 공백=AND 라 과하면 0건이 된다.
_STOPWORDS = {
    "경우", "여부", "관련", "관하여", "대하여", "대해", "검토", "검토해줘", "알려줘",
    "하는지", "있는지", "되는지", "인지", "무엇", "어떻게", "어떤", "그리고", "또는", "및",
    "해당", "이런", "저런", "위의", "아래", "합니다", "하나요", "인가요", "발생하는지",
}
_PARTICLE = re.compile(r"(을|를|이|가|은|는|에|의|와|과|으로|로|에서|에게|부터|까지|보다|처럼|만|도)$")
#: 조사처럼 보이지만 낱말의 일부인 끝소리. 이걸 조사로 떼면 세법 용어가 망가진다 —
#: "시가"→"시", "양도"→"양", "한도"→"한", "초과"→"초" 가 되어 검색어에서 통째로 빠졌다.
_NOUN_ENDINGS = (
    "시가", "대가", "평가", "원가", "증가", "추가", "인가", "허가", "국가", "고가", "저가",
    "단가", "정가", "주가", "지가", "감정가", "공시가", "분양가", "취득가", "거래가", "전문가",
    "양도", "한도", "용도", "제도", "연도", "매도", "인도", "정도", "별도",
    "근로", "도로", "경로", "초과", "결과", "효과", "성과", "부과",
    "차이", "미만", "합의", "결의", "이의", "동의", "협의", "심의", "명의", "고의", "정의",
)
#: 자동 추출 검색어의 상한. 낱말을 모두 AND 로 걸기 때문에 너무 많으면 0건이 된다.
_AUTO_KEYWORD_LIMIT = 6
#: 결과가 이보다 적으면 조건을 풀어 더 찾는다.
_ENOUGH = 3
#: 층마다 원본에서 넉넉히 받아(반환 건수의 4배, 최대 30건) 그 안에서 고른다. 원본의
#: 적합도는 낱말을 형태소로 쪼개 매겨서, 검색어가 제목·요지에 그대로 든 문서가 뒤로
#: 밀리곤 한다(실측: "자녀세액공제 연령" 의 1위가 상속세 예규).
_OVERFETCH = 4
_OVERFETCH_MAX = 30
_PUNCT = re.compile(r"[「」『』（）()\[\]{}<>,.?!·:;\"'~]")
_LAW_REF = re.compile(
    r"(?:「([^」]{2,40})」|([가-힣]{2,20}(?:법|법률|규정|특례제한법)))\s*(제\s*\d+조(?:의\s*\d+)?)?"
)


def _infer_tax_types(question: str, explicit: str | None) -> tuple[list[str], list[str]]:
    """질문에서 세목을 추정한다. 별칭이 여럿 걸리면 등장 순서가 이른 쪽을 앞세운다."""
    codes: list[str] = []
    if explicit:
        code = explicit if explicit in TAX_TYPE else TAX_TYPE_ALIAS.get(explicit.replace(" ", ""))
        if code:
            codes.append(code)
    if not codes:
        hits: list[tuple[int, str]] = []
        for alias, code in TAX_TYPE_ALIAS.items():
            if len(alias) < 2:
                continue
            at = question.find(alias)
            if at >= 0:
                hits.append((at, code))
        hits.sort()
        for _at, code in hits:
            if code not in codes:
                codes.append(code)
    top = codes[:2]
    return top, [TAX_TYPE[c] for c in top if c in TAX_TYPE]


def _extract_law_refs(question: str) -> list[dict[str, str]]:
    """질문에서 법령·조문 표현을 뽑는다. 없으면 빈 목록."""
    out: list[dict[str, str]] = []
    for m in _LAW_REF.finditer(question):
        law_name = (m.group(1) or m.group(2) or "").strip()
        if not law_name:
            continue
        entry: dict[str, str] = {"lawName": law_name}
        if m.group(3):
            entry["article"] = re.sub(r"\s+", "", m.group(3))
        if entry not in out:
            out.append(entry)
    return out


def _strip_particle(word: str) -> str:
    """낱말 끝의 조사를 뗀다. 떼고 남는 것이 낱말이 아니면 그대로 둔다."""
    if len(word) <= 2 or word.endswith(_NOUN_ENDINGS):
        return word
    stripped = _PARTICLE.sub("", word)
    return stripped if len(stripped) >= 2 else word


def _keywords(question: str, limit: int | None = _AUTO_KEYWORD_LIMIT) -> list[str]:
    """질문에서 검색어를 뽑는다. 질문의 **뒤쪽 낱말까지** 본다.

    이전에는 앞의 3개만 썼다. "특수관계인 간 부동산 저가양수 시 시가 산정" 에서 정작
    쟁점인 "시가"가 넷째 이후라 검색에서 빠졌다.
    """
    out: list[str] = []
    for word in _PUNCT.sub(" ", question).split():
        w = _strip_particle(word.strip())
        if len(w) < 2 or w in _STOPWORDS or w.isdigit():
            continue
        if w not in out:
            out.append(w)
    return _select_keywords(out, limit)


def _select_keywords(out: list[str], limit: int | None) -> list[str]:
    if limit is not None and len(out) > limit:
        # 긴 복합어를 우선하되 실제 요청에서는 원래의 어순을 유지한다.
        chosen = set(sorted(out, key=len, reverse=True)[:limit])
        return [w for w in out if w in chosen]
    return out


def _clean_keywords(keywords: list[str] | None) -> list[str]:
    """호출자가 직접 준 검색어. 조사 제거 같은 가공을 하지 않는다."""
    out: list[str] = []
    for raw in keywords or []:
        word = str(raw).strip()
        if word and word not in out:
            out.append(word)
    return out


def _search_plan(terms: list[str]) -> list[tuple[str, str, str]]:
    """검색 시도 순서 ``(검색어, match, 설명)``. 앞 시도에서 충분히 찾으면 뒤는 돌지 않는다.

    1. 전체 낱말 AND — 가장 좁고 정확하다.
    2. 앞의 3개 AND — 낱말이 많아 0건일 때. 호출자가 준 검색어는 중요한 순서라고 본다.
    3. 전체 낱말 OR(적합도순) — 여러 낱말이 함께 든 문서가 위로 온다.
    """
    if not terms:
        return []
    plan = [(" ".join(terms), "all", "전체 검색어 AND")]
    if len(terms) > 3:
        plan.append((" ".join(terms[:3]), "all", "앞의 3개 검색어 AND"))
    if len(terms) > 1:
        plan.append((" ".join(terms), "any", "검색어 중 하나 이상(OR, 적합도순)"))
    return plan


def _pick_guidance_target(
    pool: list[str], law_refs: list[dict[str, str]], tax_type_names: list[str]
) -> str | None:
    """통칙·집행기준 대상 후보 중 질문과 가장 가까운 것을 고른다. 못 고르면 None."""

    def norm(s: str) -> str:
        return re.sub(r"[\s「」]|및|의", "", s)

    for ref in law_refs:
        needle = norm(ref["lawName"])
        hit = next((p for p in pool if norm(p) == needle), None) or next(
            (p for p in pool if needle in norm(p) or norm(p) in needle), None
        )
        if hit:
            return hit
    for name in tax_type_names:
        needle = norm(name)
        hit = next((p for p in pool if needle in norm(p)), None)
        if hit:
            return hit
        # 세목명과 법령명이 다른 경우(상속증여세 ↔ 상속세 및 증여세법) 부분 대조
        stem = needle.rstrip("세")
        hit = next((p for p in pool if stem and stem in norm(p)), None)
        if hit:
            return hit
    return None


def _layer(name: str, level: AuthorityLevel, **extra: Any) -> dict[str, Any]:
    # authorityNote(층위 설명문)는 층마다 반복하지 않는다 — authorityLevel 로 충분하다.
    return {
        "layer": name,
        "authorityLevel": str(level),
        **extra,
    }


def _keyword_hits(item: dict[str, Any], terms: list[str]) -> int:
    """검색어 가운데 제목·요지에 **그대로** 들어 있는 낱말 수."""
    text = f"{item.get('title', '')} {item.get('summary', '')}"
    return sum(1 for term in terms if term in text)


def _rank_guidance(items: list[dict[str, Any]], terms: list[str], limit: int) -> tuple[list[dict[str, Any]], str]:
    """통칙·집행기준 조항을 검색어로 고른다 — 받아 둔 목록 위에서 하므로 원본 호출이 없다.

    모든 낱말이 든 조항이 있으면 그것만, 없으면 낱말이 많이 든 순서로 돌려준다.
    """
    if not terms:
        return items[:limit], "검색어 없음 — 앞에서부터"

    def score(item: dict[str, Any]) -> int:
        haystack = item["title"] + " " + item.get("text", "")
        return sum(1 for term in terms if term in haystack)

    scored = [(score(item), index, item) for index, item in enumerate(items)]
    full = [item for hits, _i, item in scored if hits == len(terms)]
    if full:
        return full[:limit], "전체 검색어 포함"
    partial = sorted((entry for entry in scored if entry[0] > 0), key=lambda e: (-e[0], e[1]))
    return [item for _h, _i, item in partial[:limit]], "검색어 일부 포함(많이 든 순)"


async def tax_research(
    *,
    question: str,
    tax_type: str | None = None,
    law: str | None = None,
    article: str | None = None,
    keywords: list[str] | None = None,
    limit_per_layer: int = 5,
    include_guidance: bool = True,
    relax: bool = True,
    sources: list[str] | None = None,
) -> dict[str, Any]:
    codes, names = _infer_tax_types(question, tax_type)
    # 세목 필터는 **사용자가 명시했을 때만** 적용한다. 질문에서 추정한 세목을 필터로
    # 강제하면 거짓 부정이 난다: '상속' 은 상속증여세(308)로 추정되지만 공동상속주택
    # 관련 예규는 세목이 양도소득세(307)로 분류돼 있어 308 필터에 걸러진다.
    # 법적 근거 조사에서 누락은 잡음보다 위험하다.
    filter_codes = codes if tax_type else []
    # 검색어는 호출자가 준 것을 우선한다. 쟁점을 법률용어로 옮기는 일은 질문을 이해하는
    # 쪽이 더 잘한다 — 여기서의 자동 추출은 낱말 자르기일 뿐이다.
    explicit_keywords = _clean_keywords(keywords)
    candidates = [] if explicit_keywords else _keywords(question, None)
    keywords = explicit_keywords or _select_keywords(candidates, _AUTO_KEYWORD_LIMIT)
    omitted = [w for w in candidates if w not in keywords]
    law_refs = (
        [{"lawName": law, **({"article": article} if article else {})}] if law else _extract_law_refs(question)
    )
    base_query = " ".join(keywords)
    layers: list[dict[str, Any]] = []

    # 1) 법령 층 — 이 서버가 다루지 않는다는 사실을 **한 층으로** 남긴다.
    #    법률·시행령·시행규칙을 세 층으로 반복하면 같은 안내문이 세 번 실린다.
    targets = ", ".join(f"{r['lawName']} {r.get('article', '')}".strip() for r in law_refs)
    layers.append(
        _layer(
            "법률·시행령·시행규칙", AuthorityLevel.STATUTE,
            provider="external", status="not_covered",
            message=(
                "법령 본문은 korean-law-mcp(get_law_text / search_law)로 확인하세요."
                + (f" 확인 대상: {targets}" if targets else "")
            ),
            # 조문만 읽으면 놓치는 것: 개정 조문의 적용 시기와 과세기간별 특례는 부칙에 있다.
            # 이 서버는 부칙을 다루지 않으므로 확인할 호출만 넘긴다.
            followUp=[
                {
                    "provider": "korean-law-mcp", "tool": "get_law_text",
                    "arguments": {"lawName": r["lawName"], "jo": "부칙"},
                    "reason": (
                        f"{r['lawName']} {r.get('article', '')}".strip()
                        + " 의 적용례·경과조치·과세기간별 특례는 부칙에 있습니다. "
                        "본문 조문만으로 적용 시점을 단정하지 마세요."
                    ),
                }
                for r in law_refs[:2]
            ] or None,
        )
    )

    # 2) 기본통칙 / 세법집행기준 — 법령명이 필요하므로 추정된 대상이 있을 때만
    if include_guidance:
        ruling_laws: list[str] | None = []
        if law_refs or names:
            try:
                ruling_laws = [x["ntstNm"] for x in await list_basic_ruling_laws()]
            except Exception as exc:
                layers.append(_layer("기본통칙", AuthorityLevel.NTS_GUIDANCE, provider="NTS",
                                     status="error", message=str(exc)))
                ruling_laws = None
        for kind, layer_name in (("basic_ruling", "기본통칙"), ("execution_standard", "세법집행기준")):
            pool = ruling_laws if kind == "basic_ruling" else [b["ntstNm"] for b in EXECUTION_STANDARD_BOOKS]
            if pool is None:
                continue
            target = None
            if kind == "execution_standard":
                # 집행기준은 세목 단위 발간물이라 법령명과 이름이 다르다(법인세법 → 법인세 집행기준)
                for ref in law_refs:
                    book = resolve_execution_book(ref["lawName"], ref.get("article"))
                    if book:
                        target = book["ntstNm"]
                        break
            target = target or _pick_guidance_target(pool, law_refs, names)
            if not target:
                layers.append(
                    _layer(
                        layer_name, AuthorityLevel.NTS_GUIDANCE, provider="NTS", status="not_covered",
                        message="대상 법령 미특정 — law 파라미터로 법령명을 지정하면 조회합니다.",
                    )
                )
                continue
            # 조문이 특정됐으면 그 조문에 딸린 조항을 먼저 본다 — 조항번호의 첫 마디가
            # 법 조문 번호다("94-0…2" 는 제94조 관련).
            cited_article = next((r["article"] for r in law_refs if r.get("article")), "")
            wanted_article = normalize_article(cited_article)
            try:
                fetch = get_basic_rulings if kind == "basic_ruling" else get_execution_standards
                full = await fetch(law_name=target, limit=None)
                pool_items = full["items"]
                by_article = [
                    i for i in pool_items
                    if wanted_article and i.get("number", "").split("-")[0] == wanted_article
                ]
                if by_article:
                    picked, how = by_article[:limit_per_layer], f"{cited_article.strip()} 관련 조항"
                    matched = len(by_article)
                else:
                    picked, how = _rank_guidance(pool_items, keywords, limit_per_layer)
                    matched = len(picked)
                layers.append(
                    _layer(
                        layer_name, AuthorityLevel.NTS_GUIDANCE, provider="NTS",
                        status="found" if picked else "empty",
                        target=f"{full['lawName']} {full['revisionYear']}",
                        selectedBy=how if picked else None,
                        matched=matched, totalInSource=len(pool_items), items=picked,
                        note=(
                            "목차만 제공. 본문은 get_tax_guidance(kind='execution_standard', "
                            f"law_name='{full['lawName']}', revision_year='{full['revisionYear']}', item_id=…)"
                            if kind == "execution_standard" and picked else None
                        ),
                    )
                )
            except Exception as exc:
                layers.append(
                    _layer(layer_name, AuthorityLevel.NTS_GUIDANCE, provider="NTS",
                           status="error", message=str(exc))
                )

    # 3~4) 국세청 해석례 + 불복 결정례 + 판례
    available = {
        "interpretation": ("국세청 해석례", list(INTERPRETATION_CLASSES), AuthorityLevel.NTS_RULING),
        "decision": ("불복 결정례(적부·이의·심사·심판)", ["05", "06", "07", "08"], AuthorityLevel.ADJUDICATION),
        "court": ("법원 판례·헌재 결정", ["09", "10"], AuthorityLevel.COURT_CASE),
    }
    plan = [entry for name, entry in available.items() if sources is None or name in sources]

    attempts = _search_plan(keywords)
    if not relax:
        attempts = attempts[:1]
    enough = min(_ENOUGH, limit_per_layer)

    async def run(classes: list[str]) -> dict[str, Any]:
        """한 층을 좁은 조건부터 찾고, 모자라면 조건을 풀어 채운다."""
        if not attempts:
            found = await search_documents(
                doc_classes=classes, tax_type_codes=filter_codes,
                limit=limit_per_layer, sort="latest",
            )
            return {**found, "searches": [{"query": "", "sort": "latest", "total": found["total"]}]}

        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        searches: list[dict[str, Any]] = []
        template: str | None = None
        first_total = 0
        for position, (query, match, label) in enumerate(attempts):
            found = await search_documents(
                doc_classes=classes, query=query, match=match,
                tax_type_codes=filter_codes, sort="relevance",
                limit=min(_OVERFETCH_MAX, limit_per_layer * _OVERFETCH),
            )
            template = template or found.get("sourceUrlTemplate")
            if position == 0:
                first_total = found["total"]
            added = 0
            # 원본 적합도 순서를 바탕으로, 검색어가 제목·요지에 그대로 든 문서를 앞에 둔다
            # (안정 정렬 — 같은 점수면 원본 순서 그대로).
            ranked = sorted(found["items"], key=lambda i: -_keyword_hits(i, keywords))
            for item in ranked:
                doc_id = item.get("ntstDcmId")
                if doc_id in seen or len(items) >= limit_per_layer:
                    continue
                seen.add(doc_id)
                # 조건을 푼 뒤에 들어온 항목은 표시한다 — 첫 조건에 맞은 것과 무게가 다르다
                items.append(item if position == 0 else {**item, "matchedBy": label})
                added += 1
            searches.append({"query": query, "match": match, "total": found["total"], "added": added})
            if len(items) >= enough:
                break
        return {
            "items": items, "total": first_total, "searches": searches,
            "sourceUrlTemplate": template,
            "relaxed": len(searches) > 1 and any(s["added"] for s in searches[1:]),
        }

    results = await asyncio.gather(*(run(c) for _n, c, _l in plan), return_exceptions=True)
    for (layer_name, _classes, level), result in zip(plan, results, strict=True):
        if isinstance(result, BaseException):
            layers.append(
                _layer(layer_name, level, provider="NTS", status="error",
                       query=base_query, message=str(result))
            )
            continue
        searches = result["searches"]
        layers.append(
            _layer(
                layer_name, level, provider="NTS",
                status="found" if result["items"] else "empty",
                query=base_query, total=result["total"], returned=len(result["items"]),
                strictTotal=result["total"] if len(searches) > 1 else None,
                maintenanceCheck={"checked": False, "followUp": "get_tax_document(ntst_dcm_id=…)"}
                if level == AuthorityLevel.NTS_RULING and result["items"] else None,
                # 조건을 풀어 다시 찾았으면 무엇으로 찾았는지 밝힌다. 한 번에 끝났으면 생략.
                searches=searches if len(searches) > 1 else None,
                relaxed=True if result.get("relaxed") else None,
                # 항목에는 URL 이 없으므로 층에 템플릿을 한 번 싣는다
                sourceUrlTemplate=result.get("sourceUrlTemplate"),
                items=result["items"],
            )
        )

    extracted: dict[str, Any] = {
        "taxTypeCodes": codes,
        "taxTypeNames": names,
        "keywords": keywords,
        "keywordSource": "caller" if explicit_keywords else "auto",
        "omittedKeywords": omitted, "allowRelaxation": relax,
        "lawReferences": law_refs,
    }
    if sources:
        extracted["sources"] = [name for name in available if name in sources]
    if filter_codes:
        extracted["taxTypeFilterApplied"] = filter_codes
    else:
        # 추정 세목을 필터로 강제하지 않았다는 사실만 짧게 알린다
        extracted["taxTypeNote"] = "세목 필터 미적용 — taxTypeCodes 는 참고용 추정치."

    return {
        "question": question,
        "extracted": drop_empty(extracted),
        "layers": layers,
        "disclaimer": DISCLAIMER,
    }
