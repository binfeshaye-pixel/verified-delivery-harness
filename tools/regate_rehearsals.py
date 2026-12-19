"""Re-run the release gate, on the current harness code, over the coded rehearsals' accepted versions.

For each rehearsal with a products/*.bundle: every version in its RELEASES.md is checked out from the bundle and
gated with the checks the examiner wrote for it (examiner/<product>/checks-v<N>.json, 12 planted bugs), less
any the arbiter ruled wrong in that release (runs/gate/<product>-v<N>.json, `arbiter`). This is
how the rehearsal READMEs' "the gate gives the same verdicts on the final code" is checked. No model is called.

    python tools/regate_rehearsals.py [--save] [rehearsals/pine-valley-2026-12-15 ...]

--save writes each verdict's public summary (per check: money, runs, re-sent, passed) to <rehearsal>/regate/.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from harness import agent_gate, examiner  # noqa: E402


def releases(root):
    rows = []
    with open(os.path.join(root, "RELEASES.md"), encoding="utf-8") as f:
        for line in f:
            m = re.match(r"\|\s*([\w.-]+)\s*\|\s*(\d+)\s*\|\s*([0-9a-f]{40})\s*\|", line)
            if m:
                rows.append(m.groups())
    return rows


def main(roots, rejudge=False, save=False):
    ok = True
    for root in roots:
        bundles = glob.glob(os.path.join(root, "products", "*.bundle"))
        if not bundles:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            for b in bundles:
                base = os.path.basename(b)[:-len(".bundle")]
                wt = os.path.join(tmp, base)
                subprocess.run(["git", "clone", "-q", b, wt], check=True)
                for pid, version, sha in releases(root):
                    if not pid.startswith(base):
                        continue
                    subprocess.run(["git", "-C", wt, "checkout", "-q", sha], check=True)
                    snap = os.path.join(tmp, f"{base}-v{version}")
                    shutil.copytree(os.path.join(wt, "app"), os.path.join(snap, "app"),
                                    ignore=shutil.ignore_patterns("__pycache__"))
                    doc = examiner.load(os.path.join(root, "examiner", base, f"checks-v{version}.json"))
                    # checks the arbiter ruled wrong in that release stay dropped, as they were when it shipped
                    rec = os.path.join(root, "runs", "gate", f"{pid}-v{version}.json")
                    dropped = []
                    if os.path.exists(rec):
                        with open(rec, encoding="utf-8") as f:
                            dropped = [r["check"] for r in json.load(f).get("arbiter") or []
                                       if r.get("verdict") == "check_wrong"]
                    if rejudge:     # --rejudge: run the arbiter-dropped checks too, under today's judge
                        dropped = []
                    v = agent_gate.run_gate(snap, doc, n_mutants=12, dropped_by_arbiter=dropped)
                    if save:        # --save: keep the verdict (no expected values) beside the rehearsal
                        os.makedirs(os.path.join(root, "regate"), exist_ok=True)
                        with open(os.path.join(root, "regate", f"{pid}-v{version}.json"), "w", encoding="utf-8") as f:
                            json.dump({"product": pid, "version": version, "commit": sha,
                                       **agent_gate.public_summary(v)}, f, indent=1, default=str)
                    ok &= bool(v["passed"])
                    print(f"{os.path.basename(root)} {base} v{version} {sha[:8]}: "
                          f"{'pass' if v['passed'] else 'FAIL'} {v['passed_count']}/{v['total']} checks, "
                          f"{v['mutants_caught']}/{v['mutants_total']} planted bugs caught, "
                          f"{len(v['invalid_checks'])} set aside, arbiter-dropped {dropped or 'none'}, requirements not tested: "
                          f"{v['requirements_unjudged'] or 'none'}" + (f", failures {v['failures'][:3]}"
                                                                     if not v["passed"] else ""), flush=True)
    return ok


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a not in ("--rejudge", "--save")]
    roots = args or sorted(glob.glob(os.path.join(HERE, "rehearsals", "*")))
    sys.exit(0 if main(roots, rejudge="--rejudge" in sys.argv[1:], save="--save" in sys.argv[1:]) else 1)
