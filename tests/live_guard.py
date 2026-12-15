"""pytest 전용 외부 통신 차단과 실서버 요청 한도. MCP 서버에서는 가져오지 않는다."""

from __future__ import annotations

import asyncio
import socket
import time
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

COOLDOWN = 30 * 60
INTERVAL = 5.0
_ALLOW_CONNECT = ContextVar("live_http_request", default=False)


def mode(args, enabled: bool) -> str:
    if "--full" in args and "--live" not in args:
        raise pytest.UsageError("--full은 --live와 함께 사용하세요.")
    if "--live" not in args:
        return "offline"
    if not enabled:
        raise pytest.UsageError("--live에는 NTS_LIVE=1도 필요합니다.")
    return "full" if "--full" in args else "smoke"


def block_network(patch: pytest.MonkeyPatch, *, offline: bool) -> None:
    def guard(original):
        def checked(sock, *args, **kwargs):
            if sock.family in (socket.AF_INET, socket.AF_INET6) and not _ALLOW_CONNECT.get():
                raise AssertionError("pytest 외부 통신 차단: fixture나 모의 응답을 사용하세요.")
            return original(sock, *args, **kwargs)
        return checked

    for method in ("connect", "connect_ex", "sendto"):
        patch.setattr(socket.socket, method, guard(getattr(socket.socket, method)))

    if offline:
        def no_dns(*args, **kwargs):
            raise AssertionError("오프라인 테스트에서 DNS 조회를 시도했습니다.")
        patch.setattr(socket, "getaddrinfo", no_dns)


class LiveGuard:
    def __init__(self, limit: int, stamp: Path):
        self.remaining = limit
        self.stamp = stamp
        self.failures = 0
        self.next_request = 0.0
        self.stopped = None

    def reserve(self):
        self.stamp.parent.mkdir(parents=True, exist_ok=True)
        if self.stamp.exists():
            if time.time() - self.stamp.stat().st_mtime < COOLDOWN:
                raise pytest.UsageError("실서버 테스트는 마지막 요청 후 30분간 재실행할 수 없습니다.")
            self.stamp.unlink()
        try:
            self.stamp.touch(exist_ok=False)
        except FileExistsError:
            raise pytest.UsageError("다른 실서버 테스트가 이미 시작되었습니다.") from None

    def stop(self, message):
        self.stopped = message
        pytest.exit(message, returncode=1)

    def failed(self):
        self.failures += 1
        if self.failures >= 2:
            self.stop("실서버 통신 연속 2회 실패")

    async def send(self, request, send):
        if self.stopped:
            self.stop(self.stopped)
        if self.remaining <= 0:
            self.stop("실서버 HTTP 요청 상한 도달")
        delay = self.next_request - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self.remaining -= 1
        self.stamp.touch()
        token = _ALLOW_CONNECT.set(True)
        try:
            response = await send(request)
            if response.status_code in (403, 429):
                try:
                    await response.aclose()
                finally:
                    self.stop(f"실서버 요청 차단: HTTP {response.status_code}")
            await response.aread()
        except httpx.RequestError:
            self.failed()
            raise
        finally:
            _ALLOW_CONNECT.reset(token)
            self.stamp.touch()
            self.next_request = time.monotonic() + INTERVAL
        if response.is_server_error:
            self.failed()
        else:
            self.failures = 0
        return response

    def install(self, patch: pytest.MonkeyPatch):
        from korean_taxlaw_mcp import action_client, olta_client

        patch.setattr(action_client, "NTS", replace(action_client.NTS, retries=0))
        patch.setattr(olta_client, "OLTA", replace(olta_client.OLTA, retries=0))
        # pytest-asyncio는 테스트마다 새 이벤트 루프를 사용한다.
        lock = asyncio.Lock()
        original = httpx.AsyncHTTPTransport.handle_async_request

        async def guarded(transport, request):
            async with lock:
                return await self.send(request, original.__get__(transport))

        patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", guarded)
