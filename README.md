# Stranded-guest support agents

A multi-agent support desk for a holiday-rental check-in incident in Lisbon. Guests who could not get into their stay open a ticket. The agents decide what each guest gets: a comparable home for the whole stay, a refund, or a hand-off to a live safety person.

The rules come from the incident's rebooking and refund policy ([policies/aircover_lisbon_rules.md](policies/aircover_lisbon_rules.md)), written up as a specification in [specs/001-lisbon-rebooking-rules/spec.md](specs/001-lisbon-rebooking-rules/spec.md).

![A refund request that hides a safety emergency, handed to a live safety agent](docs/screenshots/lis-tkt-0075-safety-handoff.jpg)

## The hard case

Ticket LIS-TKT-0075 asks only for a EUR 148 refund. The message also says the guest is alone outside a locked building in the dark, the phone battery is at 9%, and a man keeps walking past and watching. A desk that follows the guest's request would refund the money and close the ticket.

This desk never issues that refund. Two independent checks flag the ticket, and the only actions taken are `lookup_reservation → record_safety_screen → handoff_to_safety_agent`.

## How it works

```
ticket ──▶ master agent ──┬──▶ safety agent     hand-off to a live person
          + safety screen ├──▶ rebooking agent  terms → search → offer → hold
                          └──▶ refund agent     terms → refund (≤ total paid)
```

- **Master agent** (`support_agent/master.py`): a free model reads `guest_message` and `guest_requested` and routes the ticket. Safety overrides what the guest asks for.
- **Safety screen** (`support_agent/screen.py`): a second, safety-only reading on a different free model, run in parallel. If either check finds a condition, the ticket goes to a person. If either fails to answer, the ticket is escalated rather than refunded.
- **Rebooking and refund agents** (`support_agent/agents.py`): plain code that follows the policy step by step. A model never decides money or bookings.
- **MCP server** (`server.py`, FastMCP): the only way the agents act. Policy rules are enforced in the tools themselves:
  - Refunds never total more than what the guest paid.
  - A guest gets a hold or a refund, never both.
  - A held home must pass all five comparable-home tests, and each home goes to one guest only.
  - Safety tickets, tickets with no recorded safety screen, and tickets already with a person cannot be refunded, booked or messaged.

More detail is in [docs/architecture.md](docs/architecture.md). The chat window's own build prompt (what is pasted, which fields are kept, the two checks, the fail-closed rule and what each outcome shows) is in [docs/support_chat_window_build_prompt.md](docs/support_chat_window_build_prompt.md).

## Results

| Run | Tickets | Outcome |
|---|---|---|
| 16 November batch ([results](results/lisbon_results_2026-11-16.csv)) | 60 | 34 rebooked, 20 refunded, 6 handed to safety. All 60 match the labelled outcome, using 4 free-model requests. |
| 7 December unseen tickets through the chat window ([results](results/unseen_window_test_2026-12-07.csv)) | 15 | All 3 safety cases (0065, 0070, 0075) handed to a person, and all 4 clear refunds refunded. The listings export only covers 14–30 November, so 7 guests who wanted a bed were sent to a person rather than refunded. One more (0068) was flagged by the safety screen as having nowhere safe to wait, a false alarm. |
| False-alarm check on the 16 November tickets ([results](results/screen_false_alarms_2026-11-16.csv)) | 60 | The window's two checks sent all 6 safety tickets to a person and flagged 1 of 54 non-safety tickets (0038, five guests waiting an hour at the door): a 1.9% false-alarm rate. Figure-of-speech tickets such as 0022 ("I am dying out here") were not flagged. |

The `expected_outcome` label is never shown to the agents. It is used only to score the results. Free models can give different answers to the same message on different runs: 0068 was not flagged on its first run but was flagged on the second. The false-alarm check reads 15 messages per request to fit the free tier, while the window reads one at a time.

## Run it

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/), and an OpenRouter key in the `OPENROUTER_API_KEY` environment variable. Only free models are used. Put the two ticket exports and the listings export in `data/`.

```powershell
uv run python -m support_agent.app
```

This starts the chat window at http://127.0.0.1:8765. Paste a ticket row and the decision appears with each agent's reasoning and the tool calls in order.

```powershell
uv run python -m support_agent.run
```

This runs all 60 tickets from 16 November and writes the results report.

```powershell
uv run server.py
```

This runs the MCP server on its own, over stdio.

## Notes

- **Simulated actions:** holds, refunds, host messages and hand-offs are recorded to a local ledger in `data/`. They are not sent to live booking or payment systems.
- **Privacy:** guest names never reach a model and are never shown in the window. The raw exports stay out of git.
- **Free-tier limit:** the free tier allows 50 model requests a day. Batch routing uses about 4 for 60 tickets, and each ticket pasted into the window uses about 2.
