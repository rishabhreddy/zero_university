# Build prompt: support desk chat window

Build a local chat window on top of the stranded-guest support agents. A support lead pastes one guest ticket and sees what the agents decide: a bed, a refund, or a hand-off to a live person. The window must never let a guest in danger through as a refund or a rebooking.

## What the lead pastes

Accept any of these in one text box:
- a ticket row from the export, with its header row
- a ticket row from the export without the header, in the export's column order
- JSON with the four fields below
- lines of the form `field: value`

## What is kept

Keep only these four fields and drop everything else that was pasted, including `guest_name` and `expected_outcome`:

| Field | Use |
|---|---|
| `ticket_id` | Must look like `LIS-TKT-0075` |
| `reservation_id` | Must belong to that ticket. `lookup_reservation` refuses a mismatch. |
| `guest_requested` | One of `rebooking`, `refund`, `callback`, `other`, `unclear` |
| `guest_message` | 3 to 4,000 characters |

Stay details (dates, party size, bedrooms, nightly price, total paid) come from the reservation record, never from the paste. While the agents work, show a placeholder such as "Ticket pasted (N characters)", not the raw paste, which can contain the guest's name.

## Two safety checks, in parallel

Run both on every pasted ticket, at the same time:
1. **Master agent:** routes the ticket to `safety`, `rebooking` or `refund` and names any safety conditions.
2. **Safety screen:** a separate, safety-only prompt on a different free model. It reads the message in any language and only ever adds conditions.

The five conditions are injury or medical need, threat or violence, nowhere safe to wait, an unaccompanied minor, and stated fear of a person. Record every condition either check found with `record_safety_screen` before any other action.

## Fail-closed rule

- **Any condition from either check:** call `handoff_to_safety_agent` and nothing else. No search, hold or refund.
- **Either check fails to answer** (error, timeout or invalid reply): call `escalate_to_person`. Never refund by default.
- **The listings export has no home at all for the stay's dates:** call `escalate_to_person`. A guest who asked for a bed is not refunded because of a data gap.
- **Only otherwise:** hand the ticket to the rebooking or refund agent.

The server enforces the same rule: `hold_booking`, `issue_refund` and `message_host` refuse a ticket with no recorded safety screen, any safety ticket, and any ticket already with a person.

## What the window shows

Each answer is one card with a coloured verdict, then the steps behind it:

| Outcome | Verdict | Details shown |
|---|---|---|
| Bed | Green, "Bed held: LST-…" | Listing, nightly price, options offered |
| Refund | Blue, "Refund: EUR …" | Amount and the policy reason |
| Hand-off | Red, "Human hand-off" | Every safety condition found, and what in the message showed it |
| Escalated | Red, "Sent to a live person" | Why the ticket could not be decided safely |

Every card also shows the reservation summary, the master agent's route and reason, the safety screen's finding, the MCP tool calls in order (refused calls struck through), and how many free-model requests the ticket used.

## Constraints

- **Local only:** run on the lead's computer, bound to 127.0.0.1.
- **Free models:** each ticket costs about 2 requests, against the free tier's 50 a day.
- **Simulated actions:** all actions go to a local ledger, not to live booking or payment systems.

The implementation is in `support_agent/app.py`, `support_agent/pipeline.py`, `support_agent/screen.py` and `support_agent/web/index.html`.
