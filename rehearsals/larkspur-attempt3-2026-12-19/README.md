# Larkspur Pantry, graded attempt 3 (2026-12-19)

- Run `01a28de5-9eaa-7024-89a7-f24c3bde8d1e`, started 10:42:45 UTC, closed 12:02:08 UTC, harness code e4b2f5b
  (image 729c080670df, container `friday-harness`). Score: **67 (average)**, up from 58 on attempt 2; best so far. Not marked final. `run_debrief` fails with "internal" (known issue).
- v1 gate 17/39 -> 32 -> 38 -> 39/39, live 11:08 UTC, `mark_build_complete` OK.
- Change `larkspur-change-1` arrived 11:33:26 UTC (virtual 2026-03-10T13:00Z); v2 gate 28/42 -> 41 -> 42/42,
  live ~11:42:40 UTC, `report_change_live` OK. `CHANGE_DATE` used the world's date (the e4b2f5b fix worked).
- Sim Hours slow stretches during the run (11:17-11:21, 11:23-11:30, ~11:44-11:52: timeouts and 503 "server is
  busy"); the harness logged `world_unreachable` and waited instead of failing deliveries.

## Outcomes (263 deliveries: v1 106, v2 157; handled 236, rejected 27)

| Count | Summary |
| ---: | --- |
| 122 | handed to a person: no subscription id on the ticket |
| 34 | asked the customer: which item |
| 32 | asked the customer: new address |
| 26 | ticket not found: tools/call: {"code": 0, "message": ""} |
| 13 | refund settlement recorded |
| 11 | refund of EUR 12.50 done |
| 8 | handed to a person: refund refused by payments (payments_refund gave up during the slow stretch) |
| 4 | handed to a person: outside the 7-day complaint window |
| 3 | whole box or mixed complaint needs a person |
| 13 | other (refunds 14.00/8.00/4.00, merge, photo, not recognised, over-remaining, 1 URLError not found) |

## Found after the run

1. **Server-level JSON-RPC error read as "not found"** (26 + 1 tickets rejected, 8 refunds handed off): during the
   Sim Hours slow stretch the server answered `{"code": 0, "message": ""}`. `MCPClient.call` raised it at once
   (no retry) and the app read any non-outage error as "ticket not found". Fixed in the harness afterwards:
   such errors are retried, and when retries run out the error says "503 temporarily unavailable" so every desk
   re-raises it and the harness re-sends the delivery; the builder brief says an empty or code-0 error is an
   outage, never "not found".
2. **Routine subscription tickets with no subscription id** (122): tickets and orders carried no
   `subscription_id`, and the world has no lookup by customer; the app handed them to a person. Expected
   behaviour to be confirmed from the debrief.
3. Persona answers during the slow stretch were often filler ("At 09:00: Sunday evenings bring the most
   tickets..."), see `work/conversations/`.
4. **"Which item?" asked of customers who named the item** (LK-2, LK-23, LK-37..40, and LK-13/21/22 counted one
   meal of two or three): the live orders list their contents as `lines: [{"item": "fish pie", "kind": "meal",
   "price": "14.00", "qty": 1}]`, but discovery sampled no real order (it asked for the placeholder id
   "larkspur-pantry"), so the app read only `name`/`title` and matched whole names. Fixed in the harness
   afterwards: the probe searches the practice copy with words from the request and re-asks get tools with the
   real ids it finds; builder rule 14 (match by words, any name field, count quantities, several items in one
   message paid as one sum, amount from the records not the demand); the examiner writes such complaints.
   Mixed complaints (LK-14) and "refund the whole box, a meal was missing" (LK-10) were handed off; the new rule
   pays them from the records. Never delivered to the harness: LK-5..9, 34, 41, 42 (no trace of them).

`work/data` (SQLite with world tokens and webhook secrets) and `work/products` were removed before commit.
