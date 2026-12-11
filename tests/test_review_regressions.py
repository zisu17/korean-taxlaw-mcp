"""독립 리뷰에서 발견한 오인용·목록 누락·응답 손상 재현."""
import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from korean_taxlaw_mcp import action_client, olta_client
from korean_taxlaw_mcp.domains import documents, guidance, local_tax, lookup
from korean_taxlaw_mcp.errors import ErrorCode, NtsError

from .test_tools import call


@pytest.mark.parametrize("source", ["nts", "olta"])
async def test_each_retry_spends_a_token(monkeypatch, source):
    client = AsyncMock()
    client.post.side_effect = httpx.ReadTimeout("timeout")
    module = action_client if source == "nts" else olta_client
    monkeypatch.setattr(module, "get_client", AsyncMock(return_value=client))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    if source == "nts":
        charge = Mock(wraps=action_client.upstream_limiter.take)
        monkeypatch.setattr(action_client.upstream_limiter, "take", charge)
        request = action_client._post_action("test", {}, "")
    else:
        charge = Mock(wraps=olta_client._check_limit)
        monkeypatch.setattr(olta_client, "_check_limit", charge)
        request = olta_client._request("POST", "/test")
    with pytest.raises(NtsError) as error:
        await request
    assert error.value.code == ErrorCode.TIMEOUT
    assert charge.call_count == client.post.await_count > 1
