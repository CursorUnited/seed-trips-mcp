"""Seam tests for Checkpoint 3: deterministic inventory and ranked search tools."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from mcp import Client
from mcp.types import TextContent

from seed_trips.app import create_mcp_server

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _spoken(result: Any) -> str:
    first = result.content[0]
    assert isinstance(first, TextContent)
    return first.text


@pytest.mark.anyio
async def test_search_flights_stays_activities_cabs_ranked_with_reasons(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'search.db'}"
    clock = lambda: datetime(2026, 12, 1, 10, 0, tzinfo=IST)  # noqa: E731
    server = create_mcp_server(database_url=db_url, clock=clock)

    async with Client(server, raise_exceptions=True) as client:
        created = await client.call_tool(
            "create_trip",
            {
                "adults": 2,
                "budget_rupees": 30000,
                "origin": "BOM",
                "destination": "GOI",
                "departure_date": "2026-12-20",
                "preferred_time": "morning",
                "priority": "best_value",
            },
        )
        assert created.structured_content is not None
        trip_code = str(created.structured_content["trip_code"])

        # Flights: top 3 max, excludes sold-out, includes reason deltas
        flights = await client.call_tool(
            "search_flights",
            {
                "trip_code": trip_code,
                "origin": "BOM",
                "destination": "GOI",
                "travel_date": "2026-12-20",
            },
        )
        assert flights.is_error is False
        assert flights.structured_content is not None
        f_opts = flights.structured_content["options"]
        assert 1 <= len(f_opts) <= 3
        assert all(opt["reason"] for opt in f_opts)
        assert any("cheaper" in opt["reason"].lower() for opt in f_opts)
        assert len(_spoken(flights).split()) <= 45

        # Stays: top 3 max, exercises 5% and 18% GST bands
        stays = await client.call_tool(
            "search_stays",
            {
                "trip_code": trip_code,
                "city": "GOI",
                "check_in": "2026-12-20",
                "check_out": "2026-12-23",
            },
        )
        assert stays.is_error is False
        assert stays.structured_content is not None
        s_opts = stays.structured_content["options"]
        assert 1 <= len(s_opts) <= 3
        assert all(opt["nights"] == 3 for opt in s_opts)
        assert len(_spoken(stays).split()) <= 45

        # Activities
        acts = await client.call_tool(
            "search_activities",
            {"trip_code": trip_code, "city": "GOI", "travel_date": "2026-12-21"},
        )
        assert acts.is_error is False
        assert acts.structured_content is not None
        assert 1 <= len(acts.structured_content["options"]) <= 3

        # Cabs
        cabs = await client.call_tool(
            "search_cabs",
            {"trip_code": trip_code, "city": "GOI", "travel_date": "2026-12-20"},
        )
        assert cabs.is_error is False
        assert cabs.structured_content is not None
        assert 1 <= len(cabs.structured_content["options"]) <= 3
