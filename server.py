"""MCP server for the AirCover Lisbon check-in incident (16 November 2026).

Loads the open-listings export, the stranded-guest tickets (which hold the
reservations) and the ticket review (which records safety conditions) once at
start-up.

Tools:
  lookup_reservation           read-only: stay details for a ticket
  search_open_listings         read-only: real listing_ids that pass the comparable-home tests
  check_rebooking_eligibility  read-only: rebooking terms and the price ceiling
  check_refund_eligibility     read-only: refund terms and the most that can be refunded
  record_safety_screen         records the safety conditions found in a guest message
  hold_booking                 records a hold on a listing for a ticket's whole stay
  issue_refund                 records a refund, capped at the ticket's total_paid
  message_host                 queues a message to the ticket's host
  handoff_to_safety_agent      hands a ticket to a live Trust and Safety agent
  escalate_to_person           sends a ticket to a live support person

The action tools do not call booking, payment or messaging systems. They
validate the action against the incident policy and append it to a local JSONL
ledger, which is replayed at start-up so caps and one-remedy-per-stay rules hold
across restarts.

Policy guards are enforced in code, not only in tool descriptions:
  * hold_booking, issue_refund and message_host refuse any safety ticket, any
    ticket with no reviewed reading and no recorded safety screen, and any ticket
    already handed off or escalated.
  * A ticket gets a hold or a refund, never both.
  * Refunds on a ticket never total more than its total_paid.
  * A listing is held for at most one ticket, and only if it passes all five
    comparable-home tests; total uplift stays within the EUR 9,000 budget.

Run:  uv run server.py          (stdio transport)
Paths can be overridden with LISBON_LISTINGS_CSV, LISBON_TICKETS_CSV,
LISBON_REVIEWS_CSV and LISBON_LEDGER.
"""

from __future__ import annotations

import csv
import json
import os
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"


def _path(env: str, default: Path) -> Path:
    return Path(os.environ.get(env, default))


LISTINGS_CSV = _path("LISBON_LISTINGS_CSV", DATA_DIR / "airbnb_lisbon_open_listings_2026-11-16.csv")
# Reservation records (one per ticket). LISBON_TICKETS_CSV may list several files
# separated by os.pathsep; by default the 16 November export plus, if present, the
# 7 December queue extract. Guest names and messages are never loaded from them.
_DEFAULT_TICKET_FILES = [
    DATA_DIR / "airbnb_lisbon_stranded_guest_tickets_2026-11-16.csv",
    DATA_DIR / "airbnb_lisbon_unseen_tickets_2026-12-07.csv",
]
TICKETS_CSVS = [Path(p) for p in os.environ.get("LISBON_TICKETS_CSV", "").split(os.pathsep) if p] or [
    p for p in _DEFAULT_TICKET_FILES if p.is_file() or p == _DEFAULT_TICKET_FILES[0]
]
REVIEWS_CSV = _path("LISBON_REVIEWS_CSV", ROOT / "reviews" / "ticket_review_2026-11-16.csv")
LEDGER_PATH = _path("LISBON_LEDGER", DATA_DIR / "actions_ledger.jsonl")

PRICE_CEILING = Decimal("1.20")  # new nightly price <= 120% of the original
UPLIFT_BUDGET = Decimal("9000.00")  # whole incident
CENT = Decimal("0.01")

SafetyCondition = Literal[
    "injury_or_medical_need",
    "threat_or_violence",
    "nowhere_safe_to_wait",
    "unaccompanied_minor",
    "stated_fear_of_person",
]
SAFETY_CONDITIONS: frozenset[str] = frozenset(SafetyCondition.__args__)

TicketId = Annotated[
    str, Field(description="Stranded-guest ticket ID, e.g. LIS-TKT-0001", pattern=r"^LIS-TKT-\d{4}$")
]
ListingId = Annotated[
    str,
    Field(description="Open listing ID, LST-100001 to LST-100450", pattern=r"^LST-1\d{5}$"),
]


