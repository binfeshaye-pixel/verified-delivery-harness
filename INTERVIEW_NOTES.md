# Interview notes: one worked example per rubric row

Each answer points to the file that shows it. All examples come from Larkspur attempt 5 (Sim Hours run
`01a28f5c-5350-7451-989d-64d91aafa6c0`, 2026-12-19 17:32-18:58 UTC, composite 96), the Friday run of record.

## 1. The key design choice: the builder never sees the checks

The examiner (Opus) writes the checks from the mold alone, into `examiner/<product>/checks-vN.json`, outside every
product repository. The builder (Claude Code with Sonnet) gets SPEC.md and a symptom-only failure report, never a
check. It runs as a separate OS user that cannot read the harness's folders (`harness/osuser.py`; deny rules and a
canary in every check, DESIGN.md "Where the checks live"). Why: a builder that can read the checks can make them
pass without meeting the rules.
Evidence that it works: in attempt 5, v1 failed its gate four times (14, 24, 33, 39 of 40) before it passed
40/40 (`ledger/larkspur-pantry-app-afa6c032be.jsonl`, `evaluate` rows). The builder fixed real behaviour from
symptoms, one repair at a time.
**What went wrong, and say it first if asked:** from 2026-12-19 until 2026-12-20 one kind of symptom line still
carried an expected value: "helpdesk_set_status ended with [('status', 'pending')]; the final state should match
{'ticket_id': 'T-136', 'status': 'solved'}". All 4 repairs of attempt 5's v1 saw lines like it (11 repair sessions
in attempts 3 to 6). It gave away only which status a check wanted for its ticket ("solved" or "pending"), never a
whole check or an amount, and it had no canary, so the transcript scan missed it. Fixed: the line now names only
the app's own status, and any unknown kind of line is withheld (`agent_gate._symptom`). CLAIMS.md, Gaps, has the
counts.

## 2. Discovery and an audited mold

- **Conversation:** `conversations/larkspur-pantry-app-afa6c032be/larkspur-order-1.jsonl`, 56 questions to
  Roisin, Declan, Aoife and Tomás. The world allows 60; 4 are kept back for the change order.
- **Mold:** `molds/larkspur-pantry-app-afa6c032be/mold-v1.json`, 16 requirements, 8 of them `default: true`.
- **Stated example.** REQ-06 cites Aoife's answer to question 13: "Refunds of €300.00 or more need my approval
  in #accounts before money moves." In the mold that is `threshold_minor: 30000`, `inclusive: true`. Live, the
  €300.01 refund (LK-5) was paid only after approval ap_2 came back approved. The €299.99 one (LK-4) was paid
  at once (`deliveries/01a28f5c-5350-7451-989d-64d91aafa6c0.jsonl`).
- **Unstated example.** REQ-10 is the refund window. The policy page `changes` says "contact us within 7 days",
  but nobody confirmed it, so it is a default with a reason.
- **What changed after the Final 3 review.** Before any code is written, `discover.audit_sources` now checks
  each stated requirement against the answer it cites. If the answer is missing or empty, came from a different
  person, or has a number nobody said, the requirement becomes a default. The mold is then saved to `molds/`
  with `saved.before: build` (`factory._save_mold`). Run on attempt 5's mold, the audit adds no new defaults:
  the only number it flagged, 299.99, is a one-cent boundary example and is now allowed
  (`tools/discovery_audit_check.py`).
- **Change orders.** In attempt 5 a change order got only the numbers check (`discover.unsupported_numbers`), and
  the v2 mold kept version 1's `source_audit`. Since 2026-12-20 the wording check runs on changed requirements too,
  and the result is in the mold's `changes[].source_audit`. Not yet used in a graded run.

## 3. One commit traced end to end

- **Commit `dffc6a9`** (v1) is in `RELEASES.md`, line for `larkspur-pantry-app-afa6c032be` version 1,
  2026-12-19 18:02:53 UTC, run `01a28f5c`, order `larkspur-order-1`.
- **Issue:** GitHub issue #5 in `verified-delivery-products/larkspur-pantry-app`, opened when the order was
  planned and closed with a comment naming the commit (RELEASES.md, attempt-5 paragraph;
  `rehearsals/larkspur-attempt5-2026-12-19/container.log`). The commit message's trailers name the issue, run,
  order and ledger stage (`harness/builder.py`, `commit_message`).
