# Molds

The harness writes each product's mold as `mold.json` in that product's own repository and commits it with every
release (`harness/factory.py`, `build_version`; `harness/builder.py`). So that the harness repository alone shows
them, each file here is the `mold.json` of one release, taken unchanged from the release commit named in
RELEASES.md: `molds/<product>/mold-v<version>.json` = `git show <commit>:mold.json` in
`https://github.com/binfeshaye-pixel/<client>`. The conversation behind each mold is
`conversations/<product>/<order>.jsonl`.

In each mold, every requirement has `source` (the person and question number, a policy page or the change order),
`default` (true when nobody stated it) and `based_on`; every decision has a `reason`.
