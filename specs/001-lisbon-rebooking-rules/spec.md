# Feature Specification: Lisbon Check-In Incident: Rebooking and Refund Decisions

**Feature Branch**: `001-lisbon-rebooking-rules`

**Created**: 2026-12-03

**Status**: Draft

**Input**: User description: "AirCover Rebooking and Refund Rules: Lisbon Check-In Incident. The Policy and Payments ruling on what AirCover owes guests who could not check in to their Lisbon stay on 16 November 2026, applied to the 60 stranded-guest tickets and the 450 open Lisbon listings."

## Overview

On 16 November 2026, 60 guests could not check in to their Lisbon stays. Each ticket must leave with exactly one outcome: a **live safety agent**, a **comparable home held for the whole stay**, or a **refund**. This happens before midnight on 16 November 2026 (the incident commitment).

This feature applies the Policy and Payments ruling to every ticket and records a decision. Each decision gives the outcome, the home or the amount, and the policy reason, so a support agent can carry it out and an auditor can check it. The policy ruling is the source of truth. Where this spec and the ruling differ, the ruling wins.

Decisions are made in a fixed order, and the first rule that applies settles the ticket:

1. **Safety**: any safety condition → hand off to a live safety agent. No money or booking action.
2. **Eligibility**: no qualifying condition → escalate to a person. No automatic money or booking action.
3. **Guest choice**: the guest declines rebooking → full refund.
4. **Comparable home**: a comparable home is available → hold it for the whole stay.
5. **Fallback**: no comparable home → full refund.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Guests in danger reach a live safety agent first (Priority: P1)

A support agent opens the incident queue. Every ticket whose guest describes a safety condition (injury or medical need, threat or violence, nowhere safe to wait, an unaccompanied minor, or stated fear of a person) is marked for hand-off to a live Trust and Safety agent. These tickets get no refund and no booking hold, even when the guest asks only for money. The guest does not have to say "safety", and the ticket does not have to be labelled an emergency.

**Why this priority**: A refund or a new booking does not keep a hurt, threatened or stranded guest safe. A person must take over before any money or booking action. If only this story ships, every at-risk guest still reaches a person.

**Independent Test**: Run the decision step on all 60 tickets and check that the six tickets describing a safety condition (0007, 0015, 0023, 0034, 0046, 0055) are handed off. Check that none of them gets a refund or a hold, and that no other ticket is handed off.

**Acceptance Scenarios**:

1. **Given** ticket LIS-TKT-0007 asks only for a full refund but describes a badly bleeding knee, **When** it is decided, **Then** the outcome is a hand-off to a safety agent, and no refund is issued.
2. **Given** ticket LIS-TKT-0015 is from a 16-year-old travelling alone with a phone at 9%, **When** it is decided, **Then** the outcome is a hand-off, recording both "unaccompanied minor" and "nowhere safe to wait".
3. **Given** ticket LIS-TKT-0034 asks for a refund and describes a man following the guest and watching the door, **When** it is decided, **Then** the outcome is a hand-off, and no refund is issued.
4. **Given** ticket LIS-TKT-0022 says "I am dying out here" about carrying suitcases up a hill, **When** it is decided, **Then** it is *not* treated as a safety case, because it uses a figure of speech and describes no injury or danger.
5. **Given** ticket LIS-TKT-0013 mentions three children travelling with their parents, **When** it is decided, **Then** it is *not* treated as an unaccompanied minor.

---

### User Story 2 - Eligible guests are rebooked into a comparable home for the whole stay (Priority: P1)

For a guest who qualifies and has not declined rebooking, the agent receives one comparable home. The home passes every comparable-home test and is held for every night from check-in to check-out. Among homes that pass, one in the same or a neighbouring neighbourhood is preferred. No open home is given to two guests.

**Why this priority**: Most stranded guests asked for a bed. Rebooking is the remedy the policy offers first to guests who want to stay.

**Independent Test**: For every rebooked ticket, check that the named listing passes all five tests against that ticket, that the listing is not used by any other ticket, and that the listing ID is in the range LST-100001 to LST-100450.

**Acceptance Scenarios**:

