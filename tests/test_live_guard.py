"""안전장치는 모의 응답으로만 검증한다."""

import asyncio
import os
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from . import conftest, live_guard
from .live_guard import COOLDOWN, LiveGuard, mode


def test_requires_both_keys_and_explicit_full():
    assert mode([], False) == mode([], True) == "offline"
    assert mode(["--live"], True) == "smoke"
    assert mode(["--live", "--full"], True) == "full"
    with pytest.raises(pytest.UsageError):
        mode(["--live"], False)
    with pytest.raises(pytest.UsageError):
        mode(["--full"], True)


@pytest.mark.parametrize("selected,count", [("offline", 1), ("smoke", 1), ("full", 2)])
def test_collection(selected, count):
    offline = SimpleNamespace(path=Path("test_config.py"))
    smoke = SimpleNamespace(path=Path("test_live.py"), get_closest_marker=lambda _: True)
    full = SimpleNamespace(path=Path("test_live.py"), get_closest_marker=lambda _: None)
    items = [offline, smoke, full]
    hook = SimpleNamespace(pytest_deselected=lambda items: None)
    conftest.pytest_collection_modifyitems(SimpleNamespace(live_mode=selected, hook=hook), items)
    assert len(items) == count
    assert items == {"offline": [offline], "smoke": [smoke], "full": [smoke, full]}[selected]


def test_offline_sockets_blocked():
    with socket.socket() as sock, pytest.raises(AssertionError, match="외부 통신 차단"):
        sock.connect(("127.0.0.1", 0))


def test_cooldown(tmp_path):
    stamp = tmp_path / "last"
    LiveGuard(15, stamp).reserve()
    with pytest.raises(pytest.UsageError):
        LiveGuard(240, stamp).reserve()
    os.utime(stamp, (0, live_guard.time.time() - COOLDOWN - 1))
    LiveGuard(15, stamp).reserve()


@pytest.mark.parametrize("status", [403, 429])
async def test_block_is_terminal(tmp_path, status):
    guard = LiveGuard(15, tmp_path / "last")
    send = AsyncMock(return_value=httpx.Response(status))
    for _ in range(2):
        with pytest.raises(pytest.exit.Exception, match=str(status)):
            await guard.send(None, send)
    send.assert_awaited_once()


async def test_second_consecutive_failure_stops_session(tmp_path, monkeypatch):
    monkeypatch.setattr(live_guard, "INTERVAL", 0)
    guard = LiveGuard(15, tmp_path / "last")
    send = AsyncMock(side_effect=[httpx.Response(503), httpx.Response(200),
                                 httpx.Response(500), httpx.ReadTimeout("timeout")])
    for _ in range(3):
        await guard.send(None, send)
    with pytest.raises(pytest.exit.Exception, match="연속 2회"):
        await guard.send(None, send)


async def test_serial_requests_spacing_and_cap(tmp_path, monkeypatch):
    from korean_taxlaw_mcp import action_client, olta_client

    events = []
    pause = asyncio.sleep

    async def fake_transport(self, request):
        events.append("start")
        await pause(0)
        events.append("end")
        return httpx.Response(200, content=b"ok")

    async def sleep(delay):
        events.append(delay)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fake_transport)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    guard = LiveGuard(2, tmp_path / "last")
    guard.install(monkeypatch)
    assert action_client.NTS.retries == olta_client.OLTA.retries == 0
    async with httpx.AsyncClient(trust_env=False) as client:
        url = "https://mock.invalid/"
        await asyncio.gather(client.get(url), client.get(url))
        with pytest.raises(pytest.exit.Exception, match="상한"):
            await client.get(url)
    assert events == ["start", "end", pytest.approx(5, abs=0.1), "start", "end"]
