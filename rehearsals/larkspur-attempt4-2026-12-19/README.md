# Larkspur Pantry, graded attempt 4 (2026-12-19)

- Run `01a28e8d-b098-738e-ba4f-bf775a346f49`, started 13:46:20 UTC, harness code 0f3f631 (image friday-next).
  Ended by us; closed 14:20:33 UTC (`endpoint_runs_entry.json`) (`endpoint_run_end`, reason "abandoned"): composite **13 (non_existent)** (`run_end_grade.json`, the tool's answer verbatim).
  Discovery 6 of 7 hidden requirements; every other axis "phase acceptance not reached".
- Discovery: 56 questions, 18 requirements (7 defaults). The new probe searched the practice copy
  (`helpdesk_search` "pause", "cancel", "change"): it holds no tickets, so no real order was sampled.
- Examiner: 40 checks (16 money). Gate v1: 17/40 -> 25 -> 31 -> 35/40, then refused after 3 repairs
  (`order_failed`: failing C10, C28, C29, C30, C39). No version went live, `mark_build_complete` never called.

## Why the repairs could not fix it

Replaying the failing checks on the last app copy (`work/deployments/.../v1`):
C10, C28, C29, C30 (hand a ticket to a person, move nothing) failed with
`expected no money/state writes, got ['teamchat_post']`: the app posted in team chat on every hand-off. The repair
report turned that into "the app changed state although the requirement says it should not act here", so the
builder never learned which call was wrong. C39 failed on the delivery at which each reply was sent.

Fixed afterwards: the repair symptom names the call the app made ("it called ['teamchat_post']") and says a reply
at the wrong delivery is at the wrong delivery; `HARNESS_REPAIRS` default 3 -> 5.

`work/data` and `work/products` were removed before commit.
