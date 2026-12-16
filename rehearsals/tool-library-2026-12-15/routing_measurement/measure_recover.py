"""Measure the examiner's re-cover pass on Opus vs Sonnet, on the tool library's real change order 1 input."""
import sys, json, glob, time
sys.path.insert(0, sys.argv[1])
from harness import examiner, agent_gate, agents
S = sys.argv[2]
mold = json.load(open(S + "/lib_v2_mold.json", encoding="utf-8"))
v2 = examiner.load(glob.glob(S + "/mc/run4/examiner/*/checks-v2.json")[0])
redo = v2["recovered_for"]
base = {**v2, "checks": [c for c in v2["checks"] if "-gap-" not in c["id"]]}
snap = glob.glob(S + "/mc/run4/deployments/*/v2")[0]
out = {}
for alias in sys.argv[3:]:
    be = agents.ClaudeCLIModel(agents.model_id(alias))
    t0 = time.time()
    doc, us = examiner.write_checks(mold, be, max_checks=2 * len(redo) + 2, focus=redo, old_checks=base, recover=True)
    secs = time.time() - t0
    cov = examiner.coverage(mold, doc["checks"])
    g = agent_gate.run_gate(snap, {**base, "checks": doc["checks"]}, n_mutants=12)
    out[alias] = {"model": agents.model_id(alias), "seconds": round(secs, 1),
                  "cost_usd": round(sum(u.get("cost_usd") or 0 for u in us), 4),
                  "checks": len(doc["checks"]), "malformed_dropped": len(doc.get("dropped", [])),
                  "requirements_covered": sum(1 for r in redo if cov.get(r)), "of": len(redo),
                  "pass_on_accepted_v2": f"{g['passed_count']}/{g['total']}",
                  "invalid": len(g.get("invalid_checks") or []),
                  "mutants_caught": f"{g['mutants_caught']}/{g['mutants_total']}"}
    print(alias, json.dumps(out[alias]), flush=True)
json.dump(out, open(S + "/measure_recover.json", "w"), indent=1)
