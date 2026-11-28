"""Double-entry 5-account trip ledger posting and reconciliation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from seed_trips.models import LedgerEntry, LedgerJournal

ACCOUNT_TRAVELLER_CARD = "traveller_card"
ACCOUNT_ACTIVE_BOOKINGS = "active_bookings"
ACCOUNT_TAXES_AND_AIRPORT_FEES = "taxes_and_airport_fees"
ACCOUNT_CONVENIENCE_FEES = "convenience_fees"
ACCOUNT_PENALTY_AND_FORFEITED_FEES = "penalty_and_forfeited_fees"

ALL_ACCOUNTS = (
    ACCOUNT_TRAVELLER_CARD,
    ACCOUNT_ACTIVE_BOOKINGS,
    ACCOUNT_TAXES_AND_AIRPORT_FEES,
    ACCOUNT_CONVENIENCE_FEES,
    ACCOUNT_PENALTY_AND_FORFEITED_FEES,
)


@dataclass(frozen=True)
class LedgerLine:
    """Single debit or credit leg of a balanced journal."""

    account: str
    debit_paise: int = 0
    credit_paise: int = 0


@dataclass(frozen=True)
class LedgerSummary:
    """Reconciled 5-account ledger snapshot for a trip."""

    accounts_paise: dict[str, int]
    net_spend_paise: int
    total_debits_paise: int
    total_credits_paise: int
    is_balanced: bool
    journals: list[dict[str, object]]


async def post_journal(
    session: AsyncSession,
    *,
    trip_id: int,
    event_type: str,
    description: str,
    lines: list[LedgerLine],
    now: datetime,
) -> LedgerJournal:
    """Post a balanced double-entry journal, rejecting any imbalance."""
    non_zero = [line for line in lines if line.debit_paise > 0 or line.credit_paise > 0]
    total_debit = sum(line.debit_paise for line in non_zero)
    total_credit = sum(line.credit_paise for line in non_zero)
    if total_debit != total_credit:
        raise ValueError(
            f"Unbalanced journal for {event_type}: debits={total_debit}, credits={total_credit}"
        )
    for line in non_zero:
        if line.account not in ALL_ACCOUNTS:
            raise ValueError(f"Unknown ledger account: {line.account}")
        if line.debit_paise < 0 or line.credit_paise < 0:
            raise ValueError("Ledger entry amounts must be non-negative.")

    journal = LedgerJournal(
        trip_id=trip_id,
        event_type=event_type,
        description=description,
        created_at=now,
    )
    session.add(journal)
    await session.flush()

    for line in non_zero:
        session.add(
            LedgerEntry(
                journal_id=journal.id,
                trip_id=trip_id,
                account=line.account,
                debit_paise=line.debit_paise,
                credit_paise=line.credit_paise,
            )
        )
    return journal


async def get_ledger_summary(session: AsyncSession, trip_id: int) -> LedgerSummary:
    """Compute account balances and verify double-entry reconciliation."""
    journals_rows = (
        await session.execute(
            select(LedgerJournal)
            .where(LedgerJournal.trip_id == trip_id)
            .order_by(LedgerJournal.id)
        )
    ).scalars().all()
    entries_rows = (
        await session.execute(
            select(LedgerEntry)
            .where(LedgerEntry.trip_id == trip_id)
            .order_by(LedgerEntry.id)
        )
    ).scalars().all()

    debits: dict[str, int] = {acct: 0 for acct in ALL_ACCOUNTS}
    credits: dict[str, int] = {acct: 0 for acct in ALL_ACCOUNTS}
    entries_by_journal: dict[int, list[dict[str, object]]] = {}

    for entry in entries_rows:
        debits[entry.account] += entry.debit_paise
        credits[entry.account] += entry.credit_paise
        entries_by_journal.setdefault(entry.journal_id, []).append(
            {
                "account": entry.account,
                "debit_rupees": entry.debit_paise // 100,
                "credit_rupees": entry.credit_paise // 100,
            }
        )

    accounts_paise: dict[str, int] = {
        ACCOUNT_TRAVELLER_CARD: credits[ACCOUNT_TRAVELLER_CARD] - debits[ACCOUNT_TRAVELLER_CARD],
        ACCOUNT_ACTIVE_BOOKINGS: debits[ACCOUNT_ACTIVE_BOOKINGS] - credits[ACCOUNT_ACTIVE_BOOKINGS],
        ACCOUNT_TAXES_AND_AIRPORT_FEES: (
            debits[ACCOUNT_TAXES_AND_AIRPORT_FEES] - credits[ACCOUNT_TAXES_AND_AIRPORT_FEES]
        ),
        ACCOUNT_CONVENIENCE_FEES: (
            debits[ACCOUNT_CONVENIENCE_FEES] - credits[ACCOUNT_CONVENIENCE_FEES]
        ),
        ACCOUNT_PENALTY_AND_FORFEITED_FEES: (
            debits[ACCOUNT_PENALTY_AND_FORFEITED_FEES]
            - credits[ACCOUNT_PENALTY_AND_FORFEITED_FEES]
        ),
    }

    total_debits = sum(debits.values())
    total_credits = sum(credits.values())
    net_spend = accounts_paise[ACCOUNT_TRAVELLER_CARD]
    bucket_sum = (
        accounts_paise[ACCOUNT_ACTIVE_BOOKINGS]
        + accounts_paise[ACCOUNT_TAXES_AND_AIRPORT_FEES]
        + accounts_paise[ACCOUNT_CONVENIENCE_FEES]
        + accounts_paise[ACCOUNT_PENALTY_AND_FORFEITED_FEES]
    )
    is_balanced = (total_debits == total_credits) and (net_spend == bucket_sum)

    journals: list[dict[str, object]] = [
        {
            "id": j.id,
            "event_type": j.event_type,
            "description": j.description,
            "created_at": j.created_at.isoformat(),
            "entries": entries_by_journal.get(j.id, []),
        }
        for j in journals_rows
    ]

    return LedgerSummary(
        accounts_paise=accounts_paise,
        net_spend_paise=net_spend,
        total_debits_paise=total_debits,
        total_credits_paise=total_credits,
        is_balanced=is_balanced,
        journals=journals,
    )
