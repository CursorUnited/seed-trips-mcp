"""SQLAlchemy 2.0 ORM models for trips, inventory, holds, bookings, and ledger."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base for all seed-trips tables."""


class Trip(Base):
    __tablename__ = "trips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    adults: Mapped[int] = mapped_column(Integer)
    children_count: Mapped[int] = mapped_column(Integer, default=0)
    infants_count: Mapped[int] = mapped_column(Integer, default=0)
    budget_paise: Mapped[int] = mapped_column(Integer)
    origin: Mapped[str | None] = mapped_column(String(8), nullable=True)
    destination: Mapped[str | None] = mapped_column(String(8), nullable=True)
    departure_date: Mapped[str | None] = mapped_column(String(16), nullable=True)
    priority: Mapped[str] = mapped_column(String(16), default="best_value")
    preferred_time: Mapped[str] = mapped_column(String(16), default="any")
    nonstop_only: Mapped[int] = mapped_column(Integer, default=0)
    min_hotel_stars: Mapped[int] = mapped_column(Integer, default=3)
    contact_mobile: Mapped[str | None] = mapped_column(String(20), nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PartyMember(Base):
    __tablename__ = "party_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(8))
    first_name: Mapped[str] = mapped_column(String(32))
    last_name: Mapped[str] = mapped_column(String(32))
    pax_type: Mapped[str] = mapped_column(String(16), default="adult")
    dob: Mapped[str | None] = mapped_column(String(16), nullable=True)
    linked_adult_idx: Mapped[int | None] = mapped_column(Integer, nullable=True)


class InventoryItem(Base):
    __tablename__ = "inventory_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    city: Mapped[str] = mapped_column(String(8), index=True)
    origin: Mapped[str | None] = mapped_column(String(8), nullable=True)
    destination: Mapped[str | None] = mapped_column(String(8), nullable=True)
    title: Mapped[str] = mapped_column(String(128))
    carrier_or_brand: Mapped[str] = mapped_column(String(64))
    fare_class: Mapped[str | None] = mapped_column(String(16), nullable=True)
    travel_date: Mapped[str] = mapped_column(String(16), index=True)
    depart_time: Mapped[str | None] = mapped_column(String(8), nullable=True)
    arrive_time: Mapped[str | None] = mapped_column(String(8), nullable=True)
    nonstop: Mapped[int] = mapped_column(Integer, default=1)
    stars: Mapped[int] = mapped_column(Integer, default=3)
    base_paise: Mapped[int] = mapped_column(Integer)
    fuel_paise: Mapped[int] = mapped_column(Integer, default=0)
    gst_paise: Mapped[int] = mapped_column(Integer, default=0)
    airport_charges_paise: Mapped[int] = mapped_column(Integer, default=0)
    convenience_fee_paise: Mapped[int] = mapped_column(Integer, default=0)
    total_paise: Mapped[int] = mapped_column(Integer)
    capacity: Mapped[int] = mapped_column(Integer)
    meta_json: Mapped[str] = mapped_column(Text, default="{}")


class Hold(Base):
    __tablename__ = "holds"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hold_code: Mapped[str] = mapped_column(String(32), index=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    quote_kind: Mapped[str] = mapped_column(String(16), default="booking")
    target_booking_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    item_id: Mapped[int | None] = mapped_column(
        ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=True
    )
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    base_paise: Mapped[int] = mapped_column(Integer)
    taxes_and_fees_paise: Mapped[int] = mapped_column(Integer)
    convenience_fee_paise: Mapped[int] = mapped_column(Integer, default=0)
    penalty_paise: Mapped[int] = mapped_column(Integer, default=0)
    net_delta_paise: Mapped[int] = mapped_column(Integer)
    summary_text: Mapped[str] = mapped_column(String(256))
    rule_summary: Mapped[str] = mapped_column(String(256))
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Booking(Base):
    __tablename__ = "bookings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    booking_code: Mapped[str] = mapped_column(String(32), index=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("inventory_items.id"))
    kind: Mapped[str] = mapped_column(String(16), index=True)
    title: Mapped[str] = mapped_column(String(128))
    fare_class: Mapped[str | None] = mapped_column(String(16), nullable=True)
    start_date: Mapped[str] = mapped_column(String(16))
    end_date: Mapped[str] = mapped_column(String(16))
    anchor_booking_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    base_paise: Mapped[int] = mapped_column(Integer)
    taxes_and_fees_paise: Mapped[int] = mapped_column(Integer)
    convenience_fee_paise: Mapped[int] = mapped_column(Integer, default=0)
    total_paid_paise: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    refunded_paise: Mapped[int] = mapped_column(Integer, default=0)
    penalty_paise: Mapped[int] = mapped_column(Integer, default=0)
    meta_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LedgerJournal(Base):
    __tablename__ = "ledger_journals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    event_type: Mapped[str] = mapped_column(String(24))
    description: Mapped[str] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    journal_id: Mapped[int] = mapped_column(
        ForeignKey("ledger_journals.id", ondelete="CASCADE"), index=True
    )
    trip_id: Mapped[int] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    account: Mapped[str] = mapped_column(String(32), index=True)
    debit_paise: Mapped[int] = mapped_column(Integer, default=0)
    credit_paise: Mapped[int] = mapped_column(Integer, default=0)
