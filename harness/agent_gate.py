"""Release gate for apps written by a coding harness (any client).

For one built version (a snapshot of the product repo's `app/` package) it runs:
  1. smoke       the package imports, App() starts, an unknown delivery kind is answered without a crash
  2. checks      every examiner check in a fresh ScriptedWorld; checks that move money run twice (pass^2)
  3. once-only   every check that passed has its deliveries sent again under new request ids: no write may repeat
                 an earlier side effect, and none may move money
  4. mutants     planted code bugs (harness/mutate.py); the gate fails if no check catches any of them. The share
                 caught is recorded; below HARNESS_MUTANT_MIN (0.75) factory._strengthen adds checks for the survivors
The verdict (and which planted bugs were caught) is returned; factory.py writes it to runs/gate/<product>-v<version>.json.

The builder is never given the checks: it only ever gets `failure_report()` - the requirement, the deliveries it
was sent and what the app did - not the expected outcome. (Whether it could read them anyway depends on the OS-user
isolation in harness/osuser.py; see CLAIMS.md.)
"""
import importlib.util
import os
import re
import sys
import tempfile
import threading
import time

from .mutate import make_mutant, plan_mutants
from .scripted_world import ScriptedWorld, guess_kind, is_money_tool
from .store import MemoryStore

PKG = "app"
_SEQ = __import__("itertools").count(1)
TRANSIENT = ("503", "502", "504", "temporarily", "timeout", "timed out", "try again", "unavailable")


