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


def fixed_clock() -> datetime:
    return datetime(2026, 12, 10, 10, 0, tzinfo=IST)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _adult(first: str, last: str = "Shah", title: str = "Mr") -> dict[str, Any]:
    return {"title": title, "first_name": first, "last_name": last, "pax_type": "adult"}


def _child(first: str, last: str = "Shah", title: str = "Mr") -> dict[str, Any]:
    return {"title": title, "first_name": first, "last_name": last, "pax_type": "child"}


def _infant(
    first: str,
    dob: str,
    linked_adult_idx: int,
    last: str = "Shah",
    title: str = "Ms",
) -> dict[str, Any]:
    return {
        "title": title,
        "first_name": first,
        "last_name": last,
        "pax_type": "infant",
        "dob": dob,
        "linked_adult_idx": linked_adult_idx,
    }


@pytest.mark.anyio
async def test_infant_dob_validation_and_one_infant_per_adult(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'bands_val.db'}"
    mcp = create_mcp_server(database_url=db_url, clock=fixed_clock)

    async with Client(mcp, raise_exceptions=True) as client:
        created = (
            await client.call_tool(
                "create_trip",
                {
                    "adults": 2,
                    "budget_rupees": 50000,
                    "origin": "BOM",
                    "destination": "GOI",
                    "departure_date": "2026-12-20",
                },
            )
        ).structured_content
        assert created is not None
        code = str(created["trip_code"])

        too_young = await client.call_tool(
            "update_trip",
            {
                "trip_code": code,
                "contact_mobile": "9876543210",
                "contact_email": "family@example.com",
                "party_members": [
                    _adult("Aarav"),
                    _adult("Meera", title="Ms"),
                    _infant("Tara", "2026-12-16", 0),
                ],
            },
        )
        assert too_young.is_error is True
        assert isinstance(too_young.content[0], TextContent)
        assert "7 days" in too_young.content[0].text

        too_old = await client.call_tool(
            "update_trip",
            {
                "trip_code": code,
                "party_members": [
                    _adult("Aarav"),
                    _adult("Meera", title="Ms"),
                    _infant("Tara", "2024-12-20", 0),
                ],
            },
        )
        assert too_old.is_error is True
        assert isinstance(too_old.content[0], TextContent)
        assert "under 2" in too_old.content[0].text.lower()

        two_on_one_adult = await client.call_tool(
            "update_trip",
            {
                "trip_code": code,
                "party_members": [
                    _adult("Aarav"),
                    _adult("Meera", title="Ms"),
                    _infant("Tara", "2025-06-01", 0),
                    _infant("Veer", "2025-06-01", 0, title="Mr"),
                ],
            },
        )
        assert two_on_one_adult.is_error is True
        assert isinstance(two_on_one_adult.content[0], TextContent)
        assert "at most one" in two_on_one_adult.content[0].text.lower()

        valid = await client.call_tool(
            "update_trip",
            {
                "trip_code": code,
                "party_members": [
                    _adult("Aarav"),
                    _adult("Meera", title="Ms"),
                    _child("Rohan"),
                    _infant("Tara", "2025-06-01", 0),
                ],
            },
        )
        assert valid.is_error is False


