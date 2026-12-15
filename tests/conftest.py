from __future__ import annotations

import gzip
import json
import os
import pathlib

import pytest

from .live_guard import LiveGuard, block_network, mode

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


#: fixture 는 실제 응답을 저장소에 고정해 네트워크 없이 회귀 테스트를 재현한다.
#: 원본 응답이 바뀌었는지 확인할 때만 `python scripts/refresh_fixtures.py` 로 갱신한다.
FIXTURES_MISSING_REASON = (
    "테스트 fixture 가 없습니다. 저장소를 다시 확인하거나 "
    "`python scripts/refresh_fixtures.py` 로 국세법령정보시스템에서 받아오세요."
)


def fixtures_available() -> bool:
    return FIXTURES.is_dir() and (
        any(FIXTURES.glob("*.json.gz"))
        or any(FIXTURES.glob("*.json"))
        or any(FIXTURES.glob("*.html.gz"))
    )


#: fixture 가 필요한 테스트 모듈에 `pytestmark = requires_fixtures` 로 붙인다.
requires_fixtures = pytest.mark.skipif(not fixtures_available(), reason=FIXTURES_MISSING_REASON)


def load(name: str) -> dict:
    """저장된 실제 국세청 응답을 읽는다."""
    compressed = FIXTURES / f"{name}.json.gz"
    if compressed.exists():
        with gzip.open(compressed, "rt", encoding="utf-8") as fixture_file:
            return json.load(fixture_file)

    plain = FIXTURES / f"{name}.json"
    if plain.exists():
        return json.loads(plain.read_text(encoding="utf-8"))

    pytest.skip(f"{compressed.name} 없음 — {FIXTURES_MISSING_REASON}")


def load_html(name: str) -> str:
    """저장된 실제 지방세 법령정보시스템 HTML 을 읽는다.

    지방세 사이트는 JSON API 가 없어 렌더된 HTML 이 원본이다. 그래서 fixture 도
    HTML 로 저장한다.
    """
    compressed = FIXTURES / f"{name}.html.gz"
    if compressed.exists():
        with gzip.open(compressed, "rt", encoding="utf-8") as fixture_file:
            return fixture_file.read()

    plain = FIXTURES / f"{name}.html"
    if plain.exists():
        return plain.read_text(encoding="utf-8")

    pytest.skip(f"{compressed.name} 없음 — {FIXTURES_MISSING_REASON}")


@pytest.fixture
def fixture():
    return load


@pytest.fixture
def html_fixture():
    return load_html


def pytest_addoption(parser):
    parser.addoption("--live", action="store_true", help="NTS_LIVE=1과 함께 실서버 smoke 검사")
    parser.addoption("--full", action="store_true", help="--live 대상 전체 선택")


def pytest_configure(config):
    config.addinivalue_line("markers", "smoke: 실서버 최소 검사")
    # 환경변수 PYTEST_ADDOPTS나 설정 파일만으로는 실서버를 열지 않는다.
    selected = mode(config.invocation_params.args, os.getenv("NTS_LIVE") == "1")
    if selected != "offline" and (getattr(config.option, "numprocesses", None)
                                  or hasattr(config, "workerinput")):
        raise pytest.UsageError("실서버 병렬 테스트는 허용하지 않습니다.")
    config.live_mode = selected
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    block_network(patch, offline=selected == "offline")


def pytest_collection_modifyitems(config, items):
    def selected(item):
        if item.path.name != "test_live.py":
            return config.live_mode == "offline"
        return config.live_mode == "full" or (
            config.live_mode == "smoke" and item.get_closest_marker("smoke") is not None
        )

    keep, drop = [], []
    for item in items:
        (keep if selected(item) else drop).append(item)
    config.hook.pytest_deselected(items=drop)
    items[:] = keep


@pytest.fixture(scope="session")
def _live_guard(pytestconfig):
    limits = {"smoke": 15, "full": 240}
    guard = LiveGuard(limits[pytestconfig.live_mode],
                      pathlib.Path.home() / ".cache" / "korean-taxlaw-mcp" / "last-live")
    guard.reserve()
    return guard


@pytest.fixture(autouse=True)
def _isolate_shared_state(request, monkeypatch):
    """오프라인에서만 요청 한도를 초기화한다."""
    from korean_taxlaw_mcp.cache import cache
    from korean_taxlaw_mcp.domains import execution_text, maintenance
    from korean_taxlaw_mcp.olta_client import olta_limiter
    from korean_taxlaw_mcp.rate_limit import upstream_limiter

    live_site = request.node.path.name == "test_live.py"
    if live_site:
        if request.config.live_mode == "offline":
            pytest.fail("실서버 테스트가 잠겨 있습니다.")
        guard = request.getfixturevalue("_live_guard")
        guard.install(monkeypatch)

    def isolate() -> None:
        cache.clear()
        maintenance.reset()
        execution_text.reset()
        if not live_site:
            upstream_limiter.reset()
            olta_limiter.reset()

    isolate()
    yield
    isolate()
    if live_site and guard.stopped:
        pytest.exit(guard.stopped, returncode=1)
