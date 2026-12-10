# Architecture: Lisbon stranded-guest support agents

## Goal

Build a multi-agent support system that resolves the 60 stranded-guest tickets from the AirCover Lisbon check-in incident of 16 November 2026. It must follow the AirCover Rebooking and Refund Rules ([policies/aircover_lisbon_rules.md](../policies/aircover_lisbon_rules.md)) exactly. After it processes all 60 tickets, it saves a results report in the repo.

## Inputs

| File | Use |
|---|---|
| `data/airbnb_lisbon_stranded_guest_tickets_2026-11-16.csv` (60 rows) | One ticket per guest. The agents read `guest_message` and `guest_requested`. The `expected_outcome` column is a grading label: no agent may see it, and it is used only in the report. `guest_name` is never sent to the model. |
| `data/airbnb_lisbon_open_listings_2026-11-16.csv` (450 rows) | The open homes the rebooking agent may offer (LST-100001 to LST-100450). |
| `server.py` (MCP server) | The only way agents act. Its tools enforce the policy in code, so a model mistake cannot break a rule. |

## Constraint: free models only

The OpenRouter key is on the free tier: **50 free-model requests a day**. A model conversation per ticket, with the model calling tools itself, would need about 250–300 requests. So:
- **Language understanding goes to the model.** The master agent routes tickets in batches of 15, using about 4 requests for all 60.
- **Policy steps are code.** The rebooking, refund and safety agents follow the policy step by step and act only through the MCP tools, so a model never decides money or bookings.
- **Models:** `meta/muse-ember-1.1:free` is the primary router and `nvidia/nemotron-3-ultra-550b-a55b:free` is the fallback for tickets the primary leaves unrouted. Muse Ember was picked on one 15-ticket test batch, where it matched the reviewed reading on all 15 and was the fastest. The code refuses any model whose ID does not end in `:free`.

## Architecture

```
                         ┌──────────────────────────┐
  ticket ───────────────▶│       Master agent       │  LLM: reads guest_message + guest_requested
                         │  (router, no tools)      │  outputs JSON: route, safety_conditions,
                         └───────────┬──────────────┘  guest_intent, reason
            safety first │           │            │
          ┌──────────────┘           │            └───────────────┐
          ▼                          ▼                            ▼
┌───────────────────┐   ┌────────────────────────┐   ┌────────────────────────┐
│   Safety agent    │   │    Rebooking agent     │   │      Refund agent      │
│ (human hand-off)  │   │  policy code + MCP     │──▶│  policy code + MCP     │
│ handoff_to_safety │   │ eligibility → search → │   │ refund terms → refund  │
│ _agent, then stop │   │ offer options → hold   │   │ (capped at total_paid) │
└───────────────────┘   └────────────────────────┘   └────────────────────────┘
                          no home found / guest declines ─┘
```

### Master agent (router)
- **Input:** `ticket_id`, `guest_requested` and `guest_message` only. It never sees `guest_name` or `expected_outcome`.
- **Job:** understand what the guest describes and wants, then route the ticket to exactly one of `safety`, `rebooking` or `refund`.
- **Safety comes first and overrides the guest's request.** If the message describes any of the five safety conditions (injury or medical need, threat or violence, nowhere safe to wait, an unaccompanied minor under 18, or stated fear of a person), the route is `safety`, even if the guest asks only for money. Figures of speech and frustration ("I am dying out here", "worst day of our lives") are not safety conditions. Children or older people travelling with adults are not either.
- **Routing when there is no safety condition:** a guest who wants a place to stay, or who asks for a call or a question without declining a home, goes to `rebooking`. A guest who clearly declines another home goes to `refund`.
- **Output:** strict JSON with `{ticket_id, route, safety_conditions[], access_failure, guest_intent, reason}` for each ticket, validated against a schema.
- **Fail-safe rules:**
  - If a decision names a safety condition but routes elsewhere, the ticket goes to `safety`.
  - Tickets the primary model leaves unrouted are retried once on the fallback model.
  - A ticket still unrouted, or routed to `safety` with no named condition, is `escalated` to a person. It gets no refund or hold.

### Safety agent (a person)
- Calls `handoff_to_safety_agent(ticket_id, conditions, summary)` and stops. It makes no refund, hold or host message.
- **Second safety net:** if the router misses a safety ticket, the eligibility tools flag it. The rebooking or refund agent then redirects the ticket here before it acts.
- Safety tickets are high priority, so the batch processes them before any other ticket.

