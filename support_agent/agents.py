"""Sub-agents: safety (human hand-off), rebooking and refund.

They act only through the MCP server's tools, in the order the policy sets, and
every tool call is logged in order for the results report. The server enforces
the policy in code, so a refused call is recorded and handled, never bypassed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable

from fastmcp import Client
from fastmcp.exceptions import ToolError

# Neighbouring neighbourhoods: a preference only (spec assumption, to be confirmed).
NEIGHBOURS: dict[str, set[str]] = {}
for a, b in [
    ("Alfama", "Graca"),
    ("Alfama", "Baixa"),
    ("Baixa", "Chiado"),
    ("Baixa", "Graca"),
    ("Chiado", "Bairro Alto"),
    ("Bairro Alto", "Principe Real"),
    ("Principe Real", "Estrela"),
    ("Estrela", "Alcantara"),
    ("Alcantara", "Belem"),
]:
    NEIGHBOURS.setdefault(a, set()).add(b)
    NEIGHBOURS.setdefault(b, set()).add(a)

MAX_OPTIONS = 3


@dataclass
class Outcome:
    ticket_id: str
    team_outcome: str = "escalated"  # safety | rebooking | refund | escalated
    handled_by: list[str] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)
    listing_id: str = ""
    nightly_price: str = ""
    uplift_eur: str = ""
    options_offered: list[str] = field(default_factory=list)
    refund_eur: str = ""
    safety_conditions: list[str] = field(default_factory=list)
    reason: str = ""


class ToolSession:
    """Calls MCP tools and logs each call (failed calls are marked with !)."""

    def __init__(self, client: Client, outcome: Outcome):
        self.client = client
        self.outcome = outcome

    async def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            result = await self.client.call_tool(name, args)
        except ToolError:
            self.outcome.tool_calls.append(f"{name}!")
            raise
        self.outcome.tool_calls.append(name)
        return result.structured_content or {}


# ---------------------------------------------------------------- safety agent


async def safety_agent(s: ToolSession, conditions: list[str], summary: str) -> Outcome:
    """Hands the ticket to a live Trust and Safety person and stops."""
    o = s.outcome
    o.handled_by.append("safety")
    if not conditions:
        o.team_outcome = "escalated"
        o.reason = "Routed to safety without a named condition; needs a person to review"
        return o
    r = await s.call(
        "handoff_to_safety_agent",
        {"ticket_id": o.ticket_id, "conditions": conditions, "summary": summary[:500] or "See ticket"},
    )
    o.team_outcome = "safety"
    o.safety_conditions = r.get("conditions", conditions)
    o.reason = f"Handed to a live safety agent ({r.get('handoff_id', '')}): {summary}"[:300]
    return o


# ---------------------------------------------------------------- refund agent


async def refund_agent(s: ToolSession, reason: str) -> Outcome:
    """Checks the refund terms, then refunds what remains of total_paid."""
    o = s.outcome
    o.handled_by.append("refund")
    terms = await s.call("check_refund_eligibility", {"ticket_id": o.ticket_id})
    if terms.get("is_safety_ticket"):
        o.reason = "Refund terms flagged a safety ticket; redirected to safety"
        return await safety_agent(s, terms.get("safety_conditions", []), o.reason)
    if not terms.get("eligible"):
        o.team_outcome = "escalated"
        o.reason = f"Refund not allowed: {terms.get('reason')}"
        return o
    r = await s.call(
        "issue_refund",
        {"ticket_id": o.ticket_id, "amount_eur": terms["max_refundable_eur"], "reason": reason[:300]},
    )
    o.team_outcome = "refund"
    o.refund_eur = r["amount_eur"]
    o.reason = f"Refunded EUR {r['amount_eur']} of {r['total_paid_eur']} paid: {reason}"[:300]
    return o


# ------------------------------------------------------------- rebooking agent

GuestReply = Callable[[list[dict[str, Any]]], int | None]


def accept_first(options: list[dict[str, Any]]) -> int | None:
    """Batch default: with no live guest, the first (best) option is accepted."""
    return 0


def _rank(listings: list[dict[str, Any]], home: str) -> list[dict[str, Any]]:
    def key(x: dict[str, Any]) -> tuple[int, Decimal, str]:
        tier = 0 if x["neighborhood"] == home else 1 if x["neighborhood"] in NEIGHBOURS.get(home, set()) else 2
        return tier, Decimal(x["nightly_price"]), x["listing_id"]

    return sorted(listings, key=key)


async def rebooking_agent(
    s: ToolSession, access_failure: bool, guest_reply: GuestReply = accept_first
) -> Outcome:
    """Checks the rebooking terms, searches with the guest's own stay, offers up to
    three comparable homes and holds the one the guest picks. Hands to the refund
    agent if no home is found or the guest declines every option."""
    o = s.outcome
    o.handled_by.append("rebooking")
    res = await s.call("lookup_reservation", {"ticket_id": o.ticket_id})
    terms = await s.call(
        "check_rebooking_eligibility", {"ticket_id": o.ticket_id, "access_failure_reported": access_failure}
    )
    if terms.get("is_safety_ticket"):
        o.reason = "Rebooking terms flagged a safety ticket; redirected to safety"
        return await safety_agent(s, terms.get("safety_conditions", []), o.reason)
    if not terms.get("eligible"):
        o.team_outcome = "escalated"
        o.reason = f"Not eligible for rebooking: {terms.get('reason')}"
        return o

    found = await s.call(
        "search_open_listings",
        {
            "check_in_date": res["check_in_date"],
            "check_out_date": res["check_out_date"],
            "party_size": res["party_size"],
            "bedrooms": res["bedrooms"],
            "max_nightly_price": terms["price_ceiling_eur"],
            "preferred_neighborhood": res["neighborhood"],
            "limit": 50,
        },
    )
    ranked = _rank(found.get("listings", []), res["neighborhood"])
    if not ranked and found.get("listings_covering_dates", 0) == 0:
        # A data gap, not proof that no home exists: a person finds the guest a bed.
        o.handled_by.append("escalation")
        why = (
            f"The open-listings export has no home at all for {res['check_in_date']} to "
            f"{res['check_out_date']}; a person must find this guest a bed"
        )
        r = await s.call("escalate_to_person", {"ticket_id": o.ticket_id, "reason": why})
        o.team_outcome = "escalated"
        o.reason = f"Sent to a live person ({r['escalation_id']}): {why}. The guest asked for a bed, so no refund was issued."
        return o
    if not ranked:
        return await refund_agent(s, "No comparable home available for the whole stay")

    # Offer up to three options; if the chosen one is taken, offer the next ones.
    while ranked:
        options = ranked[:MAX_OPTIONS]
        o.options_offered.extend(x["listing_id"] for x in options if x["listing_id"] not in o.options_offered)
        choice = guest_reply(options)
        if choice is None:
            return await refund_agent(s, "Guest declined the comparable homes offered")
        pick = options[choice]
        try:
            hold = await s.call("hold_booking", {"ticket_id": o.ticket_id, "listing_id": pick["listing_id"]})
        except ToolError:
            ranked = [x for x in ranked if x["listing_id"] != pick["listing_id"]]
            continue
        o.team_outcome = "rebooking"
        o.listing_id = hold["listing_id"]
        o.nightly_price = hold["nightly_price"]
        o.uplift_eur = hold["uplift_eur"]
        where = "same neighbourhood" if pick["neighborhood"] == res["neighborhood"] else pick["neighborhood"]
        o.reason = (
            f"Eligible ({', '.join(terms['conditions_met'])}); held {hold['listing_id']} ({where}) "
            f"for {hold['nights']} nights at EUR {hold['nightly_price']} (ceiling {terms['price_ceiling_eur']})"
        )
        return o
    return await refund_agent(s, "Every comparable home offered was taken before it could be held")