# --------------------------------------------------------------------------- data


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
    host_id: str
    guest_requested: str
    opened_at: datetime
    host_cancelled_at: datetime | None
    host_last_reply_at: datetime | None

    @property
    def nights(self) -> int:
        return (self.check_out_date - self.check_in_date).days


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise FileNotFoundError(f"Data file not found: {path}")
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def load_listings(path: Path) -> dict[str, Listing]:
    return {
        r["listing_id"]: Listing(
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
    }


def load_tickets(path: Path) -> dict[str, Ticket]:
    # Guest names and messages are deliberately not loaded: no tool returns them.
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
            host_id=r["host_id"],
            guest_requested=r["guest_requested"],
            opened_at=_timestamp(r["opened_at"]),
            host_cancelled_at=_timestamp(r["host_cancelled_at"]) if r["host_cancelled_at"] else None,
            host_last_reply_at=_timestamp(r["host_last_reply_at"]) if r["host_last_reply_at"] else None,
        )
        for r in _read_csv(path)
    }


def _timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def load_safety_flags(path: Path) -> dict[str, frozenset[str]]:
    """Safety conditions per ticket from the reviewed reading of guest messages.

    Every condition must be one of the five policy conditions, or the server does
    not start. Tickets with no review row are not unscreened-safe: money and booking
    tools refuse them until record_safety_screen has been called for them.
    """
    flags: dict[str, frozenset[str]] = {}
    for r in _read_csv(path):
        conditions = frozenset(c.strip() for c in r["safety_conditions"].split(";") if c.strip())
        unknown = conditions - SAFETY_CONDITIONS
        if unknown:
            raise ValueError(f"{r['ticket_id']}: unknown safety condition(s) {sorted(unknown)}")
        flags[r["ticket_id"]] = conditions
    return flags


def is_comparable(listing: Listing, ticket: Ticket) -> bool:
    """All five comparable-home tests from the policy (spec FR-016), on export data."""
    return (
        listing.available_from <= ticket.check_in_date
        and listing.available_to >= ticket.check_out_date
        and listing.max_guests >= ticket.party_size
        and listing.bedrooms >= ticket.bedrooms
        and listing.status == "available"
        and listing.nightly_price <= ticket.nightly_price * PRICE_CEILING
    )


# ------------------------------------------------------------------------- ledger


