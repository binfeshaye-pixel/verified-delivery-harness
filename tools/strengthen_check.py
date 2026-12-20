"""Offline checks for the gate's strengthening pass (factory._strengthen, agent_gate.survivors / mutant_score).

No model and no world: the examiner, the app loader, the single-check runner and the gate are stubbed, so this
tests the harness's own logic (when the pass runs, which new checks are kept, what is recorded).
The real run on Larkspur attempt 5's released v1 is in rehearsals/larkspur-attempt5-2026-12-19/strengthen/.

Run: python tools/strengthen_check.py   (exit 0 = all pass)
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "tools"))
from harness import agent_gate, agents, builder, examiner, github_app  # noqa: E402
from strengthen_replay import Replay  # noqa: E402

CALLS = {"examiner": 0, "survivors": []}
_REAL_SAVE = examiner.save


def _save_stub(root, base, version, doc, name=None):
    """The checks file itself is not written; a named record (failing-new-checks) is, the real way."""
    return _REAL_SAVE(root, base, version, doc, name=name) if name else os.path.join(root, "checks.json")


def verdict(caught, total=12):
    muts = {f"compare at desk.py:{i + 1}": (["C01"] if i < caught else []) for i in range(total)}
    return {"passed": True, "passed_count": 3, "total": 3, "mutants_caught": caught, "mutants_total": total,
            "mutants": muts, "attempt": 2, "arbiter": {"ruling": "kept"}}


def stub(write_raises=False, regate_passes=True, regate_caught=9):
    def write_checks(mold, backend, max_checks=0, old_checks=None, survivors=None):
        CALLS["examiner"] += 1
        CALLS["survivors"].append([x["planted_bug"] for x in survivors or []])
        if write_raises:
            raise RuntimeError("examiner down")
        return ({"checks": [{"id": "C41", "title": "good"}, {"id": "C42", "title": "bad"}],
                 "unobservable": [{"planted_bug": "compare at desk.py:12", "why": "no rule"}],
                 "tool_kinds": {"x_tool": "read"}}, [])
    examiner.write_checks = write_checks
    examiner.save = _save_stub
    agents.model_for = lambda stage, gw=None: "stub-backend"
    agent_gate.load_app = lambda snap, name: object()
    agent_gate.run_check = lambda mod, c, kinds: ({"passed": True} if c["title"] == "good"
                                                 else {"passed": False, "problems": ["expected handled"]})
    agent_gate.run_gate = lambda snap, doc, n_mutants=12: {**verdict(regate_caught), "passed": regate_passes,
                                                          "total": len(doc["checks"]),
                                                          "passed_count": len(doc["checks"])}


def run(f, v, kind="new", doc=None):
    doc = doc if doc is not None else {"checks": [{"id": "C01"}, {"id": "C02"}, {"id": "C03"}], "tool_kinds": {}}
    o = {"order_id": "o1", "run_id": "r1"}
    return f._strengthen(o, "shop-abc123", "1", {"requirements": []}, doc, "/nowhere", v, "c0ffee", kind), doc


def main():
    results = []

    def check(name, ok, detail=""):
        ok = bool(ok)
        results.append(ok)
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))

    root = tempfile.mkdtemp()
    f = Replay(root)
    f._base = lambda pid: "shop"
    f._agent_gate_record = lambda pid, version, attempt, commit, v, doc: f.__dict__.setdefault("records", []).append(
        (attempt, agent_gate.public_summary(v)))
    rows = []
    f._ledger_usages = lambda pid, oid, run, stage, usages, t0, outcome, **kw: rows.append((stage, outcome))
    for k in ("HARNESS_MUTANT_MIN", "HARNESS_STRENGTHEN", "HARNESS_STRENGTHEN_CHANGES"):
        os.environ.pop(k, None)

    # 1. below the bar: passing new checks kept, failing one recorded, gate run again
    stub()
    v, doc = run(f, verdict(4))
    s = v.get("strengthened") or {}
    check("1 below the bar: the examiner is asked once", CALLS["examiner"] == 1)
    check("1 only the check the released app passes is added",
          [c["id"] for c in doc["checks"]][-1] == "v1-mut-C41" and len(doc["checks"]) == 4, str(doc["checks"]))
    check("1 the failing new check is recorded, not used",
          [x["id"] for x in s.get("failing_new_checks", [])] == ["v1-mut-C42"], str(s))
    check("1 before/after planted bugs recorded", s.get("before") == [4, 12] and s.get("after") == [9, 12], str(s))
    check("1 run-level fields (attempt, arbiter) survive the re-gate",
          v.get("attempt") == 2 and v.get("arbiter") == {"ruling": "kept"}, str(v.get("attempt")))
    check("1 9/12 = 75% meets the default bar: no weak_checks", "weak_checks" not in v)
    check("1 unobservable bugs carried with their reason", s.get("unobservable", [{}])[0].get("why") == "no rule")
    check("1 a ledger row with stage strengthen", rows and rows[-1][0] == "strengthen" and "4/12 -> 9/12" in rows[-1][1],
          str(rows))
    rec = f.records[-1]
    check("1 the gate record is attempt 'strengthen' and lists failing checks by id and title only",
          rec[0] == "strengthen" and rec[1]["strengthened"]["failing_new_checks"] == [{"id": "v1-mut-C42",
                                                                                      "title": "bad"}], str(rec))

    # 2. a higher bar still unmet: released as weak_checks
    os.environ["HARNESS_MUTANT_MIN"] = "0.9"
    stub()
    v, _ = run(f, verdict(4))
    check("2 still below a 90% bar: weak_checks set", v.get("weak_checks") == {"bar": 0.9}, str(v.get("weak_checks")))
    os.environ.pop("HARNESS_MUTANT_MIN")

    # 3. at or above the bar: nothing happens
    CALLS["examiner"] = 0
    v0 = verdict(10)
    v, doc = run(f, dict(v0))
    check("3 at/above the bar: no examiner call, verdict unchanged",
          CALLS["examiner"] == 0 and "strengthened" not in v and len(doc["checks"]) == 3)

    # 4. switched off, and off for change orders only
    os.environ["HARNESS_STRENGTHEN"] = "0"
    v, _ = run(f, verdict(4))
    check("4 HARNESS_STRENGTHEN=0: skipped", CALLS["examiner"] == 0 and "strengthened" not in v)
    check("4 ... but a release below the bar is still marked weak_checks, with why it was not strengthened",
          (v.get("weak_checks") or {}).get("not_strengthened") == "HARNESS_STRENGTHEN=0", str(v.get("weak_checks")))
    os.environ.pop("HARNESS_STRENGTHEN")
    os.environ["HARNESS_STRENGTHEN_CHANGES"] = "0"
    v, _ = run(f, verdict(4), kind="change")
    check("4 HARNESS_STRENGTHEN_CHANGES=0: a change order is skipped", CALLS["examiner"] == 0)
    check("4 ... and marked weak_checks when below the bar (attempt 6's v2, 6/12, had no mark)",
          "change order" in str((v.get("weak_checks") or {}).get("not_strengthened")), str(v.get("weak_checks")))
    v, _ = run(f, verdict(4), kind="new")
    check("4 HARNESS_STRENGTHEN_CHANGES=0: a new order is still strengthened", CALLS["examiner"] == 1)
    os.environ.pop("HARNESS_STRENGTHEN_CHANGES")

    # 5. the examiner fails: the release is not blocked, the error is recorded, weak_checks set
    stub(write_raises=True)
    v, doc = run(f, verdict(4))
    check("5 examiner error: no crash, error recorded, nothing added",
          "examiner down" in (v["strengthened"]["error"] or "") and len(doc["checks"]) == 3, str(v.get("strengthened")))
    check("5 examiner error: weak_checks set", v.get("weak_checks") == {"bar": 0.75})

    # 6. the re-gate does not pass (flaky check): the earlier verdict stands
    stub(regate_passes=False)
    v, _ = run(f, verdict(4))
    check("6 failed re-gate: the earlier passing verdict is kept",
          v["passed"] is True and v["mutants_caught"] == 4 and v.get("weak_checks"), json.dumps(v)[:200])

    # 7. survivors(): only uncaught bugs, with the mutated line marked
    snap = tempfile.mkdtemp()
    os.makedirs(os.path.join(snap, agent_gate.PKG))
    with open(os.path.join(snap, agent_gate.PKG, "desk.py"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(f"line{i}" for i in range(1, 21)))
    sv = agent_gate.survivors({"mutants": {"compare at desk.py:10": [], "negate at desk.py:3": ["C01"]}}, snap)
    check("7 survivors lists only uncaught bugs", [x["planted_bug"] for x in sv] == ["compare at desk.py:10"], str(sv))
    check("7 the mutated line is marked with '>'", "   10> line10" in sv[0]["code"] and "    7  line7" in sv[0]["code"],
          sv[0]["code"])
    check("7 mutant_score", agent_gate.mutant_score({"mutants_caught": 3, "mutants_total": 12}) == 0.25
          and agent_gate.mutant_score({"mutants_total": 0}) is None)

    # 8. a second round when the first is not enough; a bug judged unobservable is not shown again; the failing
    # check is saved whole and named in the issue text
    os.environ["HARNESS_MUTANT_MIN"] = "0.9"
    stub()
    CALLS["examiner"], CALLS["survivors"] = 0, []
    v, doc = run(f, verdict(4))
    s = v["strengthened"]
    check("8 still below the bar after round 1: a second round runs (default 2 rounds)",
          CALLS["examiner"] == 2 and s["rounds"] == 2, str(s.get("rounds")))
    check("8 round 2 does not show the bug judged unobservable in round 1",
          "compare at desk.py:12" in CALLS["survivors"][0] and "compare at desk.py:12" not in CALLS["survivors"][1],
          str(CALLS["survivors"]))
    check("8 round 2's checks get their own ids", [c["id"] for c in doc["checks"]][-2:] == ["v1-mut-C41",
                                                                                          "v1-mut2-C41"],
          str([c["id"] for c in doc["checks"]]))
    os.environ["HARNESS_STRENGTHEN_ROUNDS"] = "1"
    CALLS["examiner"] = 0
    run(f, verdict(4))
    check("8 HARNESS_STRENGTHEN_ROUNDS=1: one round only", CALLS["examiner"] == 1)
    os.environ.pop("HARNESS_STRENGTHEN_ROUNDS")
    os.environ.pop("HARNESS_MUTANT_MIN")
    fp = os.path.join(root, "examiner", "shop-abc123", "failing-new-checks-v1.json")   # per product instance since 2026-12-20
    saved = json.load(open(fp, encoding="utf-8")) if os.path.exists(fp) else {}
    check("8 a failing new check is saved whole (with its expectations) under examiner/",
          saved.get("checks") and saved["checks"][0]["check"]["title"] == "bad"
          and saved["checks"][0]["problems"] == ["expected handled"], str(saved)[:200])
    lines = open(fp, encoding="utf-8").read().splitlines() if os.path.exists(fp) else []
    entries = [ln for ln in lines if ln.lstrip().startswith("{")]
    check("8 the failing-new-checks file carries a canary on every line (the tripwire sees it)",
          entries and all("chk-canary-" in ln for ln in entries), str(lines[:3])[:200])
    src = open(os.path.join(HERE, "harness", "factory.py"), encoding="utf-8").read()
    check("8 the issue text names failing new checks (so the issue stays open)",
          "Checks written after the gate fail on this release" in src)

    # 9. a failing new check the arbiter rules app_wrong goes to a repair; released only if everything passes
    def setup_repair(ruling, repair_passes):
        r9 = tempfile.mkdtemp()
        f9 = Replay(r9)
        f9._base = lambda pid: "shop"
        f9._agent_gate_record = lambda *a, **k: None
        f9._ledger_usages = lambda *a, **k: None
        f9.ledger = lambda *a, **k: None
        f9._deny_dirs = lambda: []
        f9._canaries = lambda pid: []
        snap9 = os.path.join(r9, "deployments", "shop-abc123", "v1")
        os.makedirs(os.path.join(snap9, "app"))
        open(os.path.join(snap9, "app", "x.py"), "w").write("OLD = 1\n")
        repo9 = os.path.join(r9, "repo")
        os.makedirs(os.path.join(repo9, "app"))
        d9 = os.path.join(r9, "examiner", "shop-abc123")
        os.makedirs(d9)
        json.dump({"checks": [{"id": "v1-mut-C40", "title": "skip named week", "problems": ["got 0"],
                               "observed": [], "check": {"id": "v1-mut-C40", "title": "skip named week"}}]},
                  open(os.path.join(d9, "failing-new-checks-v1.json"), "w"))
        log = {"arb": 0, "builds": 0, "rewind": None}

        def arbitrate(mold, check, observed, problems, backend):
            log["arb"] += 1
            return {"verdict": ruling, "reason": "r"}, []
        examiner.arbitrate = arbitrate
        examiner.save = _save_stub
        agents.model_for = lambda stage, gw=None: "stub"
        agents.harness_for = lambda stage, gw=None: type("C", (), {"name": "stub-coder", "model": "m"})()

        def build(coder, repo, mold, kind, t, b, oid, run, deny, budget_usd=None, canaries=(), transcript_path=None):
            log["builds"] += 1
            log["body"] = b
            open(os.path.join(repo, "app", "x.py"), "w").write("NEW = 1\n")
            return 7, [], {"smoke": True, "own_tests": True, "summary": "", "saw_checks": []}
        builder.build = build
        builder.commit = lambda repo, version, title, n, oid, run, sid, gh=None, app_on=False: "c0ffee2"
        builder.rewind = lambda repo, sha, branch: log.update(rewind=(sha, branch)) or sha
        github_app.enabled = lambda: False
        agent_gate.failure_report = lambda doc, v, mold: [{"symptom": "skipped the wrong week"}]
        agent_gate.run_gate = lambda snap, doc, n_mutants=12, dropped_by_arbiter=(): {
            **verdict(10 if repair_passes else 7), "passed": repair_passes or n_mutants == 0 and False,
            "total": len(doc["checks"]), "passed_count": len(doc["checks"]), "results": []}
        v9 = {**verdict(7), "strengthened": {"failing_new_checks": [{"id": "v1-mut-C40", "title": "skip named week"}]},
              "weak_checks": {"bar": 0.75}}
        doc9 = {"checks": [{"id": "C01"}], "tool_kinds": {}}
        o9 = {"order_id": "o1", "run_id": "r1"}
        out = f9._strengthen_repair(o9, "shop-abc123", "1", {"requirements": []}, doc9, snap9, v9, "c0ffee1",
                                    "new", repo9, None, 1.0)
        return out, doc9, snap9, log

    (v9, c9), doc9, snap9, log = setup_repair("app_wrong", True)
    check("9 app_wrong: the arbiter is asked, one repair runs, its commit is released",
          log["arb"] == 1 and log["builds"] == 1 and c9 == "c0ffee2", f"{log} {c9}")
    check("9 the repair report is symptom-only (no expectation in the body)",
          "skipped the wrong week" in log["body"] and "v1-mut-C40" not in log["body"], log.get("body", "")[:200])
    check("9 the repaired app replaces the snapshot, and the check joins the release's checks",
          open(os.path.join(snap9, "app", "x.py")).read() == "NEW = 1\n" and doc9["checks"][-1]["id"] == "v1-mut-C40")
    check("9 the verdict records the repair, clears the failing check, and drops weak_checks at 10/12",
          v9["strengthened"]["repaired"]["commit"] == "c0ffee2" and not v9["strengthened"]["failing_new_checks"]
          and "weak_checks" not in v9 and v9["mutants_caught"] == 10, json.dumps(v9, default=str)[:300])
    (v9, c9), doc9, snap9, log = setup_repair("check_wrong", True)
    check("9 check_wrong: no repair, the gated commit stays", log["builds"] == 0 and c9 == "c0ffee1"
          and v9["strengthened"]["rulings"][0]["verdict"] == "check_wrong")
    (v9, c9), doc9, snap9, log = setup_repair("app_wrong", False)
    check("9 repairs that never pass: 2 sessions, then the gated commit is released and the repairs set aside",
          log["builds"] == 2 and c9 == "c0ffee1" and log["rewind"] == ("c0ffee1", "set-aside/v1-strengthen")
          and open(os.path.join(snap9, "app", "x.py")).read() == "OLD = 1\n", str(log))
    check("9 ... and the failing check is still named (the issue stays open)",
          v9["strengthened"]["failing_new_checks"] and v9["strengthened"]["repaired"] is None)
    os.environ["HARNESS_STRENGTHEN_REPAIR"] = "0"
    (v9, c9), doc9, snap9, log = setup_repair("app_wrong", True)
    check("9 HARNESS_STRENGTHEN_REPAIR=0: nothing asked, nothing built", log["arb"] == 0 and log["builds"] == 0)
    os.environ.pop("HARNESS_STRENGTHEN_REPAIR")

    # 10. a delivery record keeps its payload, without anything that looks like a credential
    r10 = tempfile.mkdtemp()
    f10 = Replay(r10)
    f10.worlds = {"p1": {"run_id": "run10"}}
    os.makedirs(os.path.join(r10, "deliveries"), exist_ok=True)
    f10._record_delivery("p1", {"kind": "schedule.packing_report", "virtual_now": "2026-03-09T09:03:00Z",
                                "payload": {"week": "2026-W10", "api_token": "x", "webhook_secret": "y"}},
                         {"request_id": "packing-report-w11", "status": "handled", "served_by_version": "1",
                          "summary": "s"}, 0.1)
    rec = json.loads(open(os.path.join(r10, "deliveries", "run10.jsonl"), encoding="utf-8").read().splitlines()[0])
    check("10 the delivery record keeps the payload, credentials left out",
          rec.get("payload") == {"week": "2026-W10"}, str(rec))

    src = open(os.path.join(HERE, "harness", "factory.py"), encoding="utf-8").read()
    check("11 an error in the strengthening steps releases the gated commit (try/except around both calls)",
          "strengthen_failed" in src and 'verdict, commit = gated[0], gated[1]' in src)

    print(f"\n{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
