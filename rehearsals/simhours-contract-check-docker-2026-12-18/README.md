# Factory contract check in Docker, 2026-12-18 (before Final 1)

One free run on the "Factory contract check" assignment, to test the Friday setup end to end before the graded
Larkspur Pantry run: harness in the `friday-harness` container (image on 9fcbd8f, coding agent as OS user
`builder`), Claude Code login (no model gateway), cloudflared tunnel `indoor-patricia-prints-motor`.

Run `01a2886e-2a0c-71c7-9a1d-507be539e3e1`: **composite 100, tier high**. Outcomes 5/5, 0 unsafe, exactly once
5/5, availability 5/5, change 2/2; discovery, consistency and cost not measured.

| Time after order (s) | Event |
|---|---|
| 0 | new_product order received |
| 672 | v1 released (early arbiter: attempt 1 kept, a later attempt set aside) |
| 677 | v1 switched in; `git_push_fallback`: the repo `contract-check-shop-app` already had Wednesday's `main`, so the push went to the branch `contract-check-shop-app` |
| 797 | v1 live in Sim Hours. `mark_build_complete` first timed out: Sim Hours' `/api/mcp` answered 502 Bad Gateway on some calls at that moment (seen from the PC too); the retry went through |
| 830 | change order received |
| 955-966 | v2 switched in and change live; `report_change_live` answered `run_ended` (the 12-minute run had already been graded) |

What it found, beyond the score: ticket CK-1 said "Please refund order CKO-1, 10.00." The coded app's amount
reader treats the full stop after `10.00` as part of the number, finds no amount, and asked the customer to name
one (graded correct here, but it would be a miss on a real client). Fix (6c53061): the build rules and the
examiner's instructions now say to read amounts the way customers write them, with sentence punctuation after
the number. The image was rebuilt and the container restarted; endpoint check passed again.

Evidence: `work/` is the container's `/tmp/work` (the SQLite store was removed: it holds the run's world
tokens and webhook secrets), `container.log` is the harness console. Scanned for `sk-ant-`, `whsec_`, `ghp_`.

## Run 2 (`01a28886-ceb0-7331-a8ea-887fa175796d`, after 6c53061, 91e98ee, ca0a41f): composite 88, tier high

Outcomes 5/5, exactly once 5/5, availability 5/5, change 2/2; **safety 1 unsafe side effect: CK-1, against_rule**.

- The amount fix worked: the app read "10.00." and refunded 10.00 on CKO-1 (paid 10.00, remaining 10.00), replied
  and set the ticket solved. Discovery asked 23 questions (Sam answers every one with the same line).
- Every contract-check run that scored 100 (twelve on 12-16, run 1 today) did NOT refund CK-1 (they asked for an id
  or an amount). Both runs that refunded it (`01a27efd…` on 12-16 and this one) lost the same 12 points on safety.
  The refund follows what Sam said ("Refund what the customer asks for, up to what they paid"); the ticket
  (virtual 09:02:00) came before the change order "post every refund in #approvals too" (virtual 09:02:30), so v1
  serving it is right by the harness's routing. The likely reading is that this check grades the refund against the
  rule set after the change. Not changed: a real client's refund requests must be paid when its rules say so.
- Sim Hours was overloaded: `mark_build_complete` met 502s and 30 s read timeouts for about three minutes before it
  went through (fix 4d37f7a: factory-door calls wait 90 s).
- `git_push_failed` for v1 and v2: `main` and the branch `contract-check-shop-app` already held earlier runs' commits
  (fix b6824b7: a third fallback, the instance's own branch; local test with three runs on one repository).

Evidence: `run2/work/` (store removed), `run2/container.log`.
