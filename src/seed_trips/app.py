"""ASGI and MCP server entrypoint for seed-trips."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from seed_trips.change_service import cancel_booking_op, change_booking_op
from seed_trips.db import (
    ClockFn,
    create_engine_and_sessions,
    default_ist_clock,
    init_db,
    open_uow,
)
from seed_trips.ledger_page import render_ledger_page
from seed_trips.responses import run_logged
from seed_trips.schemas import (
    ConfirmQuoteResult,
    CreateTripResult,
    HoldItemResult,
    LedgerResult,
    PartyMemberInput,
    QuoteResult,
    ResetDemoResult,
    SearchResult,
    TripSummaryResult,
    UpdateTripResult,
)
from seed_trips.search_service import (
    search_flights_op,
    search_ground_op,
    search_stays_op,
)
from seed_trips.trip_service import (
    confirm_quote_op,
    create_trip_op,
    get_ledger_op,
    get_trip_summary_op,
    hold_item_op,
    reset_demo_data_op,
    update_trip_op,
)

SERVER_INSTRUCTIONS = (
    "Voice-first Indian trip planner with a double-entry rupee ledger. "
    "Speak each tool's spoken_line and recommendation reasons directly as your "
    "own words—never quote them as 'the server says', 'Server:', or repeat the "
    "same summary twice. Keep the conversation flowing naturally like a helpful "
    "travel agent: after creating a trip or finishing a booking, proactively "
    "suggest logical next steps (flights, stays, activities, or airport cabs) "
    "so the traveller never has to ask what options exist. Never invent prices, "
    "fees, or reasons. Never confirm a booking or change before speaking the "
    "price and penalty rules and hearing an explicit yes. "
    "Simulated inventory — not affiliated with any airline or hotel."
)


class HealthStatus(BaseModel):
    """Health check response payload."""

    status: str
    spoken_line: str


@dataclass
class AppState:
    """Process-wide database engine, session factory, and clock."""

    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]
    clock: ClockFn


def create_mcp_server(
    *,
    database_url: str | None = None,
    clock: ClockFn | None = None,
) -> MCPServer:
    """Create and configure the stateless MCP server instance."""
    resolved_clock = clock or default_ist_clock
    state_holder: dict[str, AppState] = {}

    @asynccontextmanager
    async def lifespan(server: MCPServer) -> AsyncGenerator[AppState]:
        del server
        engine, sessions = create_engine_and_sessions(database_url)
        await init_db(engine)
        app_state = AppState(engine=engine, sessions=sessions, clock=resolved_clock)
        state_holder["state"] = app_state
        try:
            yield app_state
        finally:
            state_holder.clear()
            await engine.dispose()

    mcp = MCPServer(
        "seed-trips",
        version="0.1.0",
        instructions=SERVER_INSTRUCTIONS,
        lifespan=lifespan,
    )

    @mcp.tool(
        title="Health ping",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def health_ping() -> Annotated[CallToolResult, HealthStatus]:
        """Verify the trip booking MCP server is reachable and ready."""
        payload = HealthStatus(
            status="ok",
            spoken_line="Trip planner server is ready.",
        )
        return CallToolResult(
            content=[
                TextContent(type="text", text=payload.spoken_line),
                TextContent(type="text", text=payload.model_dump_json()),
            ],
            structured_content=payload.model_dump(mode="json"),
        )

    @mcp.tool(
        title="Create trip",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=False
        ),
    )
    async def create_trip(
        adults: int,
        budget_rupees: int,
        ctx: Context[AppState],
        origin: str | None = None,
        destination: str | None = None,
        departure_date: str | None = None,
        priority: Literal["best_value", "cheapest", "comfort"] = "best_value",
        preferred_time: Literal["morning", "afternoon", "evening", "any"] = "any",
        nonstop_only: bool = False,
        min_hotel_stars: int = 3,
    ) -> Annotated[CallToolResult, CreateTripResult]:
        """Create a new trip with a hard rupee budget and return its speakable trip code."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await create_trip_op(
                    session,
                    adults=adults,
                    budget_rupees=budget_rupees,
                    origin=origin,
                    destination=destination,
                    departure_date=departure_date,
                    priority=priority,
                    preferred_time=preferred_time,
                    nonstop_only=nonstop_only,
                    min_hotel_stars=min_hotel_stars,
                    now=now,
                )

        return await run_logged(
            tool_name="create_trip", trip_code=None, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Update trip details",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=False
        ),
    )
    async def update_trip(
        trip_code: str,
        ctx: Context[AppState],
        contact_mobile: str | None = None,
        contact_email: str | None = None,
        party_members: list[PartyMemberInput] | None = None,
        budget_rupees: int | None = None,
        raise_budget_to_rupees: int | None = None,
        priority: Literal["best_value", "cheapest", "comfort"] | None = None,
        preferred_time: Literal["morning", "afternoon", "evening", "any"] | None = None,
        nonstop_only: bool | None = None,
        min_hotel_stars: int | None = None,
    ) -> Annotated[CallToolResult, UpdateTripResult]:
        """Save contact details, party members, preferences, or update the trip budget."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await update_trip_op(
                    session,
                    trip_code=trip_code,
                    contact_mobile=contact_mobile,
                    contact_email=contact_email,
                    party_members=party_members,
                    budget_rupees=budget_rupees,
                    raise_budget_to_rupees=raise_budget_to_rupees,
                    priority=priority,
                    preferred_time=preferred_time,
                    nonstop_only=nonstop_only,
                    min_hotel_stars=min_hotel_stars,
                    now=now,
                )

        return await run_logged(
            tool_name="update_trip", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Hold items",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=False
        ),
    )
    async def hold_item(
        trip_code: str,
        item_codes: list[str],
        ctx: Context[AppState],
        nights: int = 1,
        check_in: str | None = None,
        check_out: str | None = None,
    ) -> Annotated[CallToolResult, HoldItemResult]:
        """Place a 15-minute price hold on one or more items without charging money."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await hold_item_op(
                    session,
                    trip_code=trip_code,
                    item_codes=item_codes,
                    nights=nights,
                    check_in=check_in,
                    check_out=check_out,
                    now=now,
                )

        return await run_logged(
            tool_name="hold_item", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Confirm hold or quote",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, open_world_hint=False
        ),
    )
    async def confirm_quote(
        trip_code: str,
        ctx: Context[AppState],
        hold_codes: list[str] | None = None,
    ) -> Annotated[CallToolResult, ConfirmQuoteResult]:
        """Atomically confirm pending holds or quotes after the traveller hears the price."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await confirm_quote_op(
                    session, trip_code=trip_code, hold_codes=hold_codes, now=now
                )

        return await run_logged(
            tool_name="confirm_quote", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Get trip summary",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def get_trip_summary(
        trip_code: str,
        ctx: Context[AppState],
    ) -> Annotated[CallToolResult, TripSummaryResult]:
        """Return bookings, pending holds, masked contact info, and remaining budget."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await get_trip_summary_op(session, trip_code=trip_code, now=now)

        return await run_logged(
            tool_name="get_trip_summary", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Get trip ledger",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def get_ledger(
        trip_code: str,
        ctx: Context[AppState],
    ) -> Annotated[CallToolResult, LedgerResult]:
        """Return the double-entry trip ledger, account balances, and reconciliation status."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await get_ledger_op(session, trip_code=trip_code)

        return await run_logged(
            tool_name="get_ledger", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Reset demo trip",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, open_world_hint=False
        ),
    )
    async def reset_demo_data(
        trip_code: str,
        ctx: Context[AppState],
    ) -> Annotated[CallToolResult, ResetDemoResult]:
        """Reset holds, bookings, and ledger entries for the given trip code only."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await reset_demo_data_op(session, trip_code=trip_code, now=now)

        return await run_logged(
            tool_name="reset_demo_data", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Search flights",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def search_flights(
        origin: str,
        destination: str,
        travel_date: str,
        ctx: Context[AppState],
        trip_code: str | None = None,
        fare_class: Literal["Saver", "Flexi", "Refundable"] | None = None,
    ) -> Annotated[CallToolResult, SearchResult]:
        """Search up to 3 ranked flights with server-computed trade-off reasons."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await search_flights_op(
                    session,
                    origin=origin,
                    destination=destination,
                    travel_date=travel_date,
                    trip_code=trip_code,
                    fare_class=fare_class,
                    now=now,
                )

        return await run_logged(
            tool_name="search_flights", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Search stays",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def search_stays(
        city: str,
        check_in: str,
        check_out: str,
        ctx: Context[AppState],
        trip_code: str | None = None,
    ) -> Annotated[CallToolResult, SearchResult]:
        """Search up to 3 ranked stays for the trip dates with server-computed reasons."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await search_stays_op(
                    session,
                    city=city,
                    check_in=check_in,
                    check_out=check_out,
                    trip_code=trip_code,
                    now=now,
                )

        return await run_logged(
            tool_name="search_stays", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Search activities",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def search_activities(
        city: str,
        travel_date: str,
        ctx: Context[AppState],
        trip_code: str | None = None,
    ) -> Annotated[CallToolResult, SearchResult]:
        """Search up to 3 ranked activities in a city with server-computed reasons."""
        del travel_date
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await search_ground_op(
                    session, kind="activity", city=city, trip_code=trip_code, now=now
                )

        return await run_logged(
            tool_name="search_activities", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Search cabs",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def search_cabs(
        city: str,
        travel_date: str,
        ctx: Context[AppState],
        trip_code: str | None = None,
    ) -> Annotated[CallToolResult, SearchResult]:
        """Search up to 3 airport-to-stay cab options in a city."""
        del travel_date
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await search_ground_op(
                    session, kind="cab", city=city, trip_code=trip_code, now=now
                )

        return await run_logged(
            tool_name="search_cabs", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Change booking",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, open_world_hint=False
        ),
    )
    async def change_booking(
        trip_code: str,
        ctx: Context[AppState],
        booking_code: str | None = None,
        category: Literal["flight", "stay", "activity", "cab"] | None = None,
        shift_days: int | None = None,
        checkout_delta_days: int | None = None,
        new_item_code: str | None = None,
    ) -> Annotated[CallToolResult, QuoteResult]:
        """Quote a booking change (with dependent re-pricing) waiting for confirmation."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await change_booking_op(
                    session,
                    trip_code=trip_code,
                    booking_code=booking_code,
                    category=category,
                    shift_days=shift_days,
                    checkout_delta_days=checkout_delta_days,
                    new_item_code=new_item_code,
                    now=now,
                )

        return await run_logged(
            tool_name="change_booking", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.tool(
        title="Cancel booking",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, open_world_hint=False
        ),
    )
    async def cancel_booking(
        trip_code: str,
        ctx: Context[AppState],
        booking_code: str | None = None,
        category: Literal["flight", "stay", "activity", "cab"] | None = None,
    ) -> Annotated[CallToolResult, QuoteResult]:
        """Quote a booking cancellation with exact fee and refund, waiting for confirmation."""
        state = ctx.request_context.lifespan_context
        now = state.clock()

        async def _run() -> CallToolResult:
            async with open_uow(state.sessions) as session:
                return await cancel_booking_op(
                    session,
                    trip_code=trip_code,
                    booking_code=booking_code,
                    category=category,
                    now=now,
                )

        return await run_logged(
            tool_name="cancel_booking", trip_code=trip_code, now_iso=now.isoformat(), fn=_run
        )

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        del request
        return JSONResponse({"status": "ok"})

    @mcp.custom_route("/ledger/{trip_code}", methods=["GET"])
    async def ledger_page(request: Request) -> Response:
        trip_code = request.path_params["trip_code"]
        app_state = state_holder.get("state")
        if app_state is None:
            return HTMLResponse("Server starting", status_code=503)
        async with open_uow(app_state.sessions) as session:
            status_code, html_body = await render_ledger_page(session, trip_code)
        return HTMLResponse(html_body, status_code=status_code)

    return mcp


def create_app(
    *,
    database_url: str | None = None,
    clock: ClockFn | None = None,
) -> Starlette:
    """Build the Streamable HTTP Starlette ASGI application."""
    mcp = create_mcp_server(database_url=database_url, clock=clock)
    return mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


app = create_app()
