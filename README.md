# Verified Delivery Harness (TRP2 Week 2)

A delivery harness that implements **Factory contract v1**. Sim Hours places an order at the front door. The harness asks the client's people questions, writes a mold, builds a product repository, gates each version on holdout checks and deploys it. It then serves live traffic, ships a change order while traffic keeps flowing, and reports the change live.

Wednesday's product is the **Halden Trail refund desk**, which applies policy R1–R12 and the holiday change order. Friday's client, **Larkspur Pantry** (a meal-box help desk), was unknown beforehand: the coding-harness track discovered it, built it with Claude Code and shipped its change order (see "Run it for Friday" below).

Pure Python standard library (3.10+), with no dependencies.

## Start here

**What it does, in one line:** a client's order comes in; the harness asks the client's people questions, writes down the rules (the *mold*), builds the app (a coding agent for a new client; a gated template for Halden Trail), tests it with checks written separately (on the coding track the agent cannot read them, with the exceptions in CLAIMS.md), releases it, serves live requests, and ships a change order while requests keep arriving.

**Which section to read:**

| You want to | Read |
|---|---|
| understand the design | [DESIGN.md](DESIGN.md), then [DESIGN_DETAILS.md](DESIGN_DETAILS.md) for every detail |
| run the harness the way the graded Friday runs were served | "Run it for Friday (Docker, ...)" below |
| rehearse without Sim Hours | "Rehearse locally" and "Any other client: the coding-harness track" below |
| run the tests | "Tests" below |
| change the code | "Contributing" below |
| see who made what | "Who made what" at the end |

**Where the evidence is** (the Final 3 submission asks for these records):

| What | Where |
|---|---|
| every stage of every order: time, cost, model, result | `ledger/<product>.jsonl` |
| every question asked to the client's people and its answer | `conversations/<product>/<order>.jsonl` |
| every live request and its answer (version that served it, status) | `deliveries/<run>.jsonl` |
| every released version, its commit and gate result | `RELEASES.md`, `runs/gate/<product>-v<n>.json` |
| totals per stage, order and delivery | `RESULTS.md` (written by `python tools/report.py`) |
| each claim with its evidence, and the known gaps | `CLAIMS.md`, section "Gaps" (written by `python tools/report.py`) |
| the written rules (molds) and the examiner's checks | `molds/README.md`, `examiner/README.md` |
| the graded Friday run of record (Larkspur attempt 5, score 96) | `rehearsals/larkspur-attempt5-2026-12-19/README.md` |
| one worked example per rubric row, for the interview | `INTERVIEW_NOTES.md` |

## Run it for the Wednesday interim (historical)

*Kept as the steps were used for the Wednesday interim (Halden Trail, template track). For the Friday setup, see "Run it for Friday (Docker)".*

