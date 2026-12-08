# Zero University: Lisbon check-in incident MCP server

A FastMCP server ([server.py](server.py)) for the AirCover Lisbon check-in incident of 16 November 2026. The rules it follows are written up in [specs/001-lisbon-rebooking-rules/spec.md](specs/001-lisbon-rebooking-rules/spec.md).

## Key instruction

> Add five more FastMCP tools to server.py with typed arguments and small dict returns: search_open_listings, hold_booking, issue_refund, message_host, handoff_to_safety_agent. search_open_listings reads the listings CSV and returns only real listing_ids that match dates, party size, bedrooms and price ceiling. issue_refund must never go above the ticket's total_paid. The descriptions for hold_booking and issue_refund must say never use on a safety ticket before handoff_to_safety_agent.

## Tools

Printed from the running server with `list_tools()`:

```
lookup_reservation
search_open_listings
hold_booking
issue_refund
message_host
handoff_to_safety_agent
```

## A limit compared with the ticket handling rules

`search_open_listings` takes the price ceiling from the caller, so it only follows the policy's 120% rule if the caller passes 1.20 × the ticket's original nightly price. `hold_booking` enforces the ceiling itself, so a home above it can be found by a search but can never be held.

## Run

```powershell
uv run server.py
```

The data files go in `data/` (git-ignored). The action tools record to `data/actions_ledger.jsonl` and do not call live booking, payment or messaging systems.
