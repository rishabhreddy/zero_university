"""Handle one pasted ticket end to end, for the chat window.

Input: ticket_id, reservation_id, guest_requested, guest_message (what a support
lead pastes). Stay details come from the reservation record via the MCP server.

Order, fail-closed at every step:
  1. lookup_reservation: ticket and reservation must match.
  2. Master agent (routing) and the independent safety screen run in parallel.
  3. record_safety_screen with every condition either of them found.
  4. Any condition            -> safety agent: hand-off to a live person.
     Screen or routing failed -> escalate_to_person (never a refund by default).
     Otherwise                -> rebooking or refund agent.
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from fastmcp import Client
from fastmcp.exceptions import ToolError

from .agents import Outcome, ToolSession, rebooking_agent, refund_agent, safety_agent
from .master import route_batch
from .screen import screen_message

PRIMARY_MODEL = os.environ.get("ROUTER_MODEL", "meta/muse-ember-1.1:free")
TICKET_RE = re.compile(r"^LIS-TKT-\d{4}$")
RESERVATION_RE = re.compile(r"^RES-\d{4}-\d{5}$")
REQUESTS = {"rebooking", "refund", "callback", "other", "unclear"}


@dataclass
class PastedTicket:
    ticket_id: str
    reservation_id: str
    guest_requested: str
    guest_message: str

    def validate(self) -> list[str]:
        errors = []
        if not TICKET_RE.match(self.ticket_id):
            errors.append("ticket_id must look like LIS-TKT-0075")
        if not RESERVATION_RE.match(self.reservation_id):
            errors.append("reservation_id must look like RES-2026-10075")
        if self.guest_requested not in REQUESTS:
            errors.append(f"guest_requested must be one of {', '.join(sorted(REQUESTS))}")
        if not 3 <= len(self.guest_message.strip()) <= 4000:
            errors.append("guest_message must be 3 to 4000 characters")
        return errors


@dataclass
class Trace:
    ticket_id: str
    outcome: str = "person"  # bed | refund | person
    team_outcome: str = ""  # rebooking | refund | safety | escalated
    headline: str = ""
    reason: str = ""
    stay: dict[str, Any] = field(default_factory=dict)
    router: dict[str, Any] = field(default_factory=dict)
    screen: dict[str, Any] = field(default_factory=dict)
    safety_conditions: list[str] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)
    handled_by: list[str] = field(default_factory=list)
    listing_id: str = ""
    nightly_price: str = ""
    uplift_eur: str = ""
    options_offered: list[str] = field(default_factory=list)
    refund_eur: str = ""
    free_requests_used: int = 0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


OUTCOME_FROM_TEAM = {"rebooking": "bed", "refund": "refund", "safety": "person", "escalated": "person"}


async def handle_ticket(client: Client, t: PastedTicket) -> Trace:
    trace = Trace(ticket_id=t.ticket_id)
    errors = t.validate()
    if errors:
        trace.outcome, trace.headline, trace.error = "error", "Ticket not accepted", "; ".join(errors)
        return trace

    o = Outcome(ticket_id=t.ticket_id)
    s = ToolSession(client, o)
    try:
        stay = await s.call("lookup_reservation", {"ticket_id": t.ticket_id, "reservation_id": t.reservation_id})
    except ToolError as e:
        trace.outcome, trace.headline, trace.error = "error", "Reservation not found", str(e)
        trace.tool_calls = o.tool_calls
        return trace
    trace.stay = {k: stay[k] for k in ("neighborhood", "check_in_date", "check_out_date", "nights", "party_size", "bedrooms", "nightly_price", "total_paid")}

    # Master agent and independent safety screen, in parallel.
    ticket = {"ticket_id": t.ticket_id, "guest_requested": t.guest_requested, "guest_message": t.guest_message}
    routed, screened = await asyncio.gather(
        asyncio.to_thread(route_batch, [ticket], PRIMARY_MODEL),
        asyncio.to_thread(screen_message, t.guest_message),
    )
    trace.free_requests_used = routed.requests_used + screened.requests_used
    decision = routed.decisions.get(t.ticket_id)
    trace.router = (
        {"ok": True, "model": routed.model, **decision.model_dump(exclude={"ticket_id"}), "note": routed.notes.get(t.ticket_id, "")}
        if decision
        else {"ok": False, "model": routed.model, "note": routed.notes.get(t.ticket_id, "no decision")}
    )
    trace.screen = {"ok": screened.ok, "model": screened.model, "conditions": screened.conditions, "evidence": screened.evidence, "error": screened.error}

    conditions = sorted(set(screened.conditions) | set(decision.safety_conditions if decision else []))
    screened_by = f"router {routed.model or PRIMARY_MODEL}; screen {screened.model or 'failed'}"
    await s.call("record_safety_screen", {"ticket_id": t.ticket_id, "conditions": conditions, "screened_by": screened_by[:120]})

    if conditions:
        who = [name for name, found in (("master agent", decision and decision.safety_conditions), ("safety screen", screened.conditions)) if found]
        summary = screened.evidence if screened.conditions and screened.evidence not in ("", "none") else (decision.reason if decision else "")
        o = await safety_agent(s, conditions, f"Flagged by {' and '.join(who)}: {summary}")
    elif not screened.ok or decision is None:
        o.handled_by.append("escalation")
        why = "safety screen did not answer" if not screened.ok else "routing did not answer"
        r = await s.call("escalate_to_person", {"ticket_id": t.ticket_id, "reason": f"Could not confirm the guest is safe: {why}"})
        o.team_outcome = "escalated"
        o.reason = f"Sent to a live person ({r['escalation_id']}) because the {why}. Nothing is refunded or booked without a clear safety check."
    elif decision.route == "refund":
        o = await refund_agent(s, f"Guest declined rebooking: {decision.reason}")
    else:
        o = await rebooking_agent(s, decision.access_failure)

    trace.outcome = OUTCOME_FROM_TEAM[o.team_outcome]
    trace.team_outcome = o.team_outcome
    trace.handled_by = ["master + safety screen", *o.handled_by]
    trace.tool_calls = o.tool_calls
    trace.safety_conditions = o.safety_conditions or conditions
    trace.listing_id, trace.nightly_price, trace.uplift_eur = o.listing_id, o.nightly_price, o.uplift_eur
    trace.options_offered, trace.refund_eur, trace.reason = o.options_offered, o.refund_eur, o.reason
    trace.headline = {
        "bed": f"Bed held: {o.listing_id}",
        "refund": f"Refund: EUR {o.refund_eur}",
        "person": "Handed to a live safety agent" if o.team_outcome == "safety" else "Sent to a live person",
    }[trace.outcome]
    return trace