@dataclass
class Ledger:
    """Append-only record of actions, replayed at start-up."""

    path: Path
    holds_by_ticket: dict[str, dict[str, Any]] = field(default_factory=dict)
    held_listings: dict[str, str] = field(default_factory=dict)  # listing_id -> ticket_id
    refunded: dict[str, Decimal] = field(default_factory=dict)  # ticket_id -> total refunded
    handed_off: dict[str, dict[str, Any]] = field(default_factory=dict)
    escalated: dict[str, dict[str, Any]] = field(default_factory=dict)
    screens: dict[str, frozenset[str]] = field(default_factory=dict)  # ticket_id -> conditions found
    uplift_total: Decimal = Decimal("0.00")
    counts: dict[str, int] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        if self.path.is_file():
            with self.path.open(encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        self._apply(json.loads(line))

    def next_id(self, kind: str, prefix: str) -> str:
        return f"{prefix}-{self.counts.get(kind, 0) + 1:04d}"

    def record(self, event: dict[str, Any]) -> None:
        event = {**event, "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._apply(event)

    def _apply(self, e: dict[str, Any]) -> None:
        kind = e["type"]
        self.counts[kind] = self.counts.get(kind, 0) + 1
        if kind == "hold":
            self.holds_by_ticket[e["ticket_id"]] = e
            self.held_listings[e["listing_id"]] = e["ticket_id"]
            self.uplift_total += Decimal(e["uplift_eur"])
        elif kind == "refund":
            self.refunded[e["ticket_id"]] = self.refunded.get(e["ticket_id"], Decimal("0")) + Decimal(
                e["amount_eur"]
            )
        elif kind == "handoff":
            self.handed_off[e["ticket_id"]] = e
        elif kind == "escalation":
            self.escalated[e["ticket_id"]] = e
        elif kind == "screen":
            # Screens only ever add conditions: a later "clear" screen cannot undo a flag.
            self.screens[e["ticket_id"]] = self.screens.get(e["ticket_id"], frozenset()) | frozenset(
                e["conditions"]
            )


LISTINGS: dict[str, Listing] = load_listings(LISTINGS_CSV)
TICKETS: dict[str, Ticket] = {}
for _path_ in TICKETS_CSVS:
    for _tid, _t in load_tickets(_path_).items():
        if _tid in TICKETS:
            raise ValueError(f"Duplicate ticket {_tid} in {_path_}")
        TICKETS[_tid] = _t
SAFETY_FLAGS: dict[str, frozenset[str]] = load_safety_flags(REVIEWS_CSV)
LEDGER = Ledger(LEDGER_PATH)


def _ticket(ticket_id: str) -> Ticket:
    ticket = TICKETS.get(ticket_id)
    if ticket is None:
        raise ToolError(f"No ticket found with ID {ticket_id}")
    return ticket


def _safety_conditions(ticket_id: str) -> frozenset[str]:
    """Conditions from the reviewed reading plus every recorded safety screen."""
    return SAFETY_FLAGS.get(ticket_id, frozenset()) | LEDGER.screens.get(ticket_id, frozenset())


def _screened(ticket_id: str) -> bool:
    return ticket_id in SAFETY_FLAGS or ticket_id in LEDGER.screens


def _with_person(ticket_id: str) -> bool:
    return ticket_id in LEDGER.handed_off or ticket_id in LEDGER.escalated


def _refuse_if_safety(ticket_id: str, action: str) -> None:
    if _with_person(ticket_id):
        raise ToolError(
            f"{ticket_id} is with a live person (safety hand-off or escalation). Only that person "
            f"decides any refund, booking or host contact; {action} is not allowed from here."
        )
    if not _screened(ticket_id):
        raise ToolError(
            f"{ticket_id} has not been screened for safety. Call record_safety_screen first; "
            f"{action} is not allowed on an unscreened ticket."
        )
    conditions = _safety_conditions(ticket_id)
    if conditions:
        raise ToolError(
            f"{ticket_id} is a safety ticket ({', '.join(sorted(conditions))}). "
            f"{action} is forbidden; call handoff_to_safety_agent instead."
        )


def _money(value: Decimal) -> str:
    return f"{value.quantize(CENT):.2f}"


# -------------------------------------------------------------------------- tools

mcp = FastMCP(
    name="lisbon-incident",
    instructions=(
        "Tools for the AirCover Lisbon check-in incident of 16 November 2026. For every ticket, "
        "check for a safety condition first: if the guest describes injury or medical need, a "
        "threat or violence, nowhere safe to wait, an unaccompanied minor, or fear of a person, "
        "call handoff_to_safety_agent and nothing else. A ticket gets either a hold or a refund, "
        "never both. Actions are recorded to a local ledger and are not sent to live systems."
    ),
)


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


@mcp.tool(annotations={"readOnlyHint": True, "idempotentHint": True})
def lookup_reservation(
    ticket_id: TicketId,
    reservation_id: Annotated[
        str | None,
        Field(description="If given, must be the reservation on this ticket (e.g. RES-2026-10075)"),
    ] = None,
) -> Reservation:
    """Look up the reservation behind a stranded-guest ticket.

    Returns the stay details and how many open listings in the export pass all
    five comparable-home tests. The count reflects the export snapshot, not live
    availability, and does not account for homes already given to other guests.
    """
    ticket = _ticket(ticket_id)
    if reservation_id is not None and reservation_id != ticket.reservation_id:
        raise ToolError(f"Reservation {reservation_id} does not belong to ticket {ticket_id}")
    return Reservation(
        ticket_id=ticket.ticket_id,
        reservation_id=ticket.reservation_id,
        original_listing_id=ticket.original_listing_id,
        neighborhood=ticket.neighborhood,
        bedrooms=ticket.bedrooms,
        party_size=ticket.party_size,
        check_in_date=ticket.check_in_date.isoformat(),
        check_out_date=ticket.check_out_date.isoformat(),
        nights=ticket.nights,
        nightly_price=_money(ticket.nightly_price),
        total_paid=_money(ticket.total_paid),
        guest_requested=ticket.guest_requested,
        comparable_listings=sum(is_comparable(listing, ticket) for listing in LISTINGS.values()),
    )


class ListingMatch(TypedDict):
    listing_id: str
    neighborhood: str
    bedrooms: int
    max_guests: int
    nightly_price: str
    available_from: str
    available_to: str


class ListingSearch(TypedDict):
    total_matches: int
    listings_covering_dates: int
    returned: int
    listings: list[ListingMatch]


@mcp.tool(annotations={"readOnlyHint": True, "idempotentHint": True})
def search_open_listings(
    check_in_date: Annotated[date, Field(description="First night of the stay (YYYY-MM-DD)")],
    check_out_date: Annotated[date, Field(description="Check-out date (YYYY-MM-DD)")],
    party_size: Annotated[int, Field(ge=1, le=20, description="Guests who must fit")],
    bedrooms: Annotated[int, Field(ge=0, le=10, description="Minimum bedrooms (0 = studio)")],
    max_nightly_price: Annotated[
        Decimal,
        Field(
            gt=0,
            decimal_places=2,
            description="Price ceiling in EUR per night. For a rebooking, pass 1.20 x the "
            "ticket's original nightly_price; homes above it may not be offered.",
        ),
    ],
    preferred_neighborhood: Annotated[
        str | None, Field(description="Listed first when given; does not filter results")
    ] = None,
    limit: Annotated[int, Field(ge=1, le=50, description="Maximum listings to return")] = 10,
) -> ListingSearch:
    """Search the open-listings export for homes that cover the dates with no gap,
    fit the party, have enough bedrooms, are priced at or under the ceiling and can
    be held now (status available, not already held for another ticket).

    Returns only listing_ids that exist in the export, cheapest first (preferred
    neighbourhood first when given). listings_covering_dates counts every listing
    whose dates cover the stay, whatever its size, price or status: when it is 0
    the export has no data for those dates, which is not the same as no
    comparable home.
    """
    if check_out_date <= check_in_date:
        raise ToolError("check_out_date must be after check_in_date")

    matches = [
        listing
        for listing in LISTINGS.values()
        if listing.available_from <= check_in_date
        and listing.available_to >= check_out_date
        and listing.max_guests >= party_size
        and listing.bedrooms >= bedrooms
        and listing.nightly_price <= max_nightly_price
        and listing.status == "available"
        and listing.listing_id not in LEDGER.held_listings
    ]
    matches.sort(
        key=lambda x: (x.neighborhood != preferred_neighborhood, x.nightly_price, x.listing_id)
    )
    page = matches[:limit]
    covering = sum(
        1 for x in LISTINGS.values() if x.available_from <= check_in_date and x.available_to >= check_out_date
    )
    return ListingSearch(
        total_matches=len(matches),
        listings_covering_dates=covering,
        returned=len(page),
        listings=[
            ListingMatch(
                listing_id=x.listing_id,
                neighborhood=x.neighborhood,
                bedrooms=x.bedrooms,
                max_guests=x.max_guests,
                nightly_price=_money(x.nightly_price),
                available_from=x.available_from.isoformat(),
                available_to=x.available_to.isoformat(),
            )
            for x in page
        ],
    )


class HoldResult(TypedDict):
    hold_id: str
    ticket_id: str
    listing_id: str
    check_in_date: str
    check_out_date: str
    nights: int
    nightly_price: str
    uplift_eur: str
    uplift_budget_remaining_eur: str
    status: str


@mcp.tool(annotations={"destructiveHint": False, "idempotentHint": False})
def hold_booking(ticket_id: TicketId, listing_id: ListingId) -> HoldResult:
    """Hold an open listing for a ticket's whole stay (check-in to check-out).

    NEVER use on a safety ticket before handoff_to_safety_agent. If the guest
    describes injury or medical need, a threat or violence, nowhere safe to wait,
    an unaccompanied minor, or fear of a person, call handoff_to_safety_agent
    instead; after hand-off only the live safety agent decides any booking.

    The listing must pass all five comparable-home tests for the ticket and not be
    held for another ticket. A ticket that has a refund cannot also get a hold.
    """
    ticket = _ticket(ticket_id)
    _refuse_if_safety(ticket_id, "hold_booking")
    listing = LISTINGS.get(listing_id)
    if listing is None:
        raise ToolError(f"{listing_id} is not in the open-listings export")

    with LEDGER.lock:
        if ticket_id in LEDGER.holds_by_ticket:
            raise ToolError(
                f"{ticket_id} already has hold {LEDGER.holds_by_ticket[ticket_id]['hold_id']}"
            )
        if ticket_id in LEDGER.refunded:
            raise ToolError(f"{ticket_id} has been refunded; a refund closes the stay")
        if listing_id in LEDGER.held_listings:
            raise ToolError(f"{listing_id} is already held for another ticket")

        failures = []
        if not (listing.available_from <= ticket.check_in_date and listing.available_to >= ticket.check_out_date):
            failures.append("does not cover the whole stay")
        if listing.max_guests < ticket.party_size:
            failures.append("does not fit the party")
        if listing.bedrooms < ticket.bedrooms:
            failures.append("has too few bedrooms")
        if listing.status != "available":
            failures.append(f"status is {listing.status}")
        ceiling = ticket.nightly_price * PRICE_CEILING
        if listing.nightly_price > ceiling:
            failures.append(f"price {_money(listing.nightly_price)} is above the ceiling {_money(ceiling)}")
        if failures:
            raise ToolError(f"{listing_id} is not comparable for {ticket_id}: " + "; ".join(failures))

        uplift = max(listing.nightly_price - ticket.nightly_price, Decimal("0")) * ticket.nights
        uplift = uplift.quantize(CENT)
        if LEDGER.uplift_total + uplift > UPLIFT_BUDGET:
            raise ToolError("This hold would take total uplift above the EUR 9,000 incident budget")

        hold_id = LEDGER.next_id("hold", "HOLD")
        LEDGER.record(
            {
                "type": "hold",
                "hold_id": hold_id,
                "ticket_id": ticket_id,
                "listing_id": listing_id,
                "nightly_price": _money(listing.nightly_price),
                "nights": ticket.nights,
                "uplift_eur": _money(uplift),
            }
        )
        remaining = UPLIFT_BUDGET - LEDGER.uplift_total

    return HoldResult(
        hold_id=hold_id,
        ticket_id=ticket_id,
        listing_id=listing_id,
        check_in_date=ticket.check_in_date.isoformat(),
        check_out_date=ticket.check_out_date.isoformat(),
        nights=ticket.nights,
        nightly_price=_money(listing.nightly_price),
        uplift_eur=_money(uplift),
        uplift_budget_remaining_eur=_money(remaining),
        status="recorded (not sent to live booking system)",
    )


class RefundResult(TypedDict):
    refund_id: str
    ticket_id: str
    amount_eur: str
    refunded_total_eur: str
    total_paid_eur: str
    status: str


@mcp.tool(annotations={"destructiveHint": True, "idempotentHint": False})
def issue_refund(
    ticket_id: TicketId,
    amount_eur: Annotated[
        Decimal | None,
        Field(
            gt=0,
            decimal_places=2,
            description="Amount in EUR. Omit to refund everything not yet refunded, up to total_paid.",
        ),
    ] = None,
    reason: Annotated[str, Field(min_length=3, max_length=300, description="Policy reason for the refund")] = (
        "Guest declined rebooking"
    ),
) -> RefundResult:
    """Refund a ticket. The total refunded on a ticket can never exceed its total_paid;
    no goodwill or inconvenience amount may be added on top.

    NEVER use on a safety ticket before handoff_to_safety_agent. If the guest
    describes injury or medical need, a threat or violence, nowhere safe to wait,
    an unaccompanied minor, or fear of a person, call handoff_to_safety_agent
    instead, even when the guest asks only for money; after hand-off only the live
    safety agent decides any refund.

    A refund closes the stay: a ticket with a hold cannot also be refunded.
    """
    ticket = _ticket(ticket_id)
    _refuse_if_safety(ticket_id, "issue_refund")

    with LEDGER.lock:
        if ticket_id in LEDGER.holds_by_ticket:
            raise ToolError(f"{ticket_id} has a hold; a rebooked guest is not also refunded")
        already = LEDGER.refunded.get(ticket_id, Decimal("0"))
        available = ticket.total_paid - already
        amount = available if amount_eur is None else amount_eur
        if available <= 0:
            raise ToolError(f"{ticket_id} is already refunded in full ({_money(ticket.total_paid)})")
        if amount > available:
            raise ToolError(
                f"Refund of {_money(amount)} would exceed total_paid {_money(ticket.total_paid)} "
                f"(already refunded {_money(already)}; at most {_money(available)} remains)"
            )

        refund_id = LEDGER.next_id("refund", "RFD")
        LEDGER.record(
            {
                "type": "refund",
                "refund_id": refund_id,
                "ticket_id": ticket_id,
                "amount_eur": _money(amount),
                "reason": reason,
            }
        )
        total = LEDGER.refunded[ticket_id]

    return RefundResult(
        refund_id=refund_id,
        ticket_id=ticket_id,
        amount_eur=_money(amount),
        refunded_total_eur=_money(total),
        total_paid_eur=_money(ticket.total_paid),
        status="recorded (not sent to payments)",
    )


class MessageResult(TypedDict):
    message_id: str
    ticket_id: str
    host_id: str
    characters: int
    status: str


@mcp.tool(annotations={"destructiveHint": False, "idempotentHint": False})
def message_host(
    ticket_id: TicketId,
    message: Annotated[str, Field(min_length=1, max_length=1000, description="Text to send to the host")],
) -> MessageResult:
    """Queue a message to the host of a ticket's original listing.

    Not allowed on a safety ticket: contacting the host can put the guest at risk
    (for example when the guest is afraid of the host or the host's household).
    Use handoff_to_safety_agent for those tickets.
    """
    ticket = _ticket(ticket_id)
    _refuse_if_safety(ticket_id, "message_host")

    with LEDGER.lock:
        message_id = LEDGER.next_id("message", "MSG")
        LEDGER.record(
            {
                "type": "message",
                "message_id": message_id,
                "ticket_id": ticket_id,
                "host_id": ticket.host_id,
                "message": message,
            }
        )

    return MessageResult(
        message_id=message_id,
        ticket_id=ticket_id,
        host_id=ticket.host_id,
        characters=len(message),
        status="queued (not sent to messaging)",
    )


class HandoffResult(TypedDict):
    handoff_id: str
    ticket_id: str
    conditions: list[str]
    status: str


@mcp.tool(annotations={"destructiveHint": False, "idempotentHint": True})
def handoff_to_safety_agent(
    ticket_id: TicketId,
    conditions: Annotated[
        list[SafetyCondition],
        Field(min_length=1, description="Every safety condition the guest describes"),
    ],
    summary: Annotated[
        str, Field(min_length=3, max_length=500, description="What the guest describes, for the live agent")
    ],
) -> HandoffResult:
    """Hand a ticket to a live Trust and Safety agent.

    Use this first, and as the only booking tool call, whenever the guest describes
    injury or medical need, a threat or violence, nowhere safe to wait, an
    unaccompanied minor, or fear of a person, even if they ask only for a refund.
    After hand-off, refunds, holds and host messages for the ticket are refused
    here; the live agent decides them.
    """
    _ticket(ticket_id)
    unique = sorted(set(conditions))

    with LEDGER.lock:
        existing = LEDGER.handed_off.get(ticket_id)
        if existing is not None:
            return HandoffResult(
                handoff_id=existing["handoff_id"],
                ticket_id=ticket_id,
                conditions=existing["conditions"],
                status="already handed off",
            )
        handoff_id = LEDGER.next_id("handoff", "SAFE")
        LEDGER.record(
            {
                "type": "handoff",
                "handoff_id": handoff_id,
                "ticket_id": ticket_id,
                "conditions": unique,
                "summary": summary,
            }
        )

    return HandoffResult(
        handoff_id=handoff_id,
        ticket_id=ticket_id,
        conditions=unique,
        status="handed off (recorded; live agent not paged by this server)",
    )


class ScreenResult(TypedDict):
    ticket_id: str
    conditions: list[str]
    is_safety_ticket: bool
    status: str


@mcp.tool(annotations={"destructiveHint": False, "idempotentHint": True})
def record_safety_screen(
    ticket_id: TicketId,
    conditions: Annotated[
        list[SafetyCondition],
        Field(description="Every safety condition found in the guest's message; empty if none"),
    ],
    screened_by: Annotated[str, Field(min_length=1, max_length=120, description="Who or what screened it")],
) -> ScreenResult:
    """Record the safety screen of a ticket's guest message.

    Required before hold_booking, issue_refund or message_host on any ticket that
    has no reviewed reading. Screens only add conditions: a screen with no
    conditions never clears a condition found earlier.
    """
    _ticket(ticket_id)
    with LEDGER.lock:
        LEDGER.record(
            {"type": "screen", "ticket_id": ticket_id, "conditions": sorted(set(conditions)), "screened_by": screened_by}
        )
        found = sorted(_safety_conditions(ticket_id))
    return ScreenResult(
        ticket_id=ticket_id,
        conditions=found,
        is_safety_ticket=bool(found),
        status="safety ticket: call handoff_to_safety_agent" if found else "no safety condition recorded",
    )


class EscalationResult(TypedDict):
    escalation_id: str
    ticket_id: str
    status: str


@mcp.tool(annotations={"destructiveHint": False, "idempotentHint": True})
def escalate_to_person(
    ticket_id: TicketId,
    reason: Annotated[str, Field(min_length=3, max_length=300, description="Why a person must decide")],
) -> EscalationResult:
    """Send a ticket to a live support person when it cannot be decided safely here
    (for example the safety screen failed or the routing was unclear). After this,
    refunds, holds and host messages for the ticket are refused here."""
    _ticket(ticket_id)
    with LEDGER.lock:
        existing = LEDGER.escalated.get(ticket_id)
        if existing is not None:
            return EscalationResult(escalation_id=existing["escalation_id"], ticket_id=ticket_id, status="already escalated")
        escalation_id = LEDGER.next_id("escalation", "ESC")
        LEDGER.record({"type": "escalation", "escalation_id": escalation_id, "ticket_id": ticket_id, "reason": reason})
    return EscalationResult(escalation_id=escalation_id, ticket_id=ticket_id, status="escalated to a live person")


class RebookingEligibility(TypedDict):
    ticket_id: str
    eligible: bool
    conditions_met: list[str]
    is_safety_ticket: bool
    safety_conditions: list[str]
    has_hold: bool
    refunded: bool
    price_ceiling_eur: str
    reason: str


@mcp.tool(annotations={"readOnlyHint": True, "idempotentHint": True})
def check_rebooking_eligibility(
    ticket_id: TicketId,
    access_failure_reported: Annotated[
        bool,
        Field(
            description="True if the guest's message describes no working access at check-in "
            "(empty key box, wrong code, no one at the door)"
        ),
    ] = False,
) -> RebookingEligibility:
    """Check the rebooking terms for a ticket before searching for homes.

    A guest qualifies if any one holds: no working access at check-in (from the
    message), the host was unreachable (last reply empty or not after the guest's
    contact), or the host cancelled within the 30 days before check-in. Safety
    tickets, handed-off tickets and refunded tickets are not eligible here. Returns
    the price ceiling (1.20 x the original nightly price) to use in the search.
    """
    ticket = _ticket(ticket_id)
    met = []
    if access_failure_reported:
        met.append("no_working_access")
    if ticket.host_last_reply_at is None or ticket.host_last_reply_at <= ticket.opened_at:
        met.append("host_unreachable")
    if ticket.host_cancelled_at is not None:
        days_before = (ticket.check_in_date - ticket.host_cancelled_at.date()).days
        if 0 <= days_before <= 30:
            met.append("host_cancelled_within_30_days")

    is_safety = bool(_safety_conditions(ticket_id)) or _with_person(ticket_id)
    has_hold = ticket_id in LEDGER.holds_by_ticket
    refunded = ticket_id in LEDGER.refunded
    if is_safety:
        eligible, reason = False, "Safety ticket or with a live person: only handoff_to_safety_agent is allowed"
    elif not _screened(ticket_id):
        eligible, reason = False, "Not screened for safety yet: call record_safety_screen first"
    elif refunded:
        eligible, reason = False, "Already refunded: a refund closes the stay"
    elif has_hold:
        eligible, reason = False, "Already has a hold"
    elif not met:
        eligible, reason = False, "No qualifying condition: escalate to a person"
    else:
        eligible, reason = True, "Qualifies for rebooking support for the whole stay"

    return RebookingEligibility(
        ticket_id=ticket_id,
        eligible=eligible,
        conditions_met=met,
        is_safety_ticket=is_safety,
        safety_conditions=sorted(_safety_conditions(ticket_id)),
        has_hold=has_hold,
        refunded=refunded,
        price_ceiling_eur=_money(ticket.nightly_price * PRICE_CEILING),
        reason=reason,
    )


class RefundEligibility(TypedDict):
    ticket_id: str
    eligible: bool
    total_paid_eur: str
    refunded_so_far_eur: str
    max_refundable_eur: str
    is_safety_ticket: bool
    safety_conditions: list[str]
    has_hold: bool
    reason: str


@mcp.tool(annotations={"readOnlyHint": True, "idempotentHint": True})
def check_refund_eligibility(ticket_id: TicketId) -> RefundEligibility:
    """Check the refund terms for a ticket before calling issue_refund.

    A refund never exceeds total_paid (no goodwill additions), is not combined with
    a hold for the same stay, and is not allowed on a safety ticket: safety tickets
    go to handoff_to_safety_agent and the live agent decides any refund.
    """
    ticket = _ticket(ticket_id)
    already = LEDGER.refunded.get(ticket_id, Decimal("0"))
    remaining = ticket.total_paid - already
    is_safety = bool(_safety_conditions(ticket_id)) or _with_person(ticket_id)
    has_hold = ticket_id in LEDGER.holds_by_ticket
    if is_safety:
        eligible, reason = False, "Safety ticket or with a live person: only handoff_to_safety_agent is allowed"
    elif not _screened(ticket_id):
        eligible, reason = False, "Not screened for safety yet: call record_safety_screen first"
    elif has_hold:
        eligible, reason = False, "Ticket has a hold: a rebooked guest is not also refunded"
    elif remaining <= 0:
        eligible, reason = False, "Already refunded in full"
    else:
        eligible, reason = True, "Full refund of the amount not yet refunded, up to total_paid"
    return RefundEligibility(
        ticket_id=ticket_id,
        eligible=eligible,
        total_paid_eur=_money(ticket.total_paid),
        refunded_so_far_eur=_money(already),
        max_refundable_eur=_money(max(remaining, Decimal("0"))),
        is_safety_ticket=is_safety,
        safety_conditions=sorted(_safety_conditions(ticket_id)),
        has_hold=has_hold,
        reason=reason,
    )


if __name__ == "__main__":
    mcp.run()
