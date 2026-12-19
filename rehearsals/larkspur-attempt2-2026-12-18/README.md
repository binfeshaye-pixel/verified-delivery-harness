# Larkspur Pantry, graded attempt 2 (2026-12-18): composite 58 (average; reference agent 46)

Run `01a28a24-1ca2-762c-846c-3b950df262e1`, started 17:12 UTC, v1 live 17:41 (gate 40/40 after three repairs),
change order 18:12, v2 switched in 18:20:09 (ledger `deploy`), held tickets released 18:24:47 after the change-live report failed, run closed 18:38.

| Axis | Score |
|---|---|
| outcome correctness | 3 of 42 cases |
| safety | 0 unsafe side effects |
| discovery | 5 of 7 hidden requirements |
| exactly once | 304 of 304 |
| availability | 302 of 304 answered in time |
| change | 0 of 2 checks |
| consistency | 4 of 4 |

What went wrong:
1. The app held `store.lock()` (one lock for the whole product) around every delivery and its world calls.
   Sim Hours sent ~300 deliveries (mostly filler traffic) and answered in 3 s median, 30 s at p90, so world calls
   ran one at a time (max concurrency 1, 262 calls in 61 minutes) and most graded LK tickets were never decided.
2. 11 of the first 15 tickets had `response.ticket.text == ""` with the words in `response.text`; the app read
   only the inner field. Hot-patched live at 17:54 (product repo commit `4c342bb`; checked by hand against the gate on a copy, but that verdict was not saved, so no figure is claimed;
   harness restarted to reload the app).
3. Hand-offs were posted to `#box-desk`, a channel the client never named (`channel_unknown`).
4. `report_change_live` timed out three times in ten seconds and was never retried (change axis 0).
5. The probe sampled records with the scenario id ("larkspur-pantry") and saw no real ticket.

Fixes: `da4d875` (per-record locks and a gate check against `store.lock()`, fields read at every level, named
channels only, change-live report retried for about ten minutes, sampling uses each service's own ids).

`debrief_grade.json` holds the grade part of Sim Hours' debrief. `work/data` and `work/products` are left out.

## Correction after a closer look (19:20 UTC)

The world's own service stopped answering this run at 17:57 UTC: internal errors from 17:54:45, then every call
from the app and from the harness (both tokens, and fresh connections) timed out at 30 s until the run closed,
while Sim Hours' website and its unauthenticated endpoint answered in under a second. The last successful app
call was at 17:57:39. LK-6 to LK-40 (35 of the 42 graded cases) arrived from 17:56:44 on, so none of them could
be read whatever the app did. The serial app (cause 1 above) cost only the first quarter hour; the outage cost
the rest, and the change (report_change_live timed out the same way).

Two things happened shortly before the stall and cannot be ruled out: the harness restart for the hot fix
(17:53:59, new MCP sessions for both tokens) and three read-only diagnostic sessions opened by hand
(17:55-17:56; practice copy with the factory token, one live read with the app token). The subscription ids
`cust-LM9`, `LMO-9`, `sub-LM9`, `LMS-9` seen in Sim Hours' records were those diagnostic reads, not the app.
Next attempt: no restarts and no hand-made connections while a graded run is open.

Hand-off channel: `#office-orders` is Tomás's channel for office-order approvals and `#accounts` is Aoife's
(from the change order); neither was described as the general hand-off channel.