### Rebooking agent (policy code)
- **Tools:** `lookup_reservation`, `check_rebooking_eligibility`, `search_open_listings`, `hold_booking`.
- **Order of work:**
  1. Check the terms first. Call `check_rebooking_eligibility`. If the guest does not qualify, stop and report it.
  2. Search with `search_open_listings` using the guest's own stay: the same dates, a party at least as large, at least as many bedrooms, and a price ceiling of 1.20 × the original nightly price, taken from the eligibility result.
  3. Rank the homes: the guest's own neighbourhood first, then neighbouring ones, then any other, cheapest first within each group.
  4. Offer the top 3 options and hold the one the guest picks for the whole stay. If that home was taken in the meantime, offer the next ones.
- **Hand-over to the refund agent** if no comparable home exists, or if the guest declines every option offered. It passes the reason along.
- **Guest replies in a batch run:** there is no live guest. Unless the message already declines rebooking, the guest is taken to accept the first option. A `guest_reply` hook supports declining when the agent is used interactively.

### Refund agent (policy code)
- **Tools:** `lookup_reservation`, `check_refund_eligibility`, `issue_refund`.
- **Job:** check the refund terms first, then refund the full `total_paid` (never more) with the policy reason.
- It handles tickets routed to it directly and tickets handed over by the rebooking agent.

## Chat window

`support_agent/app.py` serves a local page (127.0.0.1:8765) where a support lead pastes one ticket. Only `ticket_id`, `reservation_id`, `guest_requested` and `guest_message` are kept; stay details come from the reservation record.

Each pasted ticket goes through `support_agent/pipeline.py`:
1. `lookup_reservation` checks that the ticket and reservation match.
2. The master agent and an independent safety screen (`support_agent/screen.py`, a safety-only prompt on a second free model) read the message in parallel.
3. `record_safety_screen` stores every condition either of them found.
4. Any condition goes to the safety agent. If either check fails to answer, the ticket goes to `escalate_to_person`. Otherwise the ticket goes to the rebooking or refund agent.

New tickets have no reviewed reading, so the server refuses refunds, holds and host messages until a safety screen has been recorded.

## Policy rules the tools enforce in code
- **Safety tickets:** no `hold_booking`, `issue_refund` or `message_host`, and none after a hand-off or escalation either.
- **Unscreened tickets:** the same three tools refuse a ticket with no reviewed reading and no recorded safety screen.
- **Refund cap:** refunds on a ticket never total more than `total_paid`.
- **One remedy per stay:** a hold or a refund, never both.
- **Comparable home:** all five tests pass (dates with no gap, party size, bedrooms, status `available`, price ≤ 120%). Each home is held for one guest only, and total uplift stays within EUR 9,000.

## Run
- `uv run python -m support_agent.run`
- Processes all 60 tickets, safety tickets first and then the rest in `opened_at` order.
- Starts with a fresh action ledger for each run, so earlier runs do not block this one.
- Model: free OpenRouter models only (see above), temperature 0. The key is read from the `OPENROUTER_API_KEY` environment variable and never logged or saved.
- The run stops before routing if fewer than 10 free requests are left today.

## Results report
Saved to `results/lisbon_results_2026-11-16.csv`, one row per `ticket_id`:

| Column | Meaning |
|---|---|
| `ticket_id` | Ticket |
| `route` | The master agent's route |
| `team_outcome` | Final outcome: `rebooking`, `refund`, `safety` or `escalated` |
| `expected_outcome` | Label from the ticket export, used only for scoring |
| `match` | Whether `team_outcome` equals `expected_outcome` |
| `tool_calls` | MCP tool calls in order, e.g. `lookup_reservation > check_rebooking_eligibility > search_open_listings > hold_booking` |
| `listing_id`, `nightly_price`, `uplift_eur` | For holds |
| `options_offered` | Listing IDs offered |
| `refund_eur` | For refunds |
| `safety_conditions` | For hand-offs |
| `reason` | One line on why |

Total rows at the bottom: tickets, team outcomes by type, expected outcomes by type, matches with the expected labels, total refunded, total uplift against the EUR 9,000 budget, tool calls, tool calls refused by the policy guards, the router model, and free-model requests used.

The router's decisions are also saved to `results/lisbon_routing_2026-11-16.json`.

## Acceptance checks
- All 60 tickets get exactly one outcome.
- Every safety ticket has a hand-off and no refund or hold.
- No refund exceeds `total_paid`, and no ticket has both a refund and a hold.
- Every held home passes all five tests, and no home is held twice.
- Every mismatch with `expected_outcome` is listed in the run summary with its reason.
