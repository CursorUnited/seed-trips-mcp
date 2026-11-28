"""End-to-end 10-step finale acceptance test and read-only HTML ledger audit test."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from mcp import Client
from mcp.types import TextContent

from seed_trips.app import create_app, create_mcp_server

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _spoken(result: Any) -> str:
    first = result.content[0]
    assert isinstance(first, TextContent)
    assert len(first.text.split()) <= 45
    return first.text


@pytest.mark.anyio
async def test_ten_step_finale_script_and_html_ledger_page(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'finale.db'}"
    clock = lambda: datetime(2026, 12, 1, 10, 0, tzinfo=IST)  # noqa: E731
    server = create_mcp_server(database_url=db_url, clock=clock)

    async with Client(server, raise_exceptions=True) as client:
        # Step 1: Create trip
        c = await client.call_tool(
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
        assert c.is_error is False and c.structured_content is not None
        code = str(c.structured_content["trip_code"])
        assert "simulated" in _spoken(c).lower()

        # Step 2: Search flights with server reasons
        fl = await client.call_tool(
            "search_flights",
            {"trip_code": code, "origin": "BOM", "destination": "GOI", "travel_date": "2026-12-20"},
        )
        assert fl.is_error is False and fl.structured_content is not None
        assert len(fl.structured_content["options"]) == 3
        _spoken(fl)

        # Step 3: JIT contact & party details + hold IndiGo Flexi
        await client.call_tool(
            "update_trip",
            {
                "trip_code": code,
                "contact_mobile": "9876543210",
                "contact_email": "mukesh@example.com",
                "party_members": [
                    {"title": "Mr", "first_name": "Mukesh", "last_name": "Kumar"},
                    {"title": "Ms", "first_name": "Priya", "last_name": "Nair"},
                ],
            },
        )
        h_fl = await client.call_tool(
            "hold_item", {"trip_code": code, "item_codes": ["FL-BOMGOI-2026-12-20-6E-312-FLEXI"]}
        )
        assert h_fl.is_error is False
        assert "11,800 rupees" in _spoken(h_fl)

        # Step 4: Confirm flight + search stays
        cf_fl = await client.call_tool("confirm_quote", {"trip_code": code})
        assert cf_fl.is_error is False and cf_fl.structured_content is not None
        fl_bk = str(cf_fl.structured_content["confirmed_bookings"][0]["booking_code"])
        st = await client.call_tool(
            "search_stays",
            {"trip_code": code, "city": "GOI", "check_in": "2026-12-20", "check_out": "2026-12-23"},
        )
        assert st.is_error is False
        _spoken(st)

        # Step 5: Book Lemon Tree stay + hit budget refusal on Scuba
        await client.call_tool(
            "hold_item",
            {
                "trip_code": code,
                "item_codes": ["ST-GOI-LEMON"],
                "check_in": "2026-12-20",
                "check_out": "2026-12-23",
            },
        )
        await client.call_tool("confirm_quote", {"trip_code": code})
        await client.call_tool(
            "search_activities",
            {"trip_code": code, "city": "GOI", "travel_date": "2026-12-21"},
        )
        scuba_refusal = await client.call_tool(
            "hold_item", {"trip_code": code, "item_codes": ["ACT-GOI-SCUBA"]}
        )
        assert scuba_refusal.is_error is True
        assert "budget" in _spoken(scuba_refusal).lower()

        # Step 6: Raise budget & atomically book Scuba + Airport Sedan
        await client.call_tool("update_trip", {"trip_code": code, "raise_budget_to_rupees": 35000})
        await client.call_tool(
            "search_cabs", {"trip_code": code, "city": "GOI", "travel_date": "2026-12-20"}
        )
        h_combo = await client.call_tool(
            "hold_item", {"trip_code": code, "item_codes": ["ACT-GOI-SCUBA", "CAB-GOI-SEDAN"]}
        )
        assert h_combo.is_error is False and h_combo.structured_content is not None
        hold_codes = [h["hold_code"] for h in h_combo.structured_content["holds"]]
        cf_combo = await client.call_tool(
            "confirm_quote", {"trip_code": code, "hold_codes": hold_codes}
        )
        assert cf_combo.is_error is False

        # Step 7: Change #1 — shift flight +1 day (ripples stay + cab)
        await client.call_tool(
            "change_booking", {"trip_code": code, "booking_code": fl_bk, "shift_days": 1}
        )
        await client.call_tool("confirm_quote", {"trip_code": code})

        # Step 8: Change #2 — check out a day earlier (5,250 refund)
        await client.call_tool(
            "change_booking", {"trip_code": code, "category": "stay", "checkout_delta_days": -1}
        )
        await client.call_tool("confirm_quote", {"trip_code": code})

        # Step 9: Cancel Flexi flight + double-cancel refusal
        await client.call_tool("cancel_booking", {"trip_code": code, "booking_code": fl_bk})
        await client.call_tool("confirm_quote", {"trip_code": code})
        dbl = await client.call_tool("cancel_booking", {"trip_code": code, "booking_code": fl_bk})
        assert dbl.is_error is True
        assert "already cancelled" in _spoken(dbl).lower()

        # Step 10: Final ledger audit
        led = await client.call_tool("get_ledger", {"trip_code": code})
        assert led.is_error is False and led.structured_content is not None
        assert led.structured_content["is_balanced"] is True
        assert "reconciles" in _spoken(led).lower()

    # Check read-only HTML ledger page over ASGI HTTP
    app = create_app(database_url=db_url, clock=clock)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=transport, base_url="https://seed-trips.up.railway.app"
        ) as http,
    ):
        page = await http.get(f"/ledger/{code}")
        assert page.status_code == 200
        html = page.text
        assert "RECONCILED" in html
        assert "9876543210" not in html
        assert "3210" in html
        assert "Simulated inventory" in html

        missing = await http.get("/ledger/NOPE-0000")
        assert missing.status_code == 404
