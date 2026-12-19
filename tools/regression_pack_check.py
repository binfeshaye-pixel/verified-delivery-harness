"""Offline checks for the regression pack (harness/regression.py, tools/make_replay_pack.py) and how the gate uses
it (factory._write_checks, factory._agent_build_gate_deploy). No model, no world: the examiner, the builder and the
gate are stubbed, so this tests the harness's own logic.

Run: python tools/regression_pack_check.py [<attempt-5 v1 app> <attempt-5 v2 app> [<attempt-6 v1 app> <attempt-6 v2 app>]]
With the app paths (copies of deployments/<product>/v<n> from those runs, not kept in this repository) the pack is
also played against the real apps: attempt 5's (composite 96) must pass every check made from its tickets and fail the 6-call outage copies (its
LK-21 weakness), attempt 6's must fail some.
Exit 0 = all pass.
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "tools"))
from harness import agent_gate, agents, builder, examiner, regression  # noqa: E402
from strengthen_replay import Replay  # noqa: E402

PACK = os.path.join(HERE, "checks", "packs", "larkspur-pantry.json")
RESULTS = []


def check(name, ok, detail=""):
    ok = bool(ok)
    RESULTS.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))


def selection():
    doc = json.load(open(PACK, encoding="utf-8"))
    n1 = sum(str(c.get("version")) == "1" for c in doc["checks"])
    n2 = sum(str(c.get("version")) == "2" for c in doc["checks"])
    c1, i1 = regression.pack_checks("larkspur pantry", "1")
    check("1 the client's pack is found without case", len(c1) == n1 and i1["used"] == n1, i1)
    check("1 every pack check is marked as one", all(regression.is_pack(c) for c in c1))
    check("1 another client gets nothing", regression.pack_checks("Halden Trail", "1") == ([], None))
    check("1 an empty client name gets nothing", regression.pack_checks("", "1") == ([], None))
    c2, i2 = regression.pack_checks("Larkspur Pantry", "2", "  " + doc["change_text"].upper() + "\n")
    check("1 the same change order (any case or spacing) gets the version-2 checks", len(c2) == n2 and n2 > 0, i2)
    c3, i3 = regression.pack_checks("Larkspur Pantry", "2", "Refunds over EUR 10 need approval.")
    check("1 a different change order gets none, and says why", c3 == [] and "differs" in (i3 or {}).get("why_none", ""),
          i3)
    os.environ["HARNESS_REGRESSION_PACKS"] = "0"
    check("1 HARNESS_REGRESSION_PACKS=0 turns packs off", regression.pack_checks("Larkspur Pantry", "1") == ([], None))
    os.environ.pop("HARNESS_REGRESSION_PACKS")
    with tempfile.TemporaryDirectory() as d:
        open(os.path.join(d, "a-broken.json"), "w").write("{not json")
        shutil.copy(PACK, os.path.join(d, "b.json"))
        cb, ib = regression.pack_checks("Larkspur Pantry", "1", pack_dir=d)
        check("1 a broken pack file is skipped, the next one used", len(cb) == n1 and ib["file"] == "b.json", ib)
    ids = [c["id"] for c in doc["checks"]]
    check("1 pack ids are unique and cannot collide with the examiner's (REG- prefix)",
          len(ids) == len(set(ids)) and all(i.startswith("REG-") for i in ids))
    # attempt 5's debrief marks LK-19 and LK-21 wrong; LK-21 failed on a payment outage, and its check expects
    # what attempt 6 did with it (graded right)
    gen = [c for c in doc["checks"] if not c.get("source")]
    check("1 the ticket graded wrong in the source run is not generated from it (LK-19); LK-8, graded right, is in",
          "REG-LK-19" not in [c["id"] for c in gen] and "REG-LK-8" in ids, doc.get("skipped"))
    hand = [c for c in doc["checks"] if c.get("source")]
    check("1 hand-written checks say where they come from and why",
          hand and all(c.get("why") and "guess" in c["source"] for c in hand), [c["id"] for c in hand])
    outs = [c for c in doc["checks"] if c.get("outages")]
    check("1 outage variants: the payment tool fails 6 times first, the same money is expected once",
          len(outs) >= 3 and all(c["outages"][0]["times"] == 6 and c["id"].endswith("-outage") for c in outs),
          [c["id"] for c in outs])

    # what the outage copy asks of an app, shown with two tiny apps on REG-LK-1-outage (the gate re-sends a
    # delivery that raised a temporary error, agent_gate.GATE_RESENDS times)
    lk1 = next(c for c in outs if c["id"] == "REG-LK-1-outage")

    class Raises:                       # tries once per delivery and lets the outage propagate: the harness re-sends
        def __init__(self, *a, **k):
            self.world = a[1]

        def handle(self, d):
            self.world.call("payments_refund", {"order_id": "LKO-1", "amount": 1250, "idempotency_key": "r-LK-1"})
            return {"status": "handled", "summary": "paid"}

    class HandsOff(Raises):             # attempt 5's way: 4 tries of its own, then a person is told; no money
        def handle(self, d):
            for _ in range(4):
                try:
                    return Raises.handle(self, d)
                except Exception:  # noqa: BLE001
                    pass
            self.world.call("teamchat_post", {"channel": "accounts", "text": "payments is down"})
            return {"status": "handled", "summary": "handed to a person: payments is down"}

    ok = agent_gate.run_check(type("M", (), {"App": Raises}), lk1, {}, resend=False)
    bad = agent_gate.run_check(type("M", (), {"App": HandsOff}), lk1, {}, resend=False)
    check("1 an app that lets the outage propagate pays once after the gate's re-sends; one that hands off after "
          "its own 4 tries fails", ok["passed"] and not bad["passed"], (ok["problems"], bad["problems"]))


def write_checks():
    """_write_checks adds the pack to the examiner's checks, and a change order swaps version 1's for version 2's."""
    root = tempfile.mkdtemp()
    f = Replay(root)
    f._base = lambda pid: "larkspur"
    rows = []
    f._ledger_usages = lambda pid, oid, run, stage, usages, t0, outcome, **kw: rows.append(outcome)
    saved = {}
    old = (examiner.write_checks, examiner.save, examiner.coverage, examiner.stale_checks, agents.model_for)
    try:
        examiner.write_checks = lambda mold, backend, **k: ({"checks": [{"id": "C01", "requirements": ["R1"]}],
                                                             "tool_kinds": {}}, [])
        examiner.save = lambda root_, base, version, doc: saved.setdefault(version, doc) and "x.json"
        examiner.coverage = lambda mold, checks: {"R1": ["C01"]}
        examiner.stale_checks = lambda mold, focus, keep, backend: ([], [])
        agents.model_for = lambda stage, gw=None: "stub"
        doc = json.load(open(PACK, encoding="utf-8"))
        o = {"order_id": "o1", "product_id": "larkspur-x", "run_id": "r", "client_name": "Larkspur Pantry",
             "request_text": "build"}
        mold = {"requirements": [{"id": "R1"}]}
        d1 = f._write_checks(o, mold, "1")
        n1 = sum(str(c.get("version")) == "1" for c in doc["checks"])
        check("2 version 1: examiner checks + the pack's version-1 checks",
              len(d1["checks"]) == 1 + n1 and d1["regression_pack"]["used"] == n1, len(d1["checks"]))
        check("2 the ledger row names the pack", "regression pack larkspur-pantry.json" in rows[-1], rows[-1])
        oc = {**o, "order_id": "c1", "request_text": doc["change_text"]}
        d2 = f._write_checks(oc, mold, "2", focus=["R9"], old_doc=json.loads(json.dumps(d1)))
        ids2 = [c["id"] for c in d2["checks"]]
        v1_ids = {c["id"] for c in doc["checks"] if str(c.get("version")) == "1"}
        v2_ids = {c["id"] for c in doc["checks"] if str(c.get("version")) == "2"}
        check("2 a change order keeps no version-1 pack check", not v1_ids & set(ids2), sorted(v1_ids & set(ids2))[:3])
        check("2 the same change order gets every version-2 pack check", v2_ids <= set(ids2))
        check("2 the examiner's unchanged check is kept", "C01" in ids2)
        d3 = f._write_checks({**oc, "request_text": "something else"}, mold, "2", focus=["R9"],
                             old_doc=json.loads(json.dumps(d1)))
        check("2 another change order gets no pack check at all",
              not any(regression.is_pack(c) for c in d3["checks"]) and d3["regression_pack"]["used"] == 0,
              d3.get("regression_pack"))
    finally:
        (examiner.write_checks, examiner.save, examiner.coverage, examiner.stale_checks, agents.model_for) = old


