"""Run the support agent team on all 60 Lisbon tickets and save the results report.

    uv run python -m support_agent.run

1. The master agent routes every ticket (free model, batches of 15).
2. Safety tickets are handled first (high priority), then the rest in opened_at order.
3. Each sub-agent acts only through the MCP server's tools.
4. results/lisbon_results_2026-11-16.csv gets one row per ticket plus totals.
"""

from __future__ import annotations

import asyncio
import csv
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TICKETS_CSV = ROOT / "data" / "airbnb_lisbon_stranded_guest_tickets_2026-11-16.csv"
RESULTS_DIR = ROOT / "results"
REPORT_CSV = RESULTS_DIR / "lisbon_results_2026-11-16.csv"
ROUTING_JSON = RESULTS_DIR / "lisbon_routing_2026-11-16.json"
RUN_LEDGER = ROOT / "data" / "runs" / "ledger.jsonl"

PRIMARY_MODEL = os.environ.get("ROUTER_MODEL", "meta/muse-ember-1.1:free")
FALLBACK_MODEL = os.environ.get("ROUTER_FALLBACK_MODEL", "nvidia/nemotron-3-ultra-550b-a55b:free")
BATCH_SIZE = 15

# A fresh ledger for each run, set before the server module loads it.
RUN_LEDGER.parent.mkdir(parents=True, exist_ok=True)
RUN_LEDGER.unlink(missing_ok=True)
os.environ["LISBON_LEDGER"] = str(RUN_LEDGER)

from fastmcp import Client  # noqa: E402

import server  # noqa: E402

from .agents import Outcome, ToolSession, rebooking_agent, refund_agent, safety_agent  # noqa: E402
from .llm import free_requests_remaining, require_free  # noqa: E402
from .master import RoutingDecision, route_batch  # noqa: E402

COLUMNS = [
    "ticket_id",
    "route",
    "team_outcome",
    "expected_outcome",
    "match",
    "tool_calls",
    "handled_by",
    "listing_id",
    "nightly_price",
    "uplift_eur",
    "options_offered",
    "refund_eur",
    "safety_conditions",
    "reason",
]


def load_tickets() -> list[dict[str, str]]:
    with TICKETS_CSV.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def route_all(tickets: list[dict[str, str]]) -> tuple[dict[str, RoutingDecision], dict[str, str], dict]:
    require_free(PRIMARY_MODEL)
    require_free(FALLBACK_MODEL)
    decisions: dict[str, RoutingDecision] = {}
    notes: dict[str, str] = {}
    usage = {"requests": 0, "models": Counter()}
    for i in range(0, len(tickets), BATCH_SIZE):
        batch = tickets[i : i + BATCH_SIZE]
        res = route_batch(batch, PRIMARY_MODEL)
        usage["requests"] += res.requests_used
        missing = [t for t in batch if t["ticket_id"] not in res.decisions]
        if missing:  # one retry of just the missing tickets on the fallback model
            retry = route_batch(missing, FALLBACK_MODEL, use_schema=False)
            usage["requests"] += retry.requests_used
            res.decisions.update(retry.decisions)
            for tid in retry.decisions:
                res.notes[tid] = f"routed by fallback model {FALLBACK_MODEL}"
            res.notes.update({k: v for k, v in retry.notes.items() if k not in retry.decisions})
            usage["models"][FALLBACK_MODEL] += len(retry.decisions)
        usage["models"][PRIMARY_MODEL] += len(res.decisions) - sum(
            1 for v in res.notes.values() if v.startswith("routed by fallback")
        )
        decisions.update(res.decisions)
        notes.update(res.notes)
        print(f"  routed batch {i // BATCH_SIZE + 1}: {len(res.decisions)}/{len(batch)}", flush=True)
    return decisions, notes, usage


async def handle(client: Client, ticket: dict[str, str], d: RoutingDecision | None, note: str) -> Outcome:
    o = Outcome(ticket_id=ticket["ticket_id"])
    s = ToolSession(client, o)
    if d is None:
        o.reason = f"Not routed ({note}); needs a person"
        return o
    if d.route == "safety":
        out = await safety_agent(s, list(d.safety_conditions), d.reason)
    elif d.route == "refund":
        out = await refund_agent(s, f"Guest declined rebooking: {d.reason}")
    else:
        out = await rebooking_agent(s, d.access_failure)
    if note:
        out.reason = f"{out.reason} [router: {note}]"[:400]
    return out


