"""Deterministic 90-day simulated Indian travel inventory (seed 20261209)."""

from __future__ import annotations

import hashlib
import random
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from seed_trips.models import InventoryItem
from seed_trips.validation import round_half_up_rupee

INVENTORY_SEED = 20261209
ANCHOR_START_DATE = date(2026, 12, 1)
HORIZON_DAYS = 90

CITIES = ("DEL", "BOM", "BLR", "GOI", "HYD", "MAA", "CCU", "JAI", "COK", "AMD")
AIRPORT_UDF_PAISE: dict[str, int] = {
    "DEL": 12_900,
    "BOM": 11_400,
    "BLR": 18_400,
    "GOI": 25_000,
    "HYD": 21_000,
    "MAA": 15_000,
    "CCU": 20_000,
    "JAI": 22_000,
    "COK": 19_000,
    "AMD": 70_800,
}
ASF_PAISE = 23_600
CONVENIENCE_FEE_PAISE = 30_000


def _stable_rng(key: str) -> random.Random:
    digest = hashlib.sha256(f"{INVENTORY_SEED}:{key}".encode()).hexdigest()
    return random.Random(int(digest[:16], 16))


def _price_flight(
    *,
    base_paise: int,
    fuel_paise: int,
    origin: str,
    fare_class: str,
) -> tuple[int, int, int, int, int, int]:
    mult = {"Saver": Decimal("1.00"), "Flexi": Decimal("1.18"), "Refundable": Decimal("1.35")}[
        fare_class
    ]
    adj_base = round_half_up_rupee(Decimal(base_paise) * mult)
    gst = round_half_up_rupee(Decimal(adj_base + fuel_paise) * Decimal("0.05"))
    airport = AIRPORT_UDF_PAISE.get(origin, 15_000) + ASF_PAISE
    total = adj_base + fuel_paise + gst + airport + CONVENIENCE_FEE_PAISE
    return adj_base, fuel_paise, gst, airport, CONVENIENCE_FEE_PAISE, total


def _build_flights_for_route_date(
    origin: str, destination: str, travel_date: str
) -> list[InventoryItem]:
    if origin == destination or origin not in CITIES or destination not in CITIES:
        return []

    # Exact finale fixtures on BOM -> GOI
    if origin == "BOM" and destination == "GOI":
        specs = [
            (
                "6E-312", "IndiGo", "08:15", "09:40", 1, "Flexi",
                420_000, 80_000, 25_000, 35_000, 28,
            ),
            (
                "QP-410", "Akasa Air", "22:15", "23:40", 1, "Saver",
                295_000, 60_000, 17_800, 17_200, 24,
            ),
            (
                "AI-661", "Air India", "13:20", "14:55", 1, "Refundable",
                510_000, 70_000, 29_000, 31_000, 20,
            ),
            (
                "SG-108", "SpiceJet", "07:00", "08:30", 1, "Saver",
                350_000, 60_000, 20_500, 35_000, 0,
            ),
        ]
        items: list[InventoryItem] = []
        for code, carrier, dep, arr, nonstop, fc, base, fuel, gst, airport, cap in specs:
            total = base + fuel + gst + airport + CONVENIENCE_FEE_PAISE
            items.append(
                InventoryItem(
                    item_code=f"FL-{origin}{destination}-{travel_date}-{code}-{fc.upper()}",
                    kind="flight",
                    city=destination,
                    origin=origin,
                    destination=destination,
                    title=f"{carrier} {code} {fc} {origin}-{destination}",
                    carrier_or_brand=carrier,
                    fare_class=fc,
                    travel_date=travel_date,
                    depart_time=dep,
                    arrive_time=arr,
                    nonstop=nonstop,
                    base_paise=base,
                    fuel_paise=fuel,
                    gst_paise=gst,
                    airport_charges_paise=airport,
                    convenience_fee_paise=CONVENIENCE_FEE_PAISE,
                    total_paise=total,
                    capacity=cap,
                )
            )
        return items

    rng = _stable_rng(f"FL:{origin}:{destination}:{travel_date}")
    dt = date.fromisoformat(travel_date)
    weekend_mult = Decimal("1.18") if dt.weekday() in (4, 6) else Decimal("1.00")
    base_dist = rng.randint(280_000, 460_000)
    fuel = rng.choice((60_000, 85_000, 115_000))

    slots = [
        ("6E", "IndiGo", "07:45", "09:30", 1, "Flexi", Decimal("1.08")),
        ("QP", "Akasa Air", "22:10", "23:40", 1, "Saver", Decimal("0.85")),
        ("AI", "Air India", "13:15", "15:10", 1, "Refundable", Decimal("1.10")),
        ("SG", "SpiceJet", "17:40", "20:05", 0, "Saver", Decimal("0.92")),
    ]
    out: list[InventoryItem] = []
    for idx, (prefix, carrier, dep, arr, nonstop, fc, slot_mult) in enumerate(slots):
        num = rng.randint(100, 899) + idx
        raw_base = Decimal(base_dist) * weekend_mult * slot_mult
        adj_base, adj_fuel, gst, airport, conv, total = _price_flight(
            base_paise=int(raw_base), fuel_paise=fuel, origin=origin, fare_class=fc
        )
        out.append(
            InventoryItem(
                item_code=f"FL-{origin}{destination}-{travel_date}-{prefix}{num}-{fc.upper()}",
                kind="flight",
                city=destination,
                origin=origin,
                destination=destination,
                title=f"{carrier} {prefix}-{num} {fc} {origin}-{destination}",
                carrier_or_brand=carrier,
                fare_class=fc,
                travel_date=travel_date,
                depart_time=dep,
                arrive_time=arr,
                nonstop=nonstop,
                base_paise=adj_base,
                fuel_paise=adj_fuel,
                gst_paise=gst,
                airport_charges_paise=airport,
                convenience_fee_paise=conv,
                total_paise=total,
                capacity=rng.randint(20, 40),
            )
        )
    return out


