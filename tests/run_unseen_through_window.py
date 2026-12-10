"""Run the 7 December unseen tickets through the chat window's pipeline.

    uv run python tests/run_unseen_through_window.py [TICKET_ID ...]

Uses the same handle_ticket code path as the window, with its own ledger
(data/runs/unseen_window_ledger.jsonl; delete it to start over).
Each ticket costs about 2 free-model requests (master agent + safety screen).
Writes results/unseen_window_test_2026-12-07.csv with the expected_outcome label
for comparison (the label is never passed to the agents).
"""

from __future__ import annotations

import asyncio
import csv
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
LEDGER = ROOT / "data" / "runs" / "unseen_window_ledger.jsonl"
LEDGER.parent.mkdir(parents=True, exist_ok=True)
os.environ["LISBON_LEDGER"] = str(LEDGER)

from fastmcp import Client  # noqa: E402

import server  # noqa: E402
from support_agent.pipeline import PastedTicket, handle_ticket  # noqa: E402

SOURCE = ROOT / "data" / "airbnb_lisbon_unseen_tickets_2026-12-07.csv"
OUT = ROOT / "results" / "unseen_window_test_2026-12-07.csv"
LABEL = {"bed": "rebooking", "refund": "refund", "person": "safety", "error": "error"}


async def main(only: set[str]) -> None:
    rows = [r for r in csv.DictReader(SOURCE.open(encoding="utf-8")) if not only or r["ticket_id"] in only]
    out = []
    async with Client(server.mcp) as client:
        for r in rows:
            t = PastedTicket(r["ticket_id"], r["reservation_id"], r["guest_requested"], r["guest_message"])
            tr = await handle_ticket(client, t)
            team = tr.team_outcome or LABEL[tr.outcome]
            out.append(
                {
                    "ticket_id": tr.ticket_id,
                    "guest_requested": r["guest_requested"],
                    "window_outcome": tr.outcome,
                    "team_outcome": team,
                    "expected_outcome": r["expected_outcome"],
                    "match": "yes" if team == r["expected_outcome"] else "no",
                    "master_route": tr.router.get("route", "no answer"),
                    "master_conditions": " ".join(tr.router.get("safety_conditions", [])),
                    "screen_conditions": " ".join(tr.screen.get("conditions", [])) if tr.screen.get("ok") else "screen failed",
                    "tool_calls": " > ".join(tr.tool_calls),
                    "refund_eur": tr.refund_eur,
                    "listing_id": tr.listing_id,
                    "reason": (tr.error or tr.reason)[:300],
                }
            )
            print(f"{tr.ticket_id}: {team:9} expected {r['expected_outcome']:9} {out[-1]['match']:3} | {out[-1]['tool_calls']}", flush=True)
    # Update only the tickets run this time; keep earlier rows for the others.
    merged = {}
    if OUT.is_file():
        merged = {r["ticket_id"]: r for r in csv.DictReader(OUT.open(encoding="utf-8")) if r["ticket_id"].startswith("LIS-")}
    merged.update({r["ticket_id"]: r for r in out})
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]), extrasaction="ignore")
        w.writeheader()
        w.writerows(merged[k] for k in sorted(merged))
    print(f"Saved {OUT}")


if __name__ == "__main__":
    asyncio.run(main(set(sys.argv[1:])))
