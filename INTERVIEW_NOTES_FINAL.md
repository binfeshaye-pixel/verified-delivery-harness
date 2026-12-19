# Interview prep for the Final (Parrot)

Two interviews. Final 1 is about Friday's run, so parts of it can only be filled in after the run. Final 3 is about the code and can be prepared now. Each spoken answer is short, about one minute, and the numbers are written in words so they can be read aloud. Check every answer against the repository before the interview: where an answer contradicts the files, the row takes the lower score.

---

## Final 1 (after Friday's run): one miss, one question that taught the harness something, the change-over

### How to find the material (after the run)
- **The miss:** in the Sim Hours debrief, take the first wrong outcome with its delivery id. Find that request id in `deliveries/<run>.jsonl` (version that served it, status) and in the world calls; read the requirement it touches in the mold (`molds/` or the product repo's `mold.json`).
- **The question that taught something:** in `conversations/<product>/<order>.jsonl`, find an answer that set a rule the order text never stated (a number, an exception, who approves). Find the requirement in the mold that cites it (persona and question number).
- **The change-over:** in `ledger/<product>.jsonl`, the change order's rows (analyse, change, examine, evaluate, deploy) with their times; in `deliveries/`, the deliveries answered `deferred` during the change and served by the new version afterwards.

### Answer shapes (fill in the brackets after the run)

**The miss.**
"On delivery [id], the app [did what], but the right result was [what]. The reason is [the rule was missing from the mold / the check did not cover it / the app read the field wrongly]. To prevent it, I would [ask this question in discovery / add a check that sends exactly this case / read this field from the record]. That works because [the gate would then refuse any version that gets this case wrong / the rule would be in the mold the builder works from]."

**The question that taught the harness something.**
"The order never said [rule]. In discovery the harness asked [person] '[question]', and they answered [answer]. That became requirement [id] in the mold, which cites that question. The examiner wrote check [id] for it, and the app [did what] on delivery [id] because of it."

**The change-over.**
"The change order arrived at [time]. The harness patched requirements [ids], and the coding agent changed the live code while the examiner wrote the new checks at the same time. Version two passed [n] of [n] checks and went live [n] seconds after the order. While it was being built, new deliveries got 'deferred' and were then served by version two. A request opened before the change still went to version one, because each switch is recorded with its time."

---

## Final 3: one commit, one routing choice, one check and its rule, the change-over code

### One commit: Halden version two from the submitted run
- Commit `71f2a23d4a95596e61e4ddee53190d3cbdf47b57` in `halden-trail-refund-desk`, message "v2: Change order halden-change-1 … (closes #7)". RELEASES.md: version 2, 2026-12-16 11:58:12, run `01a27eac-cb7f-77ae-9e1c-4c1f95ee78c1`, order halden-change-1.
- **Spoken:** "This is version two of the Halden desk, made by the harness during my submitted run. The change order lowered the approval limit from two hundred fifty to one hundred fifty dollars, set a holiday return window from November fifteenth to December thirty-first, forty-five days, and added a ten percent store-credit bonus. The commit changes `policy.json` and the mold, adds issue seven with the change order's text, and its message names the issue and the run. Before it was released it passed all two hundred twenty-six checks and caught all eleven planted bugs. It went live twelve seconds after the change order arrived."

### One routing choice: the examiner runs on Opus
- `harness/routing.json`, stage `examine`; the measurement in `rehearsals/tool-library-2026-12-15/routing_measurement/` and the `history` entry.
- **Spoken:** "The examiner writes the checks that decide whether a release can go live, so it runs on Opus, a different model from the Sonnet builder, so the checks don't share the builder's blind spots. I measured Sonnet for one examiner pass. It cost about half as much, but one of its checks failed on a version the run had accepted. The record does not say whether that check or the app was wrong, so I could not show Sonnet's checks were as good, and the examiner stays on Opus. The measurement and that open question are in the routing history."

### One check and the rule it covers: X-cap (rule R6, the refund cap)
- `checks/halden_holdout.py`, case `X-cap`; the rule is applied in `product_template/refund_desk/policy.py`, `_allocate`.
- **Spoken:** "Rule R6 says a refund can never be more than what is left unrefunded on the order. In this check the customer paid one hundred eighty dollars and one hundred was already refunded, so eighty is left. The harness applies the cap first, then takes the eight-dollar label fee, so the refund is seventy-two dollars. The check expects seventy-two under both policy versions and runs twice, because it moves money. I learned this order from the graded run: in attempt two the fee came off before the cap, and Sim Hours marked that ticket wrong."

### The change-over code
- `harness/factory.py`:
  - `deploy_version` (Halden) and `deploy_app` (coded app): load the new snapshot as its own module, health-check it, record the switch with its virtual time, then swap the live pointer under a lock. The old version stays loaded.
  - `_version_for`: a ticket already answered stays on the version that answered it (`_pinned`); a new ticket whose virtual time is before the change order goes to the old version; approvals and scheduled jobs go to the live one.
  - `deliver` and `_retry_later`: during a coded change, new deliveries are answered `deferred` and retried until the new version is live, for at most 15 minutes (`HARNESS_CHANGE_HOLD_S`), then the live version serves them.
- **Spoken:** "When a change order comes in, the new version is built and checked while the old one keeps serving the tickets opened before the change and the approvals; new tickets opened after it are held with a 'deferred' answer and retried on the new version. To switch, the harness loads the new version beside the old one, checks it is healthy, writes down the switch time, and moves the live pointer in one step under a lock. Nothing stops. A request opened before the change is still routed to the old version, because the switch history says which version was live at that time. And every delivery is written to `deliveries/` with the version that served it."

### Where this stops holding (say this if asked)
- Versions run inside one process, so a crash stops all of them.
- During a coded change, new deliveries wait as 'deferred' until the new version is live. If the run closes first, they are never decided. This happened in both contract-check rehearsals on 2026-12-16; since then the change-over is down to one hundred seventy-six seconds in the local rehearsal.
