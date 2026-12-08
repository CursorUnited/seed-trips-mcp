"""Input validation, PII masking, currency rounding, and speech formatting."""

from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

VALID_TITLES = ("Mr", "Ms", "Mrs", "Dr")
_MOBILE_RE = re.compile(r"^(?:\+?91)?([6-9]\d{9})$")
_EMAIL_RE = re.compile(r"^[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")
_NAME_RE = re.compile(r"^[A-Za-z]+(?: [A-Za-z]+)*$")


class ValidationError(ValueError):
    """Speakable validation failure."""


def round_half_up_rupee(paise: Decimal | int | float) -> int:
    """Round an amount in paise half-up to the nearest whole rupee (100 paise)."""
    rupees = (Decimal(str(paise)) / Decimal(100)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(rupees) * 100


def paise_to_rupees(paise: int) -> int:
    """Convert whole-rupee paise to integer rupees."""
    return paise // 100


def format_rupees_spoken(paise: int) -> str:
    """Format an integer paise amount for speech output."""
    rupees = abs(paise) // 100
    return f"{rupees:,} rupees"


def normalize_mobile(raw: str) -> str:
    """Validate an Indian mobile number and return +91XXXXXXXXXX."""
    digits_only = re.sub(r"[\s\-()]+", "", raw.strip())
    match = _MOBILE_RE.match(digits_only)
    if not match:
        raise ValidationError(
            "Please give a valid 10-digit Indian mobile number starting with 6, 7, 8, or 9."
        )
    return f"+91{match.group(1)}"


def mask_mobile(mobile: str | None) -> str | None:
    """Return a speech-safe masked mobile string."""
    if not mobile:
        return None
    return f"ending {mobile[-4:]}"


def normalize_email(raw: str) -> str:
    """Validate and normalize an email address."""
    cleaned = raw.strip().lower()
    if not _EMAIL_RE.match(cleaned):
        raise ValidationError("Please give a valid email address.")
    return cleaned


def mask_email(email: str | None) -> str | None:
    """Return a speech-safe masked email string."""
    if not email or "@" not in email:
        return None
    local, domain = email.split("@", 1)
    return f"{local[0]}…@{domain}"


def normalize_name_part(raw: str, label: str) -> str:
    """Validate a name part (letters and single spaces, max 32 chars)."""
    collapsed = " ".join(raw.strip().split())
    if not collapsed:
        return ""
    if len(collapsed) > 32 or not _NAME_RE.match(collapsed):
        raise ValidationError(
            f"{label} must use letters and spaces only, up to 32 characters."
        )
    return collapsed.title()


def normalize_party_member(
    *,
    title: str,
    first_name: str,
    last_name: str = "",
    pax_type: Literal["adult", "child", "infant"] = "adult",
    dob: str | None = None,
    linked_adult_idx: int | None = None,
) -> dict[str, str | int | None]:
    """Validate and normalize a party member per Indian airline rules."""
    cleaned_title = title.strip().rstrip(".").title()
    if cleaned_title not in VALID_TITLES:
        raise ValidationError("Title must be Mr, Ms, Mrs, or Dr.")

    first = normalize_name_part(first_name, "First name")
    if not first:
        raise ValidationError("First name is required for every traveller.")

    last = normalize_name_part(last_name, "Last name")
    if not last:
        last = first
    elif len(last) == 1:
        last = f"{last}{last}"

    if pax_type == "infant":
        if not dob:
            raise ValidationError("Date of birth is required for an infant.")
        try:
            date.fromisoformat(dob)
        except ValueError as exc:
            raise ValidationError("Infant date of birth must be YYYY-MM-DD.") from exc
        if linked_adult_idx is None:
            raise ValidationError("An infant must be linked to an accompanying adult.")

    return {
        "title": cleaned_title,
        "first_name": first,
        "last_name": last,
        "pax_type": pax_type,
        "dob": dob,
        "linked_adult_idx": linked_adult_idx,
    }


def validate_infant_dob(dob_str: str, travel_date: date) -> None:
    """Validate that an infant is 7 days to under 2 years old on travel_date."""
    dob_date = date.fromisoformat(dob_str)
    age_days = (travel_date - dob_date).days
    if age_days < 7:
        raise ValidationError("Infant must be at least 7 days old on the travel date.")
    try:
        second_birthday = dob_date.replace(year=dob_date.year + 2)
    except ValueError:
        # Handle Feb 29 leap-day births cleanly.
        second_birthday = date(dob_date.year + 2, 2, 28)
    if travel_date >= second_birthday:
        raise ValidationError(
            "Infant must be under 2 years old on the travel date; "
            "use pax_type='child' for ages 2 to 11."
        )