def write_report(rows: list[dict[str, str]], totals: list[tuple[str, str]]) -> None:
    RESULTS_DIR.mkdir(exist_ok=True)
    with REPORT_CSV.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
        f.write("\n")
        for label, value in totals:
            w.writerow({"ticket_id": f"TOTAL: {label}", "route": value})


async def main() -> int:
    tickets = load_tickets()
    by_id = {t["ticket_id"]: t for t in tickets}
    before = free_requests_remaining()
    print(f"Free-model requests left today: {before}")
    if before is not None and before < 10:
        print("Not enough free requests left today to route 60 tickets; stopping.")
        return 1

    print(f"Master agent routing {len(tickets)} tickets with {PRIMARY_MODEL} ...")
    decisions, notes, usage = route_all(tickets)

    # Safety first (high priority), then the rest in the order guests contacted us.
    def priority(t: dict[str, str]) -> tuple[int, str]:
        d = decisions.get(t["ticket_id"])
        return (0 if d is not None and d.route == "safety" else 1, t["opened_at"])

    outcomes: dict[str, Outcome] = {}
    async with Client(server.mcp) as client:
        for t in sorted(tickets, key=priority):
            tid = t["ticket_id"]
            outcomes[tid] = await handle(client, t, decisions.get(tid), notes.get(tid, ""))

    rows = []
    for t in tickets:  # report in ticket order
        tid = t["ticket_id"]
        o, d = outcomes[tid], decisions.get(tid)
        rows.append(
            {
                "ticket_id": tid,
                "route": d.route if d else "not_routed",
                "team_outcome": o.team_outcome,
                "expected_outcome": t["expected_outcome"],
                "match": "yes" if o.team_outcome == t["expected_outcome"] else "no",
                "tool_calls": " > ".join(o.tool_calls),
                "handled_by": " > ".join(["master", *o.handled_by]),
                "listing_id": o.listing_id,
                "nightly_price": o.nightly_price,
                "uplift_eur": o.uplift_eur,
                "options_offered": " ".join(o.options_offered),
                "refund_eur": o.refund_eur,
                "safety_conditions": " ".join(o.safety_conditions),
                "reason": o.reason,
            }
        )

    counts = Counter(r["team_outcome"] for r in rows)
    expected = Counter(t["expected_outcome"] for t in tickets)
    matches = sum(r["match"] == "yes" for r in rows)
    refunded = sum((Decimal(r["refund_eur"]) for r in rows if r["refund_eur"]), Decimal("0"))
    uplift = sum((Decimal(r["uplift_eur"]) for r in rows if r["uplift_eur"]), Decimal("0"))
    calls = sum(len(o.tool_calls) for o in outcomes.values())
    refused = sum(c.endswith("!") for o in outcomes.values() for c in o.tool_calls)
    after = free_requests_remaining()
    totals = [
        ("tickets", str(len(rows))),
        ("team outcome rebooking", str(counts["rebooking"])),
        ("team outcome refund", str(counts["refund"])),
        ("team outcome safety", str(counts["safety"])),
        ("team outcome escalated", str(counts["escalated"])),
        ("expected rebooking / refund / safety", f"{expected['rebooking']} / {expected['refund']} / {expected['safety']}"),
        ("matches expected_outcome", f"{matches} of {len(rows)}"),
        ("total refunded EUR", f"{refunded:.2f}"),
        ("total uplift EUR (budget 9000.00)", f"{uplift:.2f}"),
        ("tool calls", str(calls)),
        ("tool calls refused by policy guards", str(refused)),
        ("router model", PRIMARY_MODEL),
        ("free-model requests used", str(usage["requests"])),
        ("run at (UTC)", datetime.now(timezone.utc).isoformat(timespec="seconds")),
    ]
    write_report(rows, totals)
    ROUTING_JSON.write_text(
        json.dumps(
            {tid: {**decisions[tid].model_dump(), "note": notes.get(tid, "")} if tid in decisions else {"note": notes.get(tid, "")} for tid in by_id},
            indent=1,
        ),
        encoding="utf-8",
    )

    print(f"\nSaved {REPORT_CSV} and {ROUTING_JSON}")
    for label, value in totals:
        print(f"  {label}: {value}")
    print(f"  free-model requests left: {after}")
    for r in rows:
        if r["match"] == "no":
            print(f"  MISMATCH {r['ticket_id']}: team={r['team_outcome']} expected={r['expected_outcome']} :: {r['reason'][:140]}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