@pytest.mark.anyio
async def test_band_pricing_and_room_capacity_reconcile(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'bands_price.db'}"
    mcp = create_mcp_server(database_url=db_url, clock=fixed_clock)

    async with Client(mcp, raise_exceptions=True) as client:
        adult_trip = (
            await client.call_tool(
                "create_trip",
                {
                    "adults": 2,
                    "budget_rupees": 60000,
                    "origin": "BOM",
                    "destination": "GOI",
                    "departure_date": "2026-12-20",
                    "priority": "cheapest",
                },
            )
        ).structured_content
        assert adult_trip is not None
        adult_code = str(adult_trip["trip_code"])

        adult_flights = (
            await client.call_tool(
                "search_flights",
                {
                    "origin": "BOM",
                    "destination": "GOI",
                    "travel_date": "2026-12-20",
                    "trip_code": adult_code,
                },
            )
        ).structured_content
        adult_stays = (
            await client.call_tool(
                "search_stays",
                {
                    "city": "GOI",
                    "check_in": "2026-12-20",
                    "check_out": "2026-12-21",
                    "trip_code": adult_code,
                },
            )
        ).structured_content
        adult_acts = (
            await client.call_tool(
                "search_activities",
                {"city": "GOI", "travel_date": "2026-12-20", "trip_code": adult_code},
            )
        ).structured_content
        assert adult_flights is not None and adult_stays is not None and adult_acts is not None
        two_adult_flight_price = int(adult_flights["options"][0]["total_rupees"])
        two_adult_stay_price = int(adult_stays["options"][0]["total_rupees"])
        two_adult_act_price = int(adult_acts["options"][0]["total_rupees"])

        fam_trip = (
            await client.call_tool(
                "create_trip",
                {
                    "adults": 2,
                    "budget_rupees": 60000,
                    "origin": "BOM",
                    "destination": "GOI",
                    "departure_date": "2026-12-20",
                    "priority": "cheapest",
                },
            )
        ).structured_content
        assert fam_trip is not None
        fam_code = str(fam_trip["trip_code"])
        await client.call_tool(
            "update_trip",
            {
                "trip_code": fam_code,
                "contact_mobile": "9876543210",
                "contact_email": "family@example.com",
                "party_members": [
                    _adult("Aarav"),
                    _adult("Meera", title="Ms"),
                    _child("Rohan"),
                    _infant("Tara", "2025-06-01", 0),
                ],
            },
        )

        fam_flights = (
            await client.call_tool(
                "search_flights",
                {
                    "origin": "BOM",
                    "destination": "GOI",
                    "travel_date": "2026-12-20",
                    "trip_code": fam_code,
                },
            )
        ).structured_content
        assert fam_flights is not None
        flt_opt: dict[str, Any] = fam_flights["options"][0]
        flt_total = int(flt_opt["total_rupees"])
        assert flt_total > two_adult_flight_price
        assert flt_total < int(two_adult_flight_price * 1.5) + 1575

        fam_stays = (
            await client.call_tool(
                "search_stays",
                {
                    "city": "GOI",
                    "check_in": "2026-12-20",
                    "check_out": "2026-12-21",
                    "trip_code": fam_code,
                },
            )
        ).structured_content
        assert fam_stays is not None
        stay_opt: dict[str, Any] = fam_stays["options"][0]
        stay_total = int(stay_opt["total_rupees"])
        assert stay_total == two_adult_stay_price

        fam_acts = (
            await client.call_tool(
                "search_activities",
                {"city": "GOI", "travel_date": "2026-12-20", "trip_code": fam_code},
            )
        ).structured_content
        assert fam_acts is not None
        act_opt: dict[str, Any] = fam_acts["options"][0]
        act_total = int(act_opt["total_rupees"])
        assert two_adult_act_price < act_total < int(two_adult_act_price * 1.5)

        held = (
            await client.call_tool(
                "hold_item",
                {
                    "trip_code": fam_code,
                    "item_codes": [
                        str(flt_opt["item_code"]),
                        str(stay_opt["item_code"]),
                        str(act_opt["item_code"]),
                    ],
                    "check_in": "2026-12-20",
                    "check_out": "2026-12-21",
                },
            )
        ).structured_content
        assert held is not None
        expected_total = flt_total + stay_total + act_total
        assert abs(int(held["total_rupees"]) - expected_total) <= 2

        hold_codes = [str(h["hold_code"]) for h in held["holds"]]
        confirmed = (
            await client.call_tool(
                "confirm_quote", {"trip_code": fam_code, "hold_codes": hold_codes}
            )
        ).structured_content
        assert confirmed is not None
        assert int(confirmed["net_spend_rupees"]) == int(held["total_rupees"])

        ledger = (
            await client.call_tool("get_ledger", {"trip_code": fam_code})
        ).structured_content
        assert ledger is not None
        assert ledger["is_balanced"] is True

        await client.call_tool(
            "update_trip",
            {
                "trip_code": fam_code,
                "party_members": [
                    _adult("Aarav"),
                    _adult("Meera", title="Ms"),
                    _child("Rohan"),
                    _child("Ananya", title="Ms"),
                    _infant("Tara", "2025-06-01", 0),
                ],
            },
        )
        two_room_stays = (
            await client.call_tool(
                "search_stays",
                {
                    "city": "GOI",
                    "check_in": "2026-12-20",
                    "check_out": "2026-12-21",
                    "trip_code": fam_code,
                },
            )
        ).structured_content
        assert two_room_stays is not None
        assert int(two_room_stays["options"][0]["total_rupees"]) == two_adult_stay_price * 2