def _build_city_ground_items(city: str) -> list[InventoryItem]:
    if city not in CITIES:
        return []
    rng = _stable_rng(f"CITY:{city}")
    items: list[InventoryItem] = []

    if city == "GOI":
        stays = [
            ("ST-GOI-LEMON", "Lemon Tree Baga", "Lemon Tree", 4, 500_000, 12),
            ("ST-GOI-TREEBO", "Treebo Candolim", "Treebo", 3, 320_000, 14),
            ("ST-GOI-TAJ", "Taj Fort Aguada", "Taj Hotels", 5, 1_100_000, 10),
            ("ST-GOI-FAB", "FabHotel Calangute", "FabHotels", 3, 280_000, 15),
        ]
        acts = [
            ("ACT-GOI-SCUBA", "Scuba Tour Grande Island", "attraction", 178_000, 20),
            ("ACT-GOI-WALK", "Old Goa Heritage Walk", "tour", 80_000, 20),
            ("ACT-GOI-SAFARI", "Dudhsagar Jeep Safari", "tour", 180_000, 20),
            ("ACT-GOI-PARK", "Splashdown Waterpark", "attraction", 100_000, 20),
        ]
        cabs = [
            ("CAB-GOI-HATCH", "Airport Hatchback Transfer", "Hatchback", 61_900, 25),
            ("CAB-GOI-SEDAN", "Airport Sedan Transfer", "Sedan", 95_200, 25),
            ("CAB-GOI-SUV", "Airport SUV Transfer", "SUV", 133_300, 25),
        ]
    else:
        stays = [
            (
                f"ST-{city}-LEMON", f"Lemon Tree {city}", "Lemon Tree",
                4, rng.randint(450_000, 620_000), 12,
            ),
            (
                f"ST-{city}-TREEBO", f"Treebo {city} Central", "Treebo",
                3, rng.randint(290_000, 380_000), 14,
            ),
            (
                f"ST-{city}-ITC", f"ITC {city} Grand", "ITC Hotels",
                5, rng.randint(950_000, 1_300_000), 10,
            ),
            (
                f"ST-{city}-FAB", f"FabHotel {city} Express", "FabHotels",
                3, rng.randint(260_000, 340_000), 15,
            ),
        ]
        acts = [
            (f"ACT-{city}-WALK", f"{city} Heritage Walk", "tour", 75_000, 20),
            (f"ACT-{city}-FOOD", f"{city} Street Food Tour", "tour", 110_000, 20),
            (f"ACT-{city}-FORT", f"{city} Fort & Museum Pass", "attraction", 90_000, 20),
            (f"ACT-{city}-PARK", f"{city} Adventure Park", "attraction", 160_000, 20),
        ]
        cabs = [
            (f"CAB-{city}-HATCH", f"{city} Airport Hatchback", "Hatchback", 61_900, 25),
            (f"CAB-{city}-SEDAN", f"{city} Airport Sedan", "Sedan", 95_200, 25),
            (f"CAB-{city}-SUV", f"{city} Airport SUV", "SUV", 133_300, 25),
        ]

    for code, title, brand, stars, base_night, cap in stays:
        gst_rate = Decimal("0.05") if base_night <= 750_000 else Decimal("0.18")
        gst = round_half_up_rupee(Decimal(base_night) * gst_rate)
        items.append(
            InventoryItem(
                item_code=code,
                kind="stay",
                city=city,
                title=title,
                carrier_or_brand=brand,
                stars=stars,
                travel_date="any",
                base_paise=base_night,
                gst_paise=gst,
                total_paise=base_night + gst,
                capacity=cap,
            )
        )

    for code, title, cat, base, cap in acts:
        gst_rate = Decimal("0.05") if cat == "tour" else Decimal("0.18")
        gst = round_half_up_rupee(Decimal(base) * gst_rate)
        items.append(
            InventoryItem(
                item_code=code,
                kind="activity",
                city=city,
                title=title,
                carrier_or_brand=cat,
                travel_date="any",
                base_paise=base,
                gst_paise=gst,
                total_paise=base + gst,
                capacity=cap,
            )
        )

    for code, title, brand, base, cap in cabs:
        gst = round_half_up_rupee(Decimal(base) * Decimal("0.05"))
        items.append(
            InventoryItem(
                item_code=code,
                kind="cab",
                city=city,
                title=title,
                carrier_or_brand=brand,
                travel_date="any",
                base_paise=base,
                gst_paise=gst,
                total_paise=base + gst,
                capacity=cap,
            )
        )

    return items


