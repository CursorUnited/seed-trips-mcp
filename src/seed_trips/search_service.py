"""Ranked search tools returning top-3 options with server-computed reasons."""

from __future__ import annotations

from datetime import date, datetime

from mcp.types import CallToolResult
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from seed_trips.inventory import CITIES, ensure_city_seeded, ensure_route_date_seeded
from seed_trips.ledger import get_ledger_summary
from seed_trips.models import InventoryItem, Trip
from seed_trips.responses import INVENTORY_NOTICE, tool_ok, tool_refusal
from seed_trips.schemas import SearchOptionView, SearchResult
from seed_trips.trip_service import (
    available_capacity,
    item_price_breakdown,
    item_quantity,
    stay_rooms_needed,
)
from seed_trips.validation import format_rupees_spoken, paise_to_rupees


def _time_bucket(hhmm: str | None) -> str:
    if not hhmm:
        return "any"
    hour = int(hhmm.split(":")[0])
    if hour < 12:
        return "morning"
    if hour < 17:
        return "afternoon"
    return "evening"


def _spoken_time(hhmm: str | None) -> str:
    if not hhmm:
        return ""
    hour, minute = (int(p) for p in hhmm.split(":"))
    suffix = "AM" if hour < 12 else "PM"
    hour12 = hour % 12 or 12
    return f"{hour12}:{minute:02d} {suffix}"


async def _load_trip_context(
    session: AsyncSession, trip_code: str | None
) -> tuple[Trip | None, int]:
    if not trip_code:
        return None, 10_000_000
    trip = (
        await session.execute(select(Trip).where(Trip.trip_code == trip_code.strip().upper()))
    ).scalar_one_or_none()
    if trip is None:
        return None, -1
    ledger = await get_ledger_summary(session, trip.id)
    return trip, trip.budget_paise - ledger.net_spend_paise


async def search_flights_op(
    session: AsyncSession,
    *,
    origin: str,
    destination: str,
    travel_date: str,
    trip_code: str | None,
    fare_class: str | None,
    now: datetime,
) -> CallToolResult:
    orig = origin.strip().upper()
    dest = destination.strip().upper()
    if orig not in CITIES or dest not in CITIES:
        return tool_refusal(f"Flights cover 10 Indian cities: {', '.join(CITIES)}.")
    try:
        date.fromisoformat(travel_date)
    except ValueError:
        return tool_refusal("Travel date must be YYYY-MM-DD.")

    trip, remaining_paise = await _load_trip_context(session, trip_code)
    if trip_code and trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")

    await ensure_route_date_seeded(session, orig, dest, travel_date)
    rows = (
        await session.execute(
            select(InventoryItem).where(
                InventoryItem.kind == "flight",
                InventoryItem.origin == orig,
                InventoryItem.destination == dest,
                InventoryItem.travel_date == travel_date,
            )
        )
    ).scalars().all()

    qty = trip.adults + trip.children_count if trip else 1
    pref_time = trip.preferred_time if trip else "any"
    priority = trip.priority if trip else "best_value"
    nonstop_only = bool(trip.nonstop_only) if trip else False

    candidates: list[tuple[float, InventoryItem, int]] = []
    for item in rows:
        if fare_class and (item.fare_class or "").lower() != fare_class.lower():
            continue
        if nonstop_only and not item.nonstop:
            continue
        avail = await available_capacity(session, item, now)
        if avail < qty:
            continue
        total = item_price_breakdown(item, trip)[3]
        score = float(total) / 100.0
        if priority != "cheapest":
            if pref_time != "any" and _time_bucket(item.depart_time) == pref_time:
                score -= 4000.0
            if item.nonstop:
                score -= 1500.0
            if item.fare_class == "Flexi":
                score -= 1000.0
        if total > remaining_paise:
            score += 5000.0
        candidates.append((score, item, total))

    if not candidates:
        return tool_refusal(
            f"No flights with {qty} seats left from {orig} to {dest} on {travel_date}."
        )

    candidates.sort(key=lambda entry: entry[0])
    top = candidates[:3]
    top_price = top[0][2]

    options: list[SearchOptionView] = []
    for rank, (_, item, total) in enumerate(top, start=1):
        fits = total <= remaining_paise
        diff = top_price - total
        dep_spoken = _spoken_time(item.depart_time)
        arr_spoken = _spoken_time(item.arrive_time)
        if rank == 1:
            reason = (
                f"Best match: {'nonstop ' if item.nonstop else ''}"
                f"{dep_spoken} {item.fare_class}, {format_rupees_spoken(total)}"
            )
        elif diff > 0:
            reason = (
                f"{format_rupees_spoken(diff)} cheaper, "
                f"but lands at {arr_spoken} ({item.fare_class})"
            )
        else:
            reason = (
                f"{format_rupees_spoken(-diff)} more; {item.fare_class} departing {dep_spoken}"
            )
        if not fits:
            reason += f"; {format_rupees_spoken(total - remaining_paise)} over budget"
        options.append(
            SearchOptionView(
                rank=rank,
                item_code=item.item_code,
                title=item.title,
                total_rupees=paise_to_rupees(total),
                fits_budget=fits,
                nights=1,
                reason=reason,
            )
        )

    spoken_parts = [f"{o.title} at {o.total_rupees:,} rupees ({o.reason})" for o in options[:2]]
    spoken = ". ".join(spoken_parts) + ". Which one?"
    return tool_ok(
        SearchResult(
            options=options,
            inventory_notice=INVENTORY_NOTICE,
            spoken_line=spoken,
        ),
        spoken,
    )