class Gate:
    """A scripted gate: the failing check ids for each attempt, in order; a re-gate with dropped ids passes when
    nothing else fails."""

    def __init__(self, seq):
        self.seq, self.calls = list(seq), []

    def __call__(self, snap, doc, n_mutants=12, dropped_by_arbiter=()):
        dropped = set(dropped_by_arbiter)
        failing = self.seq[min(len([c for c in self.calls if not c]), len(self.seq) - 1)] if not dropped else \
            self.calls_failing_last
        self.calls.append(sorted(dropped))
        if not dropped:
            self.calls_failing_last = failing
        left = [i for i in failing if i not in dropped]
        res = [{"id": c["id"], "passed": c["id"] not in left, "problems": ["expected 1 x payments_refund matching "
                                                                         "{'amount': 1250}, got 0"]
                if c["id"] in left else [], "observed": [{"tool": "payments_refund", "args": {"amount": 5000}}]}
               for c in doc["checks"] if c["id"] not in dropped]
        return {"passed": not left, "passed_count": sum(r["passed"] for r in res), "total": len(res),
                "results": res, "failures": [f"{i}: wrong" for i in left], "mutants": {}, "mutants_caught": 9,
                "mutants_total": 12, "seconds": 0}


def gate_loop(seq, kind="new", repairs=5):
    root = tempfile.mkdtemp()
    repo = os.path.join(root, "repo")
    os.makedirs(os.path.join(repo, "app"))
    open(os.path.join(repo, "app", "desk.py"), "w").write("x = 1\n")
    f = Replay(root)
    f.isolation = {"on": True}
    f._base = lambda pid: "larkspur"
    f._agent_repo = lambda pid: repo
    f._gh_plan_issue = lambda *a, **k: None
    f._gh_release_issue = lambda *a, **k: None
    f._push = lambda *a, **k: False
    f.deploy_app = lambda *a, **k: None
    f.pending_change = {}     # a change order releases its hold right after deploy_app
    f._record_release = lambda *a, **k: None
    f._release_links = lambda pid: {}
    f._repo_url = lambda pid, repo: "local"
    f._canaries = lambda pid: []
    f._deny_dirs = lambda: []
    f._agent_gate_record = lambda *a, **k: None
    f._strengthen = lambda o, pid, version, mold, doc, snap, verdict, commit, kind: verdict
    f._strengthen_repair = lambda o, pid, version, mold, doc, snap, verdict, commit, kind, repo, gh, budget: \
        (verdict, commit)
    ledger = []
    f.ledger = lambda pid, **kw: ledger.append(kw)
    f._ledger_usages = lambda *a, **k: None
    arbiter_saw = []
    gate = Gate(seq)
    builds = []
    old = (agent_gate.run_gate, agents.harness_for, agents.model_for, builder.build, builder.commit, builder.rewind,
           examiner.arbitrate)
    try:
        agent_gate.run_gate = gate
        agents.harness_for = lambda stage, gw=None: type("H", (), {"name": "stub", "model": "stub"})()
        agents.model_for = lambda stage, gw=None: "arb"
        builder.build = lambda *a, **k: builds.append(1) or (1, [], {"smoke": True, "own_tests": True,
                                                                       "summary": "", "saw_checks": []})
        builder.commit = lambda repo_, version, title, n, oid, run, sid, **k: f"c{len(builds)}"
        builder.rewind = lambda repo_, commit, branch: commit

        def arbitrate(mold, c, observed, problems, backend):
            arbiter_saw.append(c["id"])
            return {"verdict": "app_wrong", "reason": "stub"}, []
        examiner.arbitrate = arbitrate
        os.environ["HARNESS_REPAIRS"] = str(repairs)
        doc = {"checks": [{"id": "C01", "requirements": ["R1"]}, {"id": "REG-LK-10", "pack": "p.json"},
                          {"id": "REG-LK-15", "pack": "p.json"}], "tool_kinds": {}}
        o = {"order_id": "o1", "product_id": "larkspur-x", "run_id": "r", "virtual_now": "2026-03-09T07:00:00Z"}
        try:
            rel = f._agent_build_gate_deploy(o, {"app": None}, {"requirements": [{"id": "R1"}]}, doc, "1", kind,
                                             "t", "b")
            err = None
        except RuntimeError as e:
            rel, err = None, str(e)
        return rel, err, builds, gate.calls, arbiter_saw, ledger
    finally:
        (agent_gate.run_gate, agents.harness_for, agents.model_for, builder.build, builder.commit, builder.rewind,
         examiner.arbitrate) = old
        os.environ.pop("HARNESS_REPAIRS", None)


