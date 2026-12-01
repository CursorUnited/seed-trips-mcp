"""Adversarial edge-case tests trying to break the MCP server with weird inputs and flows."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from mcp import Client

from seed_trips.app import create_mcp_server
from seed_trips.db import IST, seed_demo_item_for_test


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _fixed_clock(dt: datetime):
    return lambda: dt


async def _setup_trip_with_party(
    client: Client, *, budget_rupees: int = 50000, adults: int = 1
) -> str:
    created = await client.call_tool(
        "create_trip",
        {
            "adults": adults,
            "budget_rupees": budget_rupees,
            "origin": "BOM",
            "destination": "GOI",
            "departure_date": "2026-12-20",
        },
    )
    assert created.is_error is False
    assert created.structured_content is not None
    trip_code = str(created.structured_content["trip_code"])

    names = ["Asha", "Vikram", "Neha", "Rohan", "Priya", "Karan"]
    party = [
        {"title": "Mr", "first_name": names[i], "last_name": "Rao", "pax_type": "adult"}
        for i in range(adults)
    ]
    updated = await client.call_tool(
        "update_trip",
        {
            "trip_code": trip_code,
            "contact_mobile": "9876543210",
            "contact_email": "asha@example.com",
            "party_members": party,
        },
    )
    assert updated.is_error is False
    return trip_code


@pytest.mark.anyio
async def test_duplicate_hold_codes_in_confirm_quote_refused_without_double_charge(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'dup_confirm.db'}"
    await seed_demo_item_for_test(
        db_url,
        item_code="FLT-DUP-1",
        kind="flight",
        title="IndiGo 6E-101 BOM-GOI",
        base_paise=400_000,
        fuel_paise=50_000,
        gst_paise=22_500,
        airport_charges_paise=37_500,
        convenience_fee_paise=30_000,
        capacity=5,
        fare_class="Flexi",
        travel_date="2026-12-20",
    )
    server = create_mcp_server(
        database_url=db_url,
        clock=_fixed_clock(datetime(2026, 12, 10, 10, 0, tzinfo=IST)),
    )
    async with Client(server, raise_exceptions=True) as client:
        trip_code = await _setup_trip_with_party(client, budget_rupees=50000, adults=1)
        held = await client.call_tool(
            "hold_item",
            {"trip_code": trip_code, "item_codes": ["FLT-DUP-1"]},
        )
        assert held.is_error is False
        assert held.structured_content is not None
        hold_code = held.structured_content["holds"][0]["hold_code"]

        dup_confirm = await client.call_tool(
            "confirm_quote",
            {"trip_code": trip_code, "hold_codes": [hold_code, hold_code]},
        )
        assert dup_confirm.is_error is True

        summary = await client.call_tool("get_trip_summary", {"trip_code": trip_code})
        assert summary.is_error is False
        assert summary.structured_content is not None
        assert len(summary.structured_content["bookings"]) == 0
        assert summary.structured_content["net_spend_rupees"] == 0


@pytest.mark.anyio
async def test_duplicate_item_codes_in_hold_item_respects_capacity(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'dup_hold.db'}"
    await seed_demo_item_for_test(
        db_url,
        item_code="FLT-CAP-1",
        kind="flight",
        title="IndiGo 6E-102 BOM-GOI",
        base_paise=400_000,
        fuel_paise=50_000,
        gst_paise=22_500,
        airport_charges_paise=37_500,
        convenience_fee_paise=30_000,
        capacity=1,
        fare_class="Flexi",
        travel_date="2026-12-20",
    )
    server = create_mcp_server(
        database_url=db_url,
        clock=_fixed_clock(datetime(2026, 12, 10, 10, 0, tzinfo=IST)),
    )
    async with Client(server, raise_exceptions=True) as client:
        trip_code = await _setup_trip_with_party(client, budget_rupees=50000, adults=1)
        held = await client.call_tool(
            "hold_item",
            {"trip_code": trip_code, "item_codes": ["FLT-CAP-1", "FLT-CAP-1"]},
        )
        assert held.is_error is True


@pytest.mark.anyio
async def test_stale_cancel_or_change_quote_after_booking_cancelled_refuses_cleanly(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'stale_quote.db'}"
    await seed_demo_item_for_test(
        db_url,
        item_code="FLT-STALE-1",
        kind="flight",
        title="IndiGo 6E-103 BOM-GOI",
        base_paise=400_000,
        fuel_paise=50_000,
        gst_paise=22_500,
        airport_charges_paise=37_500,
        convenience_fee_paise=30_000,
        capacity=5,
        fare_class="Flexi",
        travel_date="2026-12-20",
    )
    server = create_mcp_server(
        database_url=db_url,
        clock=_fixed_clock(datetime(2026, 12, 10, 10, 0, tzinfo=IST)),
    )
    async with Client(server, raise_exceptions=True) as client:
        trip_code = await _setup_trip_with_party(client, budget_rupees=50000, adults=1)
        await client.call_tool(
            "hold_item", {"trip_code": trip_code, "item_codes": ["FLT-STALE-1"]}
        )
        booked = await client.call_tool("confirm_quote", {"trip_code": trip_code})
        assert booked.is_error is False
        assert booked.structured_content is not None
        bk_code = booked.structured_content["confirmed_bookings"][0]["booking_code"]

        q1 = await client.call_tool(
            "cancel_booking", {"trip_code": trip_code, "booking_code": bk_code}
        )
        q2 = await client.call_tool(
            "cancel_booking", {"trip_code": trip_code, "booking_code": bk_code}
        )
        q3 = await client.call_tool(
            "change_booking",
            {"trip_code": trip_code, "booking_code": bk_code, "shift_days": 1},
        )
        assert q1.is_error is False and q2.is_error is False and q3.is_error is False
        assert q1.structured_content is not None
        assert q2.structured_content is not None
        assert q3.structured_content is not None
        h1 = q1.structured_content["hold_code"]
        h2 = q2.structured_content["hold_code"]
        h3 = q3.structured_content["hold_code"]

        c1 = await client.call_tool(
            "confirm_quote", {"trip_code": trip_code, "hold_codes": [h1]}
        )
        assert c1.is_error is False

        # Second cancel quote must refuse cleanly (not raise ValueError)
        c2 = await client.call_tool(
            "confirm_quote", {"trip_code": trip_code, "hold_codes": [h2]}
        )
        assert c2.is_error is True

        # Pending change quote on already-cancelled booking must also refuse cleanly
        c3 = await client.call_tool(
            "confirm_quote", {"trip_code": trip_code, "hold_codes": [h3]}
        )
        assert c3.is_error is True

        ledger = await client.call_tool("get_ledger", {"trip_code": trip_code})
        assert ledger.is_error is False
        assert ledger.structured_content is not None
        assert ledger.structured_content["is_balanced"] is True


@pytest.mark.anyio
async def test_negative_nights_and_bad_dates_refused_cleanly(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'bad_dates.db'}"
    await seed_demo_item_for_test(
        db_url,
        item_code="HTL-BAD-1",
        kind="stay",
        title="Beach Villa Goa",
        base_paise=200_000,
        fuel_paise=0,
        gst_paise=24_000,
        airport_charges_paise=0,
        convenience_fee_paise=20_000,
        capacity=5,
        origin=None,
        destination=None,
        fare_class=None,
        travel_date="any",
    )
    server = create_mcp_server(
        database_url=db_url,
        clock=_fixed_clock(datetime(2026, 12, 10, 10, 0, tzinfo=IST)),
    )
    async with Client(server, raise_exceptions=True) as client:
        bad_trip = await client.call_tool(
            "create_trip",
            {
                "adults": 1,
                "budget_rupees": 20000,
                "origin": "BOM",
                "destination": "GOI",
                "departure_date": "tomorrow",
            },
        )
        assert bad_trip.is_error is True

        bad_search = await client.call_tool(
            "search_flights",
            {"origin": "BOM", "destination": "GOI", "travel_date": "2026-02-30"},
        )
        assert bad_search.is_error is True

        trip_code = await _setup_trip_with_party(client, budget_rupees=50000, adults=1)

        for bad_nights in (0, -3):
            res = await client.call_tool(
                "hold_item",
                {"trip_code": trip_code, "item_codes": ["HTL-BAD-1"], "nights": bad_nights},
            )
            assert res.is_error is True

        reversed_dates = await client.call_tool(
            "hold_item",
            {
                "trip_code": trip_code,
                "item_codes": ["HTL-BAD-1"],
                "check_in": "2026-12-22",
                "check_out": "2026-12-20",
            },
        )
        assert reversed_dates.is_error is True

        bad_checkin = await client.call_tool(
            "hold_item",
            {
                "trip_code": trip_code,
                "item_codes": ["HTL-BAD-1"],
                "check_in": "not-a-date",
            },
        )
        assert bad_checkin.is_error is True

        summary = await client.call_tool("get_trip_summary", {"trip_code": trip_code})
        assert summary.structured_content is not None
        assert len(summary.structured_content["pending_holds"]) == 0


@pytest.mark.anyio
async def test_sold_out_search_refuses_without_index_error(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'sold_out.db'}"
    # Seed capacity=1 items in GOI for stay, activity, cab; book them all via another trip
    await seed_demo_item_for_test(
        db_url,
        item_code="HTL-ONLY-1",
        kind="stay",
        title="Tiny Homestay",
        base_paise=200_000,
        fuel_paise=0,
        gst_paise=24_000,
        airport_charges_paise=0,
        convenience_fee_paise=20_000,
        capacity=1,
        origin=None,
        destination=None,
        fare_class=None,
        travel_date="any",
    )
    await seed_demo_item_for_test(
        db_url,
        item_code="ACT-ONLY-1",
        kind="activity",
        title="Kayak Tour",
        base_paise=100_000,
        fuel_paise=0,
        gst_paise=18_000,
        airport_charges_paise=0,
        convenience_fee_paise=10_000,
        capacity=1,
        origin=None,
        destination=None,
        fare_class=None,
        travel_date="any",
    )
    await seed_demo_item_for_test(
        db_url,
        item_code="CAB-ONLY-1",
        kind="cab",
        title="Airport Sedan",
        base_paise=80_000,
        fuel_paise=0,
        gst_paise=4_000,
        airport_charges_paise=0,
        convenience_fee_paise=5_000,
        capacity=1,
        origin=None,
        destination=None,
        fare_class=None,
        travel_date="any",
    )
    server = create_mcp_server(
        database_url=db_url,
        clock=_fixed_clock(datetime(2026, 12, 10, 10, 0, tzinfo=IST)),
    )
    async with Client(server, raise_exceptions=True) as client:
        trip_code = await _setup_trip_with_party(client, budget_rupees=50000, adults=1)
        await client.call_tool(
            "hold_item",
            {"trip_code": trip_code, "item_codes": ["HTL-ONLY-1", "ACT-ONLY-1", "CAB-ONLY-1"]},
        )

        # Now search when capacity is 0
        stay_res = await client.call_tool(
            "search_stays",
            {"city": "GOI", "check_in": "2026-12-20", "check_out": "2026-12-21"},
        )
        act_res = await client.call_tool("search_activities", {"city": "GOI"})
        cab_res = await client.call_tool("search_cabs", {"city": "GOI"})
        assert stay_res.is_error is True
        assert act_res.is_error is True
        assert cab_res.is_error is True


@pytest.mark.anyio
async def test_party_validation_and_change_booking_kind_mismatch(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'party_change.db'}"
    await seed_demo_item_for_test(
        db_url,
        item_code="FLT-CHG-1",
        kind="flight",
        title="IndiGo 6E-201 BOM-GOI",
        base_paise=400_000,
        fuel_paise=50_000,
        gst_paise=22_500,
        airport_charges_paise=37_500,
        convenience_fee_paise=30_000,
        capacity=5,
        fare_class="Flexi",
        travel_date="2026-12-20",
    )
    await seed_demo_item_for_test(
        db_url,
        item_code="HTL-CHG-1",
        kind="stay",
        title="Goa Resort",
        base_paise=200_000,
        fuel_paise=0,
        gst_paise=24_000,
        airport_charges_paise=0,
        convenience_fee_paise=20_000,
        capacity=5,
        origin=None,
        destination=None,
        fare_class=None,
        travel_date="any",
    )
    server = create_mcp_server(
        database_url=db_url,
        clock=_fixed_clock(datetime(2026, 12, 10, 10, 0, tzinfo=IST)),
    )
    async with Client(server, raise_exceptions=True) as client:
        created = await client.call_tool(
            "create_trip",
            {
                "adults": 2,
                "budget_rupees": 50000,
                "origin": "BOM",
                "destination": "GOI",
                "departure_date": "2026-12-20",
            },
        )
        assert created.structured_content is not None
        trip_code = str(created.structured_content["trip_code"])

        # Passing 2 children instead of 2 adults must be refused
        two_children = await client.call_tool(
            "update_trip",
            {
                "trip_code": trip_code,
                "party_members": [
                    {"title": "Mr", "first_name": "Kid", "last_name": "One", "pax_type": "child"},
                    {"title": "Ms", "first_name": "Kid", "last_name": "Two", "pax_type": "child"},
                ],
            },
        )
        assert two_children.is_error is True

        # Passing infant with out-of-bounds linked_adult_idx must be refused
        bad_infant = await client.call_tool(
            "update_trip",
            {
                "trip_code": trip_code,
                "party_members": [
                    {"title": "Mr", "first_name": "Asha", "last_name": "Rao", "pax_type": "adult"},
                    {"title": "Ms", "first_name": "Neha", "last_name": "Rao", "pax_type": "adult"},
                    {
                        "title": "Ms",
                        "first_name": "Baby",
                        "last_name": "Rao",
                        "pax_type": "infant",
                        "dob": "2026-01-01",
                        "linked_adult_idx": 99,
                    },
                ],
            },
        )
        assert bad_infant.is_error is True

        # Valid party + hold + confirm flight and stay
        await client.call_tool(
            "update_trip",
            {
                "trip_code": trip_code,
                "contact_mobile": "9876543210",
                "contact_email": "asha@example.com",
                "party_members": [
                    {"title": "Mr", "first_name": "Asha", "last_name": "Rao", "pax_type": "adult"},
                    {"title": "Ms", "first_name": "Neha", "last_name": "Rao", "pax_type": "adult"},
                ],
            },
        )
        held = await client.call_tool(
            "hold_item",
            {"trip_code": trip_code, "item_codes": ["FLT-CHG-1", "HTL-CHG-1"]},
        )
        assert held.structured_content is not None
        hold_codes = [h["hold_code"] for h in held.structured_content["holds"]]
        booked = await client.call_tool(
            "confirm_quote", {"trip_code": trip_code, "hold_codes": hold_codes}
        )
        assert booked.is_error is False
        assert booked.structured_content is not None
        bk_flight = booked.structured_content["confirmed_bookings"][0]["booking_code"]
        bk_stay = booked.structured_content["confirmed_bookings"][1]["booking_code"]

        # Changing a flight to a stay item_code must be refused
        cross_kind = await client.call_tool(
            "change_booking",
            {"trip_code": trip_code, "booking_code": bk_flight, "new_item_code": "HTL-CHG-1"},
        )
        assert cross_kind.is_error is True

        # Changing a stay with no delta must be refused
        noop_stay = await client.call_tool(
            "change_booking",
            {"trip_code": trip_code, "booking_code": bk_stay},
        )
        assert noop_stay.is_error is True

        # Shifting flight reports booking_code in affected_bookings, not raw DB id
        shift_flt = await client.call_tool(
            "change_booking",
            {"trip_code": trip_code, "booking_code": bk_flight, "shift_days": 1},
        )
        assert shift_flt.is_error is False
        assert shift_flt.structured_content is not None
        assert bk_stay in shift_flt.structured_content["affected_bookings"]


