# 설치와 연결

[PyPI의 korean-taxlaw-mcp](https://pypi.org/project/korean-taxlaw-mcp/)를 `uvx`로 실행합니다. 별도로 서버를 설치하거나 미리 실행해 둘 필요는 없습니다.

## 1. uv 준비

인터넷 연결과 로컬 STDIO를 지원하는 클라이언트가 필요합니다. `uvx --version`이 동작하면 바로 2단계로 이동하세요. uv는 필요한 Python(3.11 이상)을 자동으로 받을 수 있습니다.

| 환경 | uv가 없을 때 실행할 명령 |
|---|---|
| Windows PowerShell (WinGet) | `winget install --id=astral-sh.uv -e` |
| macOS 터미널 (Homebrew) | `brew install uv` |

패키지 관리자가 없으면 [uv 공식 설치 안내](https://docs.astral.sh/uv/getting-started/installation/)를 참고하세요. 터미널을 다시 열고 `uvx korean-taxlaw-mcp --help`로 패키지 실행을 확인합니다.

## 2. 사용하는 앱에 등록

서버 이름은 `korean-taxlaw`입니다. 이미 등록돼 있다면 [기존 설치에서 전환하기](#기존-설치에서-전환하기)를 참고하세요.

**Claude Code** · 사용자 범위

```sh
claude mcp add --scope user --transport stdio korean-taxlaw -- uvx korean-taxlaw-mcp
```

**Codex**

```sh
codex mcp add korean-taxlaw -- uvx korean-taxlaw-mcp
```

**Claude Desktop · Cursor** · 기존 설정이 있으면 `mcpServers` 안에 `korean-taxlaw` 항목만 추가하세요.

```json
{
  "mcpServers": {
    "korean-taxlaw": {
      "command": "uvx",
      "args": ["korean-taxlaw-mcp"]
    }
  }
}
```

| 앱 | 설정 파일 |
|---|---|
| Claude Desktop · Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| Claude Desktop · macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Cursor · 모든 프로젝트 | 홈 폴더의 `.cursor/mcp.json` |
| Cursor · 현재 프로젝트 | 프로젝트 루트의 `.cursor/mcp.json` |

## 3. 연결 확인

앱을 완전히 종료한 뒤 다시 엽니다. CLI에서는 `claude mcp list` 또는 `codex mcp list`로 등록을 확인합니다. 새 대화에서 “korean-taxlaw의 도구 목록에 lookup_tax_document가 있는지 확인해 줘”라고 요청하세요. 사용 예는 [사용 가이드](USAGE.md)를 참고하세요.

## 버전 관리와 제거

- **버전 고정** · 2.1.4로 고정하려면 명령의 패키지 인수 또는 JSON의 args 안에 있는 패키지명을 `korean-taxlaw-mcp@2.1.4`로 지정합니다. 등록 이름은 그대로 둡니다.
- **최신판** · `uvx korean-taxlaw-mcp@latest --help`로 확인합니다. 실행할 때마다 최신판을 확인하려면 등록 인수도 `korean-taxlaw-mcp@latest`로 바꾸고 앱을 다시 엽니다. 고정 버전은 자동으로 바뀌지 않습니다.
- **등록 해제** · `claude mcp remove --scope user korean-taxlaw` 또는 `codex mcp remove korean-taxlaw`를 실행합니다. JSON에서는 해당 서버 항목만 지웁니다. CLI 인수를 바꾸려면 등록 해제 후 수정한 명령으로 다시 추가합니다.

## 기존 설치에서 전환하기

이미 Git 경로나 실행 파일을 등록했다면 기존 설정을 백업하고 같은 이름의 서버를 2단계 설정으로 교체하세요. 다른 범위에 중복 등록된 서버가 있는지 확인합니다. `uv tool list`에 기존 설치가 있으면 uvx가 이를 재사용할 수 있습니다. `uvx --isolated korean-taxlaw-mcp --help`로 새 배포본을 먼저 확인한 뒤 이전 설치가 필요 없으면 `uv tool uninstall korean-taxlaw-mcp`로 제거하세요.

**실행 파일을 유지하려면** PyPI에서 `uv tool install korean-taxlaw-mcp`로 설치하고 command에 `korean-taxlaw-mcp`의 절대경로, args에 `[]`를 지정하세요. 업데이트는 `uv tool upgrade korean-taxlaw-mcp`, 제거는 `uv tool uninstall korean-taxlaw-mcp`입니다. Git에서 설치한 도구를 PyPI로 바꾸려면 기존 도구를 제거한 뒤 다시 설치합니다.

## 문제 해결

| 증상 | 확인할 내용 |
|---|---|
| 터미널에서는 되지만 앱이 uvx를 찾지 못함 | Windows는 `where.exe uvx`, macOS는 `command -v uvx`로 경로를 찾아 command에 넣습니다. Windows JSON 경로의 역슬래시는 `\\`로 씁니다. |
| 패키지 또는 버전을 찾지 못함 | PyPI 패키지명과 버전, 사내 패키지 저장소 설정을 확인합니다. |
| 첫 연결이 시간 초과됨 | 터미널에서 1단계의 도움말 명령으로 다운로드를 마친 다음 앱을 다시 시작합니다. |
| 서버가 목록에 없음 | JSON 구문과 설정 파일 위치, 앱의 서버 활성화 상태를 확인합니다. |
| 도구는 보이지만 조회 실패 | 국세청·OLTA 접속과 [요청 제한 설정](CONFIGURATION.md)을 확인합니다. |