def gate():
    pack_only = ["REG-LK-10", "REG-LK-15"]
    rel, err, builds, calls, arb, ledger = gate_loop([pack_only])
    check("3 new build, only pack checks failing: released after 4 repairs, not 5",
          rel is not None and len(builds) == 5, f"builds={len(builds)} err={err}")
    check("3 the arbiter never rules on a pack check", not arb, arb)
    check("3 the release re-gate leaves out exactly the failing pack checks", calls[-1] == pack_only, calls)
    out = [x.get("outcome", "") for x in ledger if x.get("stage") == "evaluate"]
    check("3 the ledger records the regression-pack failures", any("2 regression-pack failures" in x for x in out),
          out[-1:])
    check("3 the release notes name them", "regression-pack checks still failing" in (rel or {}).get("notes", ""))
    rel, err, builds, calls, arb, ledger = gate_loop([pack_only], kind="change")
    check("3 change order, only pack checks failing: released after 2 repairs", rel is not None and len(builds) == 3,
          f"builds={len(builds)} err={err}")
    rel, err, builds, calls, arb, ledger = gate_loop([pack_only, []])
    check("3 a repair that fixes the pack checks is released normally, nothing left out",
          rel is not None and len(builds) == 2 and calls[-1] == [], calls)
    rel, err, builds, calls, arb, ledger = gate_loop([["C01"] + pack_only], repairs=3)
    check("3 an examiner check still failing (money) refuses the release as before, pack or not",
          rel is None and err and "gate refused" in err and len(builds) == 4, err)
    check("3 ... and the arbiter ruled on the examiner's check only", arb and set(arb) == {"C01"}, arb)


