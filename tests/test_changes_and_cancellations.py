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


@pytest.mark.anyio
async def test_partial_loss_cancellations_reconcile_every_rupee(tmp_path: Path) -> None:
    """Adversarial check: book items, cancel with partial/total losses, verify every rupee."""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'adversarial_cancel.db'}"
    # 2026-12-19 12:00 IST -> inside 48h for 2026-12-20 15:00 stay
    now = datetime(2026, 12, 19, 12, 0, tzinfo=IST)
    clock = FakeClock(now)
    server = create_mcp_server(database_url=db_url, clock=clock)

    async with Client(server, raise_exceptions=True) as client:
        # Saver flight (2 adults):
        # base=3000, fuel=600, gst=180, airport=350, conv=300 -> 4430 * 2 = 8860 total
        await seed_demo_item_for_test(
            db_url,
            item_code="FL-ADV-SAVER",
            kind="flight",
            title="Akasa Saver BOM-GOI",
            fare_class="Saver",
            travel_date="2026-12-20",
            base_paise=300_000,
            fuel_paise=60_000,
            gst_paise=18_000,
            airport_charges_paise=35_000,
            convenience_fee_paise=30_000,
            capacity=10,
        )
        # Stay (3 nights, 2026-12-20 -> 2026-12-23):
        # per night: base=2000, gst=240 -> 2240/night; 3 nights = 6720 + 200 conv = 6920
        await seed_demo_item_for_test(
            db_url,
            item_code="ST-ADV-STAY",
            kind="stay",
            title="Test Stay GOI",
            city="GOI",
            base_paise=200_000,
            fuel_paise=0,
            gst_paise=24_000,
            airport_charges_paise=0,
            convenience_fee_paise=20_000,
            capacity=10,
        )
        # Activity on 2026-12-20 (2 adults):
        # per pax: base=1000, gst=180, conv=50 -> 2000 base + 360 gst + 100 conv = 2460
        await seed_demo_item_for_test(
            db_url,
            item_code="ACT-ADV",
            kind="activity",
            title="Scuba GOI",
            city="GOI",
            travel_date="2026-12-20",
            base_paise=100_000,
            fuel_paise=0,
            gst_paise=18_000,
            airport_charges_paise=0,
            convenience_fee_paise=5_000,
            capacity=10,
        )
        # Cab on 2026-12-20 (per unit):
        # base=1000, gst=50, conv=50 -> 1100
        await seed_demo_item_for_test(
            db_url,
            item_code="CAB-ADV",
            kind="cab",
            title="Sedan GOI",
            city="GOI",
            travel_date="2026-12-20",
            base_paise=100_000,
            fuel_paise=0,
            gst_paise=5_000,
            airport_charges_paise=0,
            convenience_fee_paise=5_000,
            capacity=10,
        )

        code = await _setup_trip_with_details(client, budget=25000)

        # Book all 4 items: 8860 + 6920 + 2460 + 1100 = 19,340 total paid
        booking_codes: dict[str, str] = {}
        for item_code, extra in [
            ("FL-ADV-SAVER", {}),
            ("ST-ADV-STAY", {"check_in": "2026-12-20", "check_out": "2026-12-23"}),
            ("ACT-ADV", {}),
            ("CAB-ADV", {}),
        ]:
            h = await client.call_tool(
                "hold_item", {"trip_code": code, "item_codes": [item_code], **extra}
            )
            assert h.is_error is False
            c = await client.call_tool("confirm_quote", {"trip_code": code})
            assert c.is_error is False
            assert c.structured_content is not None
            bk = c.structured_content["confirmed_bookings"][0]
            booking_codes[item_code] = str(bk["booking_code"])

        # 1. Cancel Saver flight -> refunds airport (700), forfeits 7,560, conv kept (600)
        c1 = await client.call_tool(
            "cancel_booking", {"trip_code": code, "booking_code": booking_codes["FL-ADV-SAVER"]}
        )
        assert c1.is_error is False
        await client.call_tool("confirm_quote", {"trip_code": code})

        # 2. Cancel Stay inside 48h -> 1 night penalty (2,240), refunds 4,480, conv kept (200)
        c2 = await client.call_tool(
            "cancel_booking", {"trip_code": code, "booking_code": booking_codes["ST-ADV-STAY"]}
        )
        assert c2.is_error is False
        await client.call_tool("confirm_quote", {"trip_code": code})

        # 3. Advance to 2026-12-20 09:00 IST (1h before 10:00 cab/activity):
        #    - Activity inside 24h -> 100% penalty (2,360), refunds 0, conv kept (100)
        #    - Cab inside 2h -> 50% penalty (525), refunds 525, conv kept (50)
        clock.set_time(datetime(2026, 12, 20, 9, 0, tzinfo=IST))
        c3 = await client.call_tool(
            "cancel_booking", {"trip_code": code, "booking_code": booking_codes["ACT-ADV"]}
        )
        assert c3.is_error is False
        await client.call_tool("confirm_quote", {"trip_code": code})

        c4 = await client.call_tool(
            "cancel_booking", {"trip_code": code, "booking_code": booking_codes["CAB-ADV"]}
        )
        assert c4.is_error is False
        await client.call_tool("confirm_quote", {"trip_code": code})

        # Verify every single ledger account and double-entry invariant
        ledger = await client.call_tool("get_ledger", {"trip_code": code})
        assert ledger.is_error is False
        assert ledger.structured_content is not None
        sc = ledger.structured_content
        assert sc["is_balanced"] is True
        total_debits = sum(
            e["debit_rupees"] for j in sc["journals"] for e in j["entries"]
        )
        total_credits = sum(
            e["credit_rupees"] for j in sc["journals"] for e in j["entries"]
        )
        assert total_debits == total_credits
        for j in sc["journals"]:
            assert sum(e["debit_rupees"] for e in j["entries"]) == sum(
                e["credit_rupees"] for e in j["entries"]
            )

        accts = sc["accounts_rupees"]
        # All bookings cancelled -> active_bookings and taxes_and_airport_fees must be 0
        assert accts["active_bookings"] == 0
        assert accts["taxes_and_airport_fees"] == 0
        # Convenience fees never refunded: 600 + 600 (3n stay) + 100 + 50 = 1350
        assert accts["convenience_fees"] == 1350
        # Penalties: 7560 (Saver) + 2240 (Stay) + 2360 (Activity) + 525 (Cab) = 12,685
        assert accts["penalty_and_forfeited_fees"] == 12685
        # Total paid 19,740 - total refunded (700 + 4480 + 0 + 525 = 5,705) = 14,035
        assert accts["traveller_card"] == 14035
        assert sc["net_spend_rupees"] == 14035
        assert sc["remaining_budget_rupees"] == 25000 - 14035
        assert (
            accts["active_bookings"]
            + accts["taxes_and_airport_fees"]
            + accts["convenience_fees"]
            + accts["penalty_and_forfeited_fees"]
            == sc["net_spend_rupees"]
        )

        # Lowering budget below lost+fee net spend (14,035) must be refused
        bad_lower = await client.call_tool(
            "update_trip", {"trip_code": code, "budget_rupees": 14034}
        )
        assert bad_lower.is_error is True

        # Lowering budget to exact net spend (14,035) succeeds with 0 remaining
        exact_lower = await client.call_tool(
            "update_trip", {"trip_code": code, "budget_rupees": 14035}
        )
        assert exact_lower.is_error is False
        assert exact_lower.structured_content is not None
        assert exact_lower.structured_content["budget_rupees"] == 14035

        final_ledger = await client.call_tool("get_ledger", {"trip_code": code})
        assert final_ledger.structured_content is not None
        assert final_ledger.structured_content["remaining_budget_rupees"] == 0
        assert final_ledger.structured_content["is_balanced"] is True

