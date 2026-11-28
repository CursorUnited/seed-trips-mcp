"""Seam tests for Checkpoint 4: changes, cancellations, fare rules, and dependent repricing."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from mcp import Client
from mcp.types import TextContent

from seed_trips.app import create_mcp_server
from seed_trips.db import seed_demo_item_for_test

IST = ZoneInfo("Asia/Kolkata")


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def set_time(self, dt: datetime) -> None:
        self.now = dt


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _spoken(result: Any) -> str:
    first = result.content[0]
    assert isinstance(first, TextContent)
    return first.text


async def _setup_trip_with_details(client: Client, budget: int) -> str:
    created = await client.call_tool(
        "create_trip",
        {
            "adults": 2,
            "budget_rupees": budget,
            "origin": "BOM",
            "destination": "GOI",
            "departure_date": "2026-12-20",
        },
    )
    assert created.structured_content is not None
    code = str(created.structured_content["trip_code"])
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
    return code


@pytest.mark.anyio
async def test_flight_ripple_change_stay_shrink_flexi_cancel_and_double_cancel(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'changes.db'}"
    clock = FakeClock(datetime(2026, 12, 1, 10, 0, tzinfo=IST))
    server = create_mcp_server(database_url=db_url, clock=clock)

    async with Client(server, raise_exceptions=True) as client:
        code = await _setup_trip_with_details(client, budget=35000)

        # Book Flexi flight (11,800), 3-night Lemon Tree stay (15,750), and Sedan cab (1,000)
        await client.call_tool(
            "search_flights",
            {"trip_code": code, "origin": "BOM", "destination": "GOI", "travel_date": "2026-12-20"},
        )
        await client.call_tool(
            "search_stays",
            {"trip_code": code, "city": "GOI", "check_in": "2026-12-20", "check_out": "2026-12-23"},
        )
        await client.call_tool(
            "search_cabs",
            {"trip_code": code, "city": "GOI", "travel_date": "2026-12-20"},
        )

        h_fl = await client.call_tool(
            "hold_item", {"trip_code": code, "item_codes": ["FL-BOMGOI-2026-12-20-6E-312-FLEXI"]}
        )
        assert h_fl.is_error is False
        c_fl = await client.call_tool("confirm_quote", {"trip_code": code})
        assert c_fl.is_error is False
        fl_code = str(c_fl.structured_content["confirmed_bookings"][0]["booking_code"])  # type: ignore[index]

        h_st = await client.call_tool(
            "hold_item",
            {
                "trip_code": code,
                "item_codes": ["ST-GOI-LEMON"],
                "check_in": "2026-12-20",
                "check_out": "2026-12-23",
            },
        )
        assert h_st.is_error is False
        c_st = await client.call_tool("confirm_quote", {"trip_code": code})
        assert c_st.is_error is False

        h_cb = await client.call_tool(
            "hold_item", {"trip_code": code, "item_codes": ["CAB-GOI-SEDAN"]}
        )
        assert h_cb.is_error is False
        c_cb = await client.call_tool("confirm_quote", {"trip_code": code})
        assert c_cb.is_error is False

        # Change #1: shift flight +1 day -> dependent ripple updates stay + cab atomically!
        chg_q = await client.call_tool(
            "change_booking",
            {"trip_code": code, "booking_code": fl_code, "shift_days": 1},
        )
        assert chg_q.is_error is False
        assert "stay" in _spoken(chg_q).lower() or "hotel" in _spoken(chg_q).lower()
        assert "cab" in _spoken(chg_q).lower()
        chg_applied = await client.call_tool("confirm_quote", {"trip_code": code})
        assert chg_applied.is_error is False

        summary_after_c1 = await client.call_tool("get_trip_summary", {"trip_code": code})
        assert summary_after_c1.structured_content is not None
        bks = {b["kind"]: b for b in summary_after_c1.structured_content["bookings"]}
        assert bks["flight"]["start_date"] == "2026-12-21"
        assert bks["stay"]["start_date"] == "2026-12-21"
        assert bks["stay"]["end_date"] == "2026-12-24"
        assert bks["cab"]["start_date"] == "2026-12-21"

        # Change #2: check out a day earlier -> 5,250 downward refund
        shrink_q = await client.call_tool(
            "change_booking",
            {"trip_code": code, "category": "stay", "checkout_delta_days": -1},
        )
        assert shrink_q.is_error is False
        assert "5,250 rupees" in _spoken(shrink_q)
        shrink_applied = await client.call_tool("confirm_quote", {"trip_code": code})
        assert shrink_applied.is_error is False

        # Cancel Flexi flight -> 3,000 penalty (1,500 * 2), 600 conv fee kept, rest refunded!
        can_q = await client.call_tool(
            "cancel_booking", {"trip_code": code, "booking_code": fl_code}
        )
        assert can_q.is_error is False
        assert "3,000 rupees" in _spoken(can_q)
        can_applied = await client.call_tool("confirm_quote", {"trip_code": code})
        assert can_applied.is_error is False

        # Double-cancel refusal
        dbl = await client.call_tool(
            "cancel_booking", {"trip_code": code, "booking_code": fl_code}
        )
        assert dbl.is_error is True
        assert "already cancelled" in _spoken(dbl).lower()

        # Ledger must reconcile 100%
        ledger = await client.call_tool("get_ledger", {"trip_code": code})
        assert ledger.structured_content is not None
        assert ledger.structured_content["is_balanced"] is True
        accts = ledger.structured_content["accounts_rupees"]
        assert accts["convenience_fees"] == 600
        assert accts["penalty_and_forfeited_fees"] == 3000
        # Active: 2-night stay (10,500) + cab (1,000) = 11,500 + 600 + 3,000 = 15,100
        assert ledger.structured_content["net_spend_rupees"] == 15100


@pytest.mark.anyio
async def test_saver_rules_and_cutoff_penalties(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'rules.db'}"
    start = datetime(2026, 12, 18, 10, 0, tzinfo=IST)
    clock = FakeClock(start)
    server = create_mcp_server(database_url=db_url, clock=clock)

    async with Client(server, raise_exceptions=True) as client:
        await seed_demo_item_for_test(
            db_url,
            item_code="FL-SAVER",
            kind="flight",
            title="Akasa Saver",
            fare_class="Saver",
            travel_date="2026-12-20",
            base_paise=300_000,
            fuel_paise=60_000,
            gst_paise=18_000,
            airport_charges_paise=35_000,
            convenience_fee_paise=30_000,
            capacity=10,
        )
        code = await _setup_trip_with_details(client, budget=30000)
        await client.call_tool("hold_item", {"trip_code": code, "item_codes": ["FL-SAVER"]})
        conf = await client.call_tool("confirm_quote", {"trip_code": code})
        assert conf.structured_content is not None
        bk_code = str(conf.structured_content["confirmed_bookings"][0]["booking_code"])

        # Saver change refused
        chg = await client.call_tool(
            "change_booking", {"trip_code": code, "booking_code": bk_code, "shift_days": 1}
        )
        assert chg.is_error is True
        assert "saver" in _spoken(chg).lower()

        # Saver cancel refunds airport charges only (350 * 2 = 700 rupees)
        can = await client.call_tool(
            "cancel_booking", {"trip_code": code, "booking_code": bk_code}
        )
        assert can.is_error is False
        assert "700 rupees" in _spoken(can)
        await client.call_tool("confirm_quote", {"trip_code": code})

        # Inside 48h stay penalty (1 night)
        await client.call_tool(
            "search_stays",
            {"trip_code": code, "city": "GOI", "check_in": "2026-12-20", "check_out": "2026-12-23"},
        )
        await client.call_tool(
            "hold_item",
            {
                "trip_code": code,
                "item_codes": ["ST-GOI-LEMON"],
                "check_in": "2026-12-20",
                "check_out": "2026-12-23",
            },
        )
        st_conf = await client.call_tool("confirm_quote", {"trip_code": code})
        assert st_conf.structured_content is not None
        st_code = str(st_conf.structured_content["confirmed_bookings"][0]["booking_code"])

        # Advance inside 48h of 2026-12-20 15:00 IST (e.g. Dec 19 10:00 IST)
        clock.set_time(start + timedelta(days=1))
        st_can = await client.call_tool(
            "cancel_booking", {"trip_code": code, "booking_code": st_code}
        )
        assert st_can.is_error is False
        # 1 night = 5,250 penalty, 2 nights = 10,500 refund
        assert "5,250 rupees" in _spoken(st_can)
        await client.call_tool("confirm_quote", {"trip_code": code})

        ledger = await client.call_tool("get_ledger", {"trip_code": code})
        assert ledger.structured_content is not None
        assert ledger.structured_content["is_balanced"] is True
