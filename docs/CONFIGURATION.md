# 설정 가이드

모든 설정은 선택 사항이며 기본값만으로 실행할 수 있습니다.

## 요청 보호

국세와 지방세는 서로 다른 원본 서버를 사용하므로 호출량을 출처별로 계산합니다.

- 기본 한도: 출처별 분당 60회, 순간 버스트 20회
- `verify_tax_citations`는 인용 한 건에 검색을 여러 번 쓰므로 한 번에 10건까지만 대조하고
  동시 조회를 3건으로 제한합니다. 한도에 걸린 건은 잠시 기다려 한 번 더 시도하고, 그래도
  확인하지 못하면 `unverified`로 돌려줍니다.
- 429와 일시적인 원본 서버 오류는 지수 백오프로 기본 3회 재시도. 재시도도 요청마다 한도에서 차감합니다.
- 같은 요청이 동시에 들어오면 실제 원본 조회는 한 번만 수행

외부 기관의 WAF 정책이 바뀌면 요청이 차단될 수 있습니다.
보호 한도는 프로세스별이므로 같은 IP에서 여러 인스턴스를 실행하면 실제 호출량이 합산됩니다.

## 환경변수

사이트별 설정이 공통 설정보다 우선합니다.

```text
NTS_* / OLTA_*  >  TAXLAW_*  >  기본값
```

| 항목 | 공통 | 국세 전용 | 지방세 전용 | 기본값 |
|---|---|---|---|---:|
| 타임아웃(ms) | `TAXLAW_TIMEOUT_MS` | `NTS_TIMEOUT_MS` | `OLTA_TIMEOUT_MS` | `20000` |
| 재시도 횟수 | `TAXLAW_RETRIES` | `NTS_RETRIES` | `OLTA_RETRIES` | `3` |
| 재시도 대기(ms) | `TAXLAW_RETRY_BASE_MS` | `NTS_RETRY_BASE_MS` | `OLTA_RETRY_BASE_MS` | `300` |
| 분당 요청 한도 | `TAXLAW_RATE_PER_MIN` | `NTS_RATE_PER_MIN` | `OLTA_RATE_PER_MIN` | `60` |
| 버스트 | `TAXLAW_RATE_BURST` | `NTS_RATE_BURST` | `OLTA_RATE_BURST` | `20` |
| 본문 길이 상한 | `TAXLAW_BODY_LIMIT` | `NTS_BODY_LIMIT` | `OLTA_BODY_LIMIT` | `30000` |
| User-Agent | `TAXLAW_USER_AGENT` | `NTS_USER_AGENT` | `OLTA_USER_AGENT` | Chrome UA |
| 캐시 항목 수 | `TAXLAW_CACHE_MAX` | — | — | `600` |
| 집행기준 PDF 보관 폴더 | `TAXLAW_CACHE_DIR` | — | — | 없음(메모리만) |

지방세 요청만 분당 20회로 낮추려면 이렇게 설정합니다.

```bash
OLTA_RATE_PER_MIN=20
```

공통 타임아웃은 10초로 두고 국세만 30초로 늘릴 수도 있습니다.

```bash
TAXLAW_TIMEOUT_MS=10000
NTS_TIMEOUT_MS=30000
```

숫자가 아니거나 허용 범위보다 작은 값은 무시하고 다음 후보 또는 기본값을 사용합니다.
`NTS_CACHE_MAX`는 이전 버전과의 호환을 위해 계속 인식하지만 새 설정에는
`TAXLAW_CACHE_MAX`를 사용하세요.

## 캐시

인메모리 캐시는 두 출처가 공유하지만 키에 출처를 포함해 결과를 구분합니다.

| 대상 | 유지 시간 |
|---|---:|
| 검색 결과 | 30분 |
| 문서 본문 | 24시간 |
| 기본통칙·집행기준·고시·훈령 | 12시간 |
| 세법해석정비 목록 | 12시간 |
| 법령 목록 등 정적 자료 | 7일 |

캐시는 프로세스를 다시 시작하면 초기화됩니다. 최대 항목 수를 넘으면 만료된 항목을 먼저 제거하고,
그다음 가장 오래 사용하지 않은 항목을 제거합니다.

세법해석정비 목록은 전체 건수, 고유 ID와 필수 항목을 검사한 뒤 교체합니다. 갱신에
실패하면 마지막 정상 목록에 `listStale`을 표시하고 2분 뒤부터 갱신을 다시 시도합니다.
이전 목록이 없거나 오래된 목록에서 문서를 찾지 못하면 정비 상태는 `unknown`입니다.

### 집행기준 PDF

집행기준 조항 본문은 연도별 PDF(한 권 10MB 이내, 법인세판 약 8MB)에서 발췌합니다. 원본 서버가 부분 요청을
받지 않아 처음 조회할 때 한 권을 통째로 받으며, 최근에 쓴 3권까지 메모리에 둡니다.
`TAXLAW_CACHE_DIR`에 폴더를 지정하면 `execution-standards/` 아래에 PDF를 저장해 프로세스를
다시 시작해도 재사용합니다. 파일을 받은 뒤 12시간이 지나면 다음 조회 때 다시 받습니다.

```bash
TAXLAW_CACHE_DIR=~/.cache/korean-taxlaw-mcp
```

PDF 본문 추출에는 `pypdf`를 사용합니다. 설치되어 있지 않으면 본문 발췌만 빠지고 목차와
PDF 주소·쪽 번호는 그대로 제공합니다.
