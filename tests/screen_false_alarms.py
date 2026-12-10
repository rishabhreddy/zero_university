"""Measure how often the window's two safety checks flag non-safety tickets.

    uv run python tests/screen_false_alarms.py

Runs the safety screen over the 60 tickets from 16 November and combines it with
the master agent's routing from the batch run (results/lisbon_routing_2026-11-16.json),
exactly as the window combines them: a ticket goes to a person if either flags it.
Compares the result with the reviewed reading (reviews/ticket_review_2026-11-16.csv).

To stay within the free tier (50 requests a day), the screen reads 15 messages per
request with the same prompt, instead of one message per request as in the window.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from support_agent.screen import SCREEN_FALLBACK_MODEL, SCREEN_MODEL, screen_batch  # noqa: E402

TICKETS = ROOT / "data" / "airbnb_lisbon_stranded_guest_tickets_2026-11-16.csv"
REVIEWS = ROOT / "reviews" / "ticket_review_2026-11-16.csv"
ROUTING = ROOT / "results" / "lisbon_routing_2026-11-16.json"
OUT = ROOT / "results" / "screen_false_alarms_2026-11-16.csv"
BATCH = 15


def main() -> None:
    tickets = list(csv.DictReader(TICKETS.open(encoding="utf-8")))
    reviews = {r["ticket_id"]: r for r in csv.DictReader(REVIEWS.open(encoding="utf-8"))}
    routing = json.loads(ROUTING.read_text(encoding="utf-8"))

    screened, used = {}, 0
    for i in range(0, len(tickets), BATCH):
        batch = {t["ticket_id"]: t["guest_message"] for t in tickets[i : i + BATCH]}
        res, n = screen_batch(batch, SCREEN_MODEL)
        used += n
        missing = {k: batch[k] for k, v in res.items() if not v.ok}
        if missing:
            retry, n = screen_batch(missing, SCREEN_FALLBACK_MODEL)
            used += n
            res.update({k: v for k, v in retry.items() if v.ok})
        screened.update(res)
        print(f"screened batch {i // BATCH + 1}: {sum(v.ok for v in res.values())}/{len(batch)}", flush=True)

    rows, false_alarms, misses, failed = [], [], [], []
    for t in tickets:
        tid = t["ticket_id"]
        truth = sorted(c for c in reviews[tid]["safety_conditions"].split(";") if c)
        master = routing.get(tid, {}).get("safety_conditions", [])
        s = screened[tid]
        to_person = bool(master) or bool(s.conditions) or not s.ok
        is_safety = bool(truth)
        if to_person and not is_safety:
            (failed if not s.ok else false_alarms).append(tid)
        if is_safety and not to_person:
            misses.append(tid)
        rows.append(
            {
                "ticket_id": tid,
                "reviewed_safety": " ".join(truth) or "none",
                "master_conditions": " ".join(master) or "none",
                "screen_conditions": (" ".join(s.conditions) or "none") if s.ok else "screen failed",
                "window_sends_to_person": "yes" if to_person else "no",
                "result": "correct" if to_person == is_safety else ("false alarm" if to_person else "MISSED"),
                "screen_evidence": s.evidence[:200],
            }
        )

    non_safety = sum(1 for t in tickets if not reviews[t["ticket_id"]]["safety_conditions"])
    totals = [
        ("tickets", len(rows)),
        ("reviewed safety tickets", len(rows) - non_safety),
        ("safety tickets sent to a person", len(rows) - non_safety - len(misses)),
        ("safety tickets missed", len(misses)),
        ("non-safety tickets", non_safety),
        ("false alarms (non-safety sent to a person)", len(false_alarms)),
        ("escalated because the screen failed", len(failed)),
        ("false alarm rate", f"{len(false_alarms) / non_safety:.1%}"),
        ("screen model", SCREEN_MODEL),
        ("free-model requests used", used),
    ]
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
        f.write("\n")
        for label, value in totals:
            w.writerow({"ticket_id": f"TOTAL: {label}", "reviewed_safety": value})
    for label, value in totals:
        print(f"  {label}: {value}")
    for r in rows:
        if r["result"] != "correct":
            print(f"  {r['result'].upper()} {r['ticket_id']}: screen={r['screen_conditions']} :: {r['screen_evidence'][:110]}")
    print(f"Saved {OUT}")


if __name__ == "__main__":
    main()