async def search_stays_op(
    session: AsyncSession,
    *,
    city: str,
    check_in: str,
    check_out: str,
    trip_code: str | None,
    now: datetime,
) -> CallToolResult:
    city_code = city.strip().upper()
    if city_code not in CITIES:
        return tool_refusal(f"Stays cover 10 Indian cities: {', '.join(CITIES)}.")
    try:
        nights = (date.fromisoformat(check_out) - date.fromisoformat(check_in)).days
    except ValueError:
        return tool_refusal("Check-in and check-out dates must be YYYY-MM-DD.")
    if nights < 1:
        return tool_refusal("Check-out must be at least one night after check-in.")

    trip, remaining_paise = await _load_trip_context(session, trip_code)
    if trip_code and trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")

    await ensure_city_seeded(session, city_code)
    rows = (
        await session.execute(
            select(InventoryItem).where(
                InventoryItem.kind == "stay", InventoryItem.city == city_code
            )
        )
    ).scalars().all()

    rooms = stay_rooms_needed(trip.adults, trip.children_count) if trip else 1
    min_stars = trip.min_hotel_stars if trip else 3
    candidates: list[tuple[float, InventoryItem, int]] = []
    for item in rows:
        avail = await available_capacity(session, item, now)
        if avail < rooms:
            continue
        total = item_price_breakdown(item, trip, nights=nights)[3]
        score = float(total) / 100.0
        if item.stars >= min_stars:
            score -= 3000.0
        if total > remaining_paise:
            score += 5000.0
        candidates.append((score, item, total))

    if not candidates:
        return tool_refusal(
            f"No stays available in {city_code} for {rooms} {'room' if rooms == 1 else 'rooms'}."
        )
    candidates.sort(key=lambda e: e[0])
    top = candidates[:3]
    top_price = top[0][2]
    options: list[SearchOptionView] = []
    for rank, (_, item, total) in enumerate(top, start=1):
        fits = total <= remaining_paise
        diff = top_price - total
        if rank == 1:
            reason = (
                f"Best match: {item.stars}-star stay for {nights} nights, "
                "free cancel 48h prior"
            )
        elif diff > 0:
            reason = f"{format_rupees_spoken(diff)} cheaper ({item.stars}-star)"
        else:
            reason = f"{format_rupees_spoken(-diff)} more ({item.stars}-star)"
        if not fits:
            reason += f"; {format_rupees_spoken(total - remaining_paise)} over budget"
        options.append(
            SearchOptionView(
                rank=rank,
                item_code=item.item_code,
                title=item.title,
                total_rupees=paise_to_rupees(total),
                fits_budget=fits,
                nights=nights,
                reason=reason,
            )
        )

    first = options[0]
    spoken = (
        f"Top stay: {first.title} is {first.total_rupees:,} rupees for {nights} nights, "
        "free cancel 48 hours prior. Hold it or hear more?"
    )
    return tool_ok(
        SearchResult(options=options, inventory_notice=INVENTORY_NOTICE, spoken_line=spoken),
        spoken,
    )


async def search_ground_op(
    session: AsyncSession,
    *,
    kind: str,
    city: str,
    trip_code: str | None,
    now: datetime,
) -> CallToolResult:
    city_code = city.strip().upper()
    if city_code not in CITIES:
        return tool_refusal(f"Available in 10 Indian cities: {', '.join(CITIES)}.")
    trip, remaining_paise = await _load_trip_context(session, trip_code)
    if trip_code and trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")

    await ensure_city_seeded(session, city_code)
    rows = (
        await session.execute(
            select(InventoryItem).where(
                InventoryItem.kind == kind, InventoryItem.city == city_code
            )
        )
    ).scalars().all()

    candidates: list[tuple[int, InventoryItem, int]] = []
    for item in rows:
        qty = item_quantity(item, trip) if trip else 1
        avail = await available_capacity(session, item, now)
        if avail < qty:
            continue
        total = item_price_breakdown(item, trip)[3]
        candidates.append((total, item, total))

    if not candidates:
        return tool_refusal(f"No {kind} options available in {city_code}.")
    candidates.sort(key=lambda e: e[0])
    top = candidates[:3]
    options = [
        SearchOptionView(
            rank=rank,
            item_code=item.item_code,
            title=item.title,
            total_rupees=paise_to_rupees(total),
            fits_budget=(total <= remaining_paise),
            nights=1,
            reason=(
                f"{format_rupees_spoken(total)}"
                + ("" if total <= remaining_paise else "; over remaining budget")
            ),
        )
        for rank, (_, item, total) in enumerate(top, start=1)
    ]
    spoken = f"Top {kind}: {options[0].title} for {options[0].total_rupees:,} rupees. Hold it?"
    return tool_ok(
        SearchResult(options=options, inventory_notice=INVENTORY_NOTICE, spoken_line=spoken),
        spoken,
    )
