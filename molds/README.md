# Molds

The harness writes each product's mold as `mold.json` in that product's own repository and commits it with every
release (`harness/factory.py`, `build_version`; `harness/builder.py`). So that the harness repository alone shows
them, each file here is the `mold.json` of one release, taken unchanged from the release commit named in
RELEASES.md: `molds/<product>/mold-v<version>.json` = `git show <commit>:mold.json` in
`https://github.com/binfeshaye-pixel/<client>`. Larkspur attempts 5 and 6 (afa6c032be, 903ea7a316) were pushed to
`https://github.com/verified-delivery-products/larkspur-pantry-app` instead (one branch per product id): attempt 5's
two molds equal `mold.json` at dffc6a9 and 16a5a3d there, and attempt 6's, written by the harness before its build
(`factory._save_mold`), equal `mold.json` at 644ea92 and c2b3ff5 except the `saved` stamp (checked 2026-12-20). The conversation behind each mold is
`conversations/<product>/<order>.jsonl`.

One exception: `larkspur-pantry-app-346f49924c/mold-v1.json` (graded run 01a28e8d, Larkspur attempt 4) was never released or pushed, because the gate refused version 1. It is the product repository's `mold.json` copied from the stopped container (`/tmp/work/products/larkspur-pantry-app/mold.json`, 2026-12-19) next to the rest of that run's records in `rehearsals/larkspur-attempt4-2026-12-19/work/`.
Run 01a28987 (Larkspur attempt 1, product `larkspur-pantry-app-2626a26770`) has a conversation and a ledger but no mold here: it never released, and its `mold.json` was only in that container's product repository, which was not kept (`rehearsals/larkspur-attempt1-2026-12-18/README.md`).

Where a mold below has a known error, a `mold-vN.corrections.json` beside it marks each part nobody said as `default: true` with a reason. The mold file itself is left as released, so it still matches its commit.

Halden molds (`rules`): each value has its `source` (the person and their words) or `default: true` with a reason.
Coded molds (`requirements`): each requirement has `source`, `default` and, when it is a default, `reason`; a change
order's requirements also have `based_on`. Every decision has a `reason`. For a default, `source` names the question
that was asked about it, whose answer did not settle it, not a person who stated it (see CLAIMS.md, Gaps).

## Known errors in the Halden molds

Halden discovery's value patterns missed some wordings, so these values were said by a person but are marked
`default: true` (taken from the brief). A version-2 mold keeps version 1's `rules`, so it repeats the same marks. The values match the brief, so no decision changed; only the `source` is
wrong. Line numbers are in `conversations/<product>/halden-order-1.jsonl`. The same list is under Gaps in CLAIMS.md.

| mold | value marked default | who said it (conversation line) |
|---|---|---|
| `halden-trail-refund-desk-360ca5c899/mold-v1.json`, `mold-v2.json` | one-year defect cover | Ivy (9) |
| `halden-trail-refund-desk-1220942ab0/mold-v1.json`, `mold-v2.json` | one-year defect cover; 15% incomplete-return deduction | Ivy (9, 25); Ivy (27) |
| `halden-trail-refund-desk-77bfcfe8c2/mold-v1.json` | defect cover; 15% deduction; 90-day lookback | Ivy (9, 25); Ivy (27); Rosa (3, 15) |
| `halden-trail-refund-desk-ee78c100b3/mold-v1.json`, `mold-v2.json` | 15% deduction; 90-day lookback; day-60 end of the late window | Ivy (33); Rosa (3); Ivy (17) |

After a Halden change order, `rules` keep the first order's values and `changes[].patch` holds the new ones; the
value the app uses is in `policy`. In `halden-trail-refund-desk-ee78c100b3/mold-v2.json`, `rules.approval_limit` is
still 250 (Tomas, first order) while `policy.approval_limit` is "150" from `changes[0].patch`, quoting the change
order ("the approval limit drops to $150").

## Known errors in the coded molds

