# 사용 가이드

## 국세와 지방세 구분

두 출처는 문서 체계와 근거 유형이 다르므로 별도 도구로 조회합니다.

| 구분 | 대표 세목 | 문서번호 예 |
|---|---|---|
| 국세 | 양도소득세, 법인세, 부가가치세, 소득세, 상속·증여세 | `서면-2026-법규재산-0119` |
| 지방세 | 취득세, 등록면허세, 재산세, 자동차세, 주민세, 지방소득세 | `부동산세제과-1794(2026.6.9.)호`, `서울세제-4822` |

`search_taxlaw`와 `tax_research`는 국세청 자료만 찾습니다. 질문에 지방세 세목이 있으면 응답의
`localTax`에 그 세목과 지방세 도구 이름을 적어 줍니다. 두 원천을 한 번에 합쳐 찾지는 않습니다.
문서번호 체계가 달라 같은 문서가 양쪽에 함께 실린 경우를 찾지 못했기 때문입니다
([조사 결과](INVESTIGATION.md)).

## 도구 선택

| 하고 싶은 일 | 도구 |
|---|---|
| 국세 문서번호로 정확히 찾기 | `lookup_tax_document` |
| 국세청 세법해석례 검색 | `search_tax_interpretations` |
| 국세 판례·결정례 검색 | `search_tax_decisions` |
| 검색 결과에서 선택한 국세 문서 본문 조회 | `get_tax_document` |
| 기본통칙·집행기준·고시·훈령 검색 | `search_tax_guidance` |
| 기본통칙·집행기준의 특정 조항 조회 | `get_tax_guidance` |
| 고시·훈령의 발령 연혁과 시점별 발령본 | `get_tax_guidance(kind="notice"\|"directive", item_id=…)` |
| 고시이자율·세율·가산세 요약표 | `get_tax_guidance(kind="summary_table", title="당좌대출")` |
| 법령 서식·별표 검색 | `search_tax_forms` |
| 국세 전체 영역 통합 검색 | `search_taxlaw` |
| 질문과 관련된 근거를 층위별로 수집 | `tax_research` |
| 인용한 문서번호·사건번호를 한 번에 원본과 대조 | `verify_tax_citations` |
| 세법해석정비(삭제·유지 사례) 목록 검색 | `search_tax_interpretations(type="maintenance")` |
| 지방세 유권해석 검색 | `search_local_tax_interpretations` |
| 자치단체 질의회신 검색 | `search_local_tax_interpretations(type="local_gov")` |
| 지방세 시가표준액 게시 자료 | `search_tax_guidance(kind="local_standard_price")` |
| 지방세 심판·감사·법원·헌재 결정례 검색 | `search_local_tax_decisions` |
| 지방세 문서번호로 본문 조회 | `lookup_local_tax_document` |

문서번호를 알고 있다면 `lookup_tax_document` 또는 `lookup_local_tax_document`부터
사용하세요. 키워드 검색보다 빠르고 정확합니다.

## 필요한 정보만 받기

기존 호출은 그대로 사용할 수 있습니다. 제목이나 번호만 필요한 경우에만 요지를 생략하세요.
관련성 판단에 요지가 필요하다면 처음부터 기본 검색을 쓰는 편이 유리합니다.

| 목적 | 호출 예시 | 반환 범위 |
|---|---|---|
| 최신 심판례 목록 | `search_tax_decisions(query="명의신탁", type="tribunal", sort="latest", limit=5, brief=true)` | 순서·번호·제목·일자·ID 유지 |
| 회신과 사실관계 | `lookup_tax_document(document_number="서면-2026-법규재산-0119", sections=["facts"])` | 요지·회신·결론에 사실관계 추가 |
| 목차 탐색 | `search_tax_guidance(kind="basic_ruling", law_name="법인세법", brief=true)` | 본문까지 검색하되 목록에서 본문 생략 |
| 두 자료 유형 조사 | `tax_research(question="주식 명의신탁 증여세", sources=["interpretation","decision"], include_guidance=false, limit_per_layer=3)` | 국세청 해석례와 불복 결정례를 각각 최대 3건 |
| 인용 일자 확인 | `verify_tax_citations(text="조심2026지0370(2026.11.19.)", brief=true)` | 요지 생략. 문서 식별자·일자 판정·원문 링크 유지 |

