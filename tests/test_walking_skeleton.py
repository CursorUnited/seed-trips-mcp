"""Seam tests for the Checkpoint 1 walking skeleton."""

from __future__ import annotations

import httpx
import pytest
from mcp import Client
from mcp.types import TextContent

from seed_trips.app import create_app, create_mcp_server


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_mcp_ping_tool_returns_spoken_line_and_structured_content() -> None:
    server = create_mcp_server()
    async with Client(server, raise_exceptions=True) as client:
        tools = await client.list_tools()
        names = {t.name for t in tools.tools}
        assert "health_ping" in names

        result = await client.call_tool("health_ping", {})
        assert result.is_error is False
        assert len(result.content) >= 1
        first = result.content[0]
        assert isinstance(first, TextContent)
        assert "ready" in first.text.lower()
        assert result.structured_content is not None
        assert result.structured_content["status"] == "ok"


@pytest.mark.anyio
async def test_asgi_health_and_stateless_mcp_accept_public_host() -> None:
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=transport,
            base_url="https://seed-trips.up.railway.app",
        ) as http,
    ):
        health = await http.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        init_resp = await http.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "judge-test", "version": "1.0"},
                },
            },
        )
        assert init_resp.status_code == 200
        assert "mcp-session-id" not in {k.lower() for k in init_resp.headers}
        body = init_resp.json()
        assert body["result"]["serverInfo"]["name"] == "seed-trips"

        call_resp = await http.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "MCP-Protocol-Version": "2025-11-25",
            },
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "health_ping", "arguments": {}},
            },
        )
        assert call_resp.status_code == 200
        assert call_resp.json()["result"]["structuredContent"]["status"] == "ok"
