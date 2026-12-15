# 개발 가이드

## 준비 사항

- Python 3.11 이상
- [uv](https://docs.astral.sh/uv/)

## 소스에서 실행하기

Git과 uv가 있으면 PyPI 공개 전에도 실행할 수 있습니다. 이미 저장소가 있다면 해당 폴더에서 마지막 명령만 실행하세요.

```sh
git clone https://github.com/zisu17/korean-taxlaw-mcp.git
cd korean-taxlaw-mcp
uv run korean-taxlaw-mcp --help
```

클라이언트에는 `korean-taxlaw`라는 이름으로 등록합니다. command는 `uv`의 절대경로, args는 `["--directory", "저장소의 절대경로", "run", "korean-taxlaw-mcp"]`입니다. 경로를 실제 값으로 바꾸고 앱을 재시작하세요. [클라이언트 설정 위치와 연결 확인](INSTALLATION.md)

## 개발 환경

```bash
uv sync --extra dev
```

## 테스트

일반 테스트는 원본 사이트를 호출하지 않습니다.

```bash
uv run pytest -q --ignore=tests/test_live.py
```

실서버 통합 테스트는 명시적으로 활성화한 경우에만 실행됩니다.

```bash
NTS_LIVE=1 uv run pytest -q tests/test_live.py
```

## MCPB 만들기

MCPB 0.4의 `uv` 런타임을 지원하는 데스크톱 클라이언트용 패키지입니다.
서버 실행에 필요한 소스와 `uv.lock`을 묶으며 의존성은 클라이언트가 설치합니다.

```bash
npx --yes @anthropic-ai/mcpb validate manifest.json
mkdir -p dist
npx --yes @anthropic-ai/mcpb pack . dist/korean-taxlaw-mcp-2.1.1.mcpb
```

릴리스 버전을 바꾸면 `manifest.json`의 `version`과 출력 파일명도 함께 바꿉니다.

## 브랜치와 릴리스

기능 변경은 `feature/<작업명> → release/v<버전> → main` 순서로 반영합니다.
기능 PR의 대상은 해당 릴리스 브랜치이며, 릴리스 PR이 최종적으로 `main`을 대상으로 합니다.
기능 PR과 릴리스 PR 모두 CI 통과를 확인한 뒤 병합합니다.

릴리스 준비 시 `pyproject.toml`, `src/korean_taxlaw_mcp/__init__.py`, `manifest.json`의 버전을 함께
변경하고 `uv lock`으로 잠금 파일을 갱신합니다. `uv sync --locked --extra dev`,
오프라인 테스트, `uv build`를 확인해 버전이나 잠금 파일이 어긋난 상태로 병합하지 않습니다.

PyPI 게시 절차와 승인 기준은 [릴리스 가이드](RELEASE.md)를 참고하세요.
