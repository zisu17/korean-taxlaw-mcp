"""Small additive zero-result marker, exercised through the MCP tool boundary."""

import json

import pytest
from fastmcp import Client

from korean_taxlaw_mcp.domains import local_tax
from korean_taxlaw_mcp.errors import ErrorCode, NtsError
from korean_taxlaw_mcp.server import mcp


TOOLS = ["search_local_tax_interpretations", "search_local_tax_decisions"]
ZERO = '<html>검색총건수 <strong>0</strong> 건</html>'


async def call(name, **args):
    async with Client(mcp) as client:
        result = await client.call_tool(name, {"query": "fixture", **args})
    text = result.content[0].text
    return json.loads(text.split("\n", 1)[1])


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("args,confirmed", [({}, True), ({"page": 2}, False),
    ({"tax_type": "존재하지않는세목"}, False)])
async def test_only_confirmed_first_page_zero_is_marked(monkeypatch, tool, args, confirmed):
    calls = []

    async def fetch(kind, **kwargs):
        calls.append(kind)
        return ZERO

    monkeypatch.setattr(local_tax, "search_html", fetch)
    result = await call(tool, **args)
    assert result["error"]["code"] == "NOT_FOUND"
    assert result["error"].get("detail", {}).get("emptyConfirmed") is (True if confirmed else None)
    assert len(calls) >= 2  # every requested source was checked


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("failure", ["missing_count", "positive_count", "contradiction", "timeout"])
async def test_response_failures_are_never_confirmed(monkeypatch, html_fixture, tool, failure):
    async def fetch(kind, **kwargs):
        if failure == "timeout":
            raise NtsError(ErrorCode.TIMEOUT, "upstream timeout")
        if failure == "missing_count":
            return "<html>maintenance</html>"
        if failure == "positive_count":
            return ZERO.replace(">0<", ">4<")
        # Retain real rows with an explicitly contradictory zero count.
        return ZERO + html_fixture(f"olta_search_{kind}")

    monkeypatch.setattr(local_tax, "search_html", fetch)
    result = await call(tool)
    assert result["error"]["code"] == ("TIMEOUT" if failure == "timeout" else "PARSE_ERROR")
    assert "emptyConfirmed" not in result["error"].get("detail", {})


@pytest.mark.parametrize("tool", TOOLS)
async def test_one_failed_source_prevents_confirmation(monkeypatch, tool):
    calls = []

    async def fetch(kind, **kwargs):
        calls.append(kind)
        return ZERO if len(calls) == 1 else "<html>maintenance</html>"

    monkeypatch.setattr(local_tax, "search_html", fetch)
    result = await call(tool)
    assert len(calls) == 2
    assert result["error"]["code"] == "PARSE_ERROR"
    assert "emptyConfirmed" not in result["error"].get("detail", {})


@pytest.mark.parametrize("tool", TOOLS)
async def test_out_of_range_page_is_not_a_zero_search(monkeypatch, tool):
    async def fetch(kind, **kwargs):
        return ZERO.replace(">0<", ">1<")

    monkeypatch.setattr(local_tax, "search_html", fetch)
    result = await call(tool, page=20)
    assert result["error"]["code"] == "NOT_FOUND"
    assert result["error"]["detail"]["total"] > 0
    assert "emptyConfirmed" not in result["error"]["detail"]
