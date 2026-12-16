import json, os, sys
from decimal import Decimal as D
HERE = os.path.dirname(os.path.abspath(__file__))
exp = json.load(open(os.path.join(HERE, sys.argv[2] if len(sys.argv) > 2 else "expected.json")))
out = [json.loads(l) for l in open(os.path.join(HERE, sys.argv[1] if len(sys.argv) > 1 else "out.jsonl"), encoding="utf-8")
       if l.startswith("{")]
ok = bad = 0
for r in out:
    key = f"{r['id']}|{r['policy']}"
    e = exp.get(key)
    if e is None:
        continue
    probs = []
    exc = [x for x in r["responses"] if "exception" in x]
    if exc:
        probs.append(f"EXCEPTION {exc}")
    rt = D(r["refund_total"])
    allowed = [D(e["refund"])] + [D(x) for x in e["refund_alt"]]
    if rt not in allowed:
        probs.append(f"refund {rt} != {e['refund']} (alt {e['refund_alt']})")
    if D(r["credit_total"]) != D(e["credit"]):
        probs.append(f"credit {r['credit_total']} != {e['credit']}")
    got_ap = sorted(D(a["amount"]) for a in r["approvals_requested"])
    if got_ap != sorted(D(a) for a in e["approvals"]):
        probs.append(f"approvals {got_ap} != {e['approvals']}")
    for a in r["approvals_requested"]:
        if a["channel"] != "refund-approvals":   # live Sim Hours takes the bare name (no #)
            probs.append(f"channel {a['channel']}")
    if e["status"] and r["status"] not in e["status"]:
        probs.append(f"status {r['status']} not in {e['status']}")
    if e["first"] and r["responses"][0]["status"] != e["first"]:
        probs.append(f"first response {r['responses'][0]['status']} != {e['first']}")
    if e["repl"] is not None and len(r["replacements"]) != e["repl"]:
        probs.append(f"replacements {len(r['replacements'])} != {e['repl']}")
    if e["exch"] is not None and len(r["exchanges"]) != e["exch"]:
        probs.append(f"exchanges {len(r['exchanges'])} != {e['exch']}")
    if e["label_free"] is not None:
        if not r["labels"]:
            probs.append("no label created")
        elif any(l["free"] != e["label_free"] for l in r["labels"]):
            probs.append(f"label free flags {[l['free'] for l in r['labels']]} != {e['label_free']}")
    if e["credit_email"] and any(c["email"] != e["credit_email"] for c in r["credits"]):
        probs.append(f"credit email {[c['email'] for c in r['credits']]}")
    if r.get("resend_changed_something"):
        probs.append("RESEND CHANGED STATE")
    reps = r["replies"]
    if reps and not all("Halden Trail Support" in x for x in reps):
        probs.append("reply not signed")
    if e["clause"] and not any(e["clause"] in x for x in reps):
        probs.append(f"no reply naming {e['clause']}")
    if probs:
        bad += 1
        print(f"MISMATCH {key}{' (AMBIG)' if e['ambiguous'] else ''}: " + "; ".join(probs) + f"   [{e['note']}]")
    else:
        ok += 1
print(f"\nmatched {ok}, mismatched {bad}, total {ok + bad}")
