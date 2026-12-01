"""Change, cancellation, fare-rule, and dependent re-pricing operations."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from mcp.types import CallToolResult
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from seed_trips.db import IST, lock_trip
from seed_trips.inventory import ensure_route_date_seeded
from seed_trips.ledger import (
    ACCOUNT_ACTIVE_BOOKINGS,
    ACCOUNT_PENALTY_AND_FORFEITED_FEES,
    ACCOUNT_TAXES_AND_AIRPORT_FEES,
    ACCOUNT_TRAVELLER_CARD,
    LedgerLine,
    get_ledger_summary,
    post_journal,
)
from seed_trips.models import Booking, Hold, InventoryItem, Trip
from seed_trips.responses import tool_ok, tool_refusal
from seed_trips.schemas import BookingView, QuoteResult
from seed_trips.validation import (
    ValidationError,
    format_rupees_spoken,
    paise_to_rupees,
    round_half_up_rupee,
)

QUOTE_TTL_MINUTES = 15


def _event_start_ist(booking: Booking, item: InventoryItem) -> datetime:
    d = date.fromisoformat(booking.start_date)
    if booking.kind == "flight" and item.depart_time:
        hh, mm = (int(p) for p in item.depart_time.split(":"))
        return datetime.combine(d, time(hh, mm), tzinfo=IST)
    if booking.kind == "stay":
        return datetime.combine(d, time(15, 0), tzinfo=IST)
    if booking.kind == "activity":
        return datetime.combine(d, time(9, 0), tzinfo=IST)
    return datetime.combine(d, time(10, 0), tzinfo=IST)


async def _resolve_booking(
    session: AsyncSession,
    trip_id: int,
    booking_code: str | None,
    category: str | None,
) -> tuple[Booking | None, str | None]:
    stmt = select(Booking).where(Booking.trip_id == trip_id).with_for_update()
    rows = (await session.execute(stmt)).scalars().all()
    if booking_code:
        norm = booking_code.strip().upper()
        for b in rows:
            if b.booking_code == norm:
                return b, None
        return None, f"I could not find booking {booking_code} on this trip."

    active = [b for b in rows if b.status == "active"]
    if category:
        active = [b for b in active if b.kind == category.strip().lower()]
    if len(active) == 1:
        return active[0], None
    if len(active) == 0:
        return None, "There is no matching active booking to update."
    return None, "Multiple active bookings match; please name the booking code."


async def change_booking_op(
    session: AsyncSession,
    *,
    trip_code: str,
    booking_code: str | None,
    category: str | None,
    shift_days: int | None,
    checkout_delta_days: int | None,
    new_item_code: str | None,
    now: datetime,
) -> CallToolResult:
    trip = await lock_trip(session, trip_code)
    if trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")

    booking, err = await _resolve_booking(session, trip.id, booking_code, category)
    if err or booking is None:
        return tool_refusal(err or "Booking not found.")
    if booking.status != "active":
        return tool_refusal(f"Booking {booking.booking_code} is already cancelled.")

    item = (
        await session.execute(select(InventoryItem).where(InventoryItem.id == booking.item_id))
    ).scalar_one()
    start_ist = _event_start_ist(booking, item)

    if booking.kind == "flight":
        if (booking.fare_class or "").lower() == "saver":
            return tool_refusal(
                "Saver fares cannot be changed; you can cancel for an airport-charges refund "
                "and book a new flight."
            )
        if start_ist - now < timedelta(hours=3):
            return tool_refusal("Flight changes close 3 hours before departure.")
        if not shift_days and not new_item_code:
            return tool_refusal("Please specify shift_days or a new flight item code.")

        new_date = (
            (date.fromisoformat(booking.start_date) + timedelta(days=shift_days)).isoformat()
            if shift_days
            else booking.start_date
        )
        if new_item_code:
            target_item = (
                await session.execute(
                    select(InventoryItem).where(InventoryItem.item_code == new_item_code)
                )
            ).scalar_one_or_none()
            if target_item is None or target_item.kind != "flight":
                return tool_refusal(f"No flight found with code {new_item_code}.")
            from seed_trips.trip_service import available_capacity

            if target_item.id != booking.item_id:
                avail = await available_capacity(session, target_item, now)
                if avail < booking.quantity:
                    return tool_refusal(
                        f"Sorry, {target_item.title} does not have enough seats left."
                    )
        else:
            if item.origin and item.destination:
                await ensure_route_date_seeded(session, item.origin, item.destination, new_date)
            target_item = (
                await session.execute(
                    select(InventoryItem).where(
                        InventoryItem.kind == "flight",
                        InventoryItem.origin == item.origin,
                        InventoryItem.destination == item.destination,
                        InventoryItem.travel_date == new_date,
                        InventoryItem.carrier_or_brand == item.carrier_or_brand,
                        InventoryItem.fare_class == item.fare_class,
                    )
                )
            ).scalar_one_or_none()
            if target_item is None:
                target_item = item

        new_base = (target_item.base_paise + target_item.fuel_paise) * booking.quantity
        new_tax = (target_item.gst_paise + target_item.airport_charges_paise) * booking.quantity
        base_delta = new_base - booking.base_paise
        tax_delta = new_tax - booking.taxes_and_fees_paise
        net_delta = base_delta + tax_delta

        # Dependent ripple on active stay & cab
        all_active = (
            await session.execute(
                select(Booking).where(Booking.trip_id == trip.id, Booking.status == "active")
            )
        ).scalars().all()
        dep_updates: list[dict[str, object]] = []
        dep_names: list[str] = []
        if shift_days:
            for dep in all_active:
                if dep.id == booking.id:
                    continue
                if dep.kind in ("stay", "cab"):
                    ns = (
                        date.fromisoformat(dep.start_date) + timedelta(days=shift_days)
                    ).isoformat()
                    ne = (
                        date.fromisoformat(dep.end_date) + timedelta(days=shift_days)
                    ).isoformat()
                    dep_updates.append(
                        {
                            "booking_id": dep.id,
                            "booking_code": dep.booking_code,
                            "start_date": ns,
                            "end_date": ne,
                        }
                    )
                    dep_names.append(dep.kind)

        ledger = await get_ledger_summary(session, trip.id)
        if net_delta > 0 and ledger.net_spend_paise + net_delta > trip.budget_paise:
            shortfall = ledger.net_spend_paise + net_delta - trip.budget_paise
            return tool_refusal(
                f"That change costs {format_rupees_spoken(net_delta)}, putting you "
                f"{format_rupees_spoken(shortfall)} over budget."
            )

        hold_seq = (
            await session.execute(select(func.count(Hold.id)).where(Hold.trip_id == trip.id))
        ).scalar_one()
        hold_code = f"HLD-{int(hold_seq) + 1}"
        payload = {
            "booking_id": booking.id,
            "new_item_id": target_item.id,
            "new_start_date": new_date,
            "new_end_date": new_date,
            "base_delta": base_delta,
            "tax_delta": tax_delta,
            "dependents": dep_updates,
        }
        dep_note = (
            f", and shifts your {' and '.join(dep_names)} by {shift_days} "
            f"{'day' if abs(shift_days or 0) == 1 else 'days'}"
            if dep_names and shift_days
            else ""
        )
        diff_phrase = (
            f"adds {format_rupees_spoken(net_delta)}"
            if net_delta >= 0
            else f"refunds {format_rupees_spoken(-net_delta)}"
        )
        spoken = (
            f"Moving your flight to {new_date} {diff_phrase} with zero change fee{dep_note}. "
            "Confirm?"
        )
        hold = Hold(
            hold_code=hold_code,
            trip_id=trip.id,
            quote_kind="change",
            target_booking_id=booking.id,
            item_id=target_item.id,
            quantity=booking.quantity,
            base_paise=base_delta,
            taxes_and_fees_paise=tax_delta,
            convenience_fee_paise=0,
            penalty_paise=0,
            net_delta_paise=net_delta,
            summary_text=f"Change {booking.booking_code} to {new_date}",
            rule_summary="Zero change fee",
            payload_json=json.dumps(payload),
            status="pending",
            expires_at=now + timedelta(minutes=QUOTE_TTL_MINUTES),
            created_at=now,
        )
        session.add(hold)
        trip.last_activity_at = now
        await session.flush()
        return tool_ok(
            QuoteResult(
                trip_code=trip.trip_code,
                hold_code=hold_code,
                quote_kind="change",
                target_booking_code=booking.booking_code,
                penalty_rupees=0,
                net_delta_rupees=paise_to_rupees(net_delta),
                affected_bookings=[booking.booking_code]
                + [str(d["booking_code"]) for d in dep_updates],
                spoken_line=spoken,
            ),
            spoken,
        )

    if booking.kind == "stay":
        if not shift_days and not checkout_delta_days:
            return tool_refusal("Please specify shift_days or checkout_delta_days.")
        old_start = date.fromisoformat(booking.start_date)
        old_end = date.fromisoformat(booking.end_date)
        old_nights = max(1, (old_end - old_start).days)
        new_start = old_start + timedelta(days=shift_days or 0)
        new_end = old_end + timedelta(days=(shift_days or 0) + (checkout_delta_days or 0))
        new_nights = (new_end - new_start).days
        if new_nights < 1:
            return tool_refusal("Stay must be at least 1 night; cancel instead.")

        per_night_base = item.base_paise * booking.quantity
        per_night_tax = item.gst_paise * booking.quantity
        new_base = per_night_base * new_nights
        new_tax = per_night_tax * new_nights
        penalty = 0
        if start_ist - now < timedelta(hours=48) and new_nights < old_nights:
            penalty = per_night_base + per_night_tax

        base_delta = new_base - booking.base_paise
        tax_delta = new_tax - booking.taxes_and_fees_paise
        net_delta = base_delta + tax_delta + penalty

        hold_seq = (
            await session.execute(select(func.count(Hold.id)).where(Hold.trip_id == trip.id))
        ).scalar_one()
        hold_code = f"HLD-{int(hold_seq) + 1}"
        payload: dict[str, object] = {
            "booking_id": booking.id,
            "new_item_id": item.id,
            "new_start_date": new_start.isoformat(),
            "new_end_date": new_end.isoformat(),
            "base_delta": base_delta,
            "tax_delta": tax_delta,
            "dependents": [],
        }
        if net_delta < 0:
            spoken = (
                f"Adjusted stay to {new_nights} nights, refunding "
                f"{format_rupees_spoken(-net_delta)} with {format_rupees_spoken(penalty)} fee. "
                "Confirm?"
            )
        else:
            spoken = (
                f"Adjusted stay to {new_nights} nights for {format_rupees_spoken(net_delta)}. "
                "Confirm?"
            )
        hold = Hold(
            hold_code=hold_code,
            trip_id=trip.id,
            quote_kind="change",
            target_booking_id=booking.id,
            item_id=item.id,
            quantity=booking.quantity,
            base_paise=base_delta,
            taxes_and_fees_paise=tax_delta,
            convenience_fee_paise=0,
            penalty_paise=penalty,
            net_delta_paise=net_delta,
            summary_text=f"Adjust {booking.booking_code} to {new_nights} nights",
            rule_summary="Stay date adjustment",
            payload_json=json.dumps(payload),
            status="pending",
            expires_at=now + timedelta(minutes=QUOTE_TTL_MINUTES),
            created_at=now,
        )
        session.add(hold)
        trip.last_activity_at = now
        await session.flush()
        return tool_ok(
            QuoteResult(
                trip_code=trip.trip_code,
                hold_code=hold_code,
                quote_kind="change",
                target_booking_code=booking.booking_code,
                penalty_rupees=paise_to_rupees(penalty),
                net_delta_rupees=paise_to_rupees(net_delta),
                affected_bookings=[booking.booking_code],
                spoken_line=spoken,
            ),
            spoken,
        )

    return tool_refusal(
        f"Date changes are not supported for {booking.kind} {booking.booking_code}."
    )


async def cancel_booking_op(
    session: AsyncSession,
    *,
    trip_code: str,
    booking_code: str | None,
    category: str | None,
    now: datetime,
) -> CallToolResult:
    trip = await lock_trip(session, trip_code)
    if trip is None:
        return tool_refusal(f"I could not find trip {trip_code}.")

    booking, err = await _resolve_booking(session, trip.id, booking_code, category)
    if err or booking is None:
        return tool_refusal(err or "Booking not found.")
    if booking.status == "cancelled":
        return tool_refusal(
            f"Booking {booking.booking_code} is already cancelled; "
            f"{format_rupees_spoken(booking.refunded_paise)} was refunded."
        )

    item = (
        await session.execute(select(InventoryItem).where(InventoryItem.id == booking.item_id))
    ).scalar_one()
    start_ist = _event_start_ist(booking, item)

    refundable_pool = booking.base_paise + booking.taxes_and_fees_paise
    if booking.kind == "flight":
        airport = item.airport_charges_paise * booking.quantity
        fc = (booking.fare_class or "Saver").lower()
        if start_ist - now < timedelta(hours=3) or fc == "saver":
            refund = airport
            penalty = refundable_pool - refund
        elif fc == "flexi":
            raw_pen = min(150_000 * booking.quantity, booking.base_paise)
            # Keep proportional 5% GST on retained fee? Simpler exact: flat 1,500/pax penalty
            penalty = raw_pen
            refund = refundable_pool - penalty
        else:
            penalty = 0
            refund = refundable_pool
    elif booking.kind == "stay":
        if start_ist - now >= timedelta(hours=48):
            penalty = 0
        else:
            one_night = (item.base_paise + item.gst_paise) * booking.quantity
            penalty = min(one_night, refundable_pool)
        refund = refundable_pool - penalty
    elif booking.kind == "activity":
        penalty = 0 if start_ist - now >= timedelta(hours=24) else refundable_pool
        refund = refundable_pool - penalty
    else:
        if start_ist - now >= timedelta(hours=2):
            penalty = 0
        else:
            penalty = round_half_up_rupee(Decimal(refundable_pool) * Decimal("0.5"))
        refund = refundable_pool - penalty

    hold_seq = (
        await session.execute(select(func.count(Hold.id)).where(Hold.trip_id == trip.id))
    ).scalar_one()
    hold_code = f"HLD-{int(hold_seq) + 1}"
    hold = Hold(
        hold_code=hold_code,
        trip_id=trip.id,
        quote_kind="cancel",
        target_booking_id=booking.id,
        item_id=booking.item_id,
        quantity=booking.quantity,
        base_paise=booking.base_paise,
        taxes_and_fees_paise=booking.taxes_and_fees_paise,
        convenience_fee_paise=0,
        penalty_paise=penalty,
        net_delta_paise=-refund,
        summary_text=f"Cancel {booking.booking_code}: {booking.title}",
        rule_summary=f"Penalty {format_rupees_spoken(penalty)}",
        payload_json=json.dumps({"booking_id": booking.id}),
        status="pending",
        expires_at=now + timedelta(minutes=QUOTE_TTL_MINUTES),
        created_at=now,
    )
    session.add(hold)
    trip.last_activity_at = now
    await session.flush()

    spoken = (
        f"Cancelling {booking.title} has a {format_rupees_spoken(penalty)} penalty and refunds "
        f"{format_rupees_spoken(refund)} to your card. Confirm?"
    )
    return tool_ok(
        QuoteResult(
            trip_code=trip.trip_code,
            hold_code=hold_code,
            quote_kind="cancel",
            target_booking_code=booking.booking_code,
            penalty_rupees=paise_to_rupees(penalty),
            net_delta_rupees=-paise_to_rupees(refund),
            affected_bookings=[booking.booking_code],
            spoken_line=spoken,
        ),
        spoken,
    )


async def apply_change_quote(
    session: AsyncSession, trip: Trip, hold: Hold, now: datetime
) -> BookingView:
    payload = json.loads(hold.payload_json or "{}")
    booking_id = int(payload["booking_id"])
    booking = (
        await session.execute(select(Booking).where(Booking.id == booking_id).with_for_update())
    ).scalar_one()
    if booking.status != "active":
        raise ValidationError(f"Booking {booking.booking_code} is already cancelled.")
    new_item_id = int(payload["new_item_id"])
    new_item = (
        await session.execute(select(InventoryItem).where(InventoryItem.id == new_item_id))
    ).scalar_one()

    booking.item_id = new_item.id
    booking.title = new_item.title
    booking.fare_class = new_item.fare_class
    booking.start_date = str(payload["new_start_date"])
    booking.end_date = str(payload["new_end_date"])
    base_delta = int(payload["base_delta"])
    tax_delta = int(payload["tax_delta"])
    booking.base_paise += base_delta
    booking.taxes_and_fees_paise += tax_delta
    booking.total_paid_paise += hold.net_delta_paise

    for dep in payload.get("dependents", []):
        dep_bk = (
            await session.execute(
                select(Booking).where(Booking.id == int(dep["booking_id"])).with_for_update()
            )
        ).scalar_one()
        dep_bk.start_date = str(dep["start_date"])
        dep_bk.end_date = str(dep["end_date"])

    lines: list[LedgerLine] = []
    if hold.net_delta_paise >= 0:
        lines.append(LedgerLine(ACCOUNT_TRAVELLER_CARD, credit_paise=hold.net_delta_paise))
    else:
        lines.append(LedgerLine(ACCOUNT_TRAVELLER_CARD, debit_paise=-hold.net_delta_paise))
    if hold.penalty_paise > 0:
        lines.append(
            LedgerLine(ACCOUNT_PENALTY_AND_FORFEITED_FEES, debit_paise=hold.penalty_paise)
        )
    if base_delta >= 0:
        lines.append(LedgerLine(ACCOUNT_ACTIVE_BOOKINGS, debit_paise=base_delta))
    else:
        lines.append(LedgerLine(ACCOUNT_ACTIVE_BOOKINGS, credit_paise=-base_delta))
    if tax_delta >= 0:
        lines.append(LedgerLine(ACCOUNT_TAXES_AND_AIRPORT_FEES, debit_paise=tax_delta))
    else:
        lines.append(LedgerLine(ACCOUNT_TAXES_AND_AIRPORT_FEES, credit_paise=-tax_delta))

    await post_journal(
        session,
        trip_id=trip.id,
        event_type="change",
        description=f"Change {booking.booking_code}: {hold.summary_text}",
        lines=lines,
        now=now,
    )
    hold.status = "confirmed"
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


async def apply_cancel_quote(
    session: AsyncSession, trip: Trip, hold: Hold, now: datetime
) -> BookingView:
    payload = json.loads(hold.payload_json or "{}")
    booking_id = int(payload["booking_id"])
    booking = (
        await session.execute(select(Booking).where(Booking.id == booking_id).with_for_update())
    ).scalar_one()
    if booking.status != "active":
        raise ValidationError(f"Booking {booking.booking_code} is already cancelled.")

    refund_paise = -hold.net_delta_paise
    booking.status = "cancelled"
    booking.refunded_paise = refund_paise
    booking.penalty_paise = hold.penalty_paise

    await post_journal(
        session,
        trip_id=trip.id,
        event_type="cancel",
        description=f"Cancel {booking.booking_code}: {booking.title}",
        lines=[
            LedgerLine(ACCOUNT_TRAVELLER_CARD, debit_paise=refund_paise),
            LedgerLine(ACCOUNT_PENALTY_AND_FORFEITED_FEES, debit_paise=hold.penalty_paise),
            LedgerLine(ACCOUNT_ACTIVE_BOOKINGS, credit_paise=booking.base_paise),
            LedgerLine(
                ACCOUNT_TAXES_AND_AIRPORT_FEES, credit_paise=booking.taxes_and_fees_paise
            ),
        ],
        now=now,
    )
    hold.status = "confirmed"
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
