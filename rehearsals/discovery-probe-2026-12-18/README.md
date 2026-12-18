# Discovery probe after raising the follow-up budget (2026-12-18, before Final 1)

Same probe as `../discovery-probe-2026-12-15/` (`tools/discovery_probe.py`, testkit/topic_world.py: 9 rules, each
known to one person and said only when asked about its topic), after `harness/discover.py` went from 10 follow-ups
over two rounds to 24 over up to four rounds (60 questions in all at most), 3 to 5 first questions per person, and
a rule to ask about each topic a person points to.

| | 2026-12-15 | 2026-12-18 |
|---|---|---|
| rules in the mold | 9/9 | 9/9 |
| questions | 22 | 38 (round 1: 15, then 7, 7, 7, 2) |
| answered on topic | 13 | 23 |
| time, model cost | 80 s, $0.14 | 138 s, $0.34 |

Why: on Halden the template track needed about 50 questions to surface 16 of 17 hidden requirements; the coded
track (used for an unseen client) would have stopped at about a dozen follow-ups.