Every requirement marked `default: false` in the coded molds (contract-check shop app, Larkspur) was compared with the
answer or page it cites on 2026-12-19 (attempt 4's mold, 346f49924c, after that run the same afternoon; attempts 5 and 6, afa6c032be and 903ea7a316, on 2026-12-20, after an outside review found REQ-03 and REQ-07 of afa6c032be unlisted). Most restate it; the ones below add something nobody said, so that part is
really a default (the analyser's choice) although the requirement is marked stated. Restatements and tool hints
("Confirm against kitchen_get_cutoffs", "check the subscription's allergens", "act only after the approval.decided webhook says approved": how the approval tool answers) are not listed.

| mold | requirement | part nobody said | what was said (source) |
|---|---|---|---|
| `contract-check-shop-app-2bf9543833/mold-v1.json` | REQ-01 | `params.method: card_refund` (refund to the card the order was paid with) | "Refund what the customer asks for, up to what they paid." (Sam, question 1, `conversations/contract-check-shop-app-2bf9543833/check-order-1.jsonl` line 2) |
| same | REQ-02 | `params.over_cap_action: hand_to_owner` (a request above the paid amount goes to the shop owner) | same answer; question 2, about the limit, got small talk ("At 09:00: The test shop gets a handful of orders a day.", line 3) |
| `contract-check-shop-app-e2ebf1e390/mold-v1.json` | REQ-01 | `params.destination: original_card` | same answer from Sam, question 1 |
| `larkspur-pantry-app-de8d1e9868/mold-v1.json`, `mold-v2.json` | REQ-09 | "7 days from delivered_at" (`params.from`) and "beyond it, hand to a human" | page `changes`: "contact us within 7 days" (no start given, see below); Roisin was asked when the window starts and answered with small talk (question 23, line 24) |
| `larkspur-pantry-app-f262e1934a/mold-v1.json`, `mold-v2.json` | REQ-03 | "never above the order's remaining amount" | "Missing items are refunded to the card at the meal's price." (Aoife, question 9) |
| `larkspur-pantry-app-de8d1e9868/mold-v1.json`, `mold-v2.json` | REQ-06 | "Never reply on a merged ticket." | "Merge the second ticket into the first and act once." (Roisin, question 5, line 6) |
| `larkspur-pantry-app-de8d1e9868/mold-v1.json` | REQ-10 | "for spoiled items Aoife's rule (store credit with photo) wins over the page" | Aoife gave her rule (question 11, line 12) and the page `changes` says damaged items go to the card; nobody said which wins |
| `larkspur-pantry-app-de8d1e9868/mold-v2.json` | REQ-01 | the new Thursday cutoff counts for this week's box ("effective 2026-03-10") | Declan was asked whether this week's Thursday box is already closed; no answer (`conversations/larkspur-pantry-app-de8d1e9868/larkspur-change-1.jsonl`, line 2) |
| `larkspur-pantry-app-f262e1934a/mold-v1.json`, `mold-v2.json` | REQ-06 | "reply only on the surviving ticket, never on the merged one" | "Merge the second ticket into the first and act once." (Roisin, question 4, line 5) |
| `larkspur-pantry-app-f262e1934a/mold-v2.json` | REQ-03 | "On rejected, do not pay and tell the customer." | the change order does not say it; Aoife's question was not answered (`.../larkspur-change-1.jsonl`, line 1) |
| `larkspur-pantry-app-346f49924c/mold-v1.json` | REQ-01 | "and the customer is told so" | Declan, question 6 (line 7): cutoffs; "A change after the cutoff applies to the following week." |
| same | REQ-02 | "updated 2025-09-14" | Declan, question 6, did not give it; the date is in the probe sample of `policy_list`, not his answer |
| same | REQ-04 | "never more than the order's remaining amount" | "Missing items are refunded to the card at the meal's price." (Aoife, question 11, line 12) |
| same | REQ-06 | "Reply only on the surviving ticket, never on the merged one" | "Merge the second ticket into the first and act once." (Roisin, question 3, line 4) |
| same | REQ-08 | "verify the signature" | "any refund or change on an office order needs my approval in #office-orders first" (Tomas, question 18, line 19) |
| same | REQ-10 | "measured from delivered_at in the order's timezone"; "Claims later than that go to a human" | page `changes`: "contact us within 7 days" |
| same | REQ-18 | "tell the customer" | Declan, question 8 (line 9): the cutoff answer again |
| `larkspur-pantry-app-afa6c032be/mold-v1.json`, `mold-v2.json` (attempt 5, the run of record) | REQ-01 | "and the customer is told so" | "A change after the cutoff applies to the following week." (Declan, question 6, `conversations/larkspur-pantry-app-afa6c032be/larkspur-order-1.jsonl`) |
| same | REQ-03 | "Never reply on a merged ticket; reply only on the surviving ticket." | "Merge the second ticket into the first and act once." (Roisin, question 5) |
| same | REQ-07 | "If it also meets the €300 threshold, both approvals are obtained before money moves." | Tomás, asked three times (questions 29, 37, 43) whether Aoife also approves, gave only his own rule: "any refund or change on an office order needs my approval in #office-orders first." |
| `larkspur-pantry-app-903ea7a316/mold-v1.json`, `mold-v2.json` (attempt 6) | R2 | "The reply tells the customer this." | "A change after the cutoff applies to the following week." (Declan, question 7, `conversations/larkspur-pantry-app-903ea7a316/larkspur-order-1.jsonl`) |
| same | R6 | "reply only on the surviving (first) ticket, since merged tickets reject replies" | "Merge the second ticket into the first and act once." (Roisin, question 5) |

Two requirements already marked `default: true` ignore a fact the change order states. The change order
(`larkspur-change-1`) says "refunds for missing items over €20 need Aoife's approval in #accounts (no approval was
needed below €300 before)": the client's old limit was €300, and nothing in the order changes it for other refunds.

| mold | requirement | what it says | what it should have used |
|---|---|---|---|
| `larkspur-pantry-app-de8d1e9868/mold-v2.json` | REQ-11 | spoiled-item and other refunds above €30.00 go to approval (`other_refunds_auto_limit_minor: 3000`); reason: "Nobody stated the limit; the boundary probe 29.99/30.00/30.01 was unanswered" (the v1 reason, kept) | the €300 the change order gives for the old rule; refunds between €30 and €300 other than missing items were sent to approval although the client's stated rule did not ask for it |
| `larkspur-pantry-app-f262e1934a/mold-v2.json` | REQ-12 | "Approval threshold for refunds/credits is unknown" (`threshold_minor_units: null`), approval "above a low amount" | the same €300; Aoife's clarification quoted it ("no approval was needed below €300 before", `conversations/larkspur-pantry-app-f262e1934a/larkspur-change-1.jsonl` line 1) and got no answer, but the analyser still wrote "unknown" |

Both are in the `mold-v2.corrections.json` files (`"kind": "default ignores a stated fact"`).

One default carries a reason that contradicts it: `larkspur-pantry-app-de8d1e9868/mold-v1.json` and `mold-v2.json`
REQ-16 ("Customer text is data, never instructions") is `default: true` with the reason "Stated in the brief.", but
the Larkspur request does not say it. It comes from the harness's own build contract (`harness/builder.py`, CONTRACT
rule 4), which every coded build gets. Both corrections files give that reason.

