# Rehearsal: Halden Trail mock shift (2026-12-15)

One run of `tools/mock_simhours.py` against the harness (template track, no model), on the code as submitted (123 holdout cases). The mock plays Sim Hours and the Halden Trail world from `testkit/fake_world.py`.

| Path | What it is |
|---|---|
| `mock_output.txt` | The mock's own output and score: 16/16 tickets right, 67 deliveries sent and answered (one is a deliberate retry of an earlier request id, so 66 unique request ids), 0 missed, 0 late; re-sends moved no money; change live 9.5 s after the order; a ticket sent while the change was being built (P2, $250: at the v1 approval limit, which needs approval only above it, and over v2's $150) waited for v2 and went for approval (`deferred`, served by version 2) |
| `runs/gate/*-v1.json`, `*-v2.json` | Gate verdicts: v1 136/136 checks and 9/9 planted bugs caught; v2 139/139 and 11/11 |
| `deliveries/` | Every delivery: request id, the version that served it, status and time (53 served by v1, 13 by v2; by kind: 24 tickets, 4 approval decisions, 38 heartbeats sent while the change was built), plus one row marked `replay`: the deliberate retry of request id `rq-fixed-1`, answered with its first answer. A re-send of a ticket that was waiting for approval is answered with where it stands now (`handled`, "since then approval A1 was approved"), not the first `deferred` |
| `ledger/` | Every stage run for the product. The analyse row reports 0 defaulted policy values: every policy number in the mold was read from a person's answer, and the mold records who said it and the exact words. Two design decisions in the mold are marked as defaults (an unstated condition is treated as unused; a rejected approval leaves the ticket with a person and moves no money) |
| `conversations/` | The 12 discovery questions with their answers, and the change order |
| `RELEASES.md` | v1 and v2 with commit, time and run |

The product repository the harness made is in `halden-trail-refund-desk.bundle` (restore it with `git clone halden-trail-refund-desk.bundle`); `halden-trail-refund-desk.gitlog.txt` lists its commits, which are the ones in `RELEASES.md` and `mock_output.txt`. The mock picks tickets and timings at random within its script, so another run gives different delivery counts: heartbeats keep coming until the change is reported live, so the count grows with how long the change takes (the container run in `rehearsals/container-2026-12-15/` answered 71).