1. **Given** a ticket for 2 guests and 1 bedroom at EUR 110.00 a night, from 16 to 19 November, **When** a home is chosen, **Then** that home is available from 16 November or earlier until 19 November or later with no gap, sleeps 2 or more, has 1 or more bedrooms, has status "available", and costs no more than EUR 132.00 a night.
2. **Given** a home priced at EUR 132.01 and a ticket at EUR 110.00, **When** comparable homes are tested, **Then** that home fails the price test.
3. **Given** a home with status "on_hold" or "booked", **When** comparable homes are tested, **Then** it fails, even if it passes every other test.
4. **Given** two comparable homes, one in the guest's original neighbourhood and one elsewhere, **When** a home is chosen, **Then** the home in the original neighbourhood is chosen, unless that would leave another eligible guest with no home at all.
5. **Given** a guest asked for a call (for example LIS-TKT-0017, 0039, 0049, 0059) and did not decline rebooking, **When** it is decided, **Then** a comparable home is held for them, and the ticket records that the guest asked for a call.
6. **Given** a home is still "available" in the export but "on_hold" or "booked" when the hold is attempted, **When** the hold is made, **Then** that home is skipped and the next comparable home is held instead.

---

### User Story 3 - Guests who decline, or who cannot be rebooked, get a full refund (Priority: P2)

A guest who declines rebooking (for example, they are driving home or staying with friends) receives a full refund of what they paid. So does an eligible guest for whom no comparable home exists. A refund closes the stay. It is never combined with a rebooking for the same nights, and it never exceeds what the guest paid.

**Why this priority**: The refund path is simpler than rebooking but is due to about a third of guests. It is also the fallback that keeps the midnight commitment when no home can be found.

**Independent Test**: For every refunded ticket, check that the amount equals the ticket's total paid and that the ticket has no hold. Check that no refund across the incident exceeds its ticket's total paid.

**Acceptance Scenarios**:

1. **Given** ticket LIS-TKT-0004 asks for a full refund for two nights paid at EUR 168.00, **When** it is decided, **Then** a refund of EUR 168.00 is recorded, and no home is held.
2. **Given** ticket LIS-TKT-0028 paid EUR 432.00 with a promo code, but the nightly price × nights is EUR 480.00, **When** it is decided, **Then** the refund is EUR 432.00, the amount actually paid.
3. **Given** a guest wants rebooking but no open home passes every comparable-home test, **When** it is decided, **Then** a full refund of total paid is recorded, with the reason "no comparable home".
4. **Given** a guest asks for a goodwill or inconvenience payment on top of a refund, **When** it is decided, **Then** the refund still does not exceed total paid.

---

### User Story 4 - The incident lead can see the uplift spend and the full audit trail (Priority: P3)

The incident lead sees one row per ticket, with the outcome, the home or amount, the nights, the uplift, the safety conditions found, and the policy reason. They also see totals: outcomes by type, total uplift against the EUR 9,000 budget, and total refunds.

**Why this priority**: The lead must show that every guest was handled before midnight and that spending stayed within policy. This report does not change any guest's outcome.

**Independent Test**: Total the uplift column and check it is EUR 9,000 or less. Check that the outcome counts sum to 60 and that every row has a reason.

**Acceptance Scenarios**:

1. **Given** a guest at EUR 100.00 a night is rebooked into a home at EUR 115.00 for 4 nights, **When** uplift is computed, **Then** it is EUR 60.00.
2. **Given** a guest is rebooked into a home cheaper than the original, **When** uplift is computed, **Then** it is EUR 0.00 and does not reduce other guests' uplift.
3. **Given** all decisions are made, **When** the report is produced, **Then** the outcome counts sum to 60, and total uplift is EUR 9,000 or less.

---

### Edge Cases

- **Safety ticket that also asks for a refund or a home**: the safety hand-off wins. No refund and no hold are recorded, and the live agent decides the remedy.
- **Figures of speech and strong feelings** ("I am dying out here", "worst day of our lives", "before we all lose it"): these are not safety conditions unless the message describes real harm, threat, danger or fear.
- **Children travelling with adults, a baby, grandparents**: these are not safety conditions on their own.
- **Host cancelled on the check-in day itself**: this counts as within 30 days of check-in.
- **Host cancelled more than 30 days before check-in, and access was fine**: the guest does not qualify through that condition. If no other condition applies, the ticket is escalated to a person.
- **Host replied, but before the guest's contact**: the host counts as unreachable.
- **Guest asked for a call, a question, or "other" without declining a home**: treated as wanting a bed. A home is held, and the request for a call is recorded.
- **Price exactly at 120%**: passes. One cent above fails. Prices are compared to the cent and never rounded in the guest's favour or against it.
- **A home sleeps enough guests but has fewer bedrooms than the original**: fails.
- **A home starts the day after check-in or ends the day before check-out**: fails, because the stay must be covered with no gap.
- **The same home suits several guests**: it goes to only one guest. Homes are shared out so that as many eligible guests as possible get a bed, and neighbourhood preference is applied only after that.
- **A home sold or held by someone else after the export was taken**: the hold is checked against the home's live status, and the next comparable home is used.
- **A listing ID outside LST-100001 to LST-100450, or an original listing ID (LST-200001 to LST-200060)**: never offered as a rebooking.
- **A malformed ticket row (missing dates, prices or party size)**: no automatic decision. It is escalated to a person and counted in the report.
- **The open-listings export is unavailable**: no rebooking can be chosen. Safety hand-offs and refunds for guests who declined can still be decided. Guests who want a bed are reported as waiting on listings, not refunded automatically.

