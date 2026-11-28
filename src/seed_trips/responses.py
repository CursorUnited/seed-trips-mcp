"""Standard MCP response builders and masked stdout JSON logging."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Awaitable, Callable

from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel

INVENTORY_NOTICE = "Simulated inventory — not affiliated with any airline or hotel."


def tool_ok(payload: BaseModel, spoken_line: str) -> CallToolResult:
    """Build a standard MCP success result with spoken text, JSON mirror, and structuredContent."""
    return CallToolResult(
        content=[
            TextContent(type="text", text=spoken_line),
            TextContent(type="text", text=payload.model_dump_json()),
        ],
        structured_content=payload.model_dump(mode="json"),
    )


def tool_refusal(spoken_refusal: str) -> CallToolResult:
    """Build a speakable MCP tool refusal without structuredContent."""
    return CallToolResult(
        content=[TextContent(type="text", text=spoken_refusal)],
        is_error=True,
    )


def log_tool_event(
    *,
    timestamp_ist: str,
    tool_name: str,
    trip_code: str | None,
    duration_ms: float,
    outcome: str,
    detail: str | None = None,
) -> None:
    """Emit one structured JSON log line to stdout (never unmasked PII)."""
    record: dict[str, object] = {
        "timestamp_ist": timestamp_ist,
        "tool_name": tool_name,
        "trip_code": trip_code,
        "duration_ms": round(duration_ms, 2),
        "outcome": outcome,
    }
    if detail is not None:
        record["detail"] = detail
    sys.stdout.write(json.dumps(record) + "\n")
    sys.stdout.flush()


async def run_logged(
    *,
    tool_name: str,
    trip_code: str | None,
    now_iso: str,
    fn: Callable[[], Awaitable[CallToolResult]],
) -> CallToolResult:
    """Execute a tool handler and emit structured JSON telemetry."""
    start = time.perf_counter()
    try:
        result = await fn()
    except Exception as exc:
        elapsed = (time.perf_counter() - start) * 1000.0
        log_tool_event(
            timestamp_ist=now_iso,
            tool_name=tool_name,
            trip_code=trip_code,
            duration_ms=elapsed,
            outcome="error",
            detail=repr(exc),
        )
        raise

    elapsed = (time.perf_counter() - start) * 1000.0
    outcome = "refusal" if result.is_error else "ok"
    detail = (
        result.content[0].text
        if result.is_error and result.content and isinstance(result.content[0], TextContent)
        else None
    )
    log_tool_event(
        timestamp_ist=now_iso,
        tool_name=tool_name,
        trip_code=trip_code,
        duration_ms=elapsed,
        outcome=outcome,
        detail=detail,
    )
    return result
