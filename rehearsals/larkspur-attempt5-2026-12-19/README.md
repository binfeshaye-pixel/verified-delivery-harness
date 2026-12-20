# Larkspur Pantry, graded attempt 5 (2026-12-19)

- Run `01a28f5c-5350-7451-989d-64d91aafa6c0`, started 17:32:02 UTC, closed 18:58:44 UTC. Harness image built from
  commit c3343d0 (no longer on a branch: commit messages were edited on 2026-12-19; `ca4f2de` has the identical
  file tree) with the GitHub App signer (container `friday-harness`, isolation on). Score: **96 (high)**
  (`endpoint_runs_entry.json`). Not marked final at the time; the student submitted it as final on 2026-12-20 (`final1_grade_page_2026-12-20.md`). `run_debrief` answered `internal` until about 21:40 UTC; the grade is now in
  `debrief_grade.json`: only LK-19 and LK-21 were wrong, and discovery requirement 7 was not disclosed.
- Discovery 56 questions (`work/conversations/`). v1: gate 14 -> 24 -> 33 -> 39 -> 40/40 (4 repairs), live 18:03 UTC,
  4/12 planted bugs caught. Change `larkspur-change-1` arrived 18:34 UTC; v2 gate 42/44 -> 44/44, live 18:42 UTC;
  `report_change_live` accepted 18:55:42 after 773 s of Sim Hours `internal` errors.
- GitHub App: repository `verified-delivery-products/larkspur-pantry-app` (branch `larkspur-pantry-app-afa6c032be`,
  tags `-v1`, `-v2`), issues #5 (order) and #6 (change) opened when planned and closed with the commit
  (`container.log`, events `github_issue_opened`, `github_issue_closed`, `git_tag_pushed`).
- Sim Hours had world errors at 18:06 and 18:08 and again 18:33-18:47 (113 world calls with an error in `work/runs/01a28f5c-5350-7451-989d-64d91aafa6c0/world_app.jsonl`); the harness waited and
  re-sent deliveries (`world_outage_wait`, `delivery_retry`).
- 411 delivery records: 341 `handled`, 70 `deferred` (`work/deliveries/`). Counted by request id (each id's last record), that is 343 request ids, 339 handled (RESULTS.md, CLAIMS.md).

`work/data` (SQLite with world tokens and webhook secrets), `work/products` and `work/deployments` were not copied.