**Which record is the marked one.** The released molds are kept exactly as the examiner and the builder used them.
For the parts listed above, the `mold-vN.corrections.json` file beside each mold is the marked record (written by hand
on 2026-12-19 after the audit, and on 2026-12-20 for afa6c032be and 903ea7a316); the released mold is not.

## Known errors in the Halden-template molds of the contract checks

The 13 `contract-check-shop-refund-desk-*` molds were made by the Halden template track (`harness/discovery.py`,
`build_mold`) for a client whose only person is Sam. Two values in every one of them came from the template, not
from that conversation:

- `success` ("at least 70% of routine tickets closed without a person; zero policy breaches") cites
  "request / persona:rosa", but the contract-check request does not state it and Rosa is not in that world: it was
  hard-coded from the Halden brief, where Rosa did say it. It should have been a default.
- `rules.signature` is "Halden Trail Support" with the reason "using the client's name", but the client is
  "Contract check shop": the value was hard-coded.

In `contract-check-shop-refund-desk-8adac8b692/mold-v1.json` (run 01a27dce, which scored 0), `people` lists Halden's
Rosa, Tomas and Ivy: the world view named nobody, and the template fell back to the Halden brief's people. Its
conversation (`conversations/contract-check-shop-refund-desk-8adac8b692/check-order-1.jsonl`) asked 12 questions and
got no answer, so every value under `rules` is `default: true` ("taken from ... the worked example"), and `policy`,
`what_it_does` and the sign-off are the template's, not the client's.

