"""The release gate. Runs the checks in checks/ against a deployed snapshot of a version.

Two check sets, both kept outside the product repository and every deployment snapshot (the
builder never has a path to them):
  * halden_holdout:     the worked example's cases with expected outcomes per policy version
                        (unknown change orders fall back to the cases both versions agree on);
  * policy_properties:  boundary checks generated from THIS version's policy numbers, so a change
                        order nobody wrote cases for is still checked on its own terms;
  * halden2_replay:     the tickets and orders of the live Sim Hours Halden run, against the real world's tool
                        schemas and answer envelope (testkit/halden2_world.py): the world's shapes, not the policy.
Money-moving cases run twice (pass^2). Planted bugs (mutants relative to the policy) are run for
every version and the record says which checks caught each one; a mutant nobody catches fails the gate.
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from checks import halden_holdout as H  # noqa: E402
from checks import policy_properties as PP  # noqa: E402
from checks import halden2_replay as HR  # noqa: E402

V2_KEYS = {"holiday_window_days": 45, "credit_bonus_pct": 10.0, "approval_limit": 150.0}
V1_KEYS = {"window_days": 30, "label_fee": 8.0, "approval_limit": 250.0, "incomplete_pct": 15.0,
           "max_returns_90d": 3, "late_window_end": 60}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def profile_for(policy):
    """Which worked-example expectations apply: '1', '2' (with its change order) or 'invariant'."""
    p = {k: _num(v) for k, v in policy.items()}
    base_ok = all(_num(p.get(k)) == v for k, v in V1_KEYS.items() if k != "approval_limit")
    if base_ok and all(_num(p.get(k)) == v for k, v in V2_KEYS.items()) and \
            p.get("holiday_start") == "11-15" and p.get("holiday_end") == "12-31":
        return "2"
    if base_ok and _num(p.get("approval_limit")) == 250.0 and not _num(p.get("holiday_window_days") or 0) \
            and not _num(p.get("credit_bonus_pct") or 0):
        return "1"
    return "invariant"


def _cases(profile):
    if profile in ("1", "2"):
        return H.CASES, profile
    # unknown change: only cases that move no money (declines, hand-offs, asks); money is covered by the
    # property checks generated from the new policy
    def no_money(e):
        return e.get("refund", "0") == "0" and not e.get("approval") and e.get("credit", "0") == "0" \
            and not e.get("replacement")
    return [c for c in H.CASES if c[5]["1"] == c[5]["2"] and no_money(c[5]["1"])], "1"


def _suite(make_desk_for, desk_policy, true_policy, profile, repeats):
    """Run the desk built with desk_policy against expectations derived from true_policy."""
    cases, exp_key = _cases(profile)
    hold = H.run_all(make_desk_for(desk_policy), exp_key, repeats=repeats, cases=cases)
    props = PP.run_all(make_desk_for(desk_policy), true_policy, repeats=repeats)
    return [{**r, "set": "holdout"} for r in hold] + [{**r, "set": "properties"} for r in props]


def run_gate(snap_dir, policy, profile, mutants=True):
    from .factory import Factory
    t0 = time.time()
    mod = Factory.load_module(snap_dir, f"gate{int(time.time() * 1000)}", "gate")

    def make_for(pol):
        return lambda world, store: mod.RefundDesk("gate", mod.Policy.from_dict(pol), world, store, llm=None)

    results = _suite(make_for, policy, policy, profile, repeats=2)
    results.append(overlap_check(snap_dir, policy))
    results.append(live_shapes_check(mod))
    caught = {}
    if mutants:
        for name, mu in PP.mutants(policy).items():
            mres = _suite(make_for, {**policy, **mu}, policy, profile, repeats=1)
            caught[name] = [r["case"] for r in mres if not r["passed"]]
    failures = [f"{r['set']}:{r['case']}: {f}" for r in results for f in r["failures"]]
    survivors = [n for n, v in caught.items() if not v]
    if survivors:
        failures.append(f"planted bugs not caught by any check: {survivors}")
    return {
        "passed": not failures,
        "passed_count": sum(r["passed"] for r in results),
        "total": len(results),
        "profile": profile,
        "failures": failures,
        "results": results,
        "mutants": caught,
        "mutants_caught": sum(1 for v in caught.values() if v),
        "mutants_total": len(caught),
        "seconds": round(time.time() - t0, 2),
    }


def live_shapes_check(mod):
    """The live Halden 2.0.0 world's shapes (map-keyed order lines, customer ids, the in-band 503 envelope...)."""
    try:
        ok, total, fails = HR.run(mod)
    except Exception as e:     # a crash is a failure of the version, not of the gate
        ok, total, fails = 0, 1, [f"crashed: {type(e).__name__}: {e}"]
    return {"case": f"halden2_replay ({ok}/{total})", "set": "live-shapes", "passed": not fails,
            "failures": fails[:20]}


def overlap_check(snap_dir, policy):
    """Two versions loaded side by side (as during a change-over) share one store and one world. The same
    customer message sent to both at once, as two tickets, must move money once: the second is a duplicate."""
    import threading
    from .factory import Factory, ProductStore
    from .store import MemoryStore
    from testkit.fake_world import FakeWorld
    failures = []
    try:
        mods = [Factory.load_module(snap_dir, f"overlap{i}", "gate") for i in (1, 2)]
        world, store = FakeWorld(), ProductStore(MemoryStore(), "gate")
        call = world.call

        def slow(tool, args=None):          # widen the window in which the two versions could both pay
            if tool in ("payments_credit", "payments_refund"):
                time.sleep(0.2)
            return call(tool, args)
        world.call = slow
        desks = [m.RefundDesk(str(i + 1), m.Policy.from_dict(policy), world, store, llm=None, product_id="gate")
                 for i, m in enumerate(mods)]
        text = "I received this fleece jacket as a gift (order HT-1007). It's unused. Can I get store credit?"
        for t in ("T1", "T2"):
            world.add_ticket(t, "recipient@example.com", "Return request", text)
        threads = [threading.Thread(target=d.handle, args=({
            "request_id": t, "kind": "ticket.created", "virtual_now": "2026-12-14T10:00:00Z",
            "payload": {"ticket_id": t, "customer_email": "recipient@example.com", "subject": "Return request",
                        "body": text}},)) for d, t in zip(desks, ("T1", "T2"))]
        [th.start() for th in threads]
        [th.join(30) for th in threads]
        moved = len(world.credits) + len(world.refunds)
        if moved != 1:
            failures.append(f"the same message on two versions at once moved money {moved} times, expected once")
    except Exception as e:  # noqa: BLE001
        failures.append(f"overlap check could not run: {e!r}")
    return {"case": "two-versions-one-message", "passed": not failures, "failures": failures, "set": "overlap"}


def health_check(mod, policy):
    """Smoke test of a loaded version before it gets traffic: a final-sale decline, a no-ID ask and
    the approval-limit boundary for this version's own policy."""
    try:
        for case in (c for c in H.CASES if c[0] in ("E5", "E6")):
            r = H.run_case(case, lambda w, s: mod.RefundDesk("health", mod.Policy.from_dict(policy), w, s), "1")
            if not r["passed"]:
                return False, f"{case[0]}: {r['failures']}"
        for case in (c for c in PP.cases(policy) if c["id"] in ("P-limit-exact", "P-limit-above")):
            r = PP.run_case(case, lambda w, s: mod.RefundDesk("health", mod.Policy.from_dict(policy), w, s))
            if not r["passed"]:
                return False, f"{case['id']}: {r['failures']}"
        return True, "ok"
    except Exception as e:
        return False, repr(e)
