"""Async SQLAlchemy engine, session lifecycle, IST clock, and test seeding helpers."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from seed_trips.models import Base, InventoryItem, Trip

IST = ZoneInfo("Asia/Kolkata")


def default_ist_clock() -> datetime:
    """Return the current IST datetime."""
    return datetime.now(IST)


def ensure_ist(dt: datetime) -> datetime:
    """Normalize naive or aware datetimes to IST."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def normalize_database_url(url: str | None) -> str:
    """Normalize DATABASE_URL for SQLAlchemy async drivers."""
    raw = (url or os.environ.get("DATABASE_URL") or "sqlite+aiosqlite:///./seed_trips.db").strip()
    if raw.startswith("postgres://"):
        return raw.replace("postgres://", "postgresql+asyncpg://", 1)
    if raw.startswith("postgresql://"):
        return raw.replace("postgresql://", "postgresql+asyncpg://", 1)
    return raw


def create_engine_and_sessions(
    database_url: str | None = None,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """Create an async SQLAlchemy engine and session factory."""
    url = normalize_database_url(database_url)
    engine = create_async_engine(url, pool_pre_ping=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    return engine, sessions


async def init_db(engine: AsyncEngine) -> None:
    """Create all database tables if they do not exist."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@asynccontextmanager
async def open_uow(
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession]:
    """Open a transactional unit of work."""
    async with sessions() as session, session.begin():
        yield session


async def lock_trip(session: AsyncSession, trip_code: str) -> Trip | None:
    """Fetch a trip by code with a row-level write lock."""
    stmt = select(Trip).where(Trip.trip_code == trip_code.strip().upper()).with_for_update()
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def seed_demo_item_for_test(
    database_url: str,
    *,
    item_code: str,
    kind: str,
    title: str,
    base_paise: int,
    fuel_paise: int,
    gst_paise: int,
    airport_charges_paise: int,
    convenience_fee_paise: int,
    capacity: int,
    city: str = "GOI",
    origin: str | None = "BOM",
    destination: str | None = "GOI",
    carrier_or_brand: str = "IndiGo",
    fare_class: str | None = "Flexi",
    travel_date: str = "2026-12-20",
) -> None:
    """Insert or update a single inventory item for test fixtures."""
    engine, sessions = create_engine_and_sessions(database_url)
    try:
        await init_db(engine)
        total = base_paise + fuel_paise + gst_paise + airport_charges_paise + convenience_fee_paise
        async with open_uow(sessions) as session:
            existing = (
                await session.execute(
                    select(InventoryItem).where(InventoryItem.item_code == item_code)
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    InventoryItem(
                        item_code=item_code,
                        kind=kind,
                        city=city,
                        origin=origin,
                        destination=destination,
                        title=title,
                        carrier_or_brand=carrier_or_brand,
                        fare_class=fare_class,
                        travel_date=travel_date,
                        depart_time="08:15",
                        arrive_time="09:40",
                        base_paise=base_paise,
                        fuel_paise=fuel_paise,
                        gst_paise=gst_paise,
                        airport_charges_paise=airport_charges_paise,
                        convenience_fee_paise=convenience_fee_paise,
                        total_paise=total,
                        capacity=capacity,
                    )
                )
    finally:
        await engine.dispose()


ClockFn = Callable[[], datetime]
