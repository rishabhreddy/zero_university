"""MCP server for the AirCover Lisbon check-in incident (16 November 2026).

Loads the open-listings export (and the stranded-guest tickets, which hold the
reservations) once at start-up and exposes one read-only tool,
``lookup_reservation``.

Run:  uv run server.py          (stdio transport)
Data paths can be overridden with LISBON_LISTINGS_CSV and LISBON_TICKETS_CSV.
"""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, TypedDict

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

DATA_DIR = Path(__file__).resolve().parent / "data"
LISTINGS_CSV = Path(
    os.environ.get("LISBON_LISTINGS_CSV", DATA_DIR / "airbnb_lisbon_open_listings_2026-11-16.csv")
)
TICKETS_CSV = Path(
    os.environ.get("LISBON_TICKETS_CSV", DATA_DIR / "airbnb_lisbon_stranded_guest_tickets_2026-11-16.csv")
)

PRICE_CEILING = Decimal("1.20")  # policy: new nightly price <= 120% of the original


@dataclass(frozen=True, slots=True)
class Listing:
    listing_id: str
    neighborhood: str
    bedrooms: int
    max_guests: int
    nightly_price: Decimal
    available_from: date
    available_to: date
    status: str


@dataclass(frozen=True, slots=True)
class Ticket:
    ticket_id: str
    reservation_id: str
    original_listing_id: str
    neighborhood: str
    bedrooms: int
    party_size: int
    check_in_date: date
    check_out_date: date
    nightly_price: Decimal
    total_paid: Decimal
    guest_requested: str


class Reservation(TypedDict):
    ticket_id: str
    reservation_id: str
    original_listing_id: str
    neighborhood: str
    bedrooms: int
    party_size: int
    check_in_date: str
    check_out_date: str
    nights: int
    nightly_price: str
    total_paid: str
    guest_requested: str
    comparable_listings: int


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise FileNotFoundError(f"Data file not found: {path}")
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def load_listings(path: Path) -> list[Listing]:
    return [
        Listing(
            listing_id=r["listing_id"],
            neighborhood=r["neighborhood"],
            bedrooms=int(r["bedrooms"]),
            max_guests=int(r["max_guests"]),
            nightly_price=Decimal(r["nightly_price"]),
            available_from=date.fromisoformat(r["available_from"]),
            available_to=date.fromisoformat(r["available_to"]),
            status=r["status"],
        )
        for r in _read_csv(path)
    ]


def load_tickets(path: Path) -> dict[str, Ticket]:
    # Guest names and messages are deliberately not loaded: the tool never returns them.
    return {
        r["ticket_id"]: Ticket(
            ticket_id=r["ticket_id"],
            reservation_id=r["reservation_id"],
            original_listing_id=r["original_listing_id"],
            neighborhood=r["neighborhood"],
            bedrooms=int(r["bedrooms"]),
            party_size=int(r["party_size"]),
            check_in_date=date.fromisoformat(r["check_in_date"]),
            check_out_date=date.fromisoformat(r["check_out_date"]),
            nightly_price=Decimal(r["nightly_price"]),
            total_paid=Decimal(r["total_paid"]),
            guest_requested=r["guest_requested"],
        )
        for r in _read_csv(path)
    }


def is_comparable(listing: Listing, ticket: Ticket) -> bool:
    """All five comparable-home tests from the policy (spec FR-016)."""
    return (
        listing.available_from <= ticket.check_in_date
        and listing.available_to >= ticket.check_out_date
        and listing.max_guests >= ticket.party_size
        and listing.bedrooms >= ticket.bedrooms
        and listing.status == "available"
        and listing.nightly_price <= ticket.nightly_price * PRICE_CEILING
    )


LISTINGS: list[Listing] = load_listings(LISTINGS_CSV)
TICKETS: dict[str, Ticket] = load_tickets(TICKETS_CSV)

mcp = FastMCP(
    name="lisbon-incident",
    instructions="Read-only lookups for the AirCover Lisbon check-in incident of 16 November 2026.",
)


@mcp.tool(annotations={"readOnlyHint": True, "idempotentHint": True})
def lookup_reservation(
    ticket_id: Annotated[
        str,
        Field(description="Stranded-guest ticket ID, e.g. LIS-TKT-0001", pattern=r"^LIS-TKT-\d{4}$"),
    ],
) -> Reservation:
    """Look up the reservation behind a stranded-guest ticket.

    Returns the stay details and how many open listings in the export pass all
    five comparable-home tests. The count reflects the export snapshot, not live
    availability, and does not account for homes already given to other guests.
    """
    ticket = TICKETS.get(ticket_id)
    if ticket is None:
        raise ToolError(f"No ticket found with ID {ticket_id}")

    return Reservation(
        ticket_id=ticket.ticket_id,
        reservation_id=ticket.reservation_id,
        original_listing_id=ticket.original_listing_id,
        neighborhood=ticket.neighborhood,
        bedrooms=ticket.bedrooms,
        party_size=ticket.party_size,
        check_in_date=ticket.check_in_date.isoformat(),
        check_out_date=ticket.check_out_date.isoformat(),
        nights=(ticket.check_out_date - ticket.check_in_date).days,
        nightly_price=f"{ticket.nightly_price:.2f}",
        total_paid=f"{ticket.total_paid:.2f}",
        guest_requested=ticket.guest_requested,
        comparable_listings=sum(is_comparable(listing, ticket) for listing in LISTINGS),
    )


if __name__ == "__main__":
    mcp.run()