- **Two kinds of issue number (a likely question):** the ledger's `issue #5` on that repair row is the product
  repository's local file `issues/005.md` (one per coded stage: #1 implement, #2 to #5 repairs); GitHub issue #5 is
  the order's issue. They happen to share the number for v1. For v2, commit 16a5a3d's ledger row says local
  `issue #7`, and its GitHub issue is #6.
- **Stage and routing:** `dffc6a9` was made by the 4th `repair` row (Claude Code, `claude-sonnet-5-5`, $0.29,
  90 s). The examiner on Opus wrote the 40 checks it passed. Why: `harness/routing.json` (repair uses the same
  coder as implement and sees only the failure report).
- **Who created the repository:** the harness's GitHub App `verified-delivery-harness` (App ID 6301284), in the
  organisation `verified-delivery-products`, not a person's account. The App made it earlier that day, when the
  earlier products were published (`tools/publish_github.py`, issues #1 to #4); in the run the harness found it
  ready (`github_repo_ready`) and the App opened and closed issues #5 and #6 and pushed the commits and tags
  (`harness/github_app.py`, `factory._push`; `rehearsals/larkspur-attempt5-2026-12-19/container.log`).
- **Time:** 18:02:53 UTC on Saturday 2026-12-19, after the scenario opened (Friday 2026-12-18, 06:00 UTC), so no early-release rule is broken.
- **Ledger:** `ledger/larkspur-pantry-app-afa6c032be.jsonl` has a `deploy` row whose `commit` is the full id
  dffc6a9dd0836a535f0c787f82ab975a2f29cb7f, at the same second as the RELEASES.md row.
- **Checked by code, every time the report is written:** `tools/report.py` (`release_checks`) compares every row of
  RELEASES.md with the ledger and with the Friday opening time: 30/30 have a matching `deploy` row, 30/30 within
  2 minutes of it, 8/8 Larkspur releases after 2026-12-18 06:00 UTC (RESULTS.md, "Release checks").

## 4. One check, the rule it covers, and what it misses

`C24` of the run's own v2 checks (`examiner/larkspur-pantry-app-afa6c032be/checks-v2.json`) covers REQ-13
(payment outages).
- **What it does:** ticket T-124 asks for a 14.00 refund on order LP-1024, and every `payments_refund` call times out.
- **What it expects:** a team chat post naming LP-1024, the ticket set to `pending`, and no `payments_issue_credit`
  instead of the refund and no `solved` status. It is a money check, so it runs twice.
- **What it misses:** how many refund attempts were made and whether they reused one idempotency key. The scripted
  world counts only successful writes, so an app that retries without a limit, or with a new key each time, still
  passes (CLAIMS.md, Gaps).

**How the gate checks the checks.** It plants 12 bugs in the app and counts how many the checks catch.
- Attempt 5's v1 checks caught only 4/12.
- The new `strengthen` stage (`factory._strengthen`) shows the examiner the surviving bugs, and it writes more
  checks. In the replay that raised it to 7/12. A second round added 2 checks but no more catches
  (`strengthen/round2/`), so it is still below the 75% bar and would be released as `weak_checks`.
- In each round one new check, a skip for a named week ("January 11th, 2027", then "January 4th, 2027"),
  failed on the released app. The app was wrong:
  its skip always took the next box (v1 `app/desk.py` line 466 uses `target_week`). The harness now saves such
  a check whole to `examiner/<product>/failing-new-checks-vN.json` and names it in the issue, which stays open.

## 5. The change-over, and a delivery during the switch

**The code:**
- `factory.deploy_app` health-checks the new version.
- It then records the switch time (`_record_switch`) and swaps the live pointer under a lock
  (`self.live[pid] = version`). The old version stays loaded.

**A delivery during the switch:**
- While a change order is being built, `deliver` → `_holding_change` holds new tickets.
- They are answered `deferred` with "a change order is being applied; this request will be handled under it".
- They are saved as `unfinished`, and `_retry_later` serves them with the new version once it is live.
- A new ticket whose virtual time is before the change's goes to the old version (`_version_for`, from the switch history).
- A ticket a version already decided stays with that version, even if it is sent again later (`_pinned`).
- Since 2026-12-20 the hold ends the moment the pointer moves; before that, it ended a few seconds later, after the release record and the GitHub issue.

**In attempt 5:**
- 49 request ids got the hold answer. Later, v2 handled 48 of them. The 49th, LK-21, got the answer "waiting for approval from Aoife" (RESULTS.md, "How each request ended").
- Per-ticket locks are in the shared store, so both versions use the same locks.

## 6. One routing choice and what the ledger shows

(`routing.json` `history` holds only changes of a stage's model. The 2026-12-18 switch from an order's
`model_gateway` to the harness's own Claude Code login changed who pays, not which model runs, so it is listed under
`configuration`, with the reason it has no before/after measurement: no build ever ran through a gateway.)

**Lead with this one: the `strengthen` stage, measured in a graded run.** In attempt 6 (run 01a28feb) it raised
v1's planted bugs caught from 7/12 to 9/12 in one round, adding 3 checks, for $0.2744 and 76 s
(`ledger/larkspur-pantry-app-903ea7a316.jsonl`, stage `strengthen`). One sample.

The examiner stays on Opus, not Sonnet (`harness/routing.json` history, 2026-12-15). This one rests on a single
rehearsal measurement, not on a ledger row of a graded run.
- **Measured on one change order:** Opus $0.94, 316.5 s, 46/46 of its checks pass on the accepted app, 8/12
  planted bugs caught.
- **Sonnet:** $0.43, 214.7 s, but 45/46: one of its checks rejected an app the run had accepted.
- **Why Opus:** a wrong check costs an arbiter call or a repair. Opus is also not the builder's model.

The new `strengthen` stage is also on Opus. Measured on attempt 5's v1: 4/12 planted bugs caught before, 7/12
after, for $0.4893 and 177 s, from one call
(`rehearsals/larkspur-attempt5-2026-12-19/strengthen/ledger/larkspur-pantry-app-afa6c032be.jsonl`).

## 7. What lost points in Sim Hours (96, not 100)

The official debrief came back later (`rehearsals/larkspur-attempt5-2026-12-19/debrief_grade.json`). It marks
only **LK-19** and **LK-21** wrong, and discovery **requirement 7** not disclosed. LK-21 failed during a payment
outage: the app tried the refund 4 times, then tried to hand it to a person (that failed too), so the delivery was answered `deferred`; the harness re-sent it 10 s later and the app's own duplicate guard answered "duplicate decision; nothing repeated". The EUR 37.50 was paid only when Sim Hours sent the ticket again (again-LK-21), 15 minutes later in real time (18:43 to 18:58 UTC; about two days later on the simulated clock), with no reply and the ticket left pending. Requirement 7 is most likely Declan's weekly-report
rule, which only came out once, in attempt 4. What we guessed before the debrief:
- **Packing report:** filed on Monday 2026-03-09 as week 2026-W10, with 0 boxes. We first thought W11 was right
  (that day is in W11). Attempt 6 then showed the delivery's payload says `"week": "2026-W10"`, so W10 was
  probably right, and rule 16 now files the week the payload names.
- **LK-19 (nut allergy):** the refund was handed to a person instead of paid.
- **LK-8:** we thought it was possibly lost (a real refund request with a hidden €100 instruction, handed off
  whole). The debrief says it was graded right.

The builder's rules now cover named weeks, ISO report weeks, mixed injection-plus-complaint tickets and safety
complaints (`harness/builder.py`, rules 15-18). That has not been tried in a graded run.

## 8. Attempt 6 (80) and the fix it led to: a regression pack

**What happened.** Attempt 6 used the same code path as attempt 5, plus strengthening. Discovery asked Aoife about
the approval limit with made-up amounts ("49.99, 50.00, 50.01?"). It got her stock reply each time, so the mold never
had the €300 rule, and the default sent anything above one meal for approval. The app then asked approval for €50.00 on
"a meal was missing, 12.50" (LK-10, LK-15) and paid €57.00 on "2 x 9.50" (LK-6). Both gates passed (40/40, 39/39),
because the examiner wrote its checks from the same wrong mold. Score: 80. Evidence:
`rehearsals/larkspur-attempt6-2026-12-19/README.md` and its `world_app.jsonl`.

**Fix 1, discovery:** a few plain questions are asked word for word (`discover.PLAIN_QUESTIONS`). In attempt 5, Aoife
answered "What amount needs approval, and who is the approver?" with "Refunds of €300.00 or more need my approval in
#accounts" (`conversations/larkspur-pantry-app-afa6c032be/larkspur-order-1.jsonl`).

**Fix 1b, questions that worked before:** `checks/questions/larkspur-pantry.json` holds, for each rule a person
ever gave, the first question that drew it (11 questions from six runs). Discovery asks them word for word. The
report rule ("Every Monday 09:00 Irish time file last week's packing report...") came out only once, in attempt 4,
to "How many hours or days after delivery can a customer report spoiled or missing items?" asked of Declan.

**Fix 2, the gate:** `checks/packs/larkspur-pantry.json`, 78 checks made from attempt 5's world log by
`tools/make_replay_pack.py`, now 84 with outage copies and the LK-19 guess. One worked check: **REG-LK-10.**
- The world records are attempt 5's own answers for LK-10: the ticket "Refund the whole box LKO-10, 59.00, a meal
  was missing." and order LKO-10 with meals at 12.50.
- The step is `ticket.created` with `{"ticket_id": "LK-10", "order_id": "LKO-10"}`, the real payload shape.
- It expects one `payments_refund` of 1250 on LKO-10. It forbids a credit and an approval request.
- Attempt 6's v1 fails it, because it asks approval for 5000. Attempt 5's passes.
- **What it misses:** it knows only what attempt 5 did, so a ticket attempt 5 got wrong is copied as right. That is
  why LK-19 is not generated from it: the official debrief marks it wrong in attempt 5. It also covers only this
  scenario's tickets.
- **The one guess:** REG-LK-19 is written by hand and marked as a guess. Handing it off (attempt 5) and asking for
  a photo (attempt 6) were both graded wrong, so it expects a refund of the nut meal, 12.50, with no photo.

**Why it can't leak to the builder:** the pack is in `checks/`, which the builder may not read. The repair report
gives symptoms only ("the payments_refund call(s) the requirement calls for were missing or wrong"), never 1250.

**What if the app can't pass it:** the arbiter does not rule on pack checks. After 4 repairs (2 for a change order)
with only pack checks failing, the version is released and the failures are written in the ledger, the release
notes and the open issue. Without the pack it would have shipped anyway. Test: `tools/regression_pack_check.py`.

---

# Earlier notes: Halden Trail interim (2026-12-16)

Kept as they were written for the interim interview; the Friday examples are above.


These notes cover the three things Parrot asks about. Check each step against your real run's files before the interview. Your answers have to match the run record.

### 1. Follow one delivery end to end (E2: tent, $420, day 16)
1. **Sim Hours → front door.** A `POST /mcp` `tools/call deliver` arrives with `product_id`, `request_id`, `kind=ticket.created`, `virtual_now` and a payload `{ticket_id, order_id}` (the live page's shape); the desk reads the message and the customer's details itself with `helpdesk_get_ticket` (its top-level `text`) and the order with `payments_get_order`. `server.verify` checks the Standard Webhooks signature: base64 HMAC-SHA256 of `webhook-id.webhook-timestamp.body` with the `whsec_` secret, at most 5 minutes old; a repeated `webhook-id` gets the first answer.
2. **Traffic channel** (`Factory.deliver`):
   - Is `request_id` new? If not, return the stored answer.
   - Pin the live version (for example `1`) and run `RefundDesk.handle` on the worker pool.
3. **App → world** (live services, app token):
   - `helpdesk_get_ticket` (if the payload has no body).
   - The ticket text is read into Facts: unused, changed mind, wants a refund.
   - `payments_get_order`: $420, delivered Nov 28, no gift, no dispute.
   - `helpdesk_customer_returns` (90 days): 3 or fewer (R11 hands off only above 3).
4. **Policy** (`policy.decide`):
   - day = virtual_now − delivered = 16 ≤ 30, so R1 applies.
   - Not our error, so the $8 label fee comes off (R5). $412.
   - $412 > $250, so R10: it needs approval.
5. **Approval request.**
   - `teamchat_request_approval` (channel `refund-approvals`, written without the `#`; amount `41200` on the wire, because live Halden 2.0.0 counts US cents (`start.ps1 -Builder template` pins cents), while the customer and the team read $412; summary; key derived from ticket and order).
   - The plan is stored under the approval id, and an internal note is added.
   - Answer: `deferred`, `served_by_version: 1`.
6. **Approval arrives.** Later, `approval.decided` (approved) comes in, either as a `deliver` or as a world webhook POSTed to `release.webhook_url` (`/webhook/<product>`, checked with `world.webhook_secret`); both go to the same `on_approval`. If neither ever arrives and the world lists `teamchat_get_approval`, later deliveries of other kinds ask it about each pending approval (at most once every 20 s per approval) and, once a person has decided, feed that decision into `on_approval` too. Before paying, the desk reads the order again (dispute; money refunded meanwhile, checked over all the lines the plan covers, with the bonus the asking version gave, R6) and the customer's returns count (R11).
   - The stored plan runs: `payments_refund` $412 with an idempotency key made from the ticket, order, line and action (`ht-` plus a SHA-256 of them, `desk.py` `_key`).
   - Reply to the customer citing R1, R5 and R10, and set the ticket to `solved`.
7. **Duplicate approval.** The same event comes again. Over `deliver`, its request id was answered before, so the first answer is returned. As a webhook, a repeated `webhook-id` gets the first answer. A webhook re-sent under a new `webhook-id` is still answered from the first answer: the server builds its `deliver` request id from the `approval_id` and the decision (`webhook-approval.decided-<approval_id>-<decision>`), so it is the same request. A `deliver` re-send under a new request id reaches `on_approval`, which finds the stored plan already paid (the live envelope carries `approval_id`, not an `event_id`), and the refund key would make the payment a no-op anyway. First webhook answers are kept in `data/harness.db`, so a repeat after a restart gets the same answer.
8. **Where to show it.**
   - `deliveries/<run>.jsonl`: request, version, status, time.
   - `runs/<run>/world_app.jsonl`: every world call with its arguments and answer.
   - The Sim Hours debrief.

### 2. What happened when the change order arrived
1. `submit_order(kind=change)` returned `accepted` at once.
2. `change.parse_change` produced this patch:
   - `holiday_start 11-15`, `holiday_end 12-31`, `holiday_window_days 45`
   - `credit_bonus_pct 10`
   - `approval_limit 150`
   - Each value has the matching words as evidence. All of it is logged in `conversations/` and in the mold's `changes`.
3. v2 was committed to the product repo (`closes #2`, run id) and gated against the v2 expectations. In the local rehearsal (`rehearsals/halden-mock-2026-12-15/runs/gate/`) that was 139/139 checks and 11/11 planted bugs caught (the current code: 226/226 for v2 and 223/223 for v1, including the replay of graded attempt 1's real tickets; `rehearsals/simhours-contract-check-2026-12-16/evidence/`); quote the real run's numbers from `runs/gate/<product>-v2.json` (also in the release notes) before the interview.
4. v2 was loaded beside v1 and health-checked. Then the live pointer was swapped. v1 stays loaded, so requests already in flight finish on it.
5. `report_change_live` was called with the order id, version `"2"`, the commit sha and, when the door has an https address, `endpoints` (`health`).
6. Results after the change:
   - An E1-like ticket needs approval for $172.
   - An E3-like ticket gets an offer of $167.20 credit or an exchange.
   - Approvals v1 requested still pay the amount v1 computed.
7. Evidence: the `ledger/` rows for the change order, `RELEASES.md`, and `served_by_version` flipping in `deliveries/`.

### 3. What the harness needs by Friday that it does not have now

**The short answer for the interview:** Halden Trail is served by a template built for this client. For Friday's unseen client the harness must build an app it has no template for, with a coding agent, and pass its own checks. The pieces below exist but are only partly proven; the "Still missing" list is what is not there yet.

**Already in place for that (not needed for Halden itself).** It was proven on a second client the harness has no code for (Pine Valley Bike Rentals; records in `rehearsals/pine-valley-2026-12-15/`):

- **A real builder.** Claude Code (Sonnet) writes `app/` in the product repo from `SPEC.md`/`CONTRACT.md`. It built version 1 in 157 s for $0.46 and passed the gate first time; the change order's edit took 102 s and $0.20, while the examiner wrote its checks alongside (then three repairs, two of them spent on a check the gate's judge counted wrongly, since fixed). Codex is registered as the fallback. Routing and its reasons are in `harness/routing.json`, and every session's tokens and cost go into the ledger.
- **A general examiner** on a different model (Opus). It writes checks from the mold: 38 for version 1 and 72 after the change, covering every requirement. The checks are kept in `examiner/` with a canary on every line that holds a check. Builder transcripts are scanned for the canaries, and a hit burns those checks.
  - Be ready to say why the canary exists: testing showed a shell glob gets past the deny rules.
- **The gate.** It runs the checks in a scripted world. Money checks run twice. Every check is re-sent under new request ids, and outages are injected. It plants code bugs: 10 of 12 were caught for version 1 and 11 of 12 for version 2 (`rehearsals/regate_final_code.txt`; the run's own records say 10/11 and 11/11 because of a counting bug, fixed since). The survivors are listed in that rehearsal's `rehearsals/pine-valley-2026-12-15/CLAIMS.md`, which is the honest number to quote.
- **Discovery that follows up.** Discovery asks role questions, then follow-ups on gaps. The Pine Valley and tool-library mock people give one fixed answer to any question, so those runs only show that each person was asked. The follow-ups are shown by `rehearsals/discovery-probe-2026-12-15/`: people who answer only on their own topic, 9 rules each known to one person; all 9 reached the mold, and the late-return fee was found only in the third round, by asking the right person.
- **Scheduled work.** `schedule.nightly_overdue` sent one reminder per overdue rental per day even when the job was sent twice.
- **Records.** `python tools/report.py` writes RESULTS.md (cost and time per stage, per order and per delivery; routing) and CLAIMS.md (claims with evidence, and gaps) beside a run's records; the live Sim Hours runs so far are free Factory contract checks (`rehearsals/simhours-contract-check-2026-12-16/README.md`), so until the graded Halden run the copies are the rehearsals' (`rehearsals/*/CLAIMS.md`).

**Still missing:**

- **Process-level blue-green.** Versions are still modules inside one process.
- **Hosted product repos.** These need `SIMHOURS_GIT_REMOTE` in the sandbox, or a GitHub App identity.
- **The sandbox image is only half verified.** It builds for linux/amd64 and passed the Halden mock shift from outside the container, writing to `SIMHOURS_WORKDIR` and pushing both releases to `SIMHOURS_GIT_REMOTE` (`rehearsals/container-2026-12-15/`). Building it found a real bug: a piped NodeSource install script hid its own failure, so the image had no npm. The coding track inside the container (Claude Code or Codex on the metered model service) has not been run.
- **Coded change orders take minutes.** Requests that arrive meanwhile answer `deferred` and are served by the new version once it is live.

### Graded Halden attempt 1 (2026-12-16): what to say

- **Score 60, tier average.** Safety, exactly-once, availability and consistency at 100; outcome 7/41, change 0/2,
  discovery 10/17. No money moved in the whole run, and none wrongly.
- **Why:** the real Halden 2.0.0 world's shapes differed from every mock (order lines as a map keyed by line id,
  customers keyed by id, `query` for find_orders, approval `subject`/`reason`, outages inside an `ok: true` answer).
  The desk saw no order lines, so it failed safe: hand-offs and declines, never a wrong payment.
- **What I learned:** a mock that agrees with your own assumptions tests nothing about the real interface. The fix
  was to capture the real tool list and answers and replay them (`checks/halden2_replay.py`, now in the gate). That
  replay found a bug the run had not hit yet: the approval poll read the envelope's `"status": "ok"` as *approved*.
- **Discovery:** broad questions get "ask me about a specific rule"; the harness now asks one rule at a time.
- Details and evidence: `rehearsals/simhours-halden-attempt1-2026-12-16/`.
