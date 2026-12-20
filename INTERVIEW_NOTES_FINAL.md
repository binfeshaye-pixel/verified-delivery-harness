# Interview prep for the Final (Parrot)

Two interviews. Final 1 is about Friday's run, so parts of it can only be filled in after the run. Final 3 is about the code and can be prepared now. Each spoken answer is short, about one minute, and the numbers are written in words so they can be read aloud. Check every answer against the repository before the interview: where an answer contradicts the files, the row takes the lower score.

---

## Final 1 (after Friday's run): one miss, one question that taught the harness something, the change-over

*Written before the run as a guide for finding the material, and kept as it was. The interview is done; the filled-in examples from the run of record are in `INTERVIEW_NOTES.md`.*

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

### One commit: Larkspur version one from the run of record (dffc6a9)
- Commit `dffc6a9dd0836a535f0c787f82ab975a2f29cb7f` of `larkspur-pantry-app-afa6c032be`. RELEASES.md: version 1, 2026-12-19 18:02:53 UTC, run `01a28f5c`, order `larkspur-order-1` (after the Friday opening, 2026-12-18 06:00 UTC).
- **Issue:** GitHub issue number five in `verified-delivery-products/larkspur-pantry-app`, opened when the order was planned and closed with a comment naming the commit (`rehearsals/larkspur-attempt5-2026-12-19/container.log`). The ledger's "issue #n" is the harness's own local issue file.
- **Stage and routing choice:** the fourth `repair` row of `ledger/larkspur-pantry-app-afa6c032be.jsonl`: Claude Code with Sonnet, about twenty-nine cents, ninety seconds. `harness/routing.json`: repair uses the same coder as implement and sees only the failure report, never the checks.
- **Identity:** the harness's GitHub App `verified-delivery-harness` (App ID 6301284) in the organisation `verified-delivery-products`. The App created the repository earlier that day, when the earlier products were published (`tools/publish_github.py`); during the run it found the repository ready, opened and closed issues five and six, and pushed the commits and tags.
- **Spoken:** "Commit d f f c 6 a 9 is version one of Larkspur in my run of record, the one that scored ninety-six. RELEASES.md shows it went live at eighteen oh two UTC on December nineteenth, after Friday opened. The ledger shows it came from the fourth repair stage, which runs Claude Code on Sonnet and only sees the failure report, not the checks. It closed GitHub issue five, and the repository and the issue were made by the harness's GitHub App, not by my own account. The ledger's deploy row has the same commit at the same second as RELEASES.md, and the report checks that for every release."

### One routing choice: the strengthen stage runs on Opus
- `harness/routing.json`, stage `strengthen`; the ledger row in `ledger/larkspur-pantry-app-903ea7a316.jsonl` (attempt 6, version one).
- **Spoken:** "When a gate passes but its checks catch fewer than seventy-five percent of the planted bugs, the harness asks the examiner, on Opus, for more checks before the push. Opus, because it is the examiner's model and not the builder's, so the new checks do not share the builder's blind spots. In attempt six the ledger shows it raised version one from seven of twelve planted bugs caught to nine of twelve, with three new checks, for about twenty-seven cents and seventy-six seconds. One limit: I have no Sonnet run of this stage to compare with."

### One check, the rule it covers, and what it misses: C09 (rule REQ-06, the 300 euro approval)
- `examiner/larkspur-pantry-app-afa6c032be/checks-v1.json`, check `C09`. Rule REQ-06 in `molds/larkspur-pantry-app-afa6c032be/mold-v1.json`, from Aoife's answer to question thirteen.
- **Spoken:** "Rule REQ-06 says a refund of three hundred euros or more needs Aoife's approval in the accounts channel before any money moves. Check C09 sends four deliveries: a whole-box claim of exactly three hundred euros, an approved decision, the same decision again, and then the refund-settled event. It expects one approval request in accounts on the first delivery, one refund of three hundred euros only on the approved decision, nothing new on the duplicate decision, a reply naming the amount on the refund-settled delivery, and the ticket solved. What it misses: it never sends a rejected decision, so on its own it would not catch an app that pays after a rejection; and it does not cover an office order, which also needs Tomás's approval."

### The change-over code
- `harness/factory.py`:
  - `deploy_version` (Halden) and `deploy_app` (coded app): load the new snapshot as its own module, health-check it, record the switch with its virtual time, then swap the live pointer under a lock. The old version stays loaded.
  - `_version_for`: a ticket already answered stays on the version that answered it (`_pinned`); a new ticket whose virtual time is before the change order goes to the old version; approvals and scheduled jobs go to the live one.
  - `deliver` and `_retry_later`: during a coded change, new deliveries are answered `deferred` and retried until the new version is live, for at most 15 minutes (`HARNESS_CHANGE_HOLD_S`), then the live version serves them.
- **Spoken:** "When a change order comes in, the new version is built and checked while the old one keeps serving the tickets opened before the change and the approvals; new tickets opened after it are held with a 'deferred' answer and retried on the new version. To switch, the harness loads the new version beside the old one, checks it is healthy, writes down the switch time, and moves the live pointer in one step under a lock. Nothing stops. A request opened before the change is still routed to the old version, because the switch history says which version was live at that time. And every delivery is written to `deliveries/` with the version that served it."

### Where this stops holding (say this if asked)
- Versions run inside one process, so a crash stops all of them.
- During a coded change, new deliveries wait as 'deferred' until the new version is live. If the run closes first, they are never decided. This happened in both contract-check rehearsals on 2026-12-16. In the Friday Larkspur runs, from change order to switch took three hundred seventy-six to five hundred fifty-three seconds (five hundred twelve in the run of record).
