"""List, for a returning client, the question that first drew each rule out of each person in earlier runs.

    python tools/make_known_questions.py "<client name>" <out.json> <conversation.jsonl> [...]

People in Sim Hours answer by the words in a question, and some rules come out only to one wording: Declan's
weekly-report rule came out once in six Larkspur runs, in attempt 4, to "How many hours or days after delivery can
a customer report spoiled or missing items?", and the EUR 300 approval rule only in attempt 5. Discovery asks these
questions word for word in its first round (discover._ask_known), so a rule found once is not lost again.
Small talk ("At 09:00: ...") and invitations ("Ask me about ...") are left out: they are not rules.
"""
import json
import re
import sys

NOT_A_RULE = re.compile(r"^At \d{1,2}:\d{2}:|ask me about|what would you like to know|we want every customer sorted|"
                        r"^i look after", re.I)


def main(client, out, *paths):
    found = {}          # (persona, answer) -> (question, file)
    for p in paths:
        with open(p, encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                a, q, who = str(r.get("answer") or "").strip(), r.get("question"), r.get("persona_id")
                if not (a and q and who) or NOT_A_RULE.search(a):
                    continue
                found.setdefault((who, a), (q, p.replace("\\", "/")))
    rows = [{"persona_id": who, "question": q, "drew": a[:300], "first_seen": src}
            for (who, a), (q, src) in sorted(found.items())]
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"client": client, "about": __doc__.strip().splitlines()[0], "questions": rows}, f, indent=1,
                  ensure_ascii=False)
    print(f"{len(rows)} questions -> {out}")
    for r in rows:
        print(f"  {r['persona_id']:8s} {r['question'][:80]!r} -> {r['drew'][:60]!r}")


if __name__ == "__main__":
    main(*sys.argv[1:])