- `brief`는 `search_tax_interpretations`, `search_tax_decisions`, `search_tax_guidance`의 목록에서
  `summary`와 `text`를 생략합니다. 번호를 지정해 단건 조회로 전환되면 `compact`를 사용합니다.
  정비·공개 범위·첨부 경고는 유지됩니다. 통칙 목차에서 선택한 조항은 `kind`, `law_name`,
  `revision_year`와 `item_id`를 `get_tax_guidance`에 전달하면 같은 판에서 확인할 수 있습니다.
  번호를 이미 알면 `get_tax_guidance`로 바로 조회하세요.
- 국세 `lookup_tax_document`와 `get_tax_document`는 기본이 `detail="full"`입니다.
  `sections`를 지정하면 `detail`보다 우선해 `compact`에 해당 절만 추가합니다.
  선택 가능한 값은 `facts`, `question`, `issue`, `claimantView`, `agencyView`, `reasoning`,
  `relatedLawsText`, `preamble`입니다. `missingSections`는 추출하지 못한 절을 뜻합니다.
  절이 없는 판례 등은 `sections`를 빼고 `detail="full"`, `include_full_text=true`로 확인하세요.
  `body_limit`은 절별 글자 한도입니다. 응답 전체 토큰 수의 상한은 아닙니다.
- `tax_research.sources`는 국세 문서 유형을 선택합니다. `interpretation`은 해석례,
  `decision`은 적부·이의·심사·심판, `court`는 법원·헌재입니다. 생략하면 세 유형을 모두 조회합니다.
  `include_guidance`가 기본통칙·집행기준을 별도로 제어합니다. 법령 층에는 여전히 외부 조회 안내가 남습니다.
- `verify_tax_citations(brief=true)`는 지방세의 번호가 일치하고 목록에 날짜·제목·ID·주소가 있으면
  `resolvedBy="olta_list"`로 표시합니다. 날짜가 없거나 인용과 다르면 상세도 조회합니다.
  요지와 원문이 필요한 경우에는 기본 대조 결과와 상세 조회를 사용하세요.

[설계 판단과 질문별 측정 결과](MCP_EFFICIENCY.md)를 참고하세요.

## 문서번호 조회 원칙

띄어쓰기와 구분자 등 표기 차이는 정규화하지만, 일부만 일치하는 문서를 정답으로 반환하지 않습니다.

```text
정확히 일치        → found: true, exactMatch: true
같은 번호가 여러 건 → AMBIGUOUS_DOCUMENT_NUMBER
일치하는 문서 없음 → NOT_FOUND
비슷한 문서        → similarDocuments에만 표시
```

예를 들어 `법규재산-0119`처럼 일부만 입력하면 유사 문서를 안내할 수는 있지만 요청한 문서로
단정하지 않습니다. 구형 문서번호가 여러 문서에 재사용된 경우에는 `context_query`에 문서
주제의 핵심어를 넣거나, 후보의 `ntstDcmId`를 `get_tax_document`에 전달해 대상을 지정합니다.
최종 응답의 문서번호는 원본 표기를 따릅니다. 기관을 생략한 표기는 정비 목록의 별칭으로
찾습니다. 기관을 명시했는데 다른 기관의 번호만 발견되면 `agencyMismatch: true`와
`similarDocuments`로 알립니다.

사건번호는 띄어쓰기·하이픈·0 채움이 달라도 같은 번호로 봅니다. `조심 2026중1304`,
`조심2026중1304`, `조심 2026중 1304`, `조심-2026-중-1304`는 모두 같은 조회이고,
`조심2025서02155`는 원본 표기인 `조심-2025-서-2155`로 찾습니다.

`search_taxlaw`도 문서번호가 중복되면 같은 오류와 후보 목록을 반환합니다.
`법인46012-1784 퇴직금`처럼 번호 뒤에 주제를 붙여 구분할 수 있습니다.

검색에서 이미 여러 건이 나온 번호는 `lookup_tax_document`의 `candidates`와 `candidateCount`에
검색 후보를 담습니다. 정비 목록에서만 추가로 찾은 문서는 `maintenanceCandidates`에 담고
합계는 `totalCandidateCount`로 표시합니다. 통합검색에서 `maintenanceListChecked: false`가
보이면 정비 이력까지 확인하려면 단건 조회나 인용 대조를 사용하세요.

