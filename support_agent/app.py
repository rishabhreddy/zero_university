"""Local chat window for the stranded-guest support agent team.

    uv run python -m support_agent.app        then open http://127.0.0.1:8765

A support lead pastes a ticket (a CSV row from the export, with or without its
header, or JSON, or "field: value" lines). Only ticket_id, reservation_id,
guest_requested and guest_message are used; anything else pasted (such as
guest_name or expected_outcome) is dropped before the agents see it.

Runs on this computer only (bound to 127.0.0.1). Actions are recorded in
data/app_ledger.jsonl, not sent to live systems.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("LISBON_LEDGER", str(ROOT / "data" / "app_ledger.jsonl"))

import uvicorn  # noqa: E402
from fastmcp import Client  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import FileResponse, JSONResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402

import server  # noqa: E402

from .llm import LLMError, free_requests_remaining  # noqa: E402
from .pipeline import PastedTicket, handle_ticket  # noqa: E402

FIELDS = ("ticket_id", "reservation_id", "guest_requested", "guest_message")
EXPORT_COLUMNS = (
    "ticket_id,opened_at,reservation_id,guest_name,guest_language,original_listing_id,original_listing_title,"
    "neighborhood,property_type,bedrooms,party_size,check_in_date,check_out_date,nightly_price,total_paid,"
    "host_id,host_cancelled_at,host_last_reply_at,guest_requested,guest_message,expected_outcome"
).split(",")
INDEX_HTML = Path(__file__).resolve().parent / "web" / "index.html"


def parse_paste(text: str) -> dict[str, str]:
    """Pull the four fields out of whatever the lead pasted."""
    text = text.strip().lstrip("﻿")
    if not text:
        raise ValueError("Nothing was pasted")
    if text.startswith("{"):
        data = json.loads(text)
        return {k: str(data.get(k, "")).strip() for k in FIELDS}
    first = text.splitlines()[0]
    if "ticket_id" in first and "," in first:  # CSV with its header row
        rows = list(csv.DictReader(io.StringIO(text)))
        if not rows:
            raise ValueError("The CSV has a header but no ticket row")
        return {k: (rows[0].get(k) or "").strip() for k in FIELDS}
    if re.match(r"^LIS-TKT-\d{4},", text):  # a bare row in the export's column order
        row = next(csv.reader(io.StringIO(text)))
        if len(row) < EXPORT_COLUMNS.index("guest_message") + 1:
            raise ValueError("The row has fewer columns than the ticket export")
        return {k: row[EXPORT_COLUMNS.index(k)].strip() for k in FIELDS}
    found: dict[str, str] = {}  # "field: value" lines
    current = None
    for line in text.splitlines():
        m = re.match(r"^\s*(ticket_id|reservation_id|guest_requested|guest_message)\s*[:=]\s*(.*)$", line)
        if m:
            current = m.group(1)
            found[current] = m.group(2).strip()
        elif current == "guest_message":
            found[current] += "\n" + line
    if not found:
        raise ValueError("Could not find ticket_id, reservation_id, guest_requested and guest_message")
    return {k: found.get(k, "").strip().strip('"') for k in FIELDS}


async def index(request: Request) -> FileResponse:
    return FileResponse(INDEX_HTML)


async def submit(request: Request) -> JSONResponse:
    body = await request.json()
    try:
        fields = parse_paste(body.get("text", "")) if "text" in body else {k: str(body.get(k, "")).strip() for k in FIELDS}
    except (ValueError, json.JSONDecodeError, csv.Error) as e:
        return JSONResponse({"outcome": "error", "headline": "Could not read the ticket", "error": str(e)})
    ticket = PastedTicket(**fields)
    async with Client(server.mcp) as client:
        trace = await handle_ticket(client, ticket)
    return JSONResponse({"pasted": fields, **trace.to_dict()})


async def quota(request: Request) -> JSONResponse:
    try:
        return JSONResponse({"free_requests_remaining": free_requests_remaining()})
    except (LLMError, Exception) as e:  # quota display must never break the page
        return JSONResponse({"free_requests_remaining": None, "error": type(e).__name__})


app = Starlette(
    routes=[
        Route("/", index),
        Route("/api/ticket", submit, methods=["POST"]),
        Route("/api/quota", quota),
    ]
)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    print(f"Support desk running at http://127.0.0.1:{port}  (ledger: {os.environ['LISBON_LEDGER']})")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
