# Routing measurement: examiner re-cover pass, Opus vs Sonnet

`measure_recover.py` re-ran the examiner's re-cover pass (the checks it writes for unchanged requirements whose old checks were dropped as stale by a change order) on this rehearsal's change order 1: the v2 mold, the 22 requirements in `recovered_for`, and the kept v2 checks. Each model's new checks were gated alone against the v2 that was accepted in the run, with 12 planted bugs. It was run from a scratch copy of the run (paths in the script point there); `measure_recover.log` and `measure_recover.json` are its output.

| model | seconds | cost | checks | requirements covered | pass on accepted v2 | planted bugs caught |
|---|---|---|---|---|---|---|
| claude-opus-5-5 | 316.5 | $0.94 | 46 | 22/22 | 46/46 | 8/12 |
| claude-sonnet-5-5 | 214.7 | $0.43 | 46 | 22/22 | 45/46 | not run (gate failed) |

Decision: keep Opus (recorded in `harness/routing.json` `history`). Sonnet was cheaper and faster, but one of its checks failed on the app the run had accepted with its 89 checks. The script saved only totals, not that check or its result, so whether the check or the app was wrong is not recorded; in a real run either costs an arbiter call or a repair. It is also the builder's model. One sample per model, so this is a direction, not a rate.
