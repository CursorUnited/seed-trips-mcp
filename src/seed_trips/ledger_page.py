"""Read-only HTML audit page for judges at GET /ledger/{trip_code}."""

from __future__ import annotations

import html

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from seed_trips.ledger import get_ledger_summary
from seed_trips.models import Booking, PartyMember, Trip
from seed_trips.responses import INVENTORY_NOTICE
from seed_trips.validation import mask_email, mask_mobile, paise_to_rupees


def _fmt_inr(rupees: int) -> str:
    return f"&#8377;{rupees:,}"


async def render_ledger_page(session: AsyncSession, trip_code: str) -> tuple[int, str]:
    """Render the read-only HTML ledger page for a trip code."""
    norm_code = trip_code.strip().upper()
    trip = (
        await session.execute(select(Trip).where(Trip.trip_code == norm_code))
    ).scalar_one_or_none()
    if trip is None:
        return (
            404,
            "<!DOCTYPE html><html><body><h1>Trip not found</h1>"
            f"<p>No trip found for {html.escape(norm_code)}.</p></body></html>",
        )

    ledger = await get_ledger_summary(session, trip.id)
    bookings = (
        await session.execute(
            select(Booking).where(Booking.trip_id == trip.id).order_by(Booking.id)
        )
    ).scalars().all()
    members = (
        await session.execute(
            select(PartyMember).where(PartyMember.trip_id == trip.id).order_by(PartyMember.id)
        )
    ).scalars().all()

    budget_r = paise_to_rupees(trip.budget_paise)
    spend_r = paise_to_rupees(ledger.net_spend_paise)
    rem_r = budget_r - spend_r
    badge = (
        '<span class="badge ok">RECONCILED</span>'
        if ledger.is_balanced
        else '<span class="badge err">IMBALANCE</span>'
    )

    acct_rows = "".join(
        f"<tr><td>{html.escape(acct)}</td>"
        f"<td class='num'>{_fmt_inr(paise_to_rupees(val))}</td></tr>"
        for acct, val in ledger.accounts_paise.items()
    )
    bk_rows = "".join(
        "<tr>"
        f"<td>{html.escape(b.booking_code)}</td>"
        f"<td>{html.escape(b.kind)}</td>"
        f"<td>{html.escape(b.title)}</td>"
        f"<td>{html.escape(b.start_date)} &rarr; {html.escape(b.end_date)}</td>"
        f"<td>{html.escape(b.status)}</td>"
        f"<td class='num'>{_fmt_inr(paise_to_rupees(b.total_paid_paise))}</td>"
        f"<td class='num'>{_fmt_inr(paise_to_rupees(b.refunded_paise))}</td>"
        f"<td class='num'>{_fmt_inr(paise_to_rupees(b.penalty_paise))}</td>"
        "</tr>"
        for b in bookings
    )
    journal_rows = "".join(
        "<tr>"
        f"<td>{html.escape(str(j['id']))}</td>"
        f"<td>{html.escape(str(j['event_type']))}</td>"
        f"<td>{html.escape(str(j['description']))}</td>"
        "</tr>"
        for j in ledger.journals
    )
    pax_text = ", ".join(
        html.escape(f"{m.title} {m.first_name} {m.last_name}") for m in members
    ) or "Not captured yet"
    contact_text = (
        f"Mobile: {html.escape(mask_mobile(trip.contact_mobile) or '—')} | "
        f"Email: {html.escape(mask_email(trip.contact_email) or '—')}"
    )

    body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Trip Ledger — {html.escape(trip.trip_code)}</title>
  <style>
    body {{
      font-family: system-ui, sans-serif;
      margin: 24px auto;
      max-width: 960px;
      padding: 0 16px;
      color: #0f172a;
    }}
    .badge {{
      padding: 4px 10px;
      border-radius: 999px;
      font-weight: 700;
      font-size: 12px;
      color: #fff;
    }}
    .ok {{ background: #059669; }} .err {{ background: #dc2626; }}
    .grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin: 16px 0; }}
    .card {{ border: 1px solid #cbd5e1; border-radius: 8px; padding: 12px; }}
    table {{ width: 100%; border-collapse: collapse; margin: 12px 0 24px; font-size: 14px; }}
    th, td {{ border-bottom: 1px solid #e2e8f0; padding: 8px; text-align: left; }}
    td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    footer {{ margin-top: 32px; color: #64748b; font-size: 12px; }}
  </style>
</head>
<body>
  <h1>Trip {html.escape(trip.trip_code)} {badge}</h1>
  <p>{contact_text} | Party ({trip.adults}): {pax_text}</p>
  <div class="grid">
    <div class="card"><strong>Budget</strong><div>{_fmt_inr(budget_r)}</div></div>
    <div class="card"><strong>Net Spend</strong><div>{_fmt_inr(spend_r)}</div></div>
    <div class="card"><strong>Remaining</strong><div>{_fmt_inr(rem_r)}</div></div>
  </div>
  <h2>Double-Entry Accounts</h2>
  <table>
    <thead><tr><th>Account</th><th class="num">Balance</th></tr></thead>
    <tbody>{acct_rows}</tbody>
  </table>
  <h2>Bookings</h2>
  <table>
    <thead>
      <tr>
        <th>Code</th><th>Kind</th><th>Item</th><th>Dates</th><th>Status</th>
        <th class="num">Paid</th><th class="num">Refunded</th><th class="num">Penalty</th>
      </tr>
    </thead>
    <tbody>{bk_rows}</tbody>
  </table>
  <h2>Ledger Journals</h2>
  <table><thead><tr><th>#</th><th>Event</th><th>Description</th></tr></thead><tbody>{journal_rows}</tbody></table>
  <footer>{html.escape(INVENTORY_NOTICE)}</footer>
</body>
</html>"""
    return 200, body