async def ensure_city_seeded(session: AsyncSession, city: str) -> None:
    """Materialize stays, activities, and cabs for a city if missing."""
    code = city.strip().upper()
    exists = (
        await session.execute(
            select(InventoryItem.id).where(
                InventoryItem.city == code,
                InventoryItem.kind.in_(("stay", "activity", "cab")),
            ).limit(1)
        )
    ).scalar_one_or_none()
    if exists is None:
        items = _build_city_ground_items(code)
        if items:
            session.add_all(items)
            await session.flush()


async def ensure_route_date_seeded(
    session: AsyncSession, origin: str, destination: str, travel_date: str
) -> None:
    """Materialize flights for a route/date within the 90-day window if missing."""
    orig = origin.strip().upper()
    dest = destination.strip().upper()
    try:
        dt = date.fromisoformat(travel_date)
    except ValueError:
        return
    if dt < ANCHOR_START_DATE or dt >= ANCHOR_START_DATE + timedelta(days=HORIZON_DAYS):
        return

    exists = (
        await session.execute(
            select(InventoryItem.id).where(
                InventoryItem.kind == "flight",
                InventoryItem.origin == orig,
                InventoryItem.destination == dest,
                InventoryItem.travel_date == travel_date,
            ).limit(1)
        )
    ).scalar_one_or_none()
    if exists is None:
        items = _build_flights_for_route_date(orig, dest, travel_date)
        if items:
            session.add_all(items)
            await session.flush()
