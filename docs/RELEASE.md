# PyPI 릴리스

## GitHub에서 먼저 설정할 항목

1. [Environments](https://github.com/zisu17/korean-taxlaw-mcp/settings/environments)에서 `pypi` 환경을 만들고 Required reviewers에 본인을 지정합니다. 혼자 태그를 푸시하고 승인하려면 Prevent self-review는 끕니다. 관리자 우회도 차단하세요.
2. Deployment branches and tags에서 Selected branches and tags를 선택하고 태그 패턴 `v*`만 허용합니다. 저장소 Rulesets에서 해당 태그의 생성·변경·삭제 권한을 릴리스 담당자로 제한하세요.
3. Actions에서 release.yml의 액션 실행이 허용되는지 확인합니다. 배포 승인 기능을 사용할 수 없다면 승인 절차가 마련될 때까지 PyPI 연결을 보류하세요. 환경 이름만으로는 승인 대기가 적용되지 않습니다.

## PyPI에서 설정할 항목

2단계 인증을 설정한 뒤 처음 공개한다면 [계정의 Publishing](https://pypi.org/manage/account/publishing/)에서 GitHub pending publisher를 추가합니다. 이미 관리 중인 프로젝트라면 해당 프로젝트의 Publishing에서 설정합니다. 이름이 다른 소유자에게 등록되어 있지 않은지 먼저 확인하세요.

| 입력란 | 값 |
| --- | --- |
| PyPI Project Name | korean-taxlaw-mcp |
| Owner | zisu17 |
| Repository name | korean-taxlaw-mcp |
| Workflow name | release.yml |
| Environment name | pypi |

API 토큰이나 GitHub Secret은 필요 없습니다. [PyPI Trusted Publishing 안내](https://docs.pypi.org/trusted-publishers/using-a-publisher/)

## 공개를 결정한 후

1. 기존 태그와 겹치지 않는 미공개 버전을 pyproject.toml, src/korean_taxlaw_mcp/__init__.py, manifest.json에 지정합니다. 버전을 변경했다면 `uv lock`으로 uv.lock도 갱신합니다. 테스트에 필요한 fixture까지 커밋에 포함됐는지 확인합니다.
2. 검토한 커밋에 버전 앞에 v를 붙인 태그를 만들고 해당 태그만 origin으로 푸시합니다. 예를 들어 2.1.1이면 `v2.1.1`입니다. 브랜치 푸시만으로는 배포되지 않습니다.
3. [Actions](https://github.com/zisu17/korean-taxlaw-mcp/actions/workflows/release.yml)에서 Python 3.11·3.13 오프라인 테스트, 태그 검사, 빌드와 wheel과 sdist 각각의 직접 실행 및 uvx STDIO 검증 결과를 확인합니다. distributions 아티팩트와 커밋을 확인하고 공개할 때만 Review deployments에서 승인합니다.
4. 배포 후 `uvx korean-taxlaw-mcp@2.1.1 --help`에서 버전을 실제 공개 버전으로 바꿔 확인합니다.
