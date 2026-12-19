# Strengthening replay on Larkspur attempt 5's released v1

`tools/strengthen_replay.py` gates the released v1 (`dffc6a9`) again with the checks it was released with, and
then runs `factory._strengthen` the way the harness now runs it before a push. Each round is one Opus call through
the harness's Claude Code login.

| round | checks in | planted bugs | added | failing on the released app | judged unobservable | cost, time |
|---|---|---|---|---|---|---|
| 1 (this folder) | 40 | 4/12 -> 7/12 | C41-C44 (as `v1-mut-C41`..`C44`) | `v1-mut-C40`: skip "the week of January 11th, 2027" | 3 | $0.4893, 177.4 s |
| 2 (`round2/`) | 44 | 7/12 -> 7/12 | 2 (ids restart at `v1-mut-C41` because the replay ran with a single round) | `v1-mut-C40`: skip "the week of January 4th, 2027" | 2 | $0.2590, 73.6 s |

Both failing checks are right, and the app is wrong. In v1's `app/desk.py` (line 466), a skip always uses
`timing["target_week"]`, the next box after the cutoff, whatever week the customer names. Round 1's failing check
was recorded by id and title only; round 2's is saved whole in
`round2/examiner/larkspur-pantry-app/failing-new-checks-v1.json`, as the harness now does.

Still surviving after round 2: `number at parse.py:5` and `number at parse.py:213`, plus the three judged
unobservable (`compare at desk.py:317`, `drop-write at desk.py:704`, `boolean at worldio.py:34`, each with a
reason in the gate record). 7/12 is below the 75% bar, so a release like this is now marked `weak_checks`, and its
issue stays open.