def real_apps(a5v1, a5v2, a6v1=None, a6v2=None):
    doc = json.load(open(PACK, encoding="utf-8"))
    mod_kinds = {}

    def play(snap, v):
        mod = agent_gate.load_app(snap, f"pack_{abs(hash(snap))}")
        cs = [c for c in doc["checks"] if str(c.get("version")) == v]
        return cs, [c["id"] for c in cs if not agent_gate.run_check(mod, c, mod_kinds)["passed"]]
    guesses = {c["id"] for c in doc["checks"] if c.get("source")}
    for snap, v in ((a5v1, "1"), (a5v2, "2")):
        cs, bad = play(snap, v)
        gen = [c for c in cs if c["id"] not in guesses and not c["id"].endswith("-outage")]
        out = [c["id"] for c in cs if c["id"].endswith("-outage")]
        check(f"4 attempt 5's v{v} (the run the pack came from) passes all {len(gen)} checks made from its tickets",
              not set(bad) - guesses - set(out), sorted(set(bad) - guesses - set(out)))
        # its real weakness: after its own 4 payment tries it hands the ticket to a person ("payments is down") and
        # moves no money; live that lost LK-21 (the hand-off post failed too, the re-send was swallowed by its
        # duplicate guard). A 6-call outage reaches that path; the old 3-call copies did not.
        check(f"4 ... and fails all {len(out)} outage copies, as LK-21 failed live", set(out) <= set(bad),
              sorted(set(out) - set(bad)))
        if v == "1":
            check("4 ... and fails the LK-19 guess (it handed LK-19 off, graded wrong)", "REG-LK-19" in bad, bad)
    for snap, v in ((a6v1, "1"), (a6v2, "2")):
        if snap:
            cs, bad = play(snap, v)
            check(f"4 attempt 6's v{v} fails some ({len(bad)}/{len(cs)}): the pack sees what its gate did not",
                  len(bad) > 0, bad)


def main(*apps):
    selection()
    write_checks()
    gate()
    if len(apps) >= 2:
        real_apps(*apps)
    print(f"{sum(RESULTS)}/{len(RESULTS)} passed")
    sys.exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    main(*sys.argv[1:])