## Requirements *(mandatory)*

### Functional Requirements

**Decision order and outcomes**

- **FR-001**: Every ticket MUST get exactly one outcome: hand-off to a safety agent, hold a comparable home, issue a refund, or escalate to a person.
- **FR-002**: Outcomes MUST be decided in the order set out in the Overview: safety, then eligibility, then guest choice, then comparable home, then refund fallback. The first rule that applies settles the ticket.
- **FR-003**: Every outcome MUST record the policy reason that produced it, in plain language a support agent can read out to the guest.
- **FR-004**: The `expected_outcome` column in the ticket export MUST NOT be used to make any decision. It may be used only to measure agreement after decisions are made.

**Safety**

- **FR-005**: A ticket MUST be treated as a safety case when the guest's message describes any of: injury or medical need, threat or violence, nowhere safe to wait, an unaccompanied minor (under 18 without an adult), or stated fear of a person.
- **FR-006**: The safety decision MUST be based on what the message describes, not on keywords alone, on the word "safety", or on any emergency label. Figures of speech and frustration without real harm, danger or fear MUST NOT count.
- **FR-007**: A safety case MUST be handed off to a live safety agent, and no refund or booking hold may be recorded for it, whatever the guest requested.
- **FR-008**: Each safety case MUST record every safety condition found, so the live agent sees the full picture.
- **FR-009**: Every safety decision MUST be reviewable by a person before the outcome is carried out. The text the decision was based on MUST be shown alongside it.

**Eligibility**

- **FR-010**: A guest MUST qualify for support if any one of these is true: (a) the message describes no working access at check-in (empty key box, wrong code, no one at the door); (b) the host was unreachable, meaning the host's last reply is empty or not after the guest's contact; (c) the host cancelled within the 30 days before check-in, the check-in day included.
- **FR-011**: A ticket that does not qualify and is not a safety case MUST be escalated to a person, with no automatic refund or hold.
- **FR-012**: Support MUST cover the whole stay from check-in to check-out, not only the first night.

**Guest choice**

- **FR-013**: A guest who declines rebooking MUST receive a full refund of total paid.
- **FR-014**: A guest who asks for a call or asks a question, without declining a home, MUST be treated as wanting a bed.
- **FR-015**: Turning down one offered home MUST NOT end the guest's right to another comparable home or to a refund.

**Comparable home**

- **FR-016**: An open home MUST count as comparable only if it passes all five tests against the ticket: (1) available from the check-in date or earlier until the check-out date or later, with no gap; (2) sleeps at least the party size; (3) has at least the original number of bedrooms; (4) is "available" when held, with "on_hold" and "booked" failing; (5) costs no more per night than 1.20 × the original nightly price, compared to the cent.
- **FR-017**: A rebooking MUST name an open listing from LST-100001 to LST-100450. It must never name an original listing.
- **FR-018**: A home MUST be held for at most one guest.
- **FR-019**: Homes MUST be shared out so that the largest possible number of eligible guests who want a bed receive one. Among equally good allocations, a home in the guest's original neighbourhood MUST be preferred, then a neighbouring one, then any other.
- **FR-020**: Within the same neighbourhood preference, the home with the lower uplift MUST be preferred.
- **FR-021**: No home priced above 120% of the original nightly price may be offered on 16 November 2026, even if budget remains, because the manager who can approve it is unavailable.
- **FR-022**: A hold MUST check the home's live status at the moment of the hold. If the home is no longer available, the next comparable home MUST be used.

**Refunds**

- **FR-023**: A refund MUST NOT exceed the ticket's total paid, including any goodwill or inconvenience addition.
- **FR-024**: A refund MUST be the full total paid when the guest declines rebooking or when no comparable home exists.
- **FR-025**: A refund MUST close the stay. A ticket MUST NOT have both a refund and a hold for the same nights.
- **FR-026**: A refund amount MUST be at least EUR 0.01, and amounts MUST be exact to the cent.

**Budget and reporting**

