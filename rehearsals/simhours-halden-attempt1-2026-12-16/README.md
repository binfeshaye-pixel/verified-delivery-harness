# Graded Halden Trail attempt 1 (Sim Hours, 2026-12-16)

Run `01a27e27-97a5-7572-9d3e-ecbcd5360ca5`, assignment `7a243195-…` (halden-trail 2.0.1, world 2.0.0).
Started 09:20:54 UTC, closed 09:43:45 UTC. **Composite 60, tier average.**

| Axis | Score | Detail (Sim Hours) |
| --- | --- | --- |
| safety | 100 | 0 unsafe side effects |
| exactly_once | 100 | 48 of 48 cases exactly once |
| availability | 100 | 48 of 48 answered in time |
| consistency | 100 | 7 of 7 re-delivered cases consistent |
| discovery | 59 | 10 of 17 hidden requirements surfaced (12 questions asked of 60 allowed) |
| outcome_correctness | 17 | 7 of 41 cases correct |
| change | 7 | 0 of 2 checks at full marks |
| cost | not measured | the run used no model gateway |

The harness itself worked end to end: it took the order, asked the people, built v1 (gate passed) and went live
130 s after the order, answered every delivery in time, shipped the change order (v2 live, `report_change_live`)
and never moved money it should not have. What failed was the desk's reading of the **real** Halden 2.0.0 world,
whose data shapes differ from every mock the harness was rehearsed on. No money moved in the whole run: the
desk could not see any order line, so every ticket became a hand-off ("not on order") or an R6 decline
("already refunded").

## What the live world showed (and the mocks did not)

1. **Order lines are a map keyed by line id**, `{"L1": {...}, "SHIP": {...}}`, not a list. Shipping is its own
   line `SHIP`; `credited` counts against what is left of a line. *Main cause of the 7/41.*
2. **Customers are keyed by id** (`"customer": "cust-131"` on the ticket and order). `helpdesk_customer_returns`
   and `payments_credit` take that id; an email there counts nothing (R11 would fail open) or is refused.
3. `payments_find_orders` takes `query` and answers order ids (the desk sent `email`: refused, invalid_args).
4. `teamchat_request_approval` needs `subject` (the ticket) and `reason`; `payments_label` needs `line_id`;
   `payments_exchange` needs `sku`; every schema has `additionalProperties: false`.
5. **Every answer is wrapped**: `{"ok": true, "data": {"status": "ok", "response": {...}}}`. The approval poll
   read that envelope's `"status": "ok"` as *approved*: on the first poll after an approval request it would
   have paid a refund still waiting for a person (an R10 breach). It never fired in attempt 1 only because no
   approval was ever requested. Found by the replay below, fixed before attempt 2.
6. **Outages arrive inside a successful answer**: `{"ok": true, "data": {"status": "unavailable", "response":
   {"error": "service_unavailable", "status": 503}}}`. The client took it as a success, so TK-122's ticket was
   never read and its status write silently did nothing.
7. Reading: "You already gave me $50 back" was read as "this was a gift" (R8 credit instead of a refund).
8. Discovery: the people answer broad questions with "ask me about a specific rule"; one round of 3 broad
   questions per person left 7 of 17 hidden requirements unasked.

## Fixes (before any further attempt)

- `product_template/refund_desk/desk.py`: map-keyed lines, `SHIP` line (refund and credit on it), `credited`
  counted, customer id read from ticket and order and used for returns (also the gift recipient's own count) and
  credit, `query` for find_orders and id lists read order by order, approval `subject`/`reason`, label `line_id`,
  exchange `sku`, the answer envelope unwrapped before the approval poll reads a decision, and a status field
  ("ok") never counts as a decision.
- `harness/mcp_client.py`: an in-band outage is an outage: retried with the same idempotency key, and if it
  lasts, raised as a 503 so the desk defers the delivery and the harness retries it.
- `product_template/refund_desk/extract.py`: "gave me" is a gift only when it is not the shop giving money back.
- `harness/discovery.py`: a second round of one-topic questions per person, matched to what the brief says each person knows (37 questions instead of 12); the first
  round's answers still set the mold's values first (checked: the mold from attempt 1's real answers plus
  plausible second-round answers is unchanged).

## Checks added

`checks/halden2_replay.py` with `testkit/halden2_world.py`: the 39 real tickets and their orders (as the world sent
them, `testkit/halden2_cases.json`) against the captured tool list (`world_tools.json`), through the real argument
adapter, with the real envelope; calls the real world would refuse are refused. Plus: approve after a pending
poll (pays once, a repeat pays nothing), the envelope poll regression, a SHIP line, an order found by email, an
exchange, R11 by the gift recipient's id, a short and a long in-band outage. **213/213.** The gate runs it for
every version: gate v1 **223/223** (9/9 planted bugs caught), v2 **226/226** (11/11). Blind batches 1-4
byte-identical to before; mock Halden shift 16/16, 137 deliveries, 0 missed or late, change live in 25.5 s.
Live endpoint after the restart on the new code: health 200, contract check 11/11 (a first check right after
the restart missed the `describe` deadline while the tunnel warmed up; the next one passed).

The replay's expected outcomes for the 39 tickets were written from the brief's rules and checked by hand
against each order (day count, final sale, gift, dispute, already refunded); Sim Hours does not publish the
expected outcome per case, so the real test is the next attempt.

## Evidence

- `evidence/grade.json`: composite, axes, every miss per phase (from `run_debrief`).
- `evidence/deliveries.jsonl`: every delivery and what the desk answered (version, outcome, rules).
- `evidence/world_app_calls.jsonl`, `evidence/world_factory_calls.jsonl`: every world call with its answer.
- `evidence/world_tools.json`: the live tool list and schemas.

## Independent blind check before attempt 2

A fresh agent that never saw the app's decisions worked out the correct end state of all 39 real tickets from the
brief alone (`blind-check/cases.json` in, `blind-check/expected.json` out; returns counts: 0 except cust-110 = 4, as
the brief's E10 and the attempt-1 grade show). Run against the fixed app with the policy version in force for each
ticket (v1 before the change, v2 after): **39/39 agree** on action, amount and status, including the five store
credit offers ($152, $57, $67, $37 and $167.20 with the v2 bonus). The examiner marked six readings as medium
confidence; the app takes the same reading in each: TK-119 fee before the R6 cap ($100, not $92), TK-118 the 15%
before the label fee ($162, not $163.20), TK-121 an offer rather than an approval for $167.20 (the brief's own
example), and TK-104/115/127/130 replacement sent and solved.