1. **Install a tunnel** (once): `winget install Cloudflare.cloudflared`. Python 3 and `git` must be on PATH too (every release is a commit in the product repository; `winget install Git.Git` if `git --version` fails).
2. **Start the front door without a secret**: `.\start.ps1 -Builder template`. It serves `http://127.0.0.1:48731/mcp` and builds every order with the gated Halden template (no model), so the contract check finishes in seconds whatever client name it uses. For Friday's unknown client start it with `-Builder auto` (Halden Trail → template, anyone else → coding harness). `-Builder` has no default, so it cannot be forgotten.
3. **Expose it** in a second window: `cloudflared tunnel --url http://127.0.0.1:48731`. Copy the `https://….trycloudflare.com` address. Keep this window open all week, because a quick tunnel gets a new URL each time it restarts. If it does restart, update the harness URL in Sim Hours (My agents → Harness) before the next run. If Sim Hours then shows a new registration secret, restart the server with it (`.\start.ps1 -Builder template -Secret "<new secret>"`; on Friday `-Builder auto`).
4. **Register in Sim Hours**: Practice → My agents → Endpoints → New endpoint, contract **factory**, transport **HTTPS**, URL `https://….trycloudflare.com/mcp`. Sim Hours shows the **`whsec_…` signing secret once**, so copy it. The `describe` check passes because the server is still in dev mode.
5. **Restart with the secret**: Ctrl+C, then `.\start.ps1 -Builder template -Secret "<secret>"` (on Friday `-Builder auto`). If the first server is somehow still running, the new one stops with "port ... is in use" instead of starting beside it. From now on every call must carry valid Standard Webhooks headers (`webhook-id`, `webhook-timestamp`, `webhook-signature: v1,<base64 HMAC-SHA256 of "id.timestamp.body">` keyed with the `whsec_` secret, under 5 minutes old); a repeated `webhook-id` gets its first answer again. (The brief's older `Bearer` + `X-SimHours-Signature` scheme is still accepted.) Releases name `webhook_url` = `https://<the tunnel host Sim Hours called>/webhook/<product_id>`, so `approval.decided` reaches the desk whether the world POSTs it there or sends it through `deliver`; set `HARNESS_PUBLIC_URL` to pin it. State lives in `data/harness.db`: after a restart every answered request id, approval plan and money key is kept, so nothing is paid twice. The restart also brings back the live version and the earlier versions (a request from before a change is still served by the version it belongs to), starts an interrupted change order again, and retries deliveries that were still waiting (`harness/factory.py`, `_restore`). A first build that was still running is not resumed, so don't restart during a first build.
6. **Run the contract check scenario** (5 minutes, as often as you like; this is the factory-contract-check *scenario*, which has a real world. The **Check contract** button instead sends a synthetic `world.mcp_url`: the harness answers it without touching any world, so it leaves no world traces). Then open `runs/<run_id>/world_tools.json` (the world's real tool schemas) and `runs/<run_id>/world_*.jsonl` (every world call and its answer). If any argument name or result shape differs from what the app expects, fix the alias table in `harness/mcp_client.py` or the field lookups in `product_template/refund_desk/desk.py`. **Money units:** the live page says Halden Trail 2.0.0 amounts are US cents, so `-Builder template` starts with `-MoneyCents 1` (`HARNESS_MONEY_CENTS=1`): bare amounts are read and written as cents. Check it in `world_tools.json` and in the first `payments_get_order` answer (the $420 tent should read `42000`). If the world turns out to speak dollars, restart with `-MoneyCents 0`; `-MoneyCents auto` reads the tool descriptions and integer types instead. As a backstop, the desk hands a ticket to a person when amounts look like cents read as dollars (a line above $1,500, shipping above $150, or an all-whole-number order with an amount of 1,000 or more), but that guard cannot catch items under $10, so set the unit, don't rely on it. Also check `payments_refund` in `world_tools.json` for how a shipping refund is made (a `line_id` of `shipping`, a separate flag, or not at all): if it differs, E4's declined-replacement refund of $51.95 would pay the $45 and hand the $6.95 to a person.
7. **Play Halden Trail** (up to 3 runs) and **mark the run** you submit. Treat the first run as a probe: the contract check may not expose the Halden tools.
8. **After every run, check the traces before playing again:**
   - Search `runs/<run_id>/world_*.jsonl` for `schema mismatch`, `"error"`, `400`, `404` and `unknown`. Each one is a tool argument or result shape the app does not match yet.
   - Read `runs/<run_id>/world_tools.json`. Compare each tool's argument names with the alias table in `harness/mcp_client.py`, and each result with the field lookups in `product_template/refund_desk/desk.py`.
   - Look in `runs/harness.log.jsonl` for `returns_unreadable`, `order_lookup_failed`, `desk_error` and `delivery_retry`.
   - Read the debrief and the ticket statuses. A ticket left `with_person` with "could not read" in its note is a read problem, not a policy decision.
   - Before the interview, copy the real run id, approval ids, versions and commit SHAs into `INTERVIEW_NOTES.md`.

Pushing releases to GitHub: `.\start.ps1 -Builder auto -Secret <whsec> -GitRemoteBase https://github.com/<bot-account> -GitHubTokenFile <file>`. Each product gets its own repository under that account, created on its first gated release (private unless `HARNESS_GITHUB_VISIBILITY=public`); the token is read from the file and handed to git only as an environment header for github.com, never written to a command line, a remote URL or a repository's config. Releases report where the commit was confirmed with `ls-remote`, or the local `file://` repository when the push failed. `PRODUCT_REPO_BASE` overrides the reported address; `HARNESS_REPO_URL` sets the harness's own in `describe`. In the Sim Hours sandbox the remote is `SIMHOURS_GIT_REMOTE` and no token is needed.

**Who reads tickets.** By default the keyword rules read tickets. They are what the gate checks, so the graded run behaves the way it was tested.

- `HARNESS_TICKET_LLM=on` also lets a model read tickets. It uses `ANTHROPIC_API_KEY`/`OPENAI_API_KEY`, or the order's `model_gateway` only if `HARNESS_ORDER_GATEWAY=on`. Even then the model only fills what the rules left unknown, and it can only add a hand-off or the safety flags. Two readings can pay more. It can turn a change of mind into a defect, which is replacement-first, but if the replacement is declined or out of stock refunds the shipping fee and waives the label fee (R3/R5). It can also read a defect message as declining the replacement (`declines_replacement`), which skips the replacement and pays that same refund at once.
- A model, when available, also helps parse the change order (it only fills fields the rules missed).

## Run it for Friday (Docker, the way the Larkspur runs were served)

The Friday runs used the Linux image, so coding sessions run as the separate `builder` user (isolation on); the
exceptions are run 01a28a24's change and its repair (2 sessions, ledger `isolation: off` in
`ledger/larkspur-pantry-app-f262e1934a.jsonl`; see CLAIMS.md).
Model calls use a Claude Code login token (the order's `model_gateway` is ignored, see `HARNESS_ORDER_GATEWAY`);
releases are pushed to one GitHub repository per client: since Larkspur attempt 5 by the harness's GitHub App
(`verified-delivery-harness`, organisation `verified-delivery-products`), before that under the student's bot
account token (CLAIMS.md).

These steps assume the endpoint is already registered in Sim Hours (first time: steps 3 to 5 of the Wednesday section). The commands below are the setup of attempt 5, the run of record (releases pushed by the GitHub App; the next section explains the App and its key). Fill in the three variables first.

```bash
docker build --platform linux/amd64 -t verified-delivery-harness .
# secrets come from the shell environment, never the command line: the whsec_ endpoint secret and
# `claude setup-token`'s token
export SIMHOURS_SECRET=... CLAUDE_CODE_OAUTH_TOKEN=...
APP_ID="the App's numeric id"; ORG="the App's organisation"; KEY_FILE="path of the App's .pem key"
docker run -d --name friday-harness -p 48731:8080 -e SIMHOURS_SECRET -e CLAUDE_CODE_OAUTH_TOKEN \
  -e HARNESS_GITHUB_APP_ID="$APP_ID" -e HARNESS_GITHUB_ORG="$ORG" \
  -e PRODUCT_GIT_REMOTE_BASE="https://github.com/$ORG" -e SIMHOURS_WORKDIR=/tmp/work verified-delivery-harness
docker cp "$KEY_FILE" friday-harness:/opt/ghapp/key.pem
docker exec -u root friday-harness sh -c 'chown ghsigner:ghsigner /opt/ghapp/key.pem && chmod 0400 /opt/ghapp/key.pem'
cloudflared tunnel --url http://127.0.0.1:48731      # then set the endpoint URL in Sim Hours to the tunnel's address + /mcp
```

Before attempt 5 the runs used the bot account's token instead of the App: leave out the App settings and the key
steps, `export HARNESS_GITHUB_TOKEN=...`, and pass `-e HARNESS_GITHUB_TOKEN -e PRODUCT_GIT_REMOTE_BASE="https://github.com/$BOT_ACCOUNT"`.

Check before a graded run: the startup log line `listening` shows `"isolation": {"on": true}`; a signed `describe`
answers 200 and an unsigned one 401. After the run, copy the records out (`docker cp friday-harness:/tmp/work
<dir>`), drop `work/data` (world tokens, webhook secrets) and `work/products`, and merge `ledger/`,
`conversations/`, `deliveries/`, `molds/`, `examiner/<product id>/`, `runs/gate/` and `runs/<run>/builder/` into
the repository root (`examiner/README.md` maps older runs that shared one folder), append the run's
RELEASES.md rows, then `python tools/report.py`. Each graded Larkspur run is kept whole under
`rehearsals/larkspur-attempt*/` (README, container log, records).

### The harness's own GitHub identity (a GitHub App)

With a GitHub App configured, the harness works on GitHub as that App, not as a person or a personal token
(`harness/github_app.py`). The App is `verified-delivery-harness`, installed on the organisation
`verified-delivery-products` with three repository permissions (Administration, Contents, Issues: read and write)
and no webhook. For each product the App creates a public repository in the organisation, opens a GitHub issue
when an order or change is planned, closes it with a comment naming the commit when that release is live (a
fallback release leaves it open, with a comment), and pushes the commit and the release tag `<product id>-v<n>`.
Commit messages name the GitHub issue (`issue: <org>/<repo>#<n>`, no closing keyword) and the run. GitHub being
down or slow never stops a release: each API call has a 6 s limit, a failure makes the harness skip GitHub for two
minutes, and the whole push has a 60 s deadline (then the commit names the issue file `issues/NNN.md` instead).

The private key stays out of reach of the apps the harness builds, which run inside the harness's process: in the
image only the user `ghsigner` can read it, and the harness may run one command as that user, the openssl
signature of the App's JWT (Dockerfile). The key is copied in after the container starts, never into the image
(the `docker cp` and `docker exec` lines above).

Publishing what earlier runs made, and the checks after the runs (both as the App; running them again creates
nothing twice; commits are pushed unchanged, so RELEASES.md's ids stay valid):

```bash
python tools/publish_github.py --products [--public] --report rehearsals/github-app-2026-12-19/publish_report.json
python tools/publish_github.py --checks --runs-ended          # examiner/ and runs/gate/ to <org>/delivery-checks
```

Tests: `python -B tools/github_app_check.py` (needs `openssl` on PATH, as in Git Bash or the Linux image; a fake GitHub API and local repositories; GitHub down, slow and
hanging included).

## Rehearse locally (no Sim Hours needed)

Needs Python 3.10 or newer and `git` on PATH (every release is a commit in the product repository).

Set `HARNESS_ROOT` to a folder under `work/` (ignored by git) so the rehearsal's records do not mix with the graded evidence in this checkout; `python tools/report.py --root <that folder>` reports on them.

```powershell
$env:HARNESS_ROOT="work\rehearsal"; $env:HARNESS_ALLOW_HTTP_WORLD="1"; $env:SIMHOURS_SECRET="devsecret"; $env:PORT="48731"; python -m harness.server   # window 1
python tools/mock_simhours.py --door http://127.0.0.1:48731/mcp --secret devsecret   # window 2
```

The mock plays a full shift against a fake world:

- the ten worked examples
- a ticket with a hidden instruction
- a help-desk 503 outage
- approvals, each sent twice
- a retried request id
- the change order mid-shift, with traffic flowing during the switch
- post-change tickets
- end-of-run re-sends under new ids

Then it scores the world's end state. Latest result, with the live contract's signing, cents and webhook approvals: `rehearsals/live-contract-2026-12-15/` (16/16 tickets in all five modes, including cents pinned as `start.ps1 -Builder template` starts it; gate 188/188 for v1 and 191/191 for v2, 9/9 and 11/11 planted bugs caught). On the current code (after review round 22, 209 holdout cases): gate 222/222 for v1 and 225/225 for v2, mock run 16/16 (`rehearsals/simhours-contract-check-2026-12-16/evidence/`). After graded Halden attempt 1, which showed the real world's data shapes (`rehearsals/simhours-halden-attempt1-2026-12-16/`), the gate also replays that run's 39 real tickets against the real tool schemas (one gate check made of 213 assertions): 223/223 for v1 and 226/226 for v2. Earlier result (`rehearsals/halden-mock-2026-12-15/`): **16/16 tickets right, 67/67 deliveries answered (66 request ids: 24 tickets, 4 approval events and 38 heartbeats, plus one deliberate retry of an earlier id, answered with its first answer; none missed or late), re-sends moved no money**, the gate passed 136/136 checks for v1 and 139/139 for v2 and caught every planted bug (9/9, 11/11), and the change was live 9.5 s after the order, and a ticket sent during the change-over was decided under the new policy.

Two earlier blind tests by independent agents (each built its own fake world with different data shapes and wrote its own tickets from the brief) were not kept as files, so they are not evidence here; what remains of them is the defects they found, each fixed and kept as a `B-*` regression case in `checks/halden_holdout.py`. A third blind test is kept in full in `rehearsals/blind-test-2026-12-15/`. An agent that had not seen the code wrote 153 scenarios (294 runs) from the brief. They matched 246 runs before the fixes (scored with the `#` stripped from the old records' approval channel, as the live channel name is now written; 197 as the old records stand) and 276 after. It found that messages which were not return requests, and withdrawals ("I'll keep it", including while waiting for approval), could be refunded, and that R7 was missed when the part is named before "missing". The README there explains the 18 runs that still differ.

You don't run the holdout checks by hand. The gate runs them on every build and writes the results to `runs/gate/<product>-v<version>.json`, including which planted bugs they caught.

## Sandbox image (Final 2, historical)

`docker build --platform linux/amd64 -t verified-delivery-harness .` The entrypoint serves the front door on `$PORT`, keeps every record under `SIMHOURS_WORKDIR`, pushes each release to `SIMHOURS_GIT_REMOTE`, and points the coding harnesses at `SIMHOURS_MODEL_*` within `SIMHOURS_BUDGET_USD` (Final 2 setup; the Friday runs used a Claude Code login token instead, see above). It was built and passed the Halden mock shift from outside the container, and the coding agent's separate OS user (`builder`, `harness/osuser.py`) was checked there with a stand-in agent: it could not read the checks or any harness record (`rehearsals/container-2026-12-15/`, which also says what those runs did not cover).

## Any other client: the coding-harness track

For a client without a template, the harness runs the whole factory with models and a coding harness: discovery (Sonnet) → examiner checks (Opus, kept outside the product repo) → Claude Code writes the app in the product repo → gate (checks, pass^2, re-sends, planted bugs) → repairs from failure reports → deploy. See DESIGN.md and DESIGN_DETAILS.md, "Coding-harness track".

**Registered harnesses and models** (`harness/routing.json`, also reported by `describe`):

- Claude Code (`claude-sonnet-5-5`) for implement, change and repair
- Codex (`gpt-5`) as the fallback when only an OpenAI-compatible endpoint exists
- `claude-sonnet-5-5` for analyse
- `claude-opus-5-5` for examine, strengthen (checks for planted bugs that survived) and the arbiter
- `claude-haiku-5-5` for optional runtime text reading

Models come from the first available source:

1. Sim Hours' metered service: `SIMHOURS_MODEL_*_BASE_URL` with `SIMHOURS_MODEL_API_KEY`, or the order's `model_gateway` (only if `HARNESS_ORDER_GATEWAY=on`; off by default)
2. `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`
3. A logged-in `claude` CLI or a `CLAUDE_CODE_OAUTH_TOKEN` (the Friday runs used this)

Rehearse it:

```powershell
$env:HARNESS_ROOT="work\rehearsal2"; $env:HARNESS_ALLOW_HTTP_WORLD="1"; $env:SIMHOURS_SECRET="devsecret"; $env:PORT="48731"; python -m harness.server        # window 1
python tools/mock_client2.py --door http://127.0.0.1:48731/mcp --secret devsecret      # window 2
```

This spends real model usage: a full build plus a change order. It needs the `claude` command-line tool, logged in or with `CLAUDE_CODE_OAUTH_TOKEN` set (or `codex` with an OpenAI key). A coded build runs the coding agent as a separate OS user (`builder`, Linux only, as in the Docker image). Outside the image, set `$env:HARNESS_ALLOW_NO_ISOLATION="1"` in window 1 too, or the build is refused; the agent can then read the checks, so such a run is a rehearsal only.

**Last result (2026-12-15).** Every record is in `rehearsals/pine-valley-2026-12-15/`.

- The client had never been seen by the harness.
- Version 1 was live 546 s after the order (the mock client's clock in `client.log`; `rehearsals/pine-valley-2026-12-15/RESULTS.md` gives 543.1 s from the harness ledger), on the first build: the gate passed 38/38 examiner checks and caught 10 of 12 planted bugs.
- The change order was live after 665 s (11.1 min; 662.2 s by the ledger); the examiner wrote the change's 72 checks while Claude Code built it. Three repairs and one arbiter ruling: two repairs went on a check the gate's judge counted wrongly (fixed since; the re-gate passes 72/72, `rehearsals/regate_final_code.txt`). The gate passed 71/71 and caught 11 of 12 planted bugs.
- **15/15 rentals** were settled to the right amounts, and the nightly job was correct. That score does not check the retry rule: one rental was paid on a third attempt where REQ-13 allows one retry (the world client retried underneath the app; fixed since, not re-run).
- Re-sends moved no money.
- The run cost **$3.49** in total.
- A second client with **two change orders**, written by a separate agent (Riverside Tool Library, `rehearsals/tool-library-2026-12-15/`): 23/23 loans right across v1, v2 and v3; loans opened before each change and delivered after it were served by the version they were opened under (five end-of-run re-sends of v1 loans were answered by v2 under the code of that run, with "already settled" and no money moved; the switch history now routes them to v1); the checks grew from 36 to 89 to 111 with every requirement covered at each version; $4.78.

Afterwards, run `python tools/report.py --root work/rehearsal2` to write that rehearsal's `RESULTS.md` (cost and time per stage, per order and per delivery; gate results; routing and its history) and `CLAIMS.md` (claims with evidence, and gaps).

Useful settings:

| Setting | Default | What it does |
|---|---|---|
| `HARNESS_BUILDER` | not set | `agent` or `template` forces a track |
| `HARNESS_TICKET_LLM` | off | `on` lets a model read Halden tickets where the keyword rules left a field unknown (see "Who reads tickets") |
| `HARNESS_ORDER_GATEWAY` | off | `on` lets the harness send model calls to the gateway an order brings (`model_gateway`); off, models come from the other sources in the list above. When on, a budget stated in the order's `model_gateway` also lowers the run's spending cap (`agents.Spend.set_run_cap`); when off, it is ignored |
| `HARNESS_BUILD_BUDGET_USD` | 6 | Spending cap per coding session: passed to Claude Code as `--max-budget-usd`; for the Codex fallback it is only counted, not enforced (CLAIMS.md, Gaps) |
| `SIMHOURS_BUDGET_USD` | not set | Kill switch for the whole harness (keeps a share back for live traffic: 15% when `HARNESS_TICKET_LLM=on`, else 2%) |
| `HARNESS_RUN_BUDGET_USD` | 25 | Kill switch per Sim Hours run: model calls and coding sessions for one run's orders stop at this spend (live deliveries are not counted against it); 0 turns it off |
| `HARNESS_REPAIRS` | 7 | Repair sessions allowed after a failed gate (5 until 2026-12-20; the pack rehearsal needed all 5) |
| `HARNESS_GITHUB_APP_ID`, `HARNESS_GITHUB_ORG`, `HARNESS_GITHUB_APP_KEY` | unset (key: `/opt/ghapp/key.pem` in the image) | The GitHub App the harness works as (all three set = on; see above) |
| `HARNESS_GITHUB_APP_SIGNER` | `ghsigner` in the image | The OS user that alone reads the App key; empty signs as the harness user (local tests only) |
| `HARNESS_WORLD_MAX_CALLS` | 4 | World calls in flight at once per token; the rest wait for a free slot (up to 30 s) |
| `HARNESS_GITHUB_TIMEOUT_S`, `HARNESS_GITHUB_DOWN_S` | 6, 120 | Time limit of one GitHub API call; how long GitHub is skipped after a failure |
| `HARNESS_GIT_TIMEOUT_S`, `HARNESS_PUSH_DEADLINE_S` | 30, 60 | Time limit of one network git command; of the whole push of a release |
| `HARNESS_GITHUB_VISIBILITY` | private with the account token; public with the App | `public` or `private` overrides the default for new product repositories |
| `HARNESS_CHANGE_HOLD_S` | 900 | How long a request that arrives during a coded change-over waits for the new version before the old version serves it |
| `HARNESS_ALLOW_NO_ISOLATION` | unset | `1` lets a coded build run without the separate builder OS user (local tests only; refused otherwise) |
| `HARNESS_RELEASE_OMISSIONS` | 1 | `0` refuses a version whose only failing checks are required actions it never takes (see DESIGN_DETAILS.md, "Release with known omissions") |
| `HARNESS_MUTANTS` | 12 | Planted bugs per gate run |
| `HARNESS_MUTANT_MIN` | 0.75 | Share of planted bugs a passing gate's checks must catch; below it the examiner writes checks for the survivors (`strengthen` stage) and a release still below is marked `weak_checks` |
| `HARNESS_STRENGTHEN`, `HARNESS_STRENGTHEN_CHANGES` | 1, 1 | `0` turns the strengthening pass off; off for change orders only |
| `HARNESS_STRENGTHEN_ROUNDS` | 2 | Rounds of the strengthening pass while still below the bar (a bug judged unobservable is not shown again) |
| `HARNESS_STRENGTHEN_REPAIR`, `HARNESS_STRENGTHEN_REPAIRS`, `HARNESS_STRENGTHEN_REPAIR_CHANGES` | 1, 2, 0 | A check written after the gate that the released app fails goes to the arbiter. If it rules `app_wrong`, the builder gets up to 2 symptom-only repairs, and the repaired app is released only if it passes every check. `0` turns this off; the third variable turns it on for change orders |
| `HARNESS_REGRESSION_PACKS` | 1 | Add the client's regression pack (`checks/packs/*.json`, matched by client name; version-2 checks only for the same change order text) to the gate. `0` turns it off |
| `HARNESS_KNOWN_QUESTIONS` | 1 | Ask a returning client's people the questions that drew each rule in earlier runs (`checks/questions/`), word for word. `0` turns it off |
| `HARNESS_REPAIR_REPORT_CHARS` | 60000 | How much of a repair's failure report the builder gets |
| `HARNESS_PACK_REPAIRS`, `HARNESS_PACK_REPAIRS_CHANGE` | 4, 2 | Repairs spent when only regression-pack checks fail, before the version is released with them named (new build, change order) |
| `HARNESS_FOLLOWUPS` | 40 | Follow-up questions during discovery (discovery stops at 56 of the world's 60 questions) |
| `HARNESS_QUESTION_RESERVE` | 4 | Questions kept back from discovery for a change order's clarifications |
| `HARNESS_OUTAGE_WAIT_S` | 14400 | How long a ticket keeps waiting (without using its retries) while the world does not answer the app's token |
| `HARNESS_OUTAGE_POLL_S` | 30 | How often a waiting ticket is tried again during such an outage |
| `HARNESS_REPORT_WAIT_S` | 7200 | How long `mark_build_complete` and `report_change_live` keep retrying through an outage |
| `HARNESS_LIVE_WAIT_S` | 7200 | How long a delivery or approval that arrived before the first version went live waits for it |

## Layout

| Path | What it is |
|---|---|
| `DESIGN.md`, `DESIGN_DETAILS.md` | The short design, and its appendix with the full detail |
| `harness/server.py` | Front door: MCP JSON-RPC over HTTP, Standard Webhooks verification (and the brief's Bearer + HMAC), `/webhook/<product>` for world events, tools `describe` / `submit_order` / `order_status` / `deliver` |
| `harness/factory.py` | Orders and stages: analyse → implement → evaluate → deploy. Also the traffic channel (`deliver`), blue-green switch, ledger and releases |
| `harness/discovery.py` | Asks each person role-specific questions, logs them to `conversations/`, writes the mold (each value has a source or is marked `default`) |
| `harness/change.py` | Change-order text → policy patch (tested patterns first, a model only for fields they miss) |
| `harness/gate.py` | Release gate: holdout checks (money cases run twice, pass^2) plus planted-bug mutants |
| `harness/mcp_client.py` | Client for the world: SSE/JSON, sessions, retries on 503, argument adaptation to the real schemas, call trace |
| `product_template/refund_desk/` | The app code the harness commits into each product repo (`policy.py` holds R1–R12 as pure functions) |
| `checks/` | **Holdout** checks: `halden_holdout.py` (the brief's examples, boundaries, regressions), `policy_properties.py` (boundary checks generated from each version's policy) and `halden2_replay.py` (the 39 tickets of the live Halden run against the real world's tool schemas and answer envelope, `testkit/halden2_world.py`). Never copied into a product repo or deployment |
| `testkit/fake_world.py` | In-memory Halden Trail services used by the checks and the mock |
| `harness/agents.py`, `harness/routing.json` | Model backends and coding harnesses (Claude Code, Codex), usage and cost, budget kill switch; which one runs each stage and why |
| `harness/discover.py` | Model-driven discovery for any client (role questions, follow-ups, tool probing, mold with sources) and change analysis |
| `harness/examiner.py` | Examiner (writes checks from the mold, on a different model from the builder) and arbiter |
| `harness/builder.py` | Product repo prep (SPEC.md, CONTRACT.md, issues), coding-harness session, smoke test, commit with issue and run |
| `harness/agent_gate.py`, `harness/scripted_world.py`, `harness/mutate.py` | Gate for coded apps: checks in a scripted world, pass^2, re-sends, planted code bugs; failure reports without expectations |
| `examiner/<product id>/` | The examiner's checks per version (one folder per product instance; `examiner/README.md` maps older runs). The coding harness is denied access |
| `testkit/fake_world2.py`, `tools/mock_client2.py` | Second rehearsal client (Pine Valley Bike Rentals) |
| `tools/report.py` | Writes RESULTS.md and CLAIMS.md from the records |
| `tools/*_check.py` | The offline tests (see "Tests") |
| `tools/publish_github.py`, `tools/mock_simhours.py`, other `tools/*.py` | Publishing to GitHub as the App, the Halden mock client, and one-off replay and rebuild scripts used by the rehearsals (each says what it does in its first lines) |
| `products/<client>-refund-desk/`, `products/<client>-app/` | Product repositories made by the harness (template track, coding track): mold, code, issues, one commit per release (run id, issue). One repository per client; each Sim Hours run is its own product instance in it (DESIGN_DETAILS.md, "Product instances per run"). Not in git (`/products/` is ignored): the pushed releases are on GitHub (RELEASES.md), and rehearsals keep theirs as bundles under `rehearsals/*/products/` |
| `ledger/`, `conversations/`, `deliveries/`, `RELEASES.md` | Records the Final 3 submission asks for, written by the harness at its root (or `SIMHOURS_WORKDIR` in the image). They hold the Sim Hours contract checks and the graded Halden Trail runs (2026-12-16, written here directly) and the graded Larkspur Pantry runs (2026-12-18/19, copied from the container as above); `python tools/report.py` writes RESULTS.md and CLAIMS.md from them |
| `harness/github_app.py` | The harness's GitHub App identity: JWT, installation token, repositories, issues, tags |
| `harness/regression.py`, `checks/packs/`, `checks/questions/` | Regression packs (earlier runs' real tickets replayed in the gate) and the questions that drew each rule before |
| `harness/osuser.py` | Runs the coding agent as the separate OS user `builder`, so it cannot read the checks or the records |
| `harness/shapes.py`, `harness/store.py`, `harness/llm.py` | Record shapes read from the world; the SQLite state (`data/harness.db`); plain model calls |
| `molds/` | Copies of each run's mold (the written rules, each with its source); `molds/README.md` explains them |
| `runs/` | Gate results (`runs/gate/`) and coding-session transcripts per run (`runs/<run>/builder/`). World call traces (`runs/<run>/world_*.jsonl`, `world_tools.json`) stay local, not in git, because they can hold tokens; cleaned copies for the graded runs are under `rehearsals/*/work/runs/` |
| `rehearsals/` | One folder per rehearsal or graded run, each with a README saying what was run and what it showed (a few hold one data file and a short README) |
| `deployments/` | Loaded copies of each released version (written by the harness; not in git) |
| `INTERVIEW_NOTES.md`, `INTERVIEW_NOTES_FINAL.md` | One worked example per rubric row (Friday run of record, then the earlier Halden notes); the spoken answers for the interviews |
| `start.ps1`, `Dockerfile` | Starts the front door on Windows (either track, chosen by `-Builder`); the Linux image used for the Friday runs |

## Tests

All are offline: no model is called and no Sim Hours world is used. Each exits with a non-zero code on any failure.

| Command | What it checks | Needs |
|---|---|---|
| `python -B tools/regression_pack_check.py` | regression packs and how the gate uses them | nothing (with copies of attempt 5 and 6's apps as arguments, it also replays them) |
| `python -B tools/discovery_audit_check.py` | the source audit before a build, and the saved mold | nothing |
| `python -B tools/strengthen_check.py` | the gate's strengthening pass (checks written for planted bugs that survived) | nothing |
| `python -B tools/blind_fixes_check.py` | the defects found by the blind tests stay fixed | nothing |
| `python -B tools/guide_fixes_check.py` | the world-call limit and the channel names | nothing |
| `python -B tools/github_app_check.py` | the GitHub App steps against a fake GitHub | `git` and `openssl` on PATH (Git Bash or the Linux image) |
| `python -B -m checks.halden2_replay` | the 39 tickets of the live Halden run against the real tool schemas (213 assertions) | nothing |
| `python tools/isolation_check.py /tmp/isocheck` | the coding agent cannot read the checks or records | Linux with the `builder` user: run it inside the Docker image |

To run all that need no Linux at once (Git Bash; the last line says `any failure: 0` when all pass):

```bash
fail=0; for t in regression_pack_check discovery_audit_check strengthen_check blind_fixes_check guide_fixes_check github_app_check; do python -B tools/$t.py || { echo "FAILED: $t"; fail=1; }; done; python -B -m checks.halden2_replay || fail=1; echo "any failure: $fail"; (exit "$fail")
```

The holdout checks for the Halden desk run inside the gate on every build (see "Rehearse locally").

## Contributing

This is a course project; changes are made by the student (see "Who made what"). To change it:

1. Clone it and use Python 3.10 or newer. There is nothing to install for the harness itself.
2. Make the change, then run the tests above. A change to the gate, the factory or discovery should keep all of them passing.
3. If you changed what the records say (`ledger/`, `deliveries/`, `runs/gate/`, `examiner/`, RELEASES.md), `harness/routing.json` or `tools/report.py`, run `python tools/report.py` to write RESULTS.md and CLAIMS.md again. Do not edit those two files by hand: to change a claim or a gap, edit its text in `tools/report.py`.
4. If you change which model or coding harness runs a stage, add an entry to the `history` list in `harness/routing.json` saying what changed and why (a change of which account pays, with no model change, goes in `configuration`).
5. Never commit `data/`, `work/` (ignored at the root), `deployments/`, world tokens, webhook secrets, GitHub tokens or the App's private key. Before a commit, search the staged changes for `sk-ant-`, `whsec_`, `ghp_`, `ghs_`, `github_pat_` and `PRIVATE KEY`.
6. Write a commit message that says what changed and why. Commits made with Claude Code keep its `Co-Authored-By` line.

## Who made what

| Who | What |
|---|---|
| The student | The design direction, and accepting or rejecting each proposed change; running the graded Sim Hours runs and choosing the run of record; ordering the review rounds; the hand-made interventions in Larkspur run 01a28a24, made outside the harness in the student's own Claude Code assistant session: commit `4c342bb` (in the `larkspur-pantry-app` product repository, not this one), the `report_change_live` calls, and the ledger row added for traceability (CLAIMS.md, Gaps) |
| Claude Code with Claude Opus 5.5 (a coding assistant) | Wrote the harness code, the tests and these documents at the student's direction. Every commit here is authored by the student's project account `binfeshaye-pixel` (also called the bot account in this README) and carries Claude Opus 5.5's `Co-Authored-By` line (check with `git log`). The first commit, `cf47568`, bundles the work up to the Halden interim (2026-12-16) in one commit |
| Review rounds ("Council"/"BlenCouncil": Claude Opus, Gemini, GPT, reading only) | Found many of the defects fixed in later commits. The series: the interim rounds 1 to 22 (bundled in `cf47568`; rounds 19 to 22 are named in DESIGN_DETAILS.md, earlier rounds are not recorded separately; round 20 was a blind-test batch); the Friday-prep "Council R1" (`42c00be`, whose commit names GPT; `3d840eb`, `f867458`); the review of Larkspur attempt 2 by GPT 6.2 Sol and Gemini Hydrogen ("Gemini 4 Hydrogen" in `rehearsals/larkspur-attempt2-2026-12-18/FIX_LIST.md`, fixed in `589ed5e`); the Final 3 rounds R1 to R9 (`63007b2` to `4319a13`); the 12-20 review fixes `e75d001`, `4c71b0b` ("Round 2") and `6d6017f` ("Round 3"); the last code rounds 1 to 3 (`8a14589`, `93e779b`, `a4fc9c4`); and the documentation rounds (`91b2dbe` and the "Docs round N fixes" commits after it). Where a commit or fix list names the reviewers, they are named here; for the other rounds the reviewers are not recorded in this repository (they were Claude Opus, Gemini and GPT reading only, as the student ran them) |
| Independent test agents | Worked from the brief without seeing the code. 2026-12-15/16: one agent wrote batches 1 to 3 of tickets and their expected outcomes, and a second blind tester wrote batch 4 (`rehearsals/blind-test-2026-12-15/`). 2026-12-19: GPT 6.2 Sol and Gemini Hydrogen reported defects with reproductions, kept as `tools/blind_fixes_check.py`. Separate agents wrote the Riverside Tool Library client (`rehearsals/tool-library-2026-12-15/`) and the vet clinic client (`rehearsals/unseen-client-2026-12-17/`), each with its world and its expected end state |
| The harness's own models at run time (`harness/routing.json`) | Wrote the product apps and their checks: Claude Sonnet in Claude Code builds, changes and repairs; Claude Opus writes the checks, adds checks in the strengthening pass and rules as arbiter; Sonnet runs discovery. Codex is registered only as a fallback, and Haiku only as an optional ticket reader. The Halden desk is a fixed template (written by the coding assistant at the student's direction), built with no model at run time |
| Product repositories | Commits authored as `delivery-harness[bot]`; pushed with the bot account's token (`binfeshaye-pixel`) before Larkspur attempt 5, and by the GitHub App `verified-delivery-harness` from attempt 5 on |

**Outside sources.** The Factory contract, the Halden Trail policy and its worked examples come from the course brief. All code here was written for this assignment (with an AI coding assistant); the source code of every file under `harness/`, `product_template/`, `checks/`, `testkit/` and `tools/` was written by Claude Code at the student's direction (see the table above); recorded data in them (captured world answers, replay cases, regression packs) comes from the runs named in each file. No third-party code is copied in. The image installs two third-party coding harnesses as tools, not as code in this repository: Claude Code (`@anthropic-ai/claude-code`) and Codex (`@openai/codex`); the apps in the product repositories are written by them inside the harness. The MCP wire format follows the public MCP specification, and HMAC uses Python's `hmac` (RFC 2104). The GitHub App steps follow GitHub's documentation, not copied code: "Generating a JSON Web Token (JWT) for a GitHub App" (RS256 JWT, `iat` 60 s in the past, at most 10 minutes) and "Authenticating as a GitHub App installation" (`GET /orgs/{org}/installation`, `POST /app/installations/{id}/access_tokens`); the token is given to git as an `http.extraheader` in `GIT_CONFIG_*` variables, the pattern GitHub's `actions/checkout` uses. The signature is made by the `openssl` command-line tool.

**Use.** Written for the TRP2 course; no open-source license is given, so it is shared for review and teaching only.