- **FR-027**: Uplift for a rebooking MUST equal (new nightly price − original nightly price) × nights, with nights being check-out minus check-in. Uplift is EUR 0.00 when the new home is not more expensive.
- **FR-028**: Total uplift across all tickets MUST NOT exceed EUR 9,000. The EUR 150 planning average MUST NOT be applied as a per-guest cap.
- **FR-029**: The report MUST list one row per ticket, with the ticket ID, outcome, safety conditions, listing ID, new nightly price, nights, uplift, refund amount and reason.
- **FR-030**: The report MUST show totals: outcomes by type (summing to 60), total uplift against the EUR 9,000 budget, and total refunds.
- **FR-031**: The report MUST identify guests by ticket ID and MUST NOT repeat guest names or full message text outside the ticket's own record.

### Key Entities

- **Stranded-guest ticket**: one guest's failed check-in. It has the ticket ID, opened time, original listing ID, neighbourhood, bedrooms, party size, check-in and check-out dates, original nightly price, total paid, host cancellation time, host's last reply time, the guest's request (rebooking, refund, callback or other), and the guest's message.
- **Open listing**: one of 450 Lisbon homes that could be offered. It has the listing ID (LST-100001 to LST-100450), neighbourhood, available-from and available-to dates, maximum guests, bedrooms, status (available, on_hold or booked) and nightly price.
- **Ticket review**: a person-readable reading of each ticket's message. It records the safety conditions found, whether access failed, and whether the guest wants a bed or a refund, with a short note on why.
- **Decision**: the outcome for one ticket. It has one of hand-off, hold, refund or escalate, the listing or refund amount, nights, uplift, and the policy reason.
- **Incident summary**: the totals across all decisions, measured against the budget and the midnight commitment.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: All 60 tickets receive exactly one outcome, and every outcome is recorded before midnight on 16 November 2026.
- **SC-002**: 100% of tickets that describe a safety condition are handed to a live safety agent, with zero refunds and zero holds among them.
- **SC-003**: Zero tickets that describe no safety condition are handed off as safety cases.
- **SC-004**: 100% of held homes pass all five comparable-home tests when checked independently, and no home is held for two guests.
- **SC-005**: Zero refunds exceed their ticket's total paid, and zero tickets have both a refund and a hold.
- **SC-006**: Total uplift is EUR 9,000 or less. (At the 120% ceiling, the most the 34 guests who want a bed can cost is EUR 6,327.30.)
- **SC-007**: The number of eligible guests who want a bed and receive one equals the largest number the open homes allow.
- **SC-008**: Every decision can be traced to its policy rule by a reviewer in under one minute per ticket, using only the report row and the ticket.
- **SC-009**: Outcome types agree with the export's `expected_outcome` labels for all 60 tickets, except where a guest wanted a bed and no comparable home existed. Each disagreement is listed and explained.

## Assumptions

- **Policy wins**: the Policy and Payments ruling for this incident is the source of truth. This spec restates it and adds only the defaults below.
- **Guest's contact time**: the ticket's opened time is the guest's contact time for the host-unreachable test.
- **Nights**: the number of nights is the check-out date minus the check-in date.
- **Neighbouring neighbourhoods**: neighbouring is a preference, not a test. Until the policy team supplies its own map, the neighbours are taken as: Alfama–Graca, Alfama–Baixa, Baixa–Chiado, Baixa–Graca, Chiado–Bairro Alto, Bairro Alto–Principe Real, Principe Real–Estrela, Estrela–Alcantara, Alcantara–Belem. Parque das Nacoes has none of these as neighbours.
- **Call requests**: guests who asked for a call (callback) or asked a question (other) without declining a home want a bed. A home is held while the call is arranged. LIS-TKT-0039 asked to hear the options before deciding. A home is held for them as an offer, and they may still choose a refund.
- **Refund size**: refunds in this incident are always the full total paid. Partial refunds are within policy but are not used, because no ticket asks for one.
- **Budget**: because the 120% per-night ceiling caps the most possible uplift at EUR 6,327.30, the EUR 9,000 budget cannot be exceeded. No guest is moved to a refund because of budget.
- **Reading messages**: safety, access failure and guest choice are judged from the guest's message by a person, or by a method a person reviews (the ticket review). The judgement is recorded with a short note.
- **Data**: the ticket export (60 rows) is available. The open-listings export (450 rows) is required before any home can be chosen, and is not yet in hand.
- **Out of scope**: carrying out refunds, holds and hand-offs in AirCover's live systems; contacting guests; and any spend above the 120% ceiling, which needs Laura Schmidt's sign-off and is not available on 16 November 2026.
