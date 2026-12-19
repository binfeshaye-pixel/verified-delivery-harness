# Design

Two pages. [DESIGN_DETAILS.md](DESIGN_DETAILS.md) has the full detail (ticket reading, outages, every edge case the checks cover); each run's known limits are in its CLAIMS.md (`python tools/report.py`).

## Front door
`harness/server.py` is an MCP server over HTTP (JSON-RPC). Every call is checked against Standard Webhooks headers (HMAC-SHA256 of `id.timestamp.body` with the `whsec_` secret, under 5 minutes old; a repeated `webhook-id` gets its first answer). `submit_order` stores the order with an atomic insert (the same `order_id` twice is one order), starts the work in the background and answers at once; `order_status` reads the stored state; `deliver` goes to the traffic channel. World webhooks (`approval.decided`, `refund.settled`) arrive at `/webhook/<product>`, signed with the order's webhook secret.

## Discovery and the mold
Every question and answer is logged to `conversations/<product>/<order>.jsonl`.
- **Any new client** (`harness/discover.py`): reads the people from `view`, asks each person's suggested questions word for word, then role questions and up to two follow-up rounds on whatever is unknown or contradictory, and probes read-only tools on the practice copy for real record shapes. Delivery kinds always start with Factory contract v1's `ticket.created`, `approval.decided` and `schedule.<name>`.
- **Halden Trail** (`harness/discovery.py`): the same question order, reading the policy numbers from the answers.
- In the mold every requirement cites the persona and the exact words it came from; anything nobody said is `default: true` with a reason; design decisions carry their reasons.

## Stages and routing
`harness/routing.json` names the harness and model for each stage with its reason; a routing change is appended to its `history` with its measured effect. Every stage run is a row in `ledger/<product>.jsonl` (harness, model, tokens, cost, time, outcome).

| Stage | Runs on | Why |
|---|---|---|
| route | rule in `routing.json` | Halden has a hand-written, gated template (cheaper, more reliable); every other client gets a coded build |
| analyse | Sonnet | Reading answers must not miss a stated rule; runs once per order |
| examine | Opus | Writes the checks that gate every release; a different model from the builder so they do not share blind spots. Measured: Sonnet was half the cost but wrote a check that rejected an accepted app, so it stays on Opus (`rehearsals/tool-library-2026-12-15/routing_measurement/`) |
| implement, change, repair | Claude Code with Sonnet (Codex if only an OpenAI endpoint exists) | A multi-file task needs a harness that edits and runs its own tests |
| evaluate | no model (`harness/agent_gate.py`, `harness/gate.py`) | Deterministic |
| arbiter | Opus | Rules on a check that keeps failing, from the requirements alone |

`SIMHOURS_BUDGET_USD` is a kill switch that keeps a share back for live traffic (15% when deliveries call a model, else 2%); `HARNESS_RUN_BUDGET_USD` caps one run, `HARNESS_BUILD_BUDGET_USD` one coding session.

