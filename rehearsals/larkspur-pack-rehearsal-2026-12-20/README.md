# Regression-pack rehearsals (2026-12-19 night, UTC)

Both ran `tools/rebuild_replay.py` in a container built from the harness image: the real build path
(`Factory._agent_build_gate_deploy`: Claude Code + Sonnet builder as OS user `builder`, the gate with 12
planted bugs, symptom-only repairs, the arbiter, the strengthening pass), with the GitHub issue/push,
deploy and RELEASES.md switched off. The examiner's checks were not rewritten: each run used a graded
run's own `checks-v1.json`, plus the Larkspur regression pack that `_write_checks` adds in a live order.
Records here: `ledger/`, `runs/gate/` (no expected values), `rebuild.out` (status lines, release,
the hand-made checks in `rehearsals/larkspur-rebuild-2026-12-20/regression_checks.json`).

| | `a6-mold-old-rules/` | `a5-mold-new-rules/` |
|---|---|---|
| Image | commit 70aae36 | commit 5c392a4 |
| Mold and checks | attempt 6's (the wrong one: no EUR 300 rule) | attempt 5's (composite 96) |
| Pack | 45 v1 checks | 50 v1 checks (outage copies, LK-19 guess) |
| Gate per attempt | 61 -> 73 -> 81 of 88 | 54 -> 68 -> 83 -> 89 -> 89 -> 90 of 90 |
| Released | after 2 repairs, 7 pack checks still failing and named (LK-4, 5, 6, 12, 13, 14, 16) | after 5 repairs, everything passing |
| Planted bugs caught | 6/12 (strengthening added 7 checks, no gain) | 4/12 -> 7/12 (12 checks added; below the bar, `weak_checks`) |
| Time / cost | ~20 min, $2.85 | ~21 min, $4.30 |

What they showed:
- With a wrong mold the pack cannot make the app right in two repairs: what remained were the mold's own
  rules (approval for anything above one meal, sent to #office-orders). The fix for that is discovery
  (the plain and known questions), not the gate. The pack-only repair count is now 4.
- With the right mold and the new builder rules, the app passes every pack check, including the LK-19 guess
  (refund the nut meal) and the payment-outage copies.
- The first build passed 54 of 90; it took all 5 repairs, and attempts 3 and 4 were both at 89/90 on the
  examiner's status checks. A refused gate ships nothing, so `HARNESS_REPAIRS` is now 7.
- The repair report was 98,065 characters and only 30,000 were sent (first rehearsal); default write answers
  are now left out of it and the limit is 60,000.
