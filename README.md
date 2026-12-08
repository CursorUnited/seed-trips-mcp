# Seed Trips MCP Server

Built for **SEED Hackathon 2026** (Sub-theme 01: No Screens) · **Live MCP:** https://seedslimes-production.up.railway.app/mcp

[![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP-blue?logo=modelcontextprotocol)](https://modelcontextprotocol.io/introduction)
[![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-blue)](https://www.python.org/)

> Voice-first Indian trip booking MCP server with a double-entry rupee ledger that reconciles every booking, change, and cancellation.

The [Model Context Protocol](https://modelcontextprotocol.io/introduction) (MCP) standardizes how Large Language Models (LLMs) talk to external services. **Seed Trips MCP** connects any voice or chat AI assistant to a trip planner across 10 Indian cities (`DEL`, `BOM`, `BLR`, `GOI`, `HYD`, `MAA`, `CCU`, `JAI`, `COK`, `AMD`), where the server—not the LLM—owns budgets, fare rules, dependent re-pricing, and rupee reconciliation.

## Setup

### 1. Simulated inventory & PII masking

All flights, stays, activities, and airport cabs use simulated Indian inventory—test names, mobiles (`6`–`9`XXXXXXXXX), and emails are fine. Once captured before the first hold, contact details are masked (`ending XXXX`, `u…@domain`) in all tool responses and on the read-only ledger audit page.

### 2. Configure your MCP client

Most MCP clients (Claude, Cursor, MCP Inspector) require the following configuration:

```json
{
  "mcpServers": {
    "seed-trips": {
      "type": "http",
      "url": "https://seedslimes-production.up.railway.app/mcp"
    }
  }
}
```

For **OpenCode** (`opencode.json`):

```json
{
  "mcp": {
    "seed-trips": {
      "type": "remote",
      "url": "https://seedslimes-production.up.railway.app/mcp",
      "oauth": false
    }
  }
}
```

#### Self-hosted / Local

If you're running the server locally with `uv`:

```bash
uv sync --group dev
uv run uvicorn seed_trips.app:http_app --host 0.0.0.0 --port 8000
```

You can then connect your MCP client to `http://localhost:8000/mcp`.

## Available tools

| Category | Tools | Purpose |
| --- | --- | --- |
| **Trip & Party** | `create_trip`, `update_trip`, `get_trip_summary`, `get_ledger`, `reset_demo_data` | Create a trip with a hard rupee budget, save masked contact/traveller details (adults, children 2–11, lap infants 7 days to under 2 years) or preferences, inspect the ledger, and reset a single demo trip. |
| **Search** | `search_flights`, `search_stays`, `search_activities`, `search_cabs` | Return top-3 ranked options with server-computed reasons and band-specific pricing. |
| **Book & Modify** | `hold_item`, `confirm_quote`, `change_booking`, `cancel_booking`, `health_ping` | Lock 15-minute holds, atomically confirm quotes, quote changes with dependent stay re-pricing, quote cancellations with fare-tier penalties, and check server health. |

## How the ledger & fare rules work

1. **Hold-then-confirm:** `hold_item` locks capacity for 15 minutes and returns the exact total and cancellation rules. Nothing is charged until `confirm_quote` is called after explicit user confirmation.
2. **Double-entry rupee ledger:** Every booking, change, and cancellation posts a balanced journal (`debits == credits` in paise) across five accounts: `TRAVELLER_CARD`, `ACTIVE_BOOKINGS`, `TAXES_AND_AIRPORT_FEES`, `CONVENIENCE_FEES`, and `PENALTY_AND_FORFEITED_FEES`.
3. **Fare & cancellation rules:**
   - **Flights:** `Saver` (no changes; cancel refunds airport charges only), `Flexi` (free date change + fare diff; cancel fee), `Refundable` (free change and zero cancel penalty). Convenience fee is non-refundable.
   - **Stays:** Free cancellation until 48 hours before check-in; 1-night penalty thereafter.
   - **Activities:** Free cancellation until 24 hours before start; non-refundable thereafter.
   - **Airport Cabs:** Free cancellation until 2 hours before pickup; 50% penalty thereafter.

> [!NOTE]
> Every tool returns `structuredContent` alongside a short `spoken_line` designed for voice assistants to speak directly without quoting tables or inventing prices.

## For developers

Run the test suite, linter, and strict type checks:

```bash
uv run pytest -q
uv run ruff check src tests
uv run pyright
```

## Resources

- [**Live MCP Endpoint**](https://seedslimes-production.up.railway.app/mcp): Stateless Streamable HTTP endpoint (no auth required).
- [**Health Probe**](https://seedslimes-production.up.railway.app/health): Live service health check (`{"status":"ok"}`).
- **Ledger Audit Page**: `https://seedslimes-production.up.railway.app/trips/{trip_code}/ledger` (read-only HTML breakdown for any `trip_code`).
- [**Model Context Protocol**](https://modelcontextprotocol.io/introduction): Learn more about MCP and its capabilities.