유일성 확인은 다음 페이지까지 진행합니다. 검색어별 최대 10페이지(번호 검색 300건,
문맥 검색 1,000건)를 넘으면 `LOOKUP_INCOMPLETE`로 알리며 정답이나 부존재를 확정하지 않습니다.
이때는 검색 도구에서 후보를 확인한 뒤 `get_tax_document`에 `ntstDcmId`를 전달하세요.

## 세법해석정비 — 삭제·유지된 예규

국세청은 서로 충돌하거나 상급 해석으로 바뀐 예규를 정리해
[세법해석정비](https://taxlaw.nts.go.kr/qt/USEQTE001M.do) 목록으로 공개합니다. 삭제된
사례는 일반 검색에서 빠지지만 문서 자체는 남아 있어, 본문만 보면 폐기된 해석을 현행
근거로 쓰게 됩니다. 그래서 해석례를 조회하면 이 목록과 대조한 결과를 함께 돌려줍니다.

| `maintenance.status` | 의미 |
|---|---|
| `deleted` | 정비로 삭제된 사례. 현행 근거로 쓰지 말고 `maintainedCases`(유지사례)를 확인 |
| `deletion_scheduled` | 삭제 예정으로 공고된 사례 |
| `maintained` | 정비에서 유지하기로 한 사례. 함께 삭제된 사례는 `deletedCases` |
| `not_listed` | 목록에 없음. **유효성 보증이 아님** — 근거 법령의 개정 여부는 따로 확인 |
| `unknown` | 목록을 받지 못해 확인하지 못함. '정비되지 않았다'는 뜻이 아님 |

- `lookup_tax_document`·`get_tax_document`는 문서의 `maintenance`에 정비 사유, 등록일,
  짝이 되는 삭제·유지 사례의 문서번호와 `ntstDcmId`를 담습니다.
- 삭제된 예규는 검색 색인에 없어도 정비 목록의 문서 ID로 본문을 엽니다
  (`resolvedBy: "maintenance_list"`). '없는 문서'로 답하지 않습니다.
- `search_tax_interpretations` 결과에는 목록에 있는 항목에만 `maintenanceStatus`가 붙고,
  대조를 했는지는 `maintenanceCheck.checked`로 알 수 있습니다.
- 목록 자체를 찾으려면 `search_tax_interpretations(type="maintenance", query="상시근로자 법인전환")`
  처럼 주제어나 문서번호로 검색합니다.
- 갱신이 실패하면 마지막 정상 목록을 사용합니다. `listStale`, `lastSuccessfulFetch`(유닉스 초),
  `refreshError`를 함께 확인하세요. 오래되거나 불완전한 목록에서 일치 항목이 없으면
  `unknown`입니다. 이런 목록으로 정비 검색이 0건이면 `[UPSTREAM_ERROR]`를 반환합니다.
- 일반 통합검색과 `tax_research`의 해석례에 `maintenanceCheck.checked: false`가 있으면
  `get_tax_document(ntst_dcm_id=…)`로 정비 상태를 확인하세요.

지방세 자료에는 이 목록이 없으므로 지방세 응답에는 정비 상태를 붙이지 않습니다.

## 인용 대조

`verify_tax_citations`는 의견서·답변 초안에 적힌 문서번호·사건번호가 실제로 있는지를 한
번에 확인합니다. `citations`에 번호 목록을 주거나 `text`에 문단을 그대로 넣습니다.

```text
verify_tax_citations(text="서면-2021-법령해석법인-1922(2021.6.16.) 및 조심 2026중1304 참조")
```

항목마다 다음을 따로 답합니다.

| 필드 | 값 |
|---|---|
| `existence` | `confirmed` 원본에서 확인 · `not_found` 찾지 못함 · `ambiguous` 같은 번호가 여러 건 · `unverified` 번호 형식 오류 또는 원천 조회 실패 |
| `dateCheck` | `match` · `mismatch`(적힌 일자와 문서 일자가 다름) · `not_cited`(일자를 적지 않음) · `unverified` |
| `maintenance` | 위 표의 정비 상태. 지방세 문서는 `not_applicable` |
| `contentCheck` | 실재를 확인한 문서에도 `not_checked` |
| `inputIndex` · `offset` | 목록의 위치 또는 문단에서 번호가 시작하는 문자 위치. 둘 다 0부터 시작 |

- **문서가 실재한다는 것과 인용이 옳다는 것은 다릅니다.** 이 도구는 그 문서가 인용한
  취지를 뒷받침하는지 읽지 않습니다. `contentCheck`가 `not_checked`인 이유입니다.
- `not_found`와 `unverified`를 구분합니다. 원본 조회가 실패한 건은 '없는 문서'가 아니라
  `unverified`로 남깁니다.
- 같은 번호가 반복돼도 입력 순서와 일자별 판정을 유지합니다. 연도가 없는 번호는
  검색 결과와 정비 목록을 문서 ID로 합친 뒤 생산일자가 일치하는 후보를 찾습니다.
  일련번호가 허용 자릿수를 넘으면 번호 전체를 보존하고 `unverified`로 남깁니다.
- 한 번에 10건까지 대조하고 나머지는 `skipped`에 번호를 적어 돌려줍니다.
- 「소득세법」 제59조의2 같은 조문 인용은 대조하지 않고 `lawCitations`에 모아
  korean-law-mcp로 확인하도록 넘깁니다.
- 국세청에 없는 심판례·판례에는 아래의 `alternateSource`가 함께 붙습니다.

## 국세청에 없는 심판례·판례

국세청은 조세심판원 결정을 결정일보다 늦게 수록하고, 법원 판례도 전부 싣지 않습니다.
사건번호 형식의 조회가 `NOT_FOUND`이면 오류의 `detail`에 다음이 들어갑니다.

- `alternateSource`: 법제처 자료에서 다시 찾을 호출(`provider`, `tool`, `arguments`).
  심판례는 `search_decisions(domain="tax_tribunal", query="조심 2026중1304")`로 다시 찾습니다.
  지방세 심판례는 `조심 2026지0370`처럼 앞자리 0을 유지합니다. 짧은 일련번호는
  `queryVariants`의 4자리 표기도 확인하세요. 결과의 청구번호 전체를 대조해야 합니다.
  판례·헌재 결정은 `options.caseNumber`에 사건번호를 넣은 형태입니다.
- `coverage.latestProductionDate`: 국세청이 수록한 가장 최근 심판 결정일. 찾는 결정이 이
  날짜보다 뒤라면 아직 수록되지 않았을 가능성이 큽니다.

이 서버는 법제처 자료를 직접 조회하지 않습니다. 대신 조회에 필요한 인수를 그대로 넘겨
주며, 그쪽에서 확인한 문서는 출처를 법제처로 적어야 합니다. 예규에는 대체 원천이 없으므로
`alternateSource`를 붙이지 않습니다.

## 날짜와 정렬

원본에는 날짜가 두 가지 있고 서로 수개월씩 차이 날 수 있습니다.

| 날짜 | 의미 | 응답 필드 |
|---|---|---|
| 생산일자 | 회신일·결정일·선고일 | `registrationDate`(상세에서는 `productionDate`도 같은 값) |
| 등록일자 | 국세법령정보시스템에 수록된 날 | `postedDate` |

- `date_from`/`date_to`는 기본이 생산일자 기준입니다. 수록일로 거르려면
  `date_basis="posted"`를 줍니다. 적용한 기준은 응답의 `dateBasis`에 적힙니다.
- `sort`는 `relevance`(적합도) · `latest`(생산일자 최신) · `oldest` ·
  `recently_posted`(최근 수록) 중에서 고릅니다. 생략하면 검색어가 있을 때 적합도순,
  없을 때 최신순이며, 실제 적용한 정렬은 응답의 `sort`에 적힙니다.
- "최근 올라온 심판례"는 `sort="recently_posted"`, "최근 결정된 심판례"는
  `sort="latest"`입니다.
- 지방세 검색은 원천이 제공하는 `relevance`(기본, 정확도순)와 `latest`(최신순) 두 가지를
  지원합니다. 지방세 원천에는 생산일자·등록일자 구분이 없어 `date_basis`와
  `recently_posted`는 없습니다. 여러 자료 종류를 함께 최신순으로 찾으면 종류별 결과를
  날짜순으로 합친 뒤 전체 목록에서 요청한 페이지를 자릅니다. 날짜가 같으면 자료 종류
  순서와 원천의 표시 순서를 유지합니다. 뒤쪽 페이지일수록 요청 횟수가 늘어납니다.

## 기본통칙·집행기준 조항 조회

- 목록은 전체 건수(`total`)를 밝히고 `page`/`limit`으로 끝까지 넘길 수 있습니다
  (법인세법 기본통칙은 551건). `hasMore`가 `true`이면 다음 쪽이 있습니다.
- `search_tax_guidance`의 `article`에 조문(`제52조`, `59의2`)을 주면 그 조문에 딸린 조항만
  고릅니다. `query`에는 조항번호(`52-0-1`)나 공백으로 나눈 낱말을 넣을 수 있으며 낱말은
  모두 포함된 조항만 남습니다.
- `get_tax_guidance`는 `number`(조항번호), `title`(조항명 일부), `item_id` 중 하나로 한 건을
  돌려줍니다. 조항명이 여러 건에 걸리면 첫 건을 주고 나머지를 `otherMatches`로 알립니다.
- 집행기준은 `law_name`에 법령명을 줘도 해당 발간물을 찾습니다(`법인세법` → 법인세 집행기준,
  `상속세 및 증여세법` → 상속증여세 집행기준). 소득세법은 종합소득세·양도소득세 집행기준
  두 권으로 나뉘어 있어 `article`이나 `number`로 조문을 알려 주어야 합니다(제88조~제118조는
  양도소득세).

### 집행기준 본문

원본은 집행기준의 조항 본문을 따로 주지 않습니다. `get_tax_guidance`는 국세청이 배포하는
연도별 PDF에서 해당 조항만 발췌해 `item.text`로 돌려주고 출처를 함께 적습니다.

- `textSource.pages`: 발췌한 PDF 쪽 범위. `pdf.url`은 그 PDF의 주소입니다.
- 인쇄 번호로도 조회할 수 있습니다. 법인세법 2026년판의 `44-0-3의2`와 목차 번호
  `44-0-32`는 같은 조항입니다. 같은 판의 제목·시작 쪽·인쇄 번호를 확인한 경우에만
  두 번호를 연결합니다. `item.number`는 목차 번호이고 `textSource.numberInPdf`는
  목차와 다를 때 표시하는 인쇄 번호입니다.
- PDF를 기계 추출한 글이라 표·산식·각주는 깨질 수 있습니다. 숫자나 계산 예시는 PDF에서
  다시 확인하세요.
- 조항 표지를 찾지 못하거나 PDF를 받지 못하면 본문 없이 `textUnavailableReason`에 사유를
  적고 `pdf.url`과 `pdfPage`만 줍니다. 옆 조항의 문장을 대신 내놓지 않습니다.

## 고시·훈령·요약표·시가표준액

네 자료 모두 `search_tax_guidance`로 목록을 찾고 `get_tax_guidance`로 한 건을 엽니다.
`law_name`은 필요하지 않습니다.

| kind | 목록에서 받는 식별자 | 한 건 조회가 주는 것 |
|---|---|---|
| `notice` · `directive` | `noticeId` | 발령 연혁(`history`), 고른 발령본(`revision`), 본문 또는 조문 목차, 첨부 주소 |
| `summary_table` | `itemId`(예: `0107`) | 표 본문(`text`), 원천 갱신일(`lastModified`), 표 주소(`tableUrl`) |
| `local_standard_price` | `itemId` | 게시글 본문, 첨부 파일명과 주소(`attachments`) |

**고시·훈령**

```text
search_tax_guidance(kind="notice", query="현금영수증가맹점")
get_tax_guidance(kind="notice", item_id="<noticeId>", revision_year="2019")
get_tax_guidance(kind="directive", item_id="<noticeId>", number="제12조")
```

- `revision_year`에 연도나 날짜(`2019-04-16`)를 주면 그날까지 발령된 것 중 가장 최근 발령본을
  고릅니다. 생략하면 최신 발령본입니다. 그 날짜 이전 발령본이 없으면 `NOT_FOUND`이고
  가장 이른 발령일을 알려 줍니다.
- 고시는 본문이 첨부 고시문에만 있는 경우가 많습니다(표본 14건 중 본문이 200자를 넘는 것은 4건).
  이때는 `textNote`와 `attachment.url`을 주고 본문을 지어내지 않습니다.
- 훈령은 길어서(법인세 사무처리규정 약 7만 자) 본문 대신 조문 목차(`articles`)와 전체 글자 수를
  줍니다. `number`(`제12조`)나 `title`(조문 제목 일부)로 필요한 조문만 다시 조회하세요.
- 같은 훈령·고시가 법제처 행정규칙에도 실려 있으면 그쪽이 조문 단위 조회와 신구 비교에
  유리합니다. 이 서버는 국세청에만 있는 고시와 발령 연혁을 확인하는 용도입니다.

**요약표**

```text
search_tax_guidance(kind="summary_table", query="이자율")
get_tax_guidance(kind="summary_table", title="환급가산금")
```

- 고시이자율 10종, 공통 5종, 법인세·부가가치세·종합소득세·원천세 각 2종, 양도소득세 3종,
  상속증여세 4종, 지방세 7종, 국제조세·기타 각 1종으로 모두 39종입니다.
- 표의 한 행은 `칸 | 칸 | 칸` 한 줄로 옵니다. 긴 표는 `body_limit`에서 잘리고
  `textTruncated: true`가 붙습니다. 이때는 `tableUrl`의 원문을 확인하세요.
- 제목이 여러 표에 걸리면 첫 표를 주고 나머지를 `otherMatches`로 알립니다.
- **법규가 아닙니다.** 국세청이 따로 고쳐 올리는 안내 자료라 개정이 늦게 반영될 수 있습니다.
  `lastModified`와 표에 적힌 근거 조문을 korean-law-mcp로 대조하세요.

**지방세 시가표준액**

```text
search_tax_guidance(kind="local_standard_price", query="2026년 일람표")
get_tax_guidance(kind="local_standard_price", item_id="85753")
```

- 한국지방세연구원이 게시한 연도별 건축물·기타물건 시가표준액 조정기준, 일람표, 업무요령입니다.
  수치는 첨부 파일(zip·pdf·hwp)에 있고 이 서버는 파일을 열지 않습니다. 파일명과 주소만 줍니다.
- 시가표준액 **고시** 본문은 법제처 행정규칙에서 조회하세요. 여기서는 OLTA에만 있는
  일람표·업무요령을 찾는 용도입니다.

## 자치단체 질의회신

시·도 세제과 등이 회신한 지방세 질의회신입니다. 행정안전부 유권해석과 화면도 검색 방식도
달라 `type="local_gov"`로 따로 찾습니다. 기존 `type="all"`의 범위에는 들어가지 않습니다.

```text
search_local_tax_interpretations(type="local_gov", query="취득세 중과", tax_type="취득세")
lookup_local_tax_document(document_number="서울세제-4822")
```

- **수록 범위는 1987년 2월부터 2021년 1월까지 3,666건입니다.** 그 뒤의 회신은 원천에 없습니다.
  검색 응답의 `coverageNote`가 이 사실을 함께 알립니다. 최근 해석은 `type="mois"`에서 찾으세요.
- 원천이 최신순만 지원합니다. `sort`를 주지 않아도 응답의 `sort`는 `latest`입니다.
  세목은 하나만 고를 수 있고 둘 이상이면 `INVALID_INPUT`입니다.
- 번호 조회는 부서명과 일련번호가 모두 같을 때만 일치로 봅니다. 원천은 `세제과-844`를 찾으면
  `세제과-8440`도 함께 돌려주므로 서버가 걸러 냅니다. 나머지는 `similarDocuments`에만 남습니다.
- 서로 다른 자치단체가 같은 부서명과 번호를 쓴 경우가 있습니다. 이때는
  `AMBIGUOUS_DOCUMENT_NUMBER`와 후보를 돌려줍니다. `세제과-844(2021.1.18.)`처럼 시행일을
  붙이거나 후보의 `kind`와 `documentId`로 다시 조회하세요.
- `verify_tax_citations`도 같은 규칙으로 대조합니다. `서울세제`·`서울세무`로 시작하는 번호는
  자치단체 회신부터 확인합니다.
- 근거 유형은 `local_ruling`입니다. `authorityNote`에 적혀 있듯 행정안전부 유권해석보다 약한
  근거이고 다른 자치단체나 법원을 구속하지 않습니다. 회신한 자치단체 이름은 원천에 없어
  부서명(`서울세제`, `세제과` 등)으로만 짐작할 수 있습니다.

## tax_research 검색어

- 질문 전체에서 긴 낱말을 우선해 최대 6개를 원래 어순으로 뽑습니다. 개수 제한으로 빠진
  낱말은 `extracted.omittedKeywords`에서 확인합니다. 직접 정하려면 `keywords`에 넣습니다
  (`extracted.keywordSource`가 `caller`로 바뀝니다).
- 모든 낱말을 포함한 검색 결과가 부족하면 조건을 단계적으로 풉니다. 이때 층에
  `relaxed: true`와 시도한 검색(`searches`)을 남기고, 완화된 조건으로 찾은 항목에는
  `matchedBy`를 붙입니다. 완화된 결과는 관련성이 낮을 수 있습니다.
- `law`와 `article`을 주면 기본통칙·집행기준 층은 그 조문에 딸린 조항을 우선 고릅니다
  (`selectedBy`).
- `relax=false`로 지정하면 국세 해석례·결정례·판례는 모든 검색어가 일치해야 합니다.
  기본값은 `true`입니다. `total`은 최초 조건의 전체 건수이고 `returned`는 실제 반환 건수입니다.
  여러 조건을 시도했을 때는 `strictTotal`에도 최초 조건의 건수를 표시합니다.
- 법령 층은 조회하지 않고 `followUp`에 korean-law-mcp로 부칙을 확인할 호출을 남깁니다.
  과세기간별 특례·경과조치는 본문 조문이 아니라 부칙에 있는 경우가 많습니다.

## 응답 상태 읽기

응답 첫 줄의 라벨과 본문 필드로 다음 상태를 구분합니다.

| 상태 | 표시 |
|---|---|
| 정상 | `[OK]` |
| 검색 0건 | 단독 검색과 통합검색 전체가 0건이면 `[NOT_FOUND]`. 통합검색의 일부 영역은 `total: 0`, `tax_research`의 개별 층은 `status: "empty"` 가능 |
| 범위 밖 페이지 | `[NOT_FOUND]`의 `error.detail`에 `total`·`page`·`limit` 표시. 검색 조건을 유지하고 페이지를 조정 |
| 조회 범위 제한 | `[LOOKUP_INCOMPLETE]`, 또는 `[NOT_FOUND]`의 `coverage`·`alternateSource` |
| 일부만 반환 | `hasMore: true`, `partialErrors`, `skipped`, 본문이 잘렸을 때의 `fullTextTruncated`와 본문 끝의 절단 안내문 |
| 조건을 풀어 찾음 | `relaxed: true`, `matchedBy` |
| 정비·삭제된 자료 | `maintenance.status`, `maintenanceStatus` |
| 본문 미확보 | `[DETAIL_NOT_AVAILABLE]`, 또는 `[OK]`에 `textUnavailableReason` |
| 첨부 확인 필요 | `attachment`, `attachments`, `pdf.url`과 `pdfPage` |
| 원본 오류 | `[UPSTREAM_ERROR]` · `[TIMEOUT]` · `[RATE_LIMITED]` · `[PARSE_ERROR]` |
| 확인하지 못함 | `existence: "unverified"`, `maintenance.status: "unknown"`, `maintenanceCheck.checked: false` |

'결과 없음'과 '확인하지 못함'은 다른 상태입니다. 뒤쪽은 다시 조회해야 하며 자료가 없다고
답할 근거가 아닙니다.

일반 국세 문서의 HTML이 비어 있거나 첨부 안내뿐이면 `bodyUnavailable`을 표시합니다.
공개 파일 목록이 있으면 `attachments`에 파일명·크기·다운로드 주소를 담습니다.
`availabilityCheck: "metadata_only"`는 파일 내용을 열어 보지 않았다는 뜻입니다.
목록을 확인하지 못하면 `attachmentError`를 확인하세요.

## 별도 자료 유형 검색

- `search_tax_interpretations(type="curated_issue", query="상속")`: 자주찾는 쟁점별 사례
- `search_tax_decisions(type="audit_appeal", query="2025심사2038")`: 감사원 심사청구
- `search_tax_decisions(type="taxpayer_protection", query="세무조사")`: 납세자보호위원회 심의사례

`search_taxlaw`에서도 `감사원 심사청구 법인세`, `납세자보호위원회 세무조사`,
`쟁점별 사례 상속`처럼 자료 유형을 명시하면 해당 전용 검색을 사용합니다.
여러 자료 유형을 함께 지정하면 결과를 유형별로 나누고 각 유형에 `limit_per_domain`을
적용합니다. 특정 출처만 실패하면 나머지 결과와 `partialErrors`를 함께 반환합니다.
유형을 명시하지 않은 통합검색과 기존 `type="all"`의 범위는 유지됩니다.

쟁점별 사례는 일반 텍스트와 단일 세목, 감사원·납세자보호위원회는 일반 텍스트와 날짜를
지원합니다. 지원하지 않는 필터와 잘못된 날짜는 `INVALID_INPUT`으로 반환합니다.
감사원 본문은 첨부 파일로만 제공되며 `attachment_status=true`는 파일 앞부분의 서명만
확인합니다. 전체 파일 검증이나 본문 추출을 의미하지 않습니다.

## 근거 유형

| 값 | 의미 |
|---|---|
| `nts_ruling` | 국세청 해석례·예규 |
| `local_ruling` | 행정안전부·법제처 지방세 유권해석, 자치단체 질의회신 |
| `nts_guidance` | 기본통칙·집행기준·고시·훈령·요약표, 지방세 시가표준액 게시 자료 |
| `adjudication` | 과세적부·이의신청·심사청구·심판청구·감사원 결정 |
| `court_case` | 법원 판례·헌법재판소 결정 |

해석례와 행정 기준은 법령 그 자체가 아니며 법원을 구속하지 않습니다.

## 오류 해석

자료가 실제로 없는 경우와 원본 서버 문제로 조회하지 못한 경우를 구분합니다.

지방세 목록 검색 두 도구는 모든 요청 종류의 원천 응답에서 첫 페이지의 명시적 0건을
확인하면 기존 `NOT_FOUND`의 `error.detail`에 `emptyConfirmed: true`만 추가합니다.
세목을 인식하지 못했거나, 뒤쪽 페이지·응답 실패·총건수와 목록 불일치이면 붙이지 않습니다.
필드 부재는 미확인/미지원이며 해당 호출의 검색 범위 밖 자료까지 없다는 뜻이 아닙니다.
문서번호 정확 조회와 국세 검색의 기존 응답은 변경하지 않습니다.

| 오류 | 의미 |
|---|---|
| `NOT_FOUND` | 원본에 일치하는 자료가 없음 |
| `AMBIGUOUS_DOCUMENT_NUMBER` | 같은 문서번호가 여러 건이라 하나를 확정할 수 없음 |
| `LOOKUP_INCOMPLETE` | 후보 검색 한도에 도달해 문서번호의 유일성·부존재를 확정하지 못함 |
| `DETAIL_NOT_AVAILABLE` | 문서는 있지만 원본에서 본문을 제공하지 않음 |
| `UPSTREAM_ERROR` | 원본 사이트 오류·점검·비정상 응답 |
| `RATE_LIMITED` | 요청 보호 한도 초과 또는 냉각 상태 |
| `TIMEOUT` | 원본 사이트 응답 시간 초과 |
| `PARSE_ERROR` | 원본 응답 구조 변경 등으로 해석 실패 |
| `INVALID_INPUT` | 입력값 오류 |

원본 서버 장애를 자료 부존재로 바꿔 답하지 않습니다. 오류 응답에는 확인되지 않은 본문이나
결론을 생성하지 않도록 `guardrail` 정보도 포함됩니다.

## 지원 범위의 한계

- 법률·시행령·시행규칙 본문은 국가법령정보센터 기반의
  [chrisryugj/korean-law-mcp](https://github.com/chrisryugj/korean-law-mcp)에서 조회할 수 있습니다.
- 일반 판례 전체가 아니라 원본 시스템에서 조세 자료로 분류한 문서를 조회합니다.
- 원본이 본문을 제공하지 않는 고시와 서식 파일은 발령 정보와 첨부 주소만 반환합니다.
  지방세관계법 운영예규는 싣지 않습니다. 법제처 행정규칙 「지방세관계법 운영 예규」가
  원본이므로 korean-law-mcp로 조회하세요. 세법집행기준은 PDF에서 조항 본문을 발췌하며, 발췌하지 못한 조항은 원문
  위치만 안내합니다.
- 세법해석정비 목록은 국세청이 정비해 공개한 건만 담습니다. 법령 개정으로 효력을 잃었지만
  정비되지 않은 예규는 `not_listed`로 나옵니다.
- 조문·부칙·시행일은 이 서버가 판단하지 않습니다. 적용 시점은 korean-law-mcp로 확인하세요.
- 상세한 지원·미지원 범위는 [지원 범위 조사](INVESTIGATION.md)를 참고하세요.

이 서버는 원문 검색과 구조화를 위한 데이터 접근 계층이며 세무 자문을 제공하지 않습니다.
해석례·결정례는 사건의 사실관계에 따라 결론이 달라질 수 있으므로 원문과 현행 법령을 함께
확인하세요.
