# Discovery probe (2026-12-15)

The coded rehearsals' mock people (Pine Valley, tool library) give one fixed answer to every question, so they show that discovery asks each person something, not that its follow-ups find what only one person knows. This probe tests that part on its own.

`tools/discovery_probe.py` runs the harness's discovery (`harness/discover.py`, the analyse model from `harness/routing.json`, here claude-sonnet-5-5) against `testkit/topic_world.py`: a paddle rental with three people, where each of 9 rules is known to one person and said only when that person is asked about its topic (matched by keywords); any other question gets "ask someone else". It then checks which rules reached the mold.

| file | what it shows |
|---|---|
| `conversation.jsonl` | Every question, who it went to, the round (1 = first questions, 2-3 = follow-ups) and the answer |
| `mold.json` | The mold discovery wrote (requirements with sources and params; defaults marked) |
| `score.json` | 9/9 rules in the mold, 22 questions, 13 answered on topic, 79.7 s, $0.14 |

What it shows:

- All 9 rules reached the mold with their exact numbers (REQ-01 to REQ-09), each citing the answer it came from.
- The late-return fee ($15 per hour, rounded up) is known only to Lena. The first two rounds asked Maya and got her price list instead; the third round asked Lena and found it. That is a follow-up doing its job, not the first question.
- Ten things nobody said (booking limits, fleet size, overdue steps, who approves refunds outside the rules) became defaults marked `"default": true` with the safe choice (hand to a person), as the mold rules ask.

Limits: one run, one model, keyword-matched personas (a question about the "late fee" reached Maya's pricing answer because it contains "fee"). It tests discovery only, not the build or the gate.