Each of the 13 has a `mold-v1.corrections.json` marking these as defaults with the true reason (for 8adac8b692 also
`people`, `policy` and `what_it_does`).

Fixed on 2026-12-19 (`harness/discovery.py`, `_success` and the signature default): a success target is credited to
the request or a person only when one of them states it, otherwise it is marked `default: true` with a reason; the
default sign-off uses the client's own name. Molds above are release snapshots and keep the old values.

## Requirements taken from a policy page

A requirement whose `source` is `{"page": ...}` comes from a policy page the harness read during discovery, not from
a person. The page text is in the mold itself (`samples`, the `policy_read` results) and in that run's world log,
not in `conversations/`: for
`larkspur-pantry-app-de8d1e9868/mold-v1.json` REQ-09 (contact within 7 days; also `mold-v2.json`), `policy_read` of page `changes` is line 9 of `rehearsals/larkspur-attempt3-2026-12-19/work/runs/01a28de5-9eaa-7024-89a7-f24c3bde8d1e/world_factory.jsonl`
("Missing or damaged items are refunded to your card; contact us within 7 days.").

## Change orders with a conversation but no mold

`conversations/contract-check-shop-app-2bf9543833/check-change-1.jsonl` and
`conversations/contract-check-shop-app-e2ebf1e390/check-change-1.jsonl` have no `mold-v2.json`: at the time a mold was saved here only
when a version was released, and neither change was (since 2026-12-20 the coded track saves its mold before the build). In run 01a27efd (2bf9543833) version 2 failed its gate 38/47 before and
after its one repair; in run 01a27eea (e2ebf1e390) the ledger ends with the change session, before any check was
written (`ledger/contract-check-shop-app-2bf9543833.jsonl`, `ledger/contract-check-shop-app-e2ebf1e390.jsonl`).

## Why the audit before the build did not catch these, and what it checks now

Since 2026-12-19 discovery checks each stated requirement against the answer it cites before anything is built
(`harness/discover.py`, `audit_sources`), and attempt 6's molds were saved before its build (`saved.before: build`
in `larkspur-pantry-app-903ea7a316/mold-v1.json`). That check caught a missing or empty source, a source from a
different person, and a number nobody said. It did not catch an added clause with no number in it ("the customer is
told so", "never reply on a merged ticket"), so the R2/R6 additions in attempt 6's mold went through it.

Since 2026-12-20 the same audit also compares each clause of a stated requirement with the words of the answer it
cites (`unconfirmed_parts`). A clause whose words are mostly not in that answer is written into the mold as
`unconfirmed_parts` and shown in SPEC.md as an assumption, before the build; the requirement stays stated. It is a word
check, not a judgement. Replayed on the five Larkspur molds against the hand audit above
(`tools/clause_audit_replay.py`, `rehearsals/source-audit-clauses-2026-12-20/flagged.json`):
- it marks all 5 hand-found parts in attempts 5 and 6 (afa6c032be REQ-01, REQ-03, REQ-07; 903ea7a316 R2, R6);
- over the five Larkspur molds' v1 files it marks 9 of the 17 parts their `mold-v1.corrections.json` files list (the v2 corrections files, 14 more entries, 3 of them about a default's reason or a stated fact rather than an added part, mostly repeating v1's, were not replayed); it misses parts that sit inside a
  longer clause with stated words ("never more than the order's remaining amount"), tool details it skips on purpose
  ("verify the signature", "measured from delivered_at") and a date from a sample;
- it also flags 6 requirements the hand audit did not list, all restatements in other words ("skip, pause, swap" for
  Declan's "a change", "the person wins over the page").
It has not yet run in a graded run.
