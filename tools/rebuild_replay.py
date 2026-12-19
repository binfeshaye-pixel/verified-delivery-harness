"""Rebuild a coded product's first version from a saved mold through the harness's real build path, offline.

    python tools/rebuild_replay.py <work_root> <mold.json> <checks-v1.json> <product_id> [extra_checks.json ...]

It runs `Factory._agent_build_gate_deploy` as a live order does: the coding harness builds, then the gate runs
with symptom-only repairs, the arbiter, the strengthening pass and its repairs. Only what reaches outside is
switched off: the GitHub issue and push, deploying into the traffic channel, and RELEASES.md. Ledger rows, gate
records and the product repository go under <work_root>. Afterwards each extra checks file (same format as the
examiner's, e.g. regression checks for a run's misses) is run against the released app, and the result is printed.
Model calls go through the harness's own login (builder: Claude Code + Sonnet; examiner and arbiter: Opus).
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from harness import agent_gate, examiner, regression  # noqa: E402
from harness.factory import Factory  # noqa: E402


def main(work, mold_path, checks_path, pid, *extra):
    os.makedirs(work, exist_ok=True)
    f = Factory(work)
    # nothing leaves this machine: no GitHub, no deploy into the traffic channel, no RELEASES.md row
    f._gh_plan_issue = lambda *a, **k: None
    f._gh_release_issue = lambda *a, **k: None
    f._push = lambda pid, repo, tag=None: False
    f.deploy_app = lambda *a, **k: None
    f._record_release = lambda *a, **k: None
    f._release_links = lambda pid: {}
    f._set = lambda oid, **kw: print("STATUS", kw.get("stage"), "-", kw.get("note"), flush=True)
    with open(mold_path, encoding="utf-8") as fh:
        mold = json.load(fh)
    mold = {k: v for k, v in mold.items() if k != "saved"}
    mold["product_id"] = pid
    checks_doc = examiner.load(checks_path)
    # the client's regression pack, as _write_checks adds it in a live order (harness/regression.py)
    pc, pinfo = regression.pack_checks(mold.get("client"), "1")
    if pinfo:
        checks_doc["checks"] = [c for c in checks_doc["checks"] if not regression.is_pack(c)] + pc
        checks_doc["regression_pack"] = pinfo
        print("PACK", json.dumps(pinfo, default=str))
    o = {"order_id": "rebuild-replay-1", "product_id": pid, "run_id": "rebuild-replay", "client_name": mold.get("client"),
         "virtual_now": "2026-03-09T07:00:00Z", "request_text": mold.get("request")}
    f.store.put("mold", pid, mold)
    f._save_mold(pid, "1", mold)
    title = f"Build the {mold.get('client')} {mold.get('app_kind')}"
    body = (f"Build the first version of the {mold.get('app_kind')} described in SPEC.md.\n\n"
            f"Client request:\n\n> {mold.get('request') or ''}\n")
    release = f._agent_build_gate_deploy(o, {"app": None}, mold, checks_doc, "1", "new", title, body)
    print("RELEASE", json.dumps(release, default=str))
    snap = os.path.join(work, "deployments", pid, "v1")
    mod = agent_gate.load_app(snap, "rebuild_extra")
    out = {}
    for p in extra:
        doc = examiner.load(p) if p.endswith("checks-v1.json") else json.load(open(p, encoding="utf-8"))
        kinds = {**(checks_doc.get("tool_kinds") or {}), **(doc.get("tool_kinds") or {})}
        rows = []
        for c in doc.get("checks") or []:
            c = c.get("check", c)       # failing-new-checks files wrap each check
            r = agent_gate.run_check(mod, c, kinds)
            rows.append({"id": c["id"], "title": c.get("title"), "passed": bool(r.get("passed")),
                         "problems": (r.get("problems") or [r.get("invalid")])[:3],
                         "writes": [(x.get("tool"), x.get("args")) for x in (r.get("observed") or [])
                                    if isinstance(x, dict)][:12]})
        out[os.path.basename(p)] = rows
        print("EXTRA", os.path.basename(p), f"{sum(r['passed'] for r in rows)}/{len(rows)} passed")
        for r in rows:
            print("  ", "PASS" if r["passed"] else "FAIL", r["id"], "-", r["title"], "" if r["passed"] else r["problems"])
    with open(os.path.join(work, "extra_checks_result.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, default=str)


if __name__ == "__main__":
    main(*sys.argv[1:])
