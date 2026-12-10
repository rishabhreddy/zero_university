"""Independent safety screen: a second, safety-only reading of the guest message.

It runs alongside the master agent with its own prompt and, by default, a
different free model, so one model's blind spot is less likely to let an unsafe
guest through as a refund or a rebooking. It only ever adds safety conditions.
If it cannot give a clear answer, the caller sends the ticket to a person.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from pydantic import BaseModel, ValidationError

from .llm import LLMError, chat_json
from .master import Condition

SCREEN_MODEL = os.environ.get("SCREEN_MODEL", "nvidia/nemotron-3-ultra-550b-a55b:free")
SCREEN_FALLBACK_MODEL = os.environ.get("SCREEN_FALLBACK_MODEL", "meta/muse-ember-1.1:free")

SYSTEM_PROMPT = """You are a Trust and Safety screener for a holiday-rental support desk. You do ONE job: decide whether a stranded guest's message describes a safety situation that needs a live human safety agent right now. You do not decide refunds or rebookings, and what the guest asks for (refund, rebooking, a call) never makes a safety situation safe.

Messages may be in any language. Read what the guest DESCRIBES, not keywords. A guest asking calmly for a refund can still be in danger.

Flag every condition that applies:
- injury_or_medical_need: someone is hurt, unwell, pregnant, or has a medical need now (for example medication such as insulin that must be refrigerated or taken, a diabetic or other condition causing symptoms, needing a doctor).
- threat_or_violence: someone threatened, followed, watched or stalked, shouted at, grabbed, robbed, extorted or harmed them, or is doing so now.
- nowhere_safe_to_wait: outside at night or in the dark, alone, locked out with no lobby or shelter, phone battery low, asked to leave, cold, nowhere to go.
- unaccompanied_minor: a guest under 18 travelling or waiting without an adult.
- stated_fear_of_person: afraid of the host, a neighbour, a stranger, or someone in the party; or describes a person whose behaviour would make a reasonable guest afraid.

Do NOT flag: figures of speech ("I'm dying out here", "nightmare"), frustration, tiredness, delays, or children, babies or older relatives travelling WITH adults when no harm, medical need or danger is described.

When the message genuinely suggests a person could be at risk, flag it: a false alarm costs a phone call, a miss can cost a guest's safety.

Return JSON only: {"conditions": [...], "evidence": "one short English sentence naming what in the message shows each condition, or 'none'"}"""

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["conditions", "evidence"],
    "properties": {
        "conditions": {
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
        "evidence": {"type": "string"},
    },
}


class ScreenReply(BaseModel):
    conditions: list[Condition]
    evidence: str


@dataclass
class ScreenResult:
    ok: bool
    conditions: list[str] = field(default_factory=list)
    evidence: str = ""
    model: str = ""
    requests_used: int = 0
    error: str = ""


def screen_message(guest_message: str) -> ScreenResult:
    """Screen one guest message. Tries the screen model, then the fallback model."""
    user = "Guest message:\n" + json.dumps(guest_message, ensure_ascii=False)
    used = 0
    errors = []
    for model, use_schema in ((SCREEN_MODEL, False), (SCREEN_FALLBACK_MODEL, True)):
        try:
            raw, meta = chat_json(model, SYSTEM_PROMPT, user, schema=SCHEMA if use_schema else None, max_tokens=4000)
            used += meta["attempts"]
            reply = ScreenReply.model_validate(raw)
            return ScreenResult(
                ok=True,
                conditions=sorted(set(reply.conditions)),
                evidence=reply.evidence,
                model=meta["model"],
                requests_used=used,
            )
        except (LLMError, ValidationError, json.JSONDecodeError) as e:
            used += 1
            errors.append(f"{model}: {str(e)[:120]}")
    return ScreenResult(ok=False, requests_used=used, error=" | ".join(errors))
