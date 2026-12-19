# Larkspur Pantry, graded attempt 6 (2026-12-19)

- Run `01a28feb-514f-73b3-b658-ddcedb903ea7`, started 20:08:13 UTC, closed 21:14:58 UTC. Harness image built from
  commit 9576528 (container `friday-harness`, isolation on, `HARNESS_STRENGTHEN_CHANGES=0`). Score: **80
  (above_average)** (`endpoint_runs_entry.json`), below attempt 5's 96. Not marked final. The official grade is in `debrief_grade.json`:
  outcome_correctness 24 of 42 (18 LK tickets wrong), discovery 5 of 7 (requirements 4 and 7 not disclosed), change
  73%, safety, exactly_once, availability and consistency 100%.
- Discovery: 56 questions, 16 requirements, 8 defaults, none from the source audit (`work/conversations/`,
  `work/molds/`). The accounts person gave stock replies to the boundary questions (49.99 / 50.00 / 50.01), so the
  EUR 300 approval limit was never stated. The default R10 sent anything above one meal for approval.
- v1: gate 16 -> 28 -> 37 -> 40/40 (3 repairs), 7/12 planted bugs caught. The strengthening pass raised that to
  9/12 with 3 added checks, live 20:34 UTC. Change `larkspur-change-1` (R1, R4, R5) arrived 20:51 UTC; the v2 gate
  went 36/39 -> 39/39 with 6/12 caught, live 20:57:22 UTC.
- What went wrong (`work/runs/01a28feb-.../world_app.jsonl`): one missing meal (12.50) went for approval as 50.00
  (LK-10, LK-15, LK-26..28 on v1; LK-24, LK-29..35 on v2), LK-6 was paid 57.00 for "2 x 9.50", LK-5 (300.01, box
  never arrived) asked the customer, and LK-16 was not merged. The gate passed all of it, because its checks came
  from the same mold.
- The fix: `checks/packs/larkspur-pantry.json`, made by `tools/make_replay_pack.py` from attempt 5's world log.
  Played against this run's apps (`tools/regression_pack_check.py`), v1 fails 12 of 46 checks and v2 fails 9 of 32
  (the pack as made on 2026-12-19). The pack now holds 84 checks (50 + 34 tickets, 5 outage copies, 1 guess): v1
  fails 15 of 50 and v2 10 of 34, and attempt 5's apps pass all 78 ticket checks and fail the 5 outage copies and
  the guess (`rehearsals/larkspur-pack-rehearsal-2026-12-20/pack_check_with_apps.txt`).
- The packing report: Sim Hours sent `{"job": "packing_report", "week": "2026-W10"}`, and this run's app filed
  W11 (builder rule 16 at 9576528). The rule now files the week the payload names.
- GitHub App: branch `larkspur-pantry-app-903ea7a316`, tags `-v1`/`-v2`, issues #7 and #8 (`container.log`).
- 401 deliveries: 342 handled, 59 deferred (`work/deliveries/`).

`work/data` (SQLite with world tokens and webhook secrets), `work/products` and `work/deployments` were not copied.
