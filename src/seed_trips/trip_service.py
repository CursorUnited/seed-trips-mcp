"""Core trip, hold, confirmation, and ledger business logic."""

from __future__ import annotations

import json
import secrets
from datetime import date, datetime, timedelta

from mcp.types import CallToolResult
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from seed_trips.db import ensure_ist, lock_trip
from seed_trips.ledger import (
    ACCOUNT_ACTIVE_BOOKINGS,
    ACCOUNT_CONVENIENCE_FEES,
    ACCOUNT_TAXES_AND_AIRPORT_FEES,
    ACCOUNT_TRAVELLER_CARD,
    LedgerLine,
    get_ledger_summary,
    post_journal,
)
from seed_trips.models import (
    Booking,
    Hold,
    InventoryItem,
    LedgerEntry,
    LedgerJournal,
    PartyMember,
    Trip,
)
from seed_trips.responses import INVENTORY_NOTICE, tool_ok, tool_refusal
from seed_trips.schemas import (
    BookingView,
    ConfirmQuoteResult,
    CreateTripResult,
    HoldItemResult,
    HoldView,
    LedgerResult,
    PartyMemberInput,
    PartyMemberView,
    ResetDemoResult,
    TripSummaryResult,
    UpdateTripResult,
)
from seed_trips.validation import (
    ValidationError,
    format_rupees_spoken,
    mask_email,
    mask_mobile,
    normalize_email,
    normalize_mobile,
    normalize_party_member,
    paise_to_rupees,
    validate_infant_dob,
)

SPEAKABLE_WORDS = (
    "LOTUS",
    "MANGO",
    "CEDAR",
    "PEARL",
    "AMBER",
    "CORAL",
    "RIVER",
    "MAPLE",
)
HOLD_TTL_MINUTES = 15


async def _generate_trip_code(session: AsyncSession) -> str:
    for _ in range(20):
        word = SPEAKABLE_WORDS[secrets.randbelow(len(SPEAKABLE_WORDS))]
        digits = 1000 + secrets.randbelow(9000)
        code = f"{word}-{digits}"
        exists = (
            await session.execute(select(Trip.id).where(Trip.trip_code == code))
        ).scalar_one_or_none()
        if exists is None:
            return code
    raise RuntimeError("Could not allocate a unique trip code.")


def _rule_summary_for_item(item: InventoryItem) -> str:
    if item.kind == "flight":
        fc = (item.fare_class or "Saver").lower()
        if fc == "saver":
            return "Saver fare: no changes; cancel refunds airport charges only"
        if fc == "flexi":
            return "Flexi fare: free changes, 1,500 per person to cancel"
        return "Refundable fare: free changes and 0 cancel penalty; booking fee non-refundable"
    if item.kind == "stay":
        return "Free cancel until 48 hours before check-in, then one night penalty"
    if item.kind == "activity":
        return "Free cancel until 24 hours before start, then non-refundable"
    return "Free cancel until 2 hours before pickup, then 50 percent fee"


