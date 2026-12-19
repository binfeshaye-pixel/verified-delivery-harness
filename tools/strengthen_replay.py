"""Replay the gate's strengthening pass (factory._strengthen) on a version a run already released.

    python tools/strengthen_replay.py <work_root> <product_id> <version> <mold.json> <out_dir>

<work_root> is a copy of a run's harness work directory holding deployments/<product>/v<version>/ (the released
app) and examiner/<product base>/checks-v<version>.json (the checks it was gated with). The released app is gated
again with those checks (12 planted bugs, as in the run), then, if the checks catch fewer planted bugs than
HARNESS_MUTANT_MIN, the examiner model (routing stage `examine`) writes checks for the survivors exactly as the
harness now does before a release. Ledger rows and gate records go to <out_dir> (ledger/, runs/gate/, examiner/).
This calls the examiner model once.
"""
import json
import os
import shutil
import sys
import threading

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from harness import agent_gate, examiner  # noqa: E402
from harness.factory import Factory  # noqa: E402
from harness.store import Store  # noqa: E402


class Replay(Factory):
    """Only what _strengthen needs: a root for its records, a store, no world, no server."""

    def __init__(self, root):  # noqa: D107 - deliberately not Factory.__init__ (no isolation setup, no restore)
        self.root = root
        for d in ("ledger", "runs", "data"):
            os.makedirs(os.path.join(root, d), exist_ok=True)
        self.store = Store(os.path.join(root, "data", "replay.db"))
        self.lock = threading.RLock()

    def _set(self, *a, **k):
        pass


def main(work, pid, version, mold_path, out):
    base = pid.rsplit("-", 1)[0]
    snap = os.path.join(work, "deployments", pid, f"v{version}")
    checks_doc = examiner.load(os.path.join(work, "examiner", base, f"checks-v{version}.json"))
    with open(mold_path, encoding="utf-8") as f:
        mold = json.load(f)
    os.makedirs(out, exist_ok=True)
    os.makedirs(os.path.join(out, "examiner", base), exist_ok=True)
    shutil.copy(os.path.join(work, "examiner", base, f"checks-v{version}.json"),
                os.path.join(out, "examiner", base, f"checks-v{version}.json"))
    n = int(os.environ.get("HARNESS_MUTANTS", "12"))
    verdict = agent_gate.run_gate(snap, checks_doc, n_mutants=n)
    print(f"gate on the released v{version}: passed={verdict['passed']} {verdict['passed_count']}/{verdict['total']}, "
          f"planted bugs {verdict['mutants_caught']}/{verdict['mutants_total']}")
    f = Replay(out)
    o = {"order_id": f"strengthen-replay-v{version}", "product_id": pid, "run_id": "strengthen-replay"}
    v = f._strengthen(o, pid, version, mold, checks_doc, snap, verdict, "replay", "new")
    s = v.get("strengthened")
    print(json.dumps({"before": s and s["before"], "after": [v["mutants_caught"], v["mutants_total"]],
                      "added": s and s["added"], "failing_new_checks": s and [x["id"] for x in s["failing_new_checks"]],
                      "unobservable": s and s["unobservable"], "error": s and s["error"],
                      "weak_checks": v.get("weak_checks"), "mutants": v.get("mutants")}, indent=1, default=str))


if __name__ == "__main__":
    main(*sys.argv[1:6])
