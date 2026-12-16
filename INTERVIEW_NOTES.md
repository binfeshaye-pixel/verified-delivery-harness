# Interview prep (Parrot)

These notes cover the three things Parrot asks about. Check each step against your real run's files before the interview. Your answers have to match the run record.

## 1. Follow one delivery end to end (E2: tent, $420, day 16)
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

## 2. What happened when the change order arrived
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

## 3. What the harness needs by Friday that it does not have now

**The short answer for the interview:** Halden Trail is served by a template built for this client. For Friday's unseen client the harness must build an app it has no template for, with a coding agent, and pass its own checks. The pieces below exist but are only partly proven; the "Still missing" list is what is not there yet.

**Already in place for that (not needed for Halden itself).** It was proven on a second client the harness has no code for (Pine Valley Bike Rentals; records in `rehearsals/pine-valley-2026-12-15/`):

- **A real builder.** Claude Code (Sonnet) writes `app/` in the product repo from `SPEC.md`/`CONTRACT.md`. It built version 1 in 157 s for $0.46 and passed the gate first time; the change order's edit took 102 s and $0.20, while the examiner wrote its checks alongside (then three repairs, two of them spent on a check the gate's judge counted wrongly, since fixed). Codex is registered as the fallback. Routing and its reasons are in `harness/routing.json`, and every session's tokens and cost go into the ledger.
- **A general examiner** on a different model (Opus). It writes checks from the mold: 38 for version 1 and 72 after the change, covering every requirement. The checks are kept in `examiner/` with a canary on every line. Builder transcripts are scanned for the canaries, and a hit burns those checks.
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

## Graded Halden attempt 1 (2026-12-16): what to say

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
