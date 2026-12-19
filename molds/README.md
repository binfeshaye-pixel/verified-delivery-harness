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