## Where the checks live and how builders are kept from them
- **Halden:** `checks/` (209 hold-out cases under policy v1 and v2, boundary checks from each policy, and a 213-check replay of real Sim Hours tickets).
- **Coded builds:** the examiner writes checks as data from the mold only, to `examiner/<product>/checks-vN.json`, outside every product repository. Each check must assert something and cites the requirement ids it covers; a release needs every requirement covered by at least one check (the arbiter may still leave a disputed requirement unjudged; each such case is listed under Gaps in CLAIMS.md).
- **Keeping builders out:** (1) deny rules: the coding agent may not read `examiner/`, `checks/`, `testkit/`, `tools/`, `rehearsals/` or any record directory, has no web or MCP tools, and starts in the product repo; (2) a canary in every check, scanned for in each saved builder transcript (a hit burns those checks); (3) in the Linux image (used for the Friday runs; the one exception is run 01a28a24's change and its repair, ledger `isolation: off` in `ledger/larkspur-pantry-app-f262e1934a.jsonl`), the agent runs as a separate OS user that can reach only the product repositories (`harness/osuser.py`, `rehearsals/container-2026-12-15/isolation_check.txt`); since 2026-12-19 a coded build is refused when that user is not set up (`harness/factory.py`, `_agent_build_gate_deploy`; `HARNESS_ALLOW_NO_ISOLATION=1` only for local tests). On a failure the builder gets symptoms only, never expected values. Where these stop holding (Windows, globs, the app running in the harness process) is in CLAIMS.md.
- **The gate:** each check runs in a fresh scripted world; money checks run twice; every delivery of a check that passed is re-sent under a new request id and must repeat no side effect; outages are injected where asked. Up to 12 planted bugs per coded build (Halden: 9 for v1, 11 for v2, all must be caught); the record of which were caught is in `runs/gate/`. A failing build gets up to `HARNESS_REPAIRS` symptom-only repairs (default 5; 3 before 892cd39, when Larkspur attempt 4 stopped at 35/40), then the arbiter. Every gate run, refused ones too, is kept.

## Deployment and the traffic channel
- **Release:** the harness commits to the product's own repository (`products/<product>/`, author `delivery-harness[bot]`, message `vN: … (closes #n)` naming the run and ledger stage, the issue in `issues/`). Only a commit that passed its gate is pushed (`SIMHOURS_GIT_REMOTE`, or one GitHub repository per product, created on first push) and confirmed with `ls-remote`; then it is written to RELEASES.md.
- **Deploy (blue-green in one process):** the commit's snapshot is loaded as its own module, health-checked, and the live pointer is swapped under a lock. The old version stays loaded.
- **Traffic (`Factory.deliver`):** a known request id gets its stored answer and changes nothing; a retry while the first attempt runs joins it; a new request is pinned to the live version and answered within 80% of the deadline, or `deferred` while the work continues; an outage gets `deferred` and background retries; while the world does not answer at all (`mcp_client.reachable`), a waiting delivery keeps waiting without using up its retries (up to 4 h), and `mark_build_complete` / `report_change_live` keep retrying for up to 2 h. Every answer is written to `deliveries/<run>.jsonl` with request id, serving version, status and time.
- **Exactly once:** idempotency keys come from the ticket, order, line and action, never the request id; approval events are de-duplicated on `event_id`; a `paid` record is stored before the reply; per-ticket locks live in the store, so old and new versions share them during a switch.

## How a change goes live
1. `submit_order(kind=change)` arrives; new deliveries for that product are answered `deferred` until the new version is live, then served by it (at most 15 minutes; after that the live version serves them). A follow-up on a ticket or booking already answered is not held: it stays on the version that answered it.
2. The change becomes a patch: Halden parses the text (every number must be explained, or the owner is asked); a coded app's requirements are patched by `discover.analyse_change`, asking the owner about anything unclear; what is still unconfirmed after asking is recorded with the release rather than blocking it. A change that applies nothing is refused, leaving the live version untouched.
3. In parallel, the coding agent edits the live code under a new issue, and the examiner writes checks for the changed requirements (6 per changed requirement + 2), drops kept checks that expect an old number, and tops up only requirements left with no check.
4. The same gate runs; the new version is loaded beside the old, health-checked, swapped in, and `report_change_live` is called.
5. After the switch, a request opened before the change is served by the version that was live then; follow-ups keep their ticket's policy; approvals pay their stored plan.

Measured change-over on the same local client: 662 s (2026-12-15), 351 s, then 176 s after the sizing and top-up fixes (`rehearsals/friday-prep-2026-12-16/`). On Friday's client in Sim Hours (Larkspur Pantry, from the ledger): 468 s on 2026-12-18 and 553 s on 2026-12-19 from the change order to the switch (the 2026-12-18 order's ledger runs to 746 s because its change-live report then failed in the Sim Hours outage; the code of that day released held tickets only then, at 18:24:47, so new tickets were held from 18:12:34 to 18:24:45, past the 18:20:09 switch; since 589ed5e the hold ends at the switch). During the 2026-12-19 switch window 44 new tickets dated after the change were held and all 44 were then decided by v2, 302 to 1,310 s (median 986 s) after their first `deferred` answer: the hold lasts the build, and v2 then worked through the held tickets until 11:55:51 (computed from `deliveries/01a28de5-9eaa-7024-89a7-f24c3bde8d1e.jsonl`, first record to first non-deferred record per held id); the change analysis takes the world's virtual time, never the real date.