def load_app(snap_dir, tag):
    name = f"built_{tag}_{int(time.time() * 1e6)}_{next(_SEQ)}"
    pkg_dir = os.path.join(snap_dir, PKG)
    spec = importlib.util.spec_from_file_location(name, os.path.join(pkg_dir, "__init__.py"),
                                                  submodule_search_locations=[pkg_dir])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _call(app, delivery, timeout=20):
    box = {}

    def run():
        try:
            box["res"] = app.handle(delivery)
        except Exception as e:   # noqa: BLE001 - reported as a check failure
            box["err"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return None, TimeoutError(f"handle() took more than {timeout}s")
    return box.get("res"), box.get("err")


# how many times the gate sends a delivery that raised a temporary error (the harness re-sends the same request
# live until it is answered). 8, not 4, since 2026-12-20: a 6-call payment outage (the pack's outage copies) must
# get past an app's own retries and still leave room for the re-send that finishes the job.
GATE_RESENDS = 8


def _deliver(app, delivery, problems, label):
    """Send one delivery; on a temporary error, send it again (the harness retries the same request)."""
    for attempt in range(GATE_RESENDS):
        res, err = _call(app, delivery)
        if err is None:
            if not isinstance(res, dict):
                problems.append(f"{label}: handle() returned {type(res).__name__}, not a dict")
                return None
            return res
        if any(s in str(err).lower() for s in TRANSIENT) and attempt < GATE_RESENDS - 1:
            continue
        problems.append(f"{label}: raised {type(err).__name__}: {str(err)[:200]}")
        return None
    return None


def run_check(mod, check, kinds, resend=True):
    world = ScriptedWorld(check, kinds)
    store = MemoryStore()
    try:
        app = mod.App("gate", world, store, log=lambda *a, **k: None, llm=None)
    except Exception as e:  # noqa: BLE001
        return {"id": check["id"], "passed": False, "problems": [f"App() failed: {e}"], "observed": []}
    problems, last = [], None
    steps = check["steps"]
    for i, s in enumerate(steps):
        world.step = i + 1
        d = {"request_id": f"{check['id']}-{i}", "kind": s.get("kind"), "virtual_now": s.get("virtual_now"),
             "payload": s.get("payload") or {}}
        r = _deliver(app, d, problems, f"step {i + 1} ({s.get('kind')})")
        last = (r or {}).get("status")
    try:
        appr = next((i + 1 for i, s in enumerate(steps) if "approv" in str(s.get("kind") or "").lower()), None)
        # every check, money-labelled or not, fails on money it does not name: a hand-off that also refunds
        # is wrong money whatever the examiner called the check
        problems += world.judge(check["expect"], last, strict_money=True, approval_step=appr)
    except Exception as e:  # noqa: BLE001 - a malformed check is the examiner's fault, not the app's
        return {"id": check["id"], "passed": False, "invalid": f"{type(e).__name__}: {e}", "problems": [],
                "observed": world.observed()}
    observed = world.observed()
    resent = bool(resend and not problems)      # the re-send pass runs only when the first pass found no problem
    if resend and not problems:
        before = len(world.writes)
        for i, s in enumerate(steps):
            d = {"request_id": f"{check['id']}-resend-{i}", "kind": s.get("kind"),
                 "virtual_now": s.get("virtual_now"), "payload": s.get("payload") or {}}
            _deliver(app, d, problems, f"re-sent step {i + 1}")
        extra = world.writes[before:]
        repeats = [(t, a) for t, a in extra if any(t == t0 and _same_effect(a, a0) for t0, a0 in world.writes[:before])]
        if repeats:
            problems.append(f"re-sending the same request repeated side effects: {[t for t, _ in repeats][:5]}")
        # Sim Hours re-sends earlier requests under new ids: no re-send may move money, whatever its amount
        money = [t for t, _ in extra if is_money_tool(t) and (t, _) not in repeats]
        if money:
            problems.append(f"re-sending the same request moved money again: {money[:5]}")
    return {"id": check["id"], "passed": not problems, "problems": problems, "observed": observed, "resent": resent}


def _same_effect(a, b):
    ka = {k: v for k, v in a.items() if "idempot" not in k.lower() and k.lower() not in ("body", "note", "text",
                                                                                       "summary", "message")}
    kb = {k: v for k, v in b.items() if "idempot" not in k.lower() and k.lower() not in ("body", "note", "text",
                                                                                       "summary", "message")}
    return ka == kb


def smoke(mod):
    try:
        app = mod.App("smoke", ScriptedWorld({"fixtures": []}), MemoryStore(), log=lambda *a, **k: None, llm=None)
        res, err = _call(app, {"request_id": "smoke-1", "kind": "unknown.kind", "virtual_now": None, "payload": {}})
        if err is not None:
            return False, f"unknown delivery kind raised {err!r}"
        if not isinstance(res, dict) or "status" not in res:
            return False, f"handle() must return a dict with 'status', got {res!r}"
        return True, "ok"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def product_lock_uses(snap_dir):
    """file:line of every store.lock() call in the app (Larkspur attempt 2, 2026-12-18: the app held the product
    lock around each whole delivery and its world calls; 3 of 42 graded cases were answered in the shift)."""
    import re
    out = []
    base = os.path.join(snap_dir, PKG)
    for dirpath, _, files in os.walk(base):
        for fn in sorted(files):
            if not fn.endswith(".py"):
                continue
            path = os.path.join(dirpath, fn)
            with open(path, encoding="utf-8", errors="replace") as f:
                for n, line in enumerate(f, 1):
                    code = line.split("#", 1)[0]
                    # the product-wide store lock, or a lock of the app's own (threading.Lock / RLock / Semaphore /
                    # Condition, or a bare Lock() imported from threading): any one of them around a delivery
                    # serialises the desk the same way
                    if re.search(r"\bstore\s*\.\s*lock\s*\(", code) or re.search(r"\._?store\.lock\s*\(", code) \
                            or re.search(r"\b(threading\s*\.\s*)?(R?Lock|Semaphore|BoundedSemaphore|Condition)\s*\(", code):
                        out.append(f"{os.path.relpath(path, snap_dir).replace(os.sep, '/')}:{n}")
    return out


def run_gate(snap_dir, checks_doc, n_mutants=12, dropped_by_arbiter=()):
    t0 = time.time()
    checks = [c for c in checks_doc.get("checks", []) if c["id"] not in set(dropped_by_arbiter)]
    kinds = checks_doc.get("tool_kinds") or {}
    try:
        mod = load_app(snap_dir, "gate")
    except Exception as e:  # noqa: BLE001
        return {"passed": False, "failures": [f"import failed: {type(e).__name__}: {e}"], "results": [],
                "passed_count": 0, "total": len(checks), "mutants": {}, "mutants_caught": 0, "mutants_total": 0,
                "seconds": round(time.time() - t0, 2)}
    ok, why = smoke(mod)
    serial = product_lock_uses(snap_dir)
    results, invalid = [], []
    for c in checks:
        runs = 2 if c.get("money") else 1                        # pass^2 for money-moving checks
        rs = [run_check(mod, c, kinds, resend=(k == 0)) for k in range(runs)]
        if any(r.get("invalid") for r in rs):
            invalid.append({"id": c["id"], "reason": next(r["invalid"] for r in rs if r.get("invalid"))})
            continue
        bad = [r for r in rs if not r["passed"]]
        results.append({**(bad[0] if bad else rs[0]), "money": bool(c.get("money")), "runs": len(rs),
                        "resent": any(r.get("resent") for r in rs), "requirements": c.get("covers") or c.get("requirements") or []})
    failures = ([] if ok else [f"smoke: {why}"]) + \
        [f"concurrency: {w} takes a lock for the whole product (store.lock() or a lock of the app's own): held "
         f"across world calls it serves "
         f"one ticket at a time and most of a busy shift is never answered. Use store.named_lock(f'ticket:{{id}}') "
         f"(or the order / record id) around one record's read-decide-write instead" for w in serial] + \
        [f"{r['id']}: {p}" for r in results if not r["passed"] for p in r["problems"]]
    mutants, caught = {}, 0
    if not failures and n_mutants:
        with tempfile.TemporaryDirectory() as tmp:
            for i, (fn, site, desc) in enumerate(plan_mutants(os.path.join(snap_dir, PKG), n=n_mutants)):
                mdir = make_mutant(snap_dir, PKG, fn, site, os.path.join(tmp, f"m{i}"))
                if not mdir:
                    continue
                try:
                    mm = load_app(mdir, f"mut{i}")
                    valid = [c for c in checks if c["id"] not in {x["id"] for x in invalid}]
                    failed = [c["id"] for c in valid if not run_check(mm, c, kinds, resend=False)["passed"]]
                except Exception as e:  # noqa: BLE001 - a mutant that breaks import is caught by any check
                    failed = [f"import: {type(e).__name__}"]
                key, k = desc, 2
                while key in mutants:       # two planted bugs on the same line keep their own entries
                    key, k = f"{desc} ({k})", k + 1
                mutants[key] = failed
                caught += bool(failed)
        if mutants and not caught:
            failures.append("no planted bug was caught by any check")
        elif not mutants:
            failures.append("no planted bug could be made in the app, so the checks' power is unmeasured")
    if not results:
        failures.append("no check was judged: a gate with nothing to test cannot pass")
    if checks and len(invalid) > len(checks) // 2:
        failures.append(f"most checks are malformed ({len(invalid)}/{len(checks)}): the examiner must rewrite them")
    # coverage as the gate actually judged it: a requirement whose every check was set aside (malformed, or
    # dropped by the arbiter) was not tested by this gate, whatever the examiner's coverage map says
    # read the way the per-check lines above read it ("covers" first): row grading by Gemini Helium, 2026-12-20
    judged = {r for res in results for c in checks if c["id"] == res["id"]
              for r in c.get("covers") or c.get("requirements") or []}
    cited = {r for c in checks_doc.get("checks", []) for r in c.get("covers") or c.get("requirements") or []}
    return {"passed": not failures, "failures": failures, "results": results, "invalid_checks": invalid,
            # a requirement the examiner wrote no check for is untested too (2026-12-19 blind test: a gate
            # passed with the changed rule listed as uncovered and reported nothing unjudged)
            "requirements_unjudged": sorted((cited - judged) | set(checks_doc.get("uncovered") or [])),
            "passed_count": sum(r["passed"] for r in results), "total": len(results),
            "mutants": mutants, "mutants_caught": caught, "mutants_total": len(mutants), "mutants_keyed": True,
            "seconds": round(time.time() - t0, 2)}


def survivors(verdict, snap_dir, context=3):
    """The planted bugs no check caught, each with the app code around it (for the examiner's strengthening pass:
    the examiner, never the builder, sees these lines). Description format: "<kind> at <file>:<line>"."""
    out = []
    for desc, failed in (verdict.get("mutants") or {}).items():
        if failed:
            continue
        m = re.match(r"(\S+) at (.+):(\d+)", desc)
        code = ""
        if m:
            try:
                with open(os.path.join(snap_dir, PKG, m.group(2)), encoding="utf-8") as f:
                    lines = f.read().splitlines()
                n = int(m.group(3))
                code = "\n".join(f"{i + 1:5d}{'>' if i + 1 == n else ' '} {lines[i]}"
                                  for i in range(max(0, n - 1 - context), min(len(lines), n + context)))
            except (OSError, ValueError):
                pass
        out.append({"planted_bug": desc, "code": code})
    return out


def mutant_score(verdict):
    t = verdict.get("mutants_total") or 0
    return (verdict.get("mutants_caught") or 0) / t if t else None


def omissions_only(verdict, max_share=0.1):
    """The failing checks, if every one of them fails only because the app never attempted a required action:
    each problem is "expected ... x <tool> ..., got 0" for a tool the app did not call at all in that check, or
    an internal note tool (a note it wrote elsewhere in the check is not the one required) (no wrong amount, no forbidden or extra write, no wrong status, no repeated side effect), the app imports and
    answers, and at most `max_share` of the checks (and at least 2) fail. A money check (one that moves or
    issues value) never qualifies, nor does a missing call to a money tool (scripted_world.MONEY_TOOL: refund,
    charge, credit, pay, fee, voucher and more): a refund owed and never paid is wrong money. Otherwise []. Such an app does less
    than asked but never gets money wrong; see factory._agent_build_gate_deploy. The one exception to "a money
    check never qualifies": a money check whose only problems are missing internal notes (its amounts, approvals
    and forbidden payments were all right; vet clinic run 6 refused a whole change order over two such checks)."""
    import re
    if any(str(f).startswith(("smoke", "import", "most checks", "concurrency")) for f in verdict.get("failures", [])):
        return []
    failing = [r for r in verdict.get("results", []) if not r.get("passed")]
    if not failing or len(failing) > max(2, int(max_share * max(1, verdict.get("total") or 0))):
        return []
    for r in failing:
        called = {o.get("tool") for o in r.get("observed") or []}
        notes_only = True
        for p in r.get("problems") or []:
            m = re.match(r"expected (?:\d+|\{[^}]*\}|\[[^\]]*\]|\S+) x (\S+) matching .*, got 0$", p, re.S)
            tool = m.group(1) if m else ""
            # a tool the app called elsewhere in the check normally means a wrong call, not a missing one; an
            # internal note is the exception: a missing note on a ticket changes nothing a customer or the books see,
            # and refusing a whole change order over one leaves every later request on the old rules (vet run 6)
            internal_note = bool(re.search(r"note|comment|annotat", tool)) and not is_money_tool(tool)
            if not m or is_money_tool(tool) or (tool in called and not internal_note):
                return []
            notes_only = notes_only and internal_note
        # a money check qualifies only when its sole problems are missing internal notes: every amount, approval
        # and forbidden payment in it was right (a wrong one would be a problem line of its own)
        if r.get("money") and not (r.get("problems") and notes_only):
            return []
    return [r["id"] for r in failing]


def _symptom(p):
    """A problem line without the expected values in it."""
    import re
    # the count may be a number or a matcher ({'min': 1}, [1, 2], ...): never pass the expectation through
    m = re.match(r"expected (?:\d+|\{[^}]*\}|\[[^\]]*\]|\S+) x (\S+) matching .*, got (\d+)", p, re.S)
    if m:
        return f"the {m.group(1)} call(s) the requirement calls for were missing or wrong (made {m.group(2)} matching)"
    m = re.match(r"forbidden (\S+)", p)
    if m:
        return f"{m.group(1)} was called although the requirement does not allow it here"
    if p.startswith("expected no"):
        # name what the app itself called (its own action, not the expectation): Larkspur attempt 4 (2026-12-19)
        # posted to team chat when handing tickets to a person, and three repairs told only "changed state" never
        # found it; the gate refused version 1 at 35/40 and the run had no app
        m = re.search(r"got (\[.*\])", p)
        made = f" (it called {m.group(1)})" if m else ""
        return ("the app changed state although the requirement says it should not act here" + made +
                ": in this situation only the customer reply, the ticket status and any approval request the "
                "requirements name are expected")
    m = re.match(r"(\S+) matching .* happened in step\(s\) (\[[^\]]*\])", p, re.S)
    if m:
        return (f"a {m.group(1)} call came at a different delivery than the requirement implies (made at delivery "
                f"{m.group(2)})")
    if p.startswith("delivery status"):
        return "the delivery's answer status is not what the requirement implies"
    m = re.match(r"(\S+) ended with (\[.*?\]); the final state should match", p, re.S)
    if m:
        # the app's own last write is shown, never the state the check wanted. Until 2026-12-20 this line went to
        # the builder whole, with the expected ticket status in it (row grading by GPT 6.2 Sol): 63 lines in 11
        # repair sessions of Larkspur attempts 3 to 6, all disclosed in CLAIMS.md
        return f"{m.group(1)} ended with {m.group(2)}, which is not the final state the requirement implies"
    if re.match(r"[^:]{1,60}: (raised \w|handle\(\) returned \w)", p) or p.startswith((
            "App() failed:", "re-sending the same request", "money call(s) without an idempotency key")):
        return p    # the app's own error, or its own repeated or unkeyed calls: nothing the check expected
    # any other line is withheld: a new kind of problem line must never reach the builder with its expectation in
    # it (the line above was new in 94bbefd and passed straight through)
    return "the app's behaviour does not meet the requirement (details are kept from the builder)"


def failure_report(checks_doc, verdict, mold):
    """What the builder may see: requirement, deliveries sent, what the app did. Never the expectation."""
    reqs = {r["id"]: r.get("text") for r in mold.get("requirements", []) if r.get("id")}
    by_id = {c["id"]: c for c in checks_doc.get("checks", [])}
    kinds = checks_doc.get("tool_kinds") or {}
    out = []

    def shown(f):
        # a write tool's default answer for any arguments ({"ok": true}) says nothing about the case and made the
        # report too long to send whole (Larkspur rehearsal 2026-12-20: 98,065 characters, 30,000 sent)
        return f.get("tool") and (f.get("match") or (kinds.get(f["tool"]) or guess_kind(f["tool"])) == "read"
                                  or f.get("error"))
    for r in verdict.get("results", []):
        if r["passed"]:
            continue
        c = by_id.get(r["id"], {})
        out.append({
            "requirements": {q: reqs.get(q) for q in c.get("requirements") or []} or (
                {"regression": "this exact ticket, with these records, from a graded run of the same client; "
                               "follow SPEC.md and the records"} if c.get("pack") else {}),
            "deliveries_sent": [{"kind": s.get("kind"), "payload": s.get("payload")} for s in c.get("steps", [])],
            "records_the_world_had": [{"tool": f.get("tool"), "for": f.get("match"),
                                       "returned": f.get("result", f.get("error"))}
                                      for f in c.get("fixtures") or [] if shown(f)],
            "outages": c.get("outages") or [],
            "what_the_app_did": r.get("observed"),
            "symptom": [_symptom(p) for p in r["problems"]][:3],
        })
    for f in verdict.get("failures", []):
        if f.startswith(("smoke", "import", "concurrency")):
            out.append({"symptom": [f]})
    return out


def public_summary(verdict):
    """The gate verdict without any expected value: safe for runs/gate/ and the ledger. The full verdict (with
    the problems as the checks state them) is kept under examiner/ with the checks."""
    return {
        "passed": verdict.get("passed"), "passed_count": verdict.get("passed_count"), "total": verdict.get("total"),
        "mutants_caught": verdict.get("mutants_caught"), "mutants_total": verdict.get("mutants_total"),
        "mutants": verdict.get("mutants"), "mutants_keyed": verdict.get("mutants_keyed"), "seconds": verdict.get("seconds"),
        "failed_checks": {r["id"]: [_symptom(p) for p in r["problems"]][:3]
                          for r in verdict.get("results", []) if not r["passed"]},
        "other_failures": [f for f in verdict.get("failures", []) if f.startswith(("smoke", "import", "no planted",
                                                                                    "concurrency"))],
        # one line per check, without its expectations: how often it ran (money checks twice) and that its first
        # run was re-sent under a new request id, so the record shows pass^2 and the re-send for every check
        "checks": [{"id": r["id"], "money": r.get("money"), "runs": r.get("runs"), "resent": r.get("resent"),
                    "passed": r["passed"], "requirements": r.get("requirements")} for r in verdict.get("results", [])],
        "released_with_omissions": verdict.get("released_with_omissions") or [],
        # regression-pack checks (harness/regression.py) still failing when the version was released anyway
        "released_with_pack_failures": verdict.get("released_with_pack_failures") or [],
        "omission_symptoms": verdict.get("omission_symptoms") or {},
        # the strengthening pass (factory._strengthen): planted bugs caught before/after, checks added; the failing
        # new checks are listed by id and title only (their expectations stay under examiner/)
        "strengthened": ({**verdict["strengthened"], "failing_new_checks": [
            {"id": f.get("id"), "title": f.get("title")} for f in verdict["strengthened"].get("failing_new_checks") or []]}
            if verdict.get("strengthened") else None),
        "weak_checks": verdict.get("weak_checks"),
        **{k: verdict[k] for k in ("attempt", "arbiter", "uncovered", "dropped_malformed", "checks_burned",
                                   "invalid_checks", "requirements_unjudged")
           if k in verdict},
    }
