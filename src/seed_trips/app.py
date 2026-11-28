"""ASGI and MCP server entrypoint for seed-trips."""

from __future__ import annotations

from typing import Annotated

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

SERVER_INSTRUCTIONS = (
    "Voice-first Indian trip planner with a double-entry rupee ledger. "
    "Always read the server's spoken_line and recommendation reasons aloud; "
    "never invent prices, fees, or reasons. Never confirm a booking or change "
    "before speaking the price and penalty rules and hearing an explicit yes. "
    "Simulated inventory — not affiliated with any airline or hotel."
)


class HealthStatus(BaseModel):
    """Health check response payload."""

    status: str
    spoken_line: str


def create_mcp_server() -> MCPServer:
    """Create and configure the stateless MCP server instance."""
    mcp = MCPServer("seed-trips", version="0.1.0", instructions=SERVER_INSTRUCTIONS)

    @mcp.tool(
        title="Health ping",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def health_ping() -> Annotated[CallToolResult, HealthStatus]:
        """Verify the trip booking MCP server is reachable and ready."""
        payload = HealthStatus(
            status="ok",
            spoken_line="Trip planner server is ready.",
        )
        return CallToolResult(
            content=[
                TextContent(type="text", text=payload.spoken_line),
                TextContent(type="text", text=payload.model_dump_json()),
            ],
            structured_content=payload.model_dump(mode="json"),
        )

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        del request
        return JSONResponse({"status": "ok"})

    return mcp


def create_app() -> Starlette:
    """Build the Streamable HTTP Starlette ASGI application."""
    mcp = create_mcp_server()
    return mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


app = create_app()