def stay_rooms_needed(adults: int, children: int) -> int:
    """Compute hotel rooms needed: 2 adults per room, up to 1 child sharing."""
    return max((adults + 1) // 2, (adults + children + 2) // 3)


def item_quantity(item: InventoryItem, trip: Trip) -> int:
    if item.kind == "stay":
        return stay_rooms_needed(trip.adults, trip.children_count)
    if item.kind == "cab":
        return 1
    return trip.adults + trip.children_count


def item_price_breakdown(
    item: InventoryItem,
    trip: Trip | None,
    *,
    nights: int = 1,
) -> tuple[int, int, int, int]:
    """Return (base_paise, tax_paise, convenience_fee_paise, total_paise) for the party."""
    if trip is None or (trip.children_count == 0 and trip.infants_count == 0):
        qty = item_quantity(item, trip) if trip else 1
        units = qty * nights if item.kind == "stay" else qty
        base_sum = (item.base_paise + item.fuel_paise) * units
        tax_sum = (item.gst_paise + item.airport_charges_paise) * units
        conv_sum = item.convenience_fee_paise * units
        return base_sum, tax_sum, conv_sum, base_sum + tax_sum + conv_sum

    if item.kind == "flight":
        adult_base = (item.base_paise + item.fuel_paise) * trip.adults
        adult_tax = (item.gst_paise + item.airport_charges_paise) * trip.adults
        adult_conv = item.convenience_fee_paise * trip.adults

        child_base_unit = round(item.base_paise * 0.75) + item.fuel_paise
        child_gst_unit = round(child_base_unit * 0.05)
        child_base = child_base_unit * trip.children_count
        child_tax = (child_gst_unit + item.airport_charges_paise) * trip.children_count
        child_conv = item.convenience_fee_paise * trip.children_count

        infant_base = 150_000 * trip.infants_count
        infant_tax = 7_500 * trip.infants_count

        base_sum = adult_base + child_base + infant_base
        tax_sum = adult_tax + child_tax + infant_tax
        conv_sum = adult_conv + child_conv
        return base_sum, tax_sum, conv_sum, base_sum + tax_sum + conv_sum

    if item.kind == "activity":
        adult_base = (item.base_paise + item.fuel_paise) * trip.adults
        adult_tax = (item.gst_paise + item.airport_charges_paise) * trip.adults
        adult_conv = item.convenience_fee_paise * trip.adults

        child_base_unit = round(item.base_paise * 0.5)
        child_gst_unit = round(item.gst_paise * 0.5)
        child_base = child_base_unit * trip.children_count
        child_tax = child_gst_unit * trip.children_count
        child_conv = item.convenience_fee_paise * trip.children_count

        base_sum = adult_base + child_base
        tax_sum = adult_tax + child_tax
        conv_sum = adult_conv + child_conv
        return base_sum, tax_sum, conv_sum, base_sum + tax_sum + conv_sum

    qty = item_quantity(item, trip)
    units = qty * nights if item.kind == "stay" else qty
    base_sum = (item.base_paise + item.fuel_paise) * units
    tax_sum = (item.gst_paise + item.airport_charges_paise) * units
    conv_sum = item.convenience_fee_paise * units
    return base_sum, tax_sum, conv_sum, base_sum + tax_sum + conv_sum


async def available_capacity(
    session: AsyncSession, item: InventoryItem, now: datetime
) -> int:
    held_qty = (
        await session.execute(
            select(func.coalesce(func.sum(Hold.quantity), 0)).where(
                Hold.item_id == item.id,
                Hold.quote_kind == "booking",
                Hold.status == "pending",
                Hold.expires_at > now,
            )
        )
    ).scalar_one()
    booked_qty = (
        await session.execute(
            select(func.coalesce(func.sum(Booking.quantity), 0)).where(
                Booking.item_id == item.id,
                Booking.status == "active",
            )
        )
    ).scalar_one()
    return max(0, item.capacity - int(held_qty) - int(booked_qty))


async def _load_party_views(session: AsyncSession, trip_id: int) -> list[PartyMemberView]:
    rows = (
        await session.execute(
            select(PartyMember).where(PartyMember.trip_id == trip_id).order_by(PartyMember.id)
        )
    ).scalars().all()
    return [
        PartyMemberView(
            title=r.title,
            first_name=r.first_name,
            last_name=r.last_name,
            pax_type=r.pax_type,
            dob=r.dob,
        )
        for r in rows
    ]


async def _load_active_holds(
    session: AsyncSession, trip_id: int, now: datetime
) -> list[Hold]:
    rows = (
        await session.execute(
            select(Hold)
            .where(Hold.trip_id == trip_id, Hold.status == "pending")
            .order_by(Hold.id)
        )
    ).scalars().all()
    active: list[Hold] = []
    for hold in rows:
        if ensure_ist(hold.expires_at) <= now:
            hold.status = "expired"
        else:
            active.append(hold)
    return active


def _hold_to_view(hold: Hold) -> HoldView:
    return HoldView(
        hold_code=hold.hold_code,
        quote_kind=hold.quote_kind,
        title=hold.summary_text,
        quantity=hold.quantity,
        total_rupees=paise_to_rupees(hold.net_delta_paise),
        rule_summary=hold.rule_summary,
        expires_at_ist=ensure_ist(hold.expires_at).isoformat(),
    )


def _booking_to_view(booking: Booking) -> BookingView:
    return BookingView(
        booking_code=booking.booking_code,
        kind=booking.kind,
        title=booking.title,
        fare_class=booking.fare_class,
        start_date=booking.start_date,
        end_date=booking.end_date,
        total_paid_rupees=paise_to_rupees(booking.total_paid_paise),
        status=booking.status,
        refunded_rupees=paise_to_rupees(booking.refunded_paise),
        penalty_rupees=paise_to_rupees(booking.penalty_paise),
    )


async def create_trip_op(
    session: AsyncSession,
    *,
    adults: int,
    budget_rupees: int,
    origin: str | None,
    destination: str | None,
    departure_date: str | None,
    priority: str,
    preferred_time: str,
    nonstop_only: bool,
    min_hotel_stars: int,
    now: datetime,
) -> CallToolResult:
    if adults < 1 or adults > 6:
        return tool_refusal("Party size must be between 1 and 6 adults.")
    if budget_rupees < 1000:
        return tool_refusal("Budget must be at least 1,000 rupees.")
    if departure_date is not None:
        try:
            date.fromisoformat(departure_date)
        except ValueError:
            return tool_refusal("Departure date must be YYYY-MM-DD.")

    trip_code = await _generate_trip_code(session)
    trip = Trip(
        trip_code=trip_code,
        adults=adults,
        budget_paise=budget_rupees * 100,
        origin=origin.strip().upper() if origin else None,
        destination=destination.strip().upper() if destination else None,
        departure_date=departure_date,
        priority=priority,
        preferred_time=preferred_time,
        nonstop_only=1 if nonstop_only else 0,
        min_hotel_stars=min_hotel_stars,
        last_activity_at=now,
        created_at=now,
    )
    session.add(trip)
    await session.flush()

    route_hint = (
        f" Want me to search {trip.origin} to {trip.destination} flights?"
        if trip.origin and trip.destination
        else " We can look at flights, stays, activities, or airport cabs — "
        "where would you like to start?"
    )
    spoken = (
        f"Created trip {trip_code} with a {format_rupees_spoken(trip.budget_paise)} budget "
        f"for {adults} {'adult' if adults == 1 else 'adults'}. "
        f"Note, this uses simulated inventory, so test details are fine.{route_hint}"
    )
    payload = CreateTripResult(
        trip_code=trip_code,
        adults=adults,
        budget_rupees=budget_rupees,
        inventory_notice=INVENTORY_NOTICE,
        spoken_line=spoken,
    )
    return tool_ok(payload, spoken)


async def update_trip_op(
    session: AsyncSession,
    *,
    trip_code: str,
    contact_mobile: str | None,
    contact_email: str | None,
    party_members: list[PartyMemberInput] | None,
    raise_budget_to_rupees: int | None,
    priority: str | None,
    preferred_time: str | None,
    nonstop_only: bool | None,
    min_hotel_stars: int | None,
    now: datetime,
    budget_rupees: int | None = None,
) -> CallToolResult:
    trip = await lock_trip(session, trip_code)
    if trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")

    updates: list[str] = []
    try:
        if contact_mobile is not None:
            trip.contact_mobile = normalize_mobile(contact_mobile)
            updates.append(f"mobile {mask_mobile(trip.contact_mobile)}")
        if contact_email is not None:
            trip.contact_email = normalize_email(contact_email)
            updates.append(f"email {mask_email(trip.contact_email)}")

        if party_members is not None:
            if len(party_members) < trip.adults:
                return tool_refusal(
                    f"Please give details for all {trip.adults} adults in the party."
                )
            normalized = [
                normalize_party_member(
                    title=m.title,
                    first_name=m.first_name,
                    last_name=m.last_name,
                    pax_type=m.pax_type,
                    dob=m.dob,
                    linked_adult_idx=m.linked_adult_idx,
                )
                for m in party_members
            ]
            adult_count = sum(1 for item in normalized if item["pax_type"] == "adult")
            if adult_count != trip.adults:
                return tool_refusal(
                    f"Please give details for exactly {trip.adults} "
                    f"{'adult' if trip.adults == 1 else 'adults'} in the party."
                )
            travel_ref_date = (
                date.fromisoformat(trip.departure_date)
                if trip.departure_date
                else now.date()
            )
            seen_infant_adults: set[int] = set()
            for item in normalized:
                if item["pax_type"] == "infant":
                    idx = item["linked_adult_idx"]
                    if (
                        not isinstance(idx, int)
                        or idx < 0
                        or idx >= len(normalized)
                        or normalized[idx]["pax_type"] != "adult"
                    ):
                        return tool_refusal(
                            "Each infant must be linked to a valid adult in the party."
                        )
                    if idx in seen_infant_adults:
                        return tool_refusal(
                            "Each adult can accompany at most one lap infant."
                        )
                    seen_infant_adults.add(idx)
                    if item["dob"] is not None:
                        validate_infant_dob(str(item["dob"]), travel_ref_date)
            trip.children_count = sum(1 for item in normalized if item["pax_type"] == "child")
            trip.infants_count = sum(1 for item in normalized if item["pax_type"] == "infant")
            await session.execute(delete(PartyMember).where(PartyMember.trip_id == trip.id))
            for item in normalized:
                session.add(
                    PartyMember(
                        trip_id=trip.id,
                        title=str(item["title"]),
                        first_name=str(item["first_name"]),
                        last_name=str(item["last_name"]),
                        pax_type=str(item["pax_type"]),
                        dob=str(item["dob"]) if item["dob"] is not None else None,
                        linked_adult_idx=(
                            int(item["linked_adult_idx"])
                            if item["linked_adult_idx"] is not None
                            else None
                        ),
                    )
                )
            names = ", ".join(
                f"{n['first_name']} {n['last_name']}".strip() for n in normalized
            )
            updates.append(f"travellers {names}")
    except ValidationError as exc:
        return tool_refusal(str(exc))

    if (
        budget_rupees is not None
        and raise_budget_to_rupees is not None
        and budget_rupees != raise_budget_to_rupees
    ):
        return tool_refusal("Pass either budget_rupees or raise_budget_to_rupees, not both.")

    target_budget_rupees = (
        budget_rupees if budget_rupees is not None else raise_budget_to_rupees
    )
    if target_budget_rupees is not None:
        if target_budget_rupees <= 0:
            return tool_refusal("Budget must be positive in whole rupees.")
        new_paise = target_budget_rupees * 100
        ledger = await get_ledger_summary(session, trip.id)
        if new_paise < ledger.net_spend_paise:
            return tool_refusal(
                "New budget cannot be lower than current net spend of "
                f"{format_rupees_spoken(ledger.net_spend_paise)}."
            )
        if new_paise > trip.budget_paise:
            trip.budget_paise = new_paise
            updates.append(f"budget raised to {format_rupees_spoken(new_paise)}")
        elif new_paise < trip.budget_paise:
            trip.budget_paise = new_paise
            updates.append(f"budget lowered to {format_rupees_spoken(new_paise)}")

    if priority is not None:
        trip.priority = priority
    if preferred_time is not None:
        trip.preferred_time = preferred_time
    if nonstop_only is not None:
        trip.nonstop_only = 1 if nonstop_only else 0
    if min_hotel_stars is not None:
        trip.min_hotel_stars = min_hotel_stars

    trip.last_activity_at = now
    await session.flush()

    party_views = await _load_party_views(session, trip.id)
    summary_text = "; ".join(updates) if updates else "preferences updated"
    spoken = f"Saved {summary_text} on trip {trip.trip_code}. Is that right?"
    payload = UpdateTripResult(
        trip_code=trip.trip_code,
        budget_rupees=paise_to_rupees(trip.budget_paise),
        contact_mobile_masked=mask_mobile(trip.contact_mobile),
        contact_email_masked=mask_email(trip.contact_email),
        party_members=party_views,
        spoken_line=spoken,
    )
    return tool_ok(payload, spoken)


async def hold_item_op(
    session: AsyncSession,
    *,
    trip_code: str,
    item_codes: list[str],
    nights: int,
    check_in: str | None,
    check_out: str | None,
    now: datetime,
) -> CallToolResult:
    trip = await lock_trip(session, trip_code)
    if trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")
    if not item_codes:
        return tool_refusal("Please tell me which item you want to hold.")

    if not trip.contact_mobile or not trip.contact_email:
        return tool_refusal(
            "Before I hold that, what mobile number and email should I put on the booking?"
        )

    party_views = await _load_party_views(session, trip.id)
    if len(party_views) < trip.adults:
        return tool_refusal(
            f"Before I hold that, please give the title and full name for all {trip.adults} "
            "travellers as on their photo ID."
        )

    ledger = await get_ledger_summary(session, trip.id)
    items: list[InventoryItem] = []
    requested_by_item: dict[int, int] = {}
    for code in item_codes:
        item = (
            await session.execute(
                select(InventoryItem).where(InventoryItem.item_code == code).with_for_update()
            )
        ).scalar_one_or_none()
        if item is None:
            return tool_refusal(f"No item found with code {code}.")
        qty = item_quantity(item, trip)
        requested_by_item[item.id] = requested_by_item.get(item.id, 0) + qty
        avail = await available_capacity(session, item, now)
        if avail < requested_by_item[item.id]:
            return tool_refusal(
                f"Sorry, {item.title} does not have enough capacity left for your party."
            )
        items.append(item)

    if nights < 1:
        return tool_refusal("Nights must be at least 1.")

    stay_nights = nights
    if check_in is not None:
        try:
            date.fromisoformat(check_in)
        except ValueError:
            return tool_refusal("Check-in date must be YYYY-MM-DD.")
    if check_out is not None:
        try:
            date.fromisoformat(check_out)
        except ValueError:
            return tool_refusal("Check-out date must be YYYY-MM-DD.")
    if check_out and not check_in:
        return tool_refusal("Check-in date is required when check-out date is given.")
    if check_in and check_out:
        diff_days = (date.fromisoformat(check_out) - date.fromisoformat(check_in)).days
        if diff_days < 1:
            return tool_refusal("Check-out must be at least one night after check-in.")
        stay_nights = diff_days

    combined_total_paise = sum(
        item_price_breakdown(item, trip, nights=stay_nights)[3] for item in items
    )
    if ledger.net_spend_paise + combined_total_paise > trip.budget_paise:
        shortfall = ledger.net_spend_paise + combined_total_paise - trip.budget_paise
        return tool_refusal(
            f"Holding that costs {format_rupees_spoken(combined_total_paise)}, putting you "
            f"{format_rupees_spoken(shortfall)} over your "
            f"{format_rupees_spoken(trip.budget_paise)} "
            "budget. Want to raise your budget or pick something cheaper?"
        )

    existing_count = (
        await session.execute(select(func.count(Hold.id)).where(Hold.trip_id == trip.id))
    ).scalar_one()

    created_views: list[HoldView] = []
    for idx, item in enumerate(items, start=1):
        qty = item_quantity(item, trip)
        hold_code = f"HLD-{int(existing_count) + idx}"
        base_sum, tax_sum, conv_sum, total_sum = item_price_breakdown(
            item, trip, nights=stay_nights
        )
        expires_at = now + timedelta(minutes=HOLD_TTL_MINUTES)
        rule = _rule_summary_for_item(item)
        default_date = (
            trip.departure_date
            if item.kind != "flight" and trip.departure_date
            else item.travel_date
        )
        start_d = check_in or default_date
        end_d = check_out or (
            (date.fromisoformat(start_d) + timedelta(days=stay_nights)).isoformat()
            if item.kind == "stay" and start_d != "any"
            else start_d
        )

        hold = Hold(
            hold_code=hold_code,
            trip_id=trip.id,
            quote_kind="booking",
            item_id=item.id,
            quantity=qty,
            base_paise=base_sum,
            taxes_and_fees_paise=tax_sum,
            convenience_fee_paise=conv_sum,
            penalty_paise=0,
            net_delta_paise=total_sum,
            summary_text=item.title,
            rule_summary=rule,
            payload_json=json.dumps(
                {"start_date": start_d, "end_date": end_d, "nights": stay_nights}
            ),
            status="pending",
            expires_at=expires_at,
            created_at=now,
        )
        session.add(hold)
        created_views.append(_hold_to_view(hold))

    trip.last_activity_at = now
    await session.flush()

    names = " and ".join(h.title for h in created_views)
    rules = "; ".join({h.rule_summary for h in created_views})
    spoken = (
        f"Held {names} for {format_rupees_spoken(combined_total_paise)} total, including taxes "
        f"and fees. {rules}. Shall I book it?"
    )
    payload = HoldItemResult(
        trip_code=trip.trip_code,
        holds=created_views,
        total_rupees=paise_to_rupees(combined_total_paise),
        spoken_line=spoken,
    )
    return tool_ok(payload, spoken)


async def _confirm_booking_hold(
    session: AsyncSession,
    trip: Trip,
    hold: Hold,
    booking_seq: int,
    now: datetime,
) -> Booking:
    if hold.item_id is None:
        raise ValueError("Booking hold is missing item_id.")
    item = (
        await session.execute(
            select(InventoryItem).where(InventoryItem.id == hold.item_id).with_for_update()
        )
    ).scalar_one()
    avail = await available_capacity(session, item, now)
    if avail + hold.quantity < hold.quantity:
        raise ValidationError(f"Sorry, {item.title} just sold out before confirmation.")

    meta = json.loads(hold.payload_json or "{}")
    start_date = str(meta.get("start_date") or item.travel_date)
    end_date = str(meta.get("end_date") or item.travel_date)
    booking_code = f"BK-{booking_seq}"
    booking = Booking(
        booking_code=booking_code,
        trip_id=trip.id,
        item_id=item.id,
        kind=item.kind,
        title=item.title,
        fare_class=item.fare_class,
        start_date=start_date,
        end_date=end_date,
        quantity=hold.quantity,
        base_paise=hold.base_paise,
        taxes_and_fees_paise=hold.taxes_and_fees_paise,
        convenience_fee_paise=hold.convenience_fee_paise,
        total_paid_paise=hold.net_delta_paise,
        status="active",
        meta_json=hold.payload_json or "{}",
        created_at=now,
    )
    session.add(booking)
    hold.status = "confirmed"

    await post_journal(
        session,
        trip_id=trip.id,
        event_type="confirm",
        description=f"Confirm {booking_code}: {item.title}",
        now=now,
        lines=[
            LedgerLine(ACCOUNT_TRAVELLER_CARD, credit_paise=hold.net_delta_paise),
            LedgerLine(ACCOUNT_ACTIVE_BOOKINGS, debit_paise=hold.base_paise),
            LedgerLine(ACCOUNT_TAXES_AND_AIRPORT_FEES, debit_paise=hold.taxes_and_fees_paise),
            LedgerLine(ACCOUNT_CONVENIENCE_FEES, debit_paise=hold.convenience_fee_paise),
        ],
    )
    return booking


async def confirm_quote_op(
    session: AsyncSession,
    *,
    trip_code: str,
    hold_codes: list[str] | None,
    now: datetime,
) -> CallToolResult:
    trip = await lock_trip(session, trip_code)
    if trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")

    all_holds = (
        await session.execute(
            select(Hold).where(Hold.trip_id == trip.id).order_by(Hold.id).with_for_update()
        )
    ).scalars().all()

    targets: list[Hold] = []
    if not hold_codes:
        active: list[Hold] = []
        for h in all_holds:
            if h.status == "pending":
                if ensure_ist(h.expires_at) <= now:
                    h.status = "expired"
                else:
                    active.append(h)
        if len(active) == 0:
            expired_recent = any(h.status == "expired" for h in all_holds)
            if expired_recent:
                return tool_refusal(
                    "That hold expired after 15 minutes. Shall I search again for current prices?"
                )
            return tool_refusal("There is no pending hold or quote to confirm on this trip.")
        if len(active) > 1:
            desc = " and ".join(
                f"{h.summary_text} for {format_rupees_spoken(h.net_delta_paise)}" for h in active
            )
            return tool_refusal(
                f"You have {len(active)} pending holds: {desc}. Which one should I book, or both?"
            )
        targets = active
    else:
        by_code = {h.hold_code: h for h in all_holds}
        seen_codes: set[str] = set()
        for code in hold_codes:
            if code in seen_codes:
                return tool_refusal(
                    f"Hold {code} was listed more than once; I will not apply it twice."
                )
            seen_codes.add(code)
            hold = by_code.get(code)
            if hold is None:
                return tool_refusal(f"I could not find hold {code} on trip {trip.trip_code}.")
            if hold.status == "confirmed":
                return tool_refusal(
                    f"Hold {code} is already confirmed and booked; I will not charge you twice."
                )
            if hold.status == "expired" or ensure_ist(hold.expires_at) <= now:
                hold.status = "expired"
                return tool_refusal(
                    f"Hold {code} expired after 15 minutes. Shall I search again?"
                )
            if hold.status != "pending":
                return tool_refusal(f"Hold {code} is no longer pending.")
            targets.append(hold)

    ledger = await get_ledger_summary(session, trip.id)
    delta_total = sum(h.net_delta_paise for h in targets)
    if delta_total > 0 and ledger.net_spend_paise + delta_total > trip.budget_paise:
        shortfall = ledger.net_spend_paise + delta_total - trip.budget_paise
        return tool_refusal(
            f"Booking that costs {format_rupees_spoken(delta_total)}, putting you "
            f"{format_rupees_spoken(shortfall)} over your "
            f"{format_rupees_spoken(trip.budget_paise)} "
            "budget. Want to raise your budget?"
        )

    existing_bk_count = (
        await session.execute(select(func.count(Booking.id)).where(Booking.trip_id == trip.id))
    ).scalar_one()

    confirmed_views: list[BookingView] = []
    try:
        from seed_trips.change_service import apply_cancel_quote, apply_change_quote

        for idx, hold in enumerate(targets, start=1):
            if hold.quote_kind == "change":
                bk_view = await apply_change_quote(session, trip, hold, now)
            elif hold.quote_kind == "cancel":
                bk_view = await apply_cancel_quote(session, trip, hold, now)
            else:
                bk = await _confirm_booking_hold(
                    session, trip, hold, int(existing_bk_count) + idx, now
                )
                bk_view = _booking_to_view(bk)
            confirmed_views.append(bk_view)
    except ValidationError as exc:
        return tool_refusal(str(exc))

    trip.last_activity_at = now
    await session.flush()

    updated_ledger = await get_ledger_summary(session, trip.id)
    remaining_paise = trip.budget_paise - updated_ledger.net_spend_paise
    names = " and ".join(b.title for b in confirmed_views)
    spoken = (
        f"Booked {names} for {format_rupees_spoken(delta_total)}; "
        f"{format_rupees_spoken(remaining_paise)} left in your budget. "
        "Would you like to add flights, stays, activities, a cab, or check your trip summary?"
    )
    payload = ConfirmQuoteResult(
        trip_code=trip.trip_code,
        confirmed_bookings=confirmed_views,
        net_spend_rupees=paise_to_rupees(updated_ledger.net_spend_paise),
        remaining_budget_rupees=paise_to_rupees(remaining_paise),
        spoken_line=spoken,
    )
    return tool_ok(payload, spoken)


async def get_trip_summary_op(
    session: AsyncSession, *, trip_code: str, now: datetime
) -> CallToolResult:
    trip = (
        await session.execute(
            select(Trip).where(Trip.trip_code == trip_code.strip().upper())
        )
    ).scalar_one_or_none()
    if trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")

    ledger = await get_ledger_summary(session, trip.id)
    party_views = await _load_party_views(session, trip.id)
    active_holds = [_hold_to_view(h) for h in await _load_active_holds(session, trip.id, now)]
    booking_rows = (
        await session.execute(
            select(Booking).where(Booking.trip_id == trip.id).order_by(Booking.id)
        )
    ).scalars().all()
    booking_views = [_booking_to_view(b) for b in booking_rows]
    remaining = trip.budget_paise - ledger.net_spend_paise

    spoken = (
        f"Trip {trip.trip_code}: net spend is {format_rupees_spoken(ledger.net_spend_paise)} "
        f"with {format_rupees_spoken(remaining)} remaining, and "
        f"{sum(1 for b in booking_views if b.status == 'active')} active bookings."
    )
    payload = TripSummaryResult(
        trip_code=trip.trip_code,
        adults=trip.adults,
        budget_rupees=paise_to_rupees(trip.budget_paise),
        net_spend_rupees=paise_to_rupees(ledger.net_spend_paise),
        remaining_budget_rupees=paise_to_rupees(remaining),
        contact_mobile_masked=mask_mobile(trip.contact_mobile),
        contact_email_masked=mask_email(trip.contact_email),
        party_members=party_views,
        pending_holds=active_holds,
        bookings=booking_views,
        inventory_notice=INVENTORY_NOTICE,
        spoken_line=spoken,
    )
    return tool_ok(payload, spoken)


async def get_ledger_op(session: AsyncSession, *, trip_code: str) -> CallToolResult:
    trip = (
        await session.execute(
            select(Trip).where(Trip.trip_code == trip_code.strip().upper())
        )
    ).scalar_one_or_none()
    if trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")

    ledger = await get_ledger_summary(session, trip.id)
    remaining = trip.budget_paise - ledger.net_spend_paise
    accounts_rupees = {k: paise_to_rupees(v) for k, v in ledger.accounts_paise.items()}
    status_word = "reconciles to the rupee" if ledger.is_balanced else "has an imbalance"
    spoken = (
        f"Net spend is {format_rupees_spoken(ledger.net_spend_paise)} against your "
        f"{format_rupees_spoken(trip.budget_paise)} budget. Every entry {status_word}."
    )
    payload = LedgerResult(
        trip_code=trip.trip_code,
        budget_rupees=paise_to_rupees(trip.budget_paise),
        net_spend_rupees=paise_to_rupees(ledger.net_spend_paise),
        remaining_budget_rupees=paise_to_rupees(remaining),
        is_balanced=ledger.is_balanced,
        accounts_rupees=accounts_rupees,
        journals=ledger.journals,
        audit_url=f"/ledger/{trip.trip_code}",
        inventory_notice=INVENTORY_NOTICE,
        spoken_line=spoken,
    )
    return tool_ok(payload, spoken)


async def reset_demo_data_op(
    session: AsyncSession, *, trip_code: str, now: datetime
) -> CallToolResult:
    trip = await lock_trip(session, trip_code)
    if trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")

    await session.execute(delete(LedgerEntry).where(LedgerEntry.trip_id == trip.id))
    await session.execute(delete(LedgerJournal).where(LedgerJournal.trip_id == trip.id))
    await session.execute(delete(Booking).where(Booking.trip_id == trip.id))
    await session.execute(delete(Hold).where(Hold.trip_id == trip.id))
    trip.last_activity_at = now
    await session.flush()

    spoken = f"Reset holds, bookings, and ledger for trip {trip.trip_code}."
    return tool_ok(ResetDemoResult(trip_code=trip.trip_code, spoken_line=spoken), spoken)
