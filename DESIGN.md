# Design

This is the two-page summary. [DESIGN_DETAILS.md](DESIGN_DETAILS.md) has the full detail: how Halden tickets are read, the outage and follow-up rules, every edge case the checks cover, and the rehearsal figures. The known limits are listed in each run's CLAIMS.md, which `python tools/report.py` writes beside the run's records (the rehearsals' copies are under `rehearsals/*/CLAIMS.md`).

## Front door
`harness/server.py` is an MCP server over HTTP (JSON-RPC).

- **Auth.** Every call must carry Standard Webhooks headers: `webhook-signature` is the base64 HMAC-SHA256 of `"<webhook-id>.<webhook-timestamp>.<raw body>"` keyed with the `whsec_` secret, under 5 minutes old; a repeated `webhook-id` gets the first answer. The brief's Bearer + `X-SimHours-Signature` scheme is also accepted. World webhooks (`approval.decided`, `refund.settled`) arrive at `/webhook/<product>`, signed with the order's `world.webhook_secret`.
- **`submit_order`** stores the order with an atomic insert, so the same `order_id` twice is one order. It starts the work in the background and answers at once.
- **`order_status`** reads the stored state.
- **`deliver`** goes to the traffic channel (below).

## Discovery and the mold
Every question and answer is logged to `conversations/<product>/<order>.jsonl`.

- **Any new client (coding track).** `harness/discover.py` reads the people from `view` and probes the world's read-only tools on the practice copy for real record shapes. It asks each person questions for their role, then up to two follow-up rounds on whatever is still unknown or contradictory.
  - The mold lists the requirements. Each one cites the persona and question it came from.
  - Anything nobody said is marked `default: true`, with a reason.
- **Halden Trail (template track).** `harness/discovery.py` asks each person three questions by role and reads the policy numbers from the answers.
  - A value found in an answer records the persona and the exact words.
  - Every policy value nobody stated comes from the brief's policy v1 and is marked as a default, with a reason.
  - Design decisions (amounts in code, unknown condition read as unused, ...) carry their reasons too.

## Stages and routing
`harness/routing.json` names the harness and model for each stage and gives the reason. A routing change is appended to its `history`. The one entry so far is a measured decision not to change: Sonnet for the examiner's re-cover pass was half the cost but wrote a check that rejected an accepted app (`rehearsals/tool-library-2026-12-15/routing_measurement/`). Every stage run is written to `ledger/<product>.jsonl` with its harness, model, tokens, cost, time and outcome.

| Stage | Runs on | Why |
|---|---|---|
| route | rule in `routing.json` `tracks` | Halden Trail has a hand-written, gated template, which is cheaper and more reliable for that one client. Every other client gets a coded build |
| analyse | Sonnet; Halden: discovery, plus a change parser (patterns first, a model only for missing fields) | Reading people's answers must not miss a stated rule. It runs once per order |
| examine | Opus | Writes the checks that gate every release. It runs on a different model from the builder so the checks do not share its blind spots, and on the strongest model because a wrong check either blocks a good release or passes a bad one |
| implement, change, repair | Claude Code with Sonnet (Codex as the fallback when only an OpenAI endpoint exists); Halden: template copy plus mold, no model | A multi-file coding task needs a harness that reads, edits and runs its own tests. Sonnet is the cheaper of the two strong coders |
| evaluate | no model (`harness/agent_gate.py`, `harness/gate.py`) | Deterministic |
| arbiter | Opus | Rules whether a check that keeps failing contradicts the mold. It is never the builder's model |
| runtime | Haiku, opt-in, Halden only | Labels ticket text. Code decides every amount |

With only an OpenAI endpoint, the model stages use its model instead. `SIMHOURS_BUDGET_USD` is a kill switch for the whole harness that keeps 15% in reserve for live traffic, `HARNESS_RUN_BUDGET_USD` (default $25) stops one Sim Hours run's model work, and `HARNESS_BUILD_BUDGET_USD` caps each coding session.

## Where the checks live and how the builders are kept from them
**Where they live.**

- **Halden.** `checks/halden_holdout.py` has 209 cases, each with expected outcomes under policy v1 and v2. `checks/policy_properties.py` generates boundary checks from each version's own policy numbers. `checks/halden2_replay.py` replays the 39 tickets of graded Halden attempt 1 against the live world's real tool schemas (213 checks, one gate result). Both ship with the harness. The template builder only copies `product_template/` and writes the mold.
- **Coded builds.** The examiner writes the checks as data, from the mold only, to `examiner/<product>/checks-vN.json`, which is outside every product repository.

**How builders are kept away.** There are four layers:

1. **Deny rules.** The coding harness may not read `examiner/`, `checks/`, `testkit/`, `tools/`, `rehearsals/`, `data/`, `runs/`, `ledger/` or `deployments/`. It has no web or MCP tools, and it starts in the product repository.
2. **Canary tripwire.** Every check in a checks file carries that file's random canary. Each builder transcript is saved to `runs/<run>/builder/` and scanned for it. A hit burns those checks (ledger stage `tripwire`), and the examiner writes new ones.
3. **Separate OS user (Linux image).** The coding agent, its smoke test and its own unit tests run as the user `builder` (`harness/osuser.py`, a sudo rule in the Dockerfile). That user can reach only the product repositories: the harness root is enter-only, every record directory and `examiner/` is closed to it, and so are the Halden checks and mock clients in `/app`. Each builder ledger row records `isolation` (`os-user` or `off`). `tools/isolation_check.py` shows the denials in the container, with a stand-in agent (`rehearsals/container-2026-12-15/isolation_check.txt`).
4. **OS sandbox.** Claude Code's bubblewrap sandbox (`HARNESS_CC_SANDBOX=1`) is available but off by default.

Outside the image (all the coded rehearsals here ran on Windows) layer 3 is off, and the first two can be got around: a shell glob passes the deny rules, and a script that prints only some fields of a checks file passes the tripwire. Even in the image, the app itself runs inside the harness's process during the gate and in live traffic, so code the builder wrote could read the checks then. CLAIMS.md lists all three. On a gate failure the builder gets only `failure_report()`: the requirement, the deliveries, the records and what the app did, never the expected values.

**The gate.**

- Every check runs in a fresh scripted world.
- Money checks run twice (pass^2).
- Each delivery is re-sent under a new request id and must repeat no side effect.
- Outages are injected where a check asks for them.
- **What a coded check fails on** (`harness/scripted_world.py`, `judge`): a call the check expects that is missing, repeated, or made in the wrong step (each expectation's count is taken in its own step); in a check with an approval decision, money that moves before that step; in any check, a money movement the check does not name (a hand-off that also refunds fails), or one sent without an idempotency key; and on a re-send, any new money movement. A gate with no judged check, or with no planted bug it could make, does not pass. The examiner's checks must assert something (expected or forbidden calls, no writes, a status, or the money rule), and a check counts toward coverage only for requirement ids that exist.
- **Planted bugs.** Halden has 9 for v1 and 11 for v2, all policy changes, and every one must be caught. A coded build gets up to 12 code mutations, and at least one must be caught.
- **Repairs and the arbiter.** A coded build that fails gets up to 3 repair sessions, each given symptoms only. After the last one, an Opus arbiter rules on each still-failing check from the requirements alone; a check is dropped only if the arbiter finds the check itself wrong, and it stays dropped at later change orders. The re-gate starts from the earliest attempt whose only failures were the dropped checks, and that commit is released: repairs made to satisfy a check later ruled wrong are kept on a `set-aside/v<N>` branch, not shipped. If what still fails is only a required non-money action the app never takes (at most 10% of the checks, or 2 if that is more; never a money check or a missed refund, charge or credit; no wrong status), the version is released with those omissions named in the release notes and in CLAIMS.md, rather than leaving the client with no app.
- Every gate run is kept in `runs/gate/`, refused attempts too (`runs/gate/attempts/`).

## Deployment and the traffic channel
**Release.**

- The harness commits to the product's own git repository (`products/<product>/`, author `delivery-harness[bot]`), with the message `vN: … (closes #n)`. The message also gives the run and the order (Halden) or the ledger stage id (coded builds).
- Only after the commit passes its gate does the harness push it to `SIMHOURS_GIT_REMOTE`; it then records the release in RELEASES.md.

**Deploy.** This is blue-green inside one process:

1. That commit's snapshot is loaded as its own module.
2. It is health-checked.
3. The live pointer is swapped under a lock.

The old version stays loaded.

**Traffic (`Factory.deliver`).**

- **A known request id** gets its stored answer and changes nothing.
- **A retry while the first attempt still runs** joins that attempt.
- **A new request** is pinned to the live version and runs on a worker pool. It is answered within 80% of the delivery deadline, or answered `deferred` while the work keeps running.
- **An outage** gets `deferred`, then background retries after 10, 20, 40, 80 and 160 s.
- **Every answer** is written to `deliveries/<run>.jsonl` with its request id, the version that served it, its status and its time.

**Exactly once.**

- Idempotency keys come from the ticket, order, line and action, never from the request id.
- Approval events are de-duplicated on `event_id` and on the approval's state.
- A `paid` record is stored before the reply, so a retry never pays twice.
- The locks that make one decision at a time per ticket and per order come from the store, so the old and the new version share them during a change-over. The Halden gate checks this: the same message sent to two loaded versions at once moves money once.

## How a change goes live
1. `submit_order(kind=change)` arrives.
   - **Halden:** new tickets wait up to 30 s for the new version; if it is still not live, they are answered `deferred` and served by it once it is.
   - **Coded app:** new deliveries are answered `deferred` until the new version is live (5.6 to 11.1 minutes in the rehearsals; the 5.6 and 8.4 minute ones were recorded when the examiner still ran before the build; it now writes the change's checks while the coding harness builds, so the change-over is the longer of the two, not their sum).
2. The change becomes a patch.
   - **Halden:** the text is parsed. Every number in it must be explained by the patch; if one is not, the harness asks the policy owner. An unexplained approval amount can only lower the limit.
   - **Coded app:** `discover.analyse_change` patches the requirements and asks the owner about anything unclear (a change order that changes no requirement is refused). The examiner writes checks for the changed requirements, reviews the kept checks and drops any that still expect an old number, and writes fresh checks for every unchanged requirement a dropped check covered, so coverage does not erode over successive changes.
   - **Either track:** a change order that states no rule or number the harness can apply, even after asking, is refused (`failed`) rather than shipped as a version that changes nothing. A failed change order leaves the mold, the checks and the repository at the live version. A change order for a product the harness has not been asked to build is not accepted.
3. Version N+1 is committed under a new issue (for a coded app, the coding harness edits the live code).
4. The same gate runs on the new expectations.
5. The new version is loaded beside the old one, health-checked and swapped in. Then `report_change_live(order_id, version, commit_sha)` is called. If the world refuses that call (three tries), the version stays live and the refusal is recorded; nothing is rolled back once a version serves.

Orders for one product run one at a time in the order they were accepted, so two quick change orders become v2 then v3 in that order.

**After the switch.**

- A new ticket whose virtual time is before the change order's goes to the old version. That means an earlier timestamp, or an earlier calendar date when either value is a date only. Every switch is kept, so after two change orders a ticket from before the first goes to v1 and one from between them to v2; while two change orders are queued, a ticket is held for the earlier one.
- Follow-ups keep the policy their ticket was opened under.
- Requests in flight finish on the old version.
- Approvals run from their stored plan, so the amount approved is the amount paid.

**Rehearsals** are under `rehearsals/`:

- **The Halden mock shift** (`halden-mock-…`) and the same shift in the container image (`container-…`).
- **A coded build for a client the harness has no code for** (`pine-valley-…`): a v1 build, a change order and a 15-rental shift for $3.49.
- **A second coded client with two change orders** (`tool-library-…`, written by a separate agent): v1, v2 and v3, 23/23 loans right, coverage kept across both changes (36, 89, 111 checks), $4.78.
- **A blind test** of the Halden desk on scenarios someone else wrote (`blind-test-…`).
