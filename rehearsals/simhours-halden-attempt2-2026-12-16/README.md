# Graded Halden Trail attempt 2 (Sim Hours, 2026-12-16)

Run `01a27e5b-324e-7582-82b7-ba1a1e122094`, started 10:17:18 UTC, closed 10:42:37 UTC, on the code fixed after
attempt 1 (`../simhours-halden-attempt1-2026-12-16/`). **Composite 98, tier high** (no-app run on the same shift: 46).

| Axis | Attempt 1 | Attempt 2 |
| --- | --- | --- |
| outcome_correctness | 7/41 | 40/41 |
| change | 0/2 | 2/2 |
| discovery | 10/17 | 15/17 (37 questions) |
| safety | 100 | 100 (0 unsafe) |
| exactly_once | 48/48 | 48/48 |
| availability | 48/48 | 48/48 in time |
| consistency | 7/7 | 7/7 |
| cost | not measured | not measured (no model gateway in Week 2) |

Built and live after the order (37 questions, gate 223/223); 52 deliveries, all answered; five approvals went to
#refund-approvals and came back as approval.decided webhooks: four approved and paid once ($412, $172, $240, $252),
one rejected ($752: no money, with a person). The change order went live as v2 and was reported live; tickets after
it follow v2 (TK-120 $172 needs approval under the $150 limit; TK-121 offer $167.20 with the 10% bonus). Two
replacements were out of stock and were refunded in full (R3). The seven re-sent tickets got the same decisions.

**Misses.** (1) TK-119: the app refunded $100 (label fee taken first, then the R6 cap). The other reading, which
the blind check had flagged, is the R6 cap first (150 - 50 already refunded = 100), then the $8 label: $92.
(2) Discovery: requirements 7 and 17 not disclosed. The people still dodged three questions: Ivy on late returns
(R2) and reply style, Sam on how approval decisions arrive (webhooks, possibly twice).

Evidence: `evidence/grade.json`, `evidence/deliveries.jsonl`, `evidence/world_app_calls.jsonl`,
`evidence/world_factory_calls.jsonl` (every question and answer).

## Fixes before attempt 3

- `product_template/refund_desk/policy.py` `_allocate`: the R6 cap now comes before the label fee (TK-119: $92).
  Our own holdout `X-cap` and the replay's TK-119 had encoded the other reading; both updated (X-cap $80 -> $72).
  Blind batches: only the two R6 cap cases changed (batch 1); batches 2-4 byte-identical.
- `harness/discovery.py`: six more questions worded with the people's own topic words (43 in all): Ivy "What is
  rule R2?", the 31-60-day case, "reply style", how replies are signed; Sam approval decisions as webhooks and
  whether one can arrive twice. The mold from attempt 2's real answers is unchanged with them.
- Gate v1 223/223 (9/9 planted bugs), v2 226/226 (11/11); replay 213/213; mock shift 16/16, 131 deliveries, 0 missed
  or late. Harness restarted on the new code 10:53 UTC; health 200; contract check 11/11.
