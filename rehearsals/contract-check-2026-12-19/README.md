# Contract check of 2026-12-19 (run 01a28daf): records lost

Sim Hours run `01a28daf-9e2d-74fc-8956-872c5b94ae5f`, scenario `factory-contract-check`, 2026-12-19 09:43:46 to
09:58:44 UTC, composite 88, tier high (`rehearsals/simhours_endpoint_runs_2026-12-19.json`). It was the practice
contract check run in the `friday-harness` container before graded Larkspur attempt 3; it is not a graded run.

**What is missing.** Its ledger, deliveries, conversation, gate records and builder transcripts were in the
container's working folder (`/tmp/work`). At 10:16 UTC the container was removed and recreated to load a fix before
attempt 3, and that folder was not copied out first. So this run has no file in `ledger/`, `deliveries/`,
`conversations/` or `runs/gate/`, and no row in RELEASES.md. Its cost, delivery times and gate results are not known
and are not quoted anywhere.

**What survives.** The harness's four commits in the product repository `contract-check-shop-app`, branch
`contract-check-shop-app-94ae5ff3e3` (product `contract-check-shop-app-94ae5ff3e3`), each naming its issue, run and
the ledger row it was written for (`commits.txt`, copied with `git log` from a mirror of that repository). Their
`mold.json` is the mold of that run. The ledger rows they name no longer exist.

The 88 is Sim Hours' own score, copied from its list of runs; the harness did not compute it.
