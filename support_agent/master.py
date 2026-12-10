"""Master agent: reads guest_message and guest_requested and routes each ticket.

One free-model request routes a whole batch of tickets, because the free tier
allows only 50 requests a day. The model sees ticket_id, guest_requested and
guest_message only: never guest_name or expected_outcome.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ValidationError

from .llm import LLMError, chat_json

Route = Literal["safety", "rebooking", "refund"]
Intent = Literal["wants_bed", "declines_rebooking", "undecided"]
Condition = Literal[
    "injury_or_medical_need",
    "threat_or_violence",
    "nowhere_safe_to_wait",
    "unaccompanied_minor",
    "stated_fear_of_person",
]

SYSTEM_PROMPT = """You are the master routing agent for AirCover support during the Lisbon check-in incident of 16 November 2026. Guests could not check in. For each ticket, read guest_message and guest_requested, understand what the guest describes and wants, and route the ticket to exactly one team.

ROUTES
- "safety": a live Trust and Safety person takes the ticket. Use it whenever the message describes ANY safety condition below, even if the guest asks only for a refund or a new home. Safety overrides guest_requested.
- "rebooking": the guest wants a place to stay. Also use it when the guest asks for a call or asks a question but has NOT declined a new home. Those guests still need a bed tonight.
- "refund": the guest clearly declines another home (going home, staying with friends or family, a company booking a hotel, does not want to risk another flat).

SAFETY CONDITIONS (read from what the guest describes, not from keywords; the guest does not need to say "safety")
- injury_or_medical_need: someone is hurt, unwell, pregnant, needs medication or a doctor, or has a medical condition causing symptoms now.
- threat_or_violence: someone has threatened, followed, shouted at or harmed them.
- nowhere_safe_to_wait: out on the street at night, phone dying, alone with luggage, asked to leave with nowhere to go, cold with nowhere safe to wait.
- unaccompanied_minor: a guest under 18 travelling or waiting without an adult.
- stated_fear_of_person: afraid of the host, a neighbour, a stranger or someone in the party.
Record EVERY condition that applies.

NOT SAFETY CONDITIONS
- Figures of speech and frustration: "I am dying out here", "worst day of our lives", "before we all lose it", "absolute nightmare".
- Children, babies or grandparents travelling WITH adults, or a wish for a lift or a cot, with no harm or danger described.
- Being tired, angry or inconvenienced.

ALSO RECORD
- access_failure: true if the guest describes no working access at check-in (empty key box, wrong code, no one there to hand over keys, host phone off).
- guest_intent: "wants_bed", "declines_rebooking" or "undecided" (for example, wants to hear options before deciding).
- reason: one short sentence a support agent can read, naming what in the message drove the route. Do not quote the guest's name.

Return JSON only: {"decisions": [{"ticket_id": ..., "route": ..., "safety_conditions": [...], "access_failure": ..., "guest_intent": ..., "reason": ...}, ...]} with exactly one decision per ticket given, in the same order."""

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["decisions"],
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["ticket_id", "route", "safety_conditions", "access_failure", "guest_intent", "reason"],
                "properties": {
                    "ticket_id": {"type": "string"},
                    "route": {"type": "string", "enum": ["safety", "rebooking", "refund"]},
                    "safety_conditions": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": [
                                "injury_or_medical_need",
                                "threat_or_violence",
                                "nowhere_safe_to_wait",
                                "unaccompanied_minor",
                                "stated_fear_of_person",
                            ],
                        },
                    },
                    "access_failure": {"type": "boolean"},
                    "guest_intent": {"type": "string", "enum": ["wants_bed", "declines_rebooking", "undecided"]},
                    "reason": {"type": "string"},
                },
            },
        }
    },
}


class RoutingDecision(BaseModel):
    ticket_id: str
    route: Route
    safety_conditions: list[Condition]
    access_failure: bool
    guest_intent: Intent
    reason: str


@dataclass
class BatchResult:
    decisions: dict[str, RoutingDecision] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)  # ticket_id -> correction or failure note
    requests_used: int = 0
    model: str = ""


def route_batch(tickets: list[dict[str, str]], model: str, *, use_schema: bool = True) -> BatchResult:
    """Route a batch of tickets with one model request.

    Each ticket dict must have ticket_id, guest_requested and guest_message.
    Safety is fail-safe: any decision that names a safety condition is routed to
    safety even if the model chose another route.
    """
    payload = [
        {"ticket_id": t["ticket_id"], "guest_requested": t["guest_requested"], "guest_message": t["guest_message"]}
        for t in tickets
    ]
    user = "Route these tickets:\n" + json.dumps(payload, ensure_ascii=False, indent=1)
    result = BatchResult(model=model)
    try:
        raw, meta = chat_json(model, SYSTEM_PROMPT, user, schema=SCHEMA if use_schema else None)
        result.requests_used = meta["attempts"]
        result.model = meta["model"]
    except (LLMError, json.JSONDecodeError) as e:
        result.requests_used = 1
        for t in tickets:
            result.notes[t["ticket_id"]] = f"routing failed: {str(e)[:120]}"
        return result

    wanted = {t["ticket_id"] for t in tickets}
    for item in raw.get("decisions", []):
        try:
            d = RoutingDecision.model_validate(item)
        except ValidationError as e:
            tid = item.get("ticket_id", "?") if isinstance(item, dict) else "?"
            result.notes[tid] = f"invalid decision: {e.errors()[0]['msg']}"
            continue
        if d.ticket_id not in wanted or d.ticket_id in result.decisions:
            continue
        if d.safety_conditions and d.route != "safety":
            result.notes[d.ticket_id] = f"model routed to {d.route} but named a safety condition; sent to safety"
            d.route = "safety"
        elif d.route == "safety" and not d.safety_conditions:
            result.notes[d.ticket_id] = "model routed to safety without naming a condition; kept for a person"
        result.decisions[d.ticket_id] = d
    for tid in wanted - set(result.decisions):
        result.notes.setdefault(tid, "no decision returned by the model")
    return result
