"""Pydantic schemas for MCP tool inputs and structured outputs."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PartyMemberInput(BaseModel):
    """Input record for one party member."""

    title: str = Field(description="Mr, Ms, Mrs, or Dr.")
    first_name: str = Field(description="Given name as on photo ID.")
    last_name: str = Field(default="", description="Surname as on photo ID; blank if single name.")
    pax_type: Literal["adult", "child", "infant"] = "adult"
    dob: str | None = Field(default=None, description="ISO date YYYY-MM-DD (required for infants).")
    linked_adult_idx: int | None = Field(
        default=None, description="0-based index of accompanying adult for lap infants."
    )


class PartyMemberView(BaseModel):
    """Sanitized party member output."""

    title: str
    first_name: str
    last_name: str
    pax_type: str
    dob: str | None = None


class CreateTripResult(BaseModel):
    trip_code: str
    adults: int
    budget_rupees: int
    inventory_notice: str
    spoken_line: str


class UpdateTripResult(BaseModel):
    trip_code: str
    budget_rupees: int
    contact_mobile_masked: str | None
    contact_email_masked: str | None
    party_members: list[PartyMemberView]
    spoken_line: str


class HoldView(BaseModel):
    hold_code: str
    quote_kind: str
    title: str
    quantity: int
    total_rupees: int
    rule_summary: str
    expires_at_ist: str


class HoldItemResult(BaseModel):
    trip_code: str
    holds: list[HoldView]
    total_rupees: int
    spoken_line: str


class BookingView(BaseModel):
    booking_code: str
    kind: str
    title: str
    fare_class: str | None
    start_date: str
    end_date: str
    total_paid_rupees: int
    status: str
    refunded_rupees: int
    penalty_rupees: int


class ConfirmQuoteResult(BaseModel):
    trip_code: str
    confirmed_bookings: list[BookingView]
    net_spend_rupees: int
    remaining_budget_rupees: int
    spoken_line: str


class TripSummaryResult(BaseModel):
    trip_code: str
    adults: int
    budget_rupees: int
    net_spend_rupees: int
    remaining_budget_rupees: int
    contact_mobile_masked: str | None
    contact_email_masked: str | None
    party_members: list[PartyMemberView]
    pending_holds: list[HoldView]
    bookings: list[BookingView]
    inventory_notice: str
    spoken_line: str


class LedgerResult(BaseModel):
    trip_code: str
    budget_rupees: int
    net_spend_rupees: int
    remaining_budget_rupees: int
    is_balanced: bool
    accounts_rupees: dict[str, int]
    journals: list[dict[str, object]]
    audit_url: str
    inventory_notice: str
    spoken_line: str


class ResetDemoResult(BaseModel):
    trip_code: str
    spoken_line: str


class SearchOptionView(BaseModel):
    rank: int
    item_code: str
    title: str
    total_rupees: int
    fits_budget: bool
    nights: int = 1
    reason: str


class SearchResult(BaseModel):
    options: list[SearchOptionView]
    inventory_notice: str
    spoken_line: str


class QuoteResult(BaseModel):
    trip_code: str
    hold_code: str
    quote_kind: str
    target_booking_code: str
    penalty_rupees: int
    net_delta_rupees: int
    affected_bookings: list[str]
    spoken_line: str
