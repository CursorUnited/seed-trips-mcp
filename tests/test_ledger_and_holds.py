"""Seam tests for Checkpoint 2: trips, JIT details, holds, confirms, and double-entry ledger."""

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

    def advance(self, minutes: int = 0) -> None:
        self.now += timedelta(minutes=minutes)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _spoken(result: Any) -> str:
    first = result.content[0]
    assert isinstance(first, TextContent)
    return first.text


@pytest.mark.anyio
async def test_trip_jit_details_hold_confirm_and_ledger_reconciles(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    clock = FakeClock(datetime(2026, 12, 1, 10, 0, tzinfo=IST))
    server = create_mcp_server(database_url=db_url, clock=clock)

    async with Client(server, raise_exceptions=True) as client:
        await seed_demo_item_for_test(
            db_url,
            item_code="FL-6E312-FLEXI",
            kind="flight",
            title="IndiGo 6E-312 Flexi BOM-GOI",
            base_paise=420_000,
            fuel_paise=80_000,
            gst_paise=25_000,
            airport_charges_paise=35_000,
            convenience_fee_paise=30_000,
            capacity=10,
        )

        # 1. Create trip
        created = await client.call_tool(
            "create_trip",
            {"adults": 2, "budget_rupees": 30000, "origin": "BOM", "destination": "GOI"},
        )
        assert created.is_error is False
        assert created.structured_content is not None
        trip_code = str(created.structured_content["trip_code"])
        assert "simulated" in _spoken(created).lower()

        # 2. Hold without contact details -> Alexa-style prompt for next missing detail
        missing_contact = await client.call_tool(
            "hold_item",
            {"trip_code": trip_code, "item_codes": ["FL-6E312-FLEXI"]},
        )
        assert missing_contact.is_error is True
        assert "mobile" in _spoken(missing_contact).lower()

        # 3. Save contact (masked in response!)
        saved_contact = await client.call_tool(
            "update_trip",
            {
                "trip_code": trip_code,
                "contact_mobile": "9876543210",
                "contact_email": "mukesh@example.com",
            },
        )
        assert saved_contact.is_error is False
        assert "9876543210" not in _spoken(saved_contact)
        assert "3210" in _spoken(saved_contact)

        # 4. Hold without party members -> asks for passenger names
        missing_pax = await client.call_tool(
            "hold_item",
            {"trip_code": trip_code, "item_codes": ["FL-6E312-FLEXI"]},
        )
        assert missing_pax.is_error is True
        assert "passenger" in _spoken(missing_pax).lower() or "name" in _spoken(missing_pax).lower()

        # 5. Save party members (including single-name IndiGo rule)
        saved_pax = await client.call_tool(
            "update_trip",
            {
                "trip_code": trip_code,
                "party_members": [
                    {"title": "Mr", "first_name": "Mukesh", "last_name": "Kumar"},
                    {"title": "Ms", "first_name": "Priya", "last_name": ""},
                ],
            },
        )
        assert saved_pax.is_error is False
        assert saved_pax.structured_content is not None
        assert saved_pax.structured_content["party_members"][1]["last_name"] == "Priya"

        # 6. Hold flight for 2 adults: (4200+800+250+350+300)*2 = 11,800 rupees
        held = await client.call_tool(
            "hold_item",
            {"trip_code": trip_code, "item_codes": ["FL-6E312-FLEXI"]},
        )
        assert held.is_error is False
        assert held.structured_content is not None
        assert held.structured_content["total_rupees"] == 11800
        assert "11,800 rupees" in _spoken(held)

        # 7. Bare confirm targets single pending hold
        confirmed = await client.call_tool("confirm_quote", {"trip_code": trip_code})
        assert confirmed.is_error is False
        assert confirmed.structured_content is not None
        assert confirmed.structured_content["net_spend_rupees"] == 11800
        assert confirmed.structured_content["remaining_budget_rupees"] == 18200

        # 8. Double confirm refused cleanly with zero extra charge
        hold_code = str(held.structured_content["holds"][0]["hold_code"])
        double_confirm = await client.call_tool(
            "confirm_quote",
            {"trip_code": trip_code, "hold_codes": [hold_code]},
        )
        assert double_confirm.is_error is True
        assert "already" in _spoken(double_confirm).lower()

        # 9. Ledger reconciles across all 5 accounts
        ledger = await client.call_tool("get_ledger", {"trip_code": trip_code})
        assert ledger.is_error is False
        assert ledger.structured_content is not None
        data = ledger.structured_content
        assert data["is_balanced"] is True
        assert data["net_spend_rupees"] == 11800
        accts = data["accounts_rupees"]
        assert accts["traveller_card"] == 11800
        assert accts["active_bookings"] == 10000
        assert accts["taxes_and_airport_fees"] == 1200
        assert accts["convenience_fees"] == 600
        assert accts["penalty_and_forfeited_fees"] == 0


@pytest.mark.anyio
async def test_hold_expiry_over_budget_compound_atomic_and_reset_isolation(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'test2.db'}"
    clock = FakeClock(datetime(2026, 12, 1, 10, 0, tzinfo=IST))
    server = create_mcp_server(database_url=db_url, clock=clock)

    async with Client(server, raise_exceptions=True) as client:
        await seed_demo_item_for_test(
            db_url,
            item_code="ACT-SCUBA",
            kind="activity",
            title="Scuba Tour",
            base_paise=350_000,
            fuel_paise=0,
            gst_paise=63_000,
            airport_charges_paise=0,
            convenience_fee_paise=0,
            capacity=10,
        )
        await seed_demo_item_for_test(
            db_url,
            item_code="CAB-SEDAN",
            kind="cab",
            title="Airport Sedan",
            base_paise=95_200,
            fuel_paise=0,
            gst_paise=4_800,
            airport_charges_paise=0,
            convenience_fee_paise=0,
            capacity=10,
        )

        t1 = await client.call_tool("create_trip", {"adults": 1, "budget_rupees": 4500})
        t2 = await client.call_tool("create_trip", {"adults": 1, "budget_rupees": 10000})
        assert t1.structured_content is not None and t2.structured_content is not None
        code1 = str(t1.structured_content["trip_code"])
        code2 = str(t2.structured_content["trip_code"])

        for code in (code1, code2):
            await client.call_tool(
                "update_trip",
                {
                    "trip_code": code,
                    "contact_mobile": "9876543210",
                    "contact_email": "a@b.com",
                    "party_members": [{"title": "Mr", "first_name": "Test", "last_name": "User"}],
                },
            )

        # Hold scuba (4,130) -> fits 4,500 budget; then advance clock 16 min -> expired!
        h_exp = await client.call_tool(
            "hold_item", {"trip_code": code1, "item_codes": ["ACT-SCUBA"]}
        )
        assert h_exp.is_error is False
        clock.advance(minutes=16)
        expired_confirm = await client.call_tool("confirm_quote", {"trip_code": code1})
        assert expired_confirm.is_error is True
        assert "expired" in _spoken(expired_confirm).lower()

        # Hold scuba (4,130) + cab (1,000) -> 5,130 > 4,500 budget -> atomic rollback!
        h1 = await client.call_tool("hold_item", {"trip_code": code1, "item_codes": ["ACT-SCUBA"]})
        h2 = await client.call_tool("hold_item", {"trip_code": code1, "item_codes": ["CAB-SEDAN"]})
        assert h1.structured_content is not None and h2.structured_content is not None
        hc1 = str(h1.structured_content["holds"][0]["hold_code"])
        hc2 = str(h2.structured_content["holds"][0]["hold_code"])

        # Bare confirm with 2 pending holds refuses ambiguity
        ambig = await client.call_tool("confirm_quote", {"trip_code": code1})
        assert ambig.is_error is True
        assert "two" in _spoken(ambig).lower() or "which" in _spoken(ambig).lower()

        # Explicit multi-hold confirm breaks budget -> all-or-nothing refusal (0 spent)
        over = await client.call_tool(
            "confirm_quote", {"trip_code": code1, "hold_codes": [hc1, hc2]}
        )
        assert over.is_error is True
        assert "budget" in _spoken(over).lower()
        summary1 = await client.call_tool("get_trip_summary", {"trip_code": code1})
        assert summary1.structured_content is not None
        assert summary1.structured_content["net_spend_rupees"] == 0

        # Raise budget explicitly -> compound confirm succeeds atomically!
        await client.call_tool(
            "update_trip", {"trip_code": code1, "raise_budget_to_rupees": 6000}
        )
        ok_both = await client.call_tool(
            "confirm_quote", {"trip_code": code1, "hold_codes": [hc1, hc2]}
        )
        assert ok_both.is_error is False
        assert ok_both.structured_content is not None
        assert ok_both.structured_content["net_spend_rupees"] == 5130

        # Book on trip 2, then reset trip 1 -> trip 2 untouched!
        await client.call_tool("hold_item", {"trip_code": code2, "item_codes": ["CAB-SEDAN"]})
        await client.call_tool("confirm_quote", {"trip_code": code2})
        await client.call_tool("reset_demo_data", {"trip_code": code1})

        s1_after = await client.call_tool("get_trip_summary", {"trip_code": code1})
        s2_after = await client.call_tool("get_trip_summary", {"trip_code": code2})
        assert s1_after.structured_content is not None
        assert s2_after.structured_content is not None
        assert s1_after.structured_content["net_spend_rupees"] == 0
        assert s2_after.structured_content["net_spend_rupees"] == 1000


@pytest.mark.anyio
async def test_update_trip_allows_lowering_above_net_spend(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    clock = FakeClock(datetime(2026, 12, 1, 10, 0, tzinfo=IST))
    server = create_mcp_server(database_url=db_url, clock=clock)

    async with Client(server, raise_exceptions=True) as client:
        await seed_demo_item_for_test(
            db_url,
            item_code="CAB-SEDAN",
            kind="cab",
            title="Airport Sedan",
            base_paise=100_000,
            fuel_paise=0,
            gst_paise=0,
            airport_charges_paise=0,
            convenience_fee_paise=0,
            capacity=10,
        )

        created = await client.call_tool(
            "create_trip",
            {"adults": 1, "budget_rupees": 17000, "origin": "MAA", "destination": "BLR"},
        )
        assert created.structured_content is not None
        trip_code = str(created.structured_content["trip_code"])

        # Lowering with zero spend succeeds via budget_rupees
        lowered = await client.call_tool(
            "update_trip", {"trip_code": trip_code, "budget_rupees": 16000}
        )
        assert lowered.is_error is False
        assert lowered.structured_content is not None
        assert lowered.structured_content["budget_rupees"] == 16000
        assert "lowered" in _spoken(lowered).lower()

        # Save contact and passenger, hold & confirm 1,000 rupee cab
        await client.call_tool(
            "update_trip",
            {
                "trip_code": trip_code,
                "contact_mobile": "9876543210",
                "contact_email": "a@example.com",
                "party_members": [{"title": "Mr", "first_name": "Asha", "last_name": "Rao"}],
            },
        )
        await client.call_tool("hold_item", {"trip_code": trip_code, "item_codes": ["CAB-SEDAN"]})
        confirmed = await client.call_tool("confirm_quote", {"trip_code": trip_code})
        assert confirmed.is_error is False

        # Lowering to exactly net spend (1,000) succeeds
        at_spend = await client.call_tool(
            "update_trip", {"trip_code": trip_code, "budget_rupees": 1000}
        )
        assert at_spend.is_error is False
        assert at_spend.structured_content is not None
        assert at_spend.structured_content["budget_rupees"] == 1000

        # Lowering below confirmed net spend (900 < 1,000) is refused
        below_spend = await client.call_tool(
            "update_trip", {"trip_code": trip_code, "budget_rupees": 900}
        )
        assert below_spend.is_error is True
        assert "spend" in _spoken(below_spend).lower()

        # Non-positive budget is refused
        zero_budget = await client.call_tool(
            "update_trip", {"trip_code": trip_code, "budget_rupees": 0}
        )
        assert zero_budget.is_error is True

