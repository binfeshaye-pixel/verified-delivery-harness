"""Replay the source audit's clause check (discover.unconfirmed_parts, added 2026-12-20) on every saved Larkspur mold
and its conversation, and compare what it flags with the hand audit in molds/README.md ("Known errors").
No model, no world. Writes rehearsals/source-audit-clauses-2026-12-20/flagged.json.

Run: python tools/clause_audit_replay.py
"""
import copy
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from harness import discover  # noqa: E402

def hand_parts(pid):
    """The parts the hand audit marked (the `mold-v1.corrections.json` beside the mold), by requirement."""
    p = os.path.join(HERE, "molds", pid, "mold-v1.corrections.json")
    if not os.path.exists(p):
        return {}
    out = {}
    for c in json.load(open(p, encoding="utf-8")).get("corrections", []):
        if c.get("kind") != "default with a wrong reason":
            out.setdefault(c["requirement"], []).append(c["part"])
    return out


def overlaps(part, flagged):
    a = discover._stems(part)
    return any(part in f or f in part or (a and len(a & discover._stems(f)) / len(a) >= 0.5) for f in flagged)


def main():
    out = {"what": __doc__.strip().splitlines()[0], "molds": {}}
    caught = missed = 0
    for mf in sorted(glob.glob(os.path.join(HERE, "molds", "larkspur-pantry-app-*", "mold-v1.json"))):
        pid = os.path.basename(os.path.dirname(mf))
        m = json.load(open(mf, encoding="utf-8"))
        qa = []
        for cf in glob.glob(os.path.join(HERE, "conversations", pid, "*.jsonl")):
            qa += [d for d in map(json.loads, open(cf, encoding="utf-8")) if "n" in d and "order" in os.path.basename(cf)]
        rs = copy.deepcopy(m["requirements"])
        made_default = discover.audit_sources(rs, qa, m.get("samples"), m.get("view_excerpt"), m.get("request"))
        flagged = {r["id"]: r["unconfirmed_parts"] for r in rs if r.get("unconfirmed_parts")}
        hand = hand_parts(pid)
        defaults = {r["id"] for r in rs if r.get("default")}
        result = {}
        for rid, parts in hand.items():
            for part in parts:
                hit = rid in defaults or overlaps(part, flagged.get(rid, []))
                caught += hit
                missed += not hit
                result[f"{rid}: {part}"] = "caught" if hit else "missed"
        out["molds"][pid] = {"stated": sum(1 for r in rs if not r.get("default")),
                             "made_default_by_numbers": made_default, "flagged_parts": flagged,
                             "hand_audit_parts": result,
                             "flagged_not_in_hand_audit": {k: v for k, v in flagged.items() if k not in hand}}
    out["hand_audit_parts_caught"] = f"{caught}/{caught + missed}"
    d = os.path.join(HERE, "rehearsals", "source-audit-clauses-2026-12-20")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "flagged.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"hand-audit parts caught: {out['hand_audit_parts_caught']}; "
          f"flagged elsewhere: {sum(len(v['flagged_not_in_hand_audit']) for v in out['molds'].values())} requirements")


if __name__ == "__main__":
    main()
