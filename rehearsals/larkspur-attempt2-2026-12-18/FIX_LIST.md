# Larkspur fix list before the next graded run

Sources: Sim Hours debrief of attempt 2 (run 01a28a24-1ca2-762c-846c-3b950df262e1, score 58), the operating thread's
write-up (rehearsals/larkspur-attempt2-2026-12-18/README.md), and read-only reviews by GPT 6.2 Sol and Gemini 4
Hydrogen. Paths: `harness/...` = current harness code; `v1/`, `v2/` = the generated app in
`rehearsals/larkspur-attempt2-2026-12-18/work/deployments/larkspur-pantry-app-f262e1934a/{v1,v2}/app/`.
Already fixed (da4d875, 592fc88, 3be02a4): store.lock() serial app, fields read at every level, invented #box-desk
channel, change-live report gave up too soon, probe ids, follow-up budget 40, isolation after restart.

## P0: blocks a high score

1. **No restarts or manual sessions during a graded run.** The 17:54 restart and hand-made sessions came just before
   the 17:57 stall and caused the 2 protocol errors. Also persist unfinished work so a restart cannot lose it.
2. **Refund window (LK-1, €12.50 missing meal).** Policy page `changes` says "refunded to your card; contact us within
   7 days". `harness/discover.py:~91` probe reads one page (`cand[0]`): read every page policy_list returns.
   `v1/config.py:21` had `REFUND_WINDOW_DAYS = None` → hand-off. Builder must never ship None for a rule a page
   states. Correct the 592fc88 note in `harness/builder.py:~50` (delivered_at was read; the window was missing).
3. **Photo evidence (LK-2 / LK-3).** `helpdesk_get_ticket` has no attachment field. "Photo attached." in the text
   counts; "No photo" does not. `v1/desk.py:156-160` looked only for attachment fields.
4. **Whole box not delivered (LK-4 €299.99, LK-5 €300.01).** Refund the order total (`order.total`), capped at
   the remaining amount. `v1/desk.py:310-332, 371-381` (meal_price) handed these off.
5. **Approval limit €300, not €15.** `v1/config.py:15` guessed 1500 cents. Office orders → Tomás in `#office-orders`.
   `v1/desk.py:442,461`: approval subject is order_id but indexed by ticket_id; make them match.
6. **Examiner must not invent.** It invented an `attachments` field, a `refunds` policy page, and a check treating
   "I have attached a photo" as untrusted (checks-v2 C08/C20). `harness/examiner.py:97-103`: only fields and pages
   the tool descriptions/samples show; include whole-box and €299.99/€300.01 fixtures; use the real 2-page policy.
7. **Change-over hold.** `harness/factory.py:495-499` clears `pending_change` only after report_change_live returns:
   26 deliveries stayed held after v2 went live at 18:20; da4d875's ~10-min retry makes it longer. Clear the hold at
   the swap, report from a background retry, and wake held deliveries on switch (`_retry_later` sleeps
   10/20/40/80/160 s, `factory.py:1860-1874`). Keep v1 serving until the atomic swap.
8. **v2 rules.** Change order: missing-item refunds over €20 → Aoife approval in `#accounts`; spoiled item with photo
   → card refund (not credit); Thursday cutoff → Tuesday 12:00 Dublin. v2 exempted spoiled from any threshold after
   a clarify timeout (`v2/desk.py:437-445`), kept €15, kept the window None, and let stale `kitchen_get_cutoffs`
   (tue 18:00) override 12:00 (`v2/cutoffs.py:19`, `v2/desk.py:545,573`). Test with stale 18:00 kitchen data.
9. **Discovery 5/7.** 26 of 39 questions were near-repeats: bundled multi-topic questions hit canned answers.
   Ask single-topic questions (~15 words), detect identical answers and pivot, and ask directly: approval limit and
   approver (try €299.99/€300/€300.01), refund window, general hand-off channel (Róisín), payment-timeout procedure
   (Aoife), a worked Monday packing report (Declan). `discover.py:184-206`: 4 rounds × 8 caps follow-ups at 32 and a
   fully filtered round ends discovery. If the tool list is still empty after retries, stop before building.
10. **Duplicate webhook replay (LM-5, LM-11 protocol_error).** `harness/server.py:105-123, 337-343` replays the
    stored raw JSON-RPC body with the first request's `id`. Store the result and re-wrap it with the current id;
    test replay across a restart.

## P1: other score risks

11. **Gate concurrency check.** "concurrency:" failures are omitted from `failure_report()`/`public_summary()`
    (`harness/agent_gate.py:291-306`); regex misses `threading.Lock/RLock` (`agent_gate.py:135-149`); omission
    releases must not bypass it (`agent_gate.py:217`). Add a behavioural replay: slow reads, LM/LR filler load, two
    requests for the same order.
12. **Throughput.** 48 workers (`factory.py:238`) starve with 30 s calls; `repeat_complainer` does up to 25 serial
    get_ticket calls (`v1/desk.py:426`); address handling loops orders_search. Remove redundant lookups, bound retries.
13. **Duplicate complaints.** Lock and pay per order (`named_lock("order:"+oid)`); paid state keyed (typ, oid, tid)
    (`v1/desk.py:818`); first_ticket skips only `closed`, not `solved` (`v1/desk.py:189-236`); merge marks done even
    when the tool refuses (`v2/desk.py:229`).
14. **Money edge cases.** Refund-timeout recovery can mistake an unrelated rise in refunded total; an approval can
    arrive before the plan is saved; a payout followed by a failed reply skips the reply on retry
    (`v2/desk.py:445, 764`). Persist per-action state.
15. **Probe samples.** Seed `*_search` tools so ticket/order/subscription samples exist (`discover.py`).
16. **Subscriptions.** Verify ids and effective weeks; late swaps; pause/cancel; address replies must not promise an
    update with no target.
17. **Allergens.** Parser never tested on the real page (`v1/desk.py:598-611`); never swap into a declared allergen.
18. **Packing report** filed all-zero counts (`v1/desk.py:884-898`); use authoritative counts.

## P2: hardening

19. **Isolation.** 3be02a4 accepts any OSError when the group matches (`harness/osuser.py:61-73`); verify mode and
    setgid; confirm `isolation: on` at startup (the code rubric checks builders are kept from checks).
20. **Replay before spending an attempt.** Run LK-1..LK-5's real records through the fixed app (expected: €12.50
    card refund; €14.00 credit (v1); ask for photo; €299.99 refund no approval; €300.01 approval request to Tomás).
21. **Run day:** free contract check → graded run → touch nothing until it closes.

## Not fixable on our side
Sim Hours' world stopped answering 17:57-18:38 UTC (35 of 42 graded cases unreadable; change report timed out);
attempt 1 got HTTP 502 on tools/list. Reported to the tutor.
