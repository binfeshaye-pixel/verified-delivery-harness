# Molds

The harness writes each product's mold as `mold.json` in that product's own repository and commits it with every
release (`harness/factory.py`, `build_version`; `harness/builder.py`). So that the harness repository alone shows
them, each file here is the `mold.json` of one release, taken unchanged from the release commit named in
RELEASES.md: `molds/<product>/mold-v<version>.json` = `git show <commit>:mold.json` in
`https://github.com/binfeshaye-pixel/<client>`. The conversation behind each mold is
`conversations/<product>/<order>.jsonl`.

Halden molds (`rules`): each value has its `source` (the person and their words) or `default: true` with a reason.
Coded molds (`requirements`): each requirement has `source`, `default` and, when it is a default, `reason`; a change
order's requirements also have `based_on`. Every decision has a `reason`. For a default, `source` names the question
that was asked about it, whose answer did not settle it, not a person who stated it (see CLAIMS.md, Gaps).

## Known errors in the Halden molds

Halden discovery's value patterns missed some wordings, so these values were said by a person but are marked
`default: true` (taken from the brief). The values match the brief, so no decision changed; only the `source` is
wrong. Line numbers are in `conversations/<product>/halden-order-1.jsonl`. The same list is under Gaps in CLAIMS.md.

| mold | value marked default | who said it (conversation line) |
|---|---|---|
| `halden-trail-refund-desk-360ca5c899/mold-v1.json` | one-year defect cover | Ivy (9) |
| `halden-trail-refund-desk-1220942ab0/mold-v1.json` | one-year defect cover; 15% incomplete-return deduction | Ivy (9, 25); Ivy (27) |
| `halden-trail-refund-desk-77bfcfe8c2/mold-v1.json` | defect cover; 15% deduction; 90-day lookback | Ivy (9, 25); Ivy (27); Rosa (3, 15) |
| `halden-trail-refund-desk-ee78c100b3/mold-v1.json`, `mold-v2.json` | 15% deduction; 90-day lookback; day-60 end of the late window | Ivy (33); Rosa (3); Ivy (17) |

After a Halden change order, `rules` keep the first order's values and `changes[].patch` holds the new ones; the
value the app uses is in `policy`. In `halden-trail-refund-desk-ee78c100b3/mold-v2.json`, `rules.approval_limit` is
still 250 (Tomas, first order) while `policy.approval_limit` is "150" from `changes[0].patch`, quoting the change
order ("the approval limit drops to $150").
