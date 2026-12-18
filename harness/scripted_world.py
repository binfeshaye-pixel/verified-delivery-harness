"""A world for running the examiner's checks against a built app, for any client.

The examiner describes each check as data:
  fixtures   what the world's read tools return for given arguments (and errors / outages to inject)
  steps      the deliveries to send, in order (a ticket, then an approval decision, a scheduled job, ...)
  expect     the writes that must happen (tool, argument matchers, exact count), writes that must not
             happen, and the status the last delivery must answer

The world answers read tools from the fixtures, records every write tool call (honouring idempotency keys the
way the real services do: the same key returns the first result and changes nothing), and the gate compares
what was written with what was expected.
"""
import json
import copy
import re
from decimal import Decimal, InvalidOperation

READ_WORDS = ("get", "find", "list", "search", "lookup", "look_up", "view", "fetch", "read", "query", "show",
              "status_of", "check", "count", "history")


class WorldError(Exception):
    pass


def guess_kind(tool):
    t = tool.lower()
    return "read" if any(re.search(rf"(^|_){w}(_|$)", t) for w in READ_WORDS) else "write"


def _dec(v):
    try:
        if isinstance(v, bool):
            return None
        return Decimal(str(v).replace("$", "").replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def value_matches(matcher, actual):
    """Matcher grammar: literal | {"contains": s|[s]} | {"approx": n, "tol": t} | {"one_of": [...]} |
    {"any": true} | {"absent": true} | {"not": matcher}."""
    if isinstance(matcher, dict):
        if matcher.get("any"):
            return actual is not None
        if matcher.get("absent"):
            return actual is None
        if "not" in matcher:
            return not value_matches(matcher["not"], actual)
        if "one_of" in matcher:
            return any(value_matches(m, actual) for m in matcher["one_of"])
        if "contains" in matcher:
            subs = matcher["contains"] if isinstance(matcher["contains"], list) else [matcher["contains"]]
            hay = str(actual if not isinstance(actual, (dict, list)) else repr(actual)).lower()
            return actual is not None and all(str(s).lower() in hay for s in subs)
        if "approx" in matcher:
            a, b = _dec(actual), _dec(matcher["approx"])
            return a is not None and b is not None and abs(a - b) <= Decimal(str(matcher.get("tol", "0.01")))
        return isinstance(actual, dict) and all(value_matches(v, actual.get(k)) for k, v in matcher.items())
    if actual is None:
        return matcher is None
    if isinstance(matcher, bool) or isinstance(actual, bool):
        return str(actual).lower() == str(matcher).lower()
    a, b = _dec(actual), _dec(matcher)
    numeric = not isinstance(matcher, str) or re.fullmatch(r"\s*\$?-?[\d,]+(\.\d+)?\s*", matcher)
    if a is not None and b is not None and numeric:
        return abs(a - b) < Decimal("0.005")          # money to the cent, whatever the number's type
    return str(actual).strip().lower() == str(matcher).strip().lower()


# writes that undo or replace something a customer has: one the check does not name is a wrong action, whatever
# the check expected besides (2026-12-19 blind test: a check passed when the app also cancelled an unrelated booking)
DESTRUCTIVE = re.compile(r"cancel|delete|remove|void|revoke|replace|reschedul|rebook|terminate|suspend|reopen", re.I)
STATE_KEYS = ("status", "state", "ticket_status", "new_status")


def args_match(matchers, args):
    return all(value_matches(m, (args or {}).get(k)) for k, m in (matchers or {}).items())


def count_ok(want, n):
    """A call count: an integer, or a matcher ({"min": 1}, {"max": 2}, {"one_of": [1, 2]}, {"any": true})."""
    if isinstance(want, dict):
        if "min" in want or "max" in want:
            return n >= int(want.get("min", 0)) and (want.get("max") is None or n <= int(want["max"]))
        return value_matches(want, n)
    if isinstance(want, list):
        return n in [int(x) for x in want]
    return n == int(want)


# a write whose tool name says it changes what someone owes or is owed. Names only: a tool that moves value under
# another name (e.g. "settle_account") is not recognised, so its calls are judged only where a check names them.
MONEY_TOOL = re.compile(r"refund|charge|credit|pay|deposit|invoice|bill|fee|fine|debit|transfer|payout|waive|"
                        r"balance|reimburs|compensat|discount|rebate|write_?off|forgiv|voucher|coupon|gift_?card",
                        re.I)


def is_money_tool(tool):
    return bool(MONEY_TOOL.search(str(tool or "")))


def refused(res):
    """The refusal a write's reply carries, or "": {"ok": false}, an "error" beside no "ok", or the live envelope's
    {"ok": true, "data": {"status": "error", "response": {"error": ...}}}."""
    r = res
    if isinstance(r, str):
        try:
            r = json.loads(r)
        except ValueError:
            return ""
    if not isinstance(r, dict):
        return ""
    if r.get("ok") is False or r.get("success") is False or r.get("accepted") is False or \
            (r.get("error") and not r.get("ok")):
        return str(r.get("error") or "refused")[:200]
    d = r.get("data")
    if isinstance(d, dict) and str(d.get("status", "")).lower() in ("error", "failed", "rejected", "unavailable"):
        resp = d.get("response")
        err = resp.get("error") if isinstance(resp, dict) else resp
        return str(err or d.get("status"))[:200]
    return ""


class ScriptedWorld:
    def __init__(self, check, tool_kinds=None):
        self.check = check
        self.kinds = dict(tool_kinds or {})
        self.fixtures = copy.deepcopy(check.get("fixtures") or [])
        self.outages = {o["tool"]: int(o.get("times", 1)) for o in (check.get("outages") or []) if o.get("tool")}
        self.calls, self.writes, self.keys = [], [], {}
        self.failed = []      # (position among writes, tool, args, error): write calls that failed and are not counted
        self.n = 0
        self.step = 0         # which delivery of the check is being handled (1-based; set by the gate)
        self.write_steps = []  # the step each write happened in, parallel to self.writes

    def kind(self, tool):
        return self.kinds.get(tool) or guess_kind(tool)

    def _fixture(self, tool, args):
        best, best_n = None, -1
        for fx in self.fixtures:
            if fx.get("tool") != tool:
                continue
            m = fx.get("match") or {}
            if args_match(m, args) and len(m) > best_n:
                best, best_n = fx, len(m)
        return best

    def call(self, tool, args=None):
        args = dict(args or {})
        self.calls.append((tool, args))
        if self.outages.get(tool, 0) > 0:
            self.outages[tool] -= 1
            err = f"503 Service Unavailable: {tool} temporarily unavailable"
            if self.kind(tool) != "read":
                self.failed.append((len(self.writes), tool, args, err))
            raise WorldError(err)
        fx = self._fixture(tool, args)
        if fx and fx.get("error"):
            if self.kind(tool) != "read":
                self.failed.append((len(self.writes), tool, args, str(fx["error"])))
            raise WorldError(str(fx["error"]))
        if self.kind(tool) == "read":
            if fx is None:
                raise WorldError(f"404 not found: {tool} {args}")
            return copy.deepcopy(fx.get("result"))
        key = next((str(v) for k, v in args.items() if "idempot" in str(k).lower() and v), None)
        if key and key in self.keys:
            return copy.deepcopy(self.keys[key])
        self.n += 1
        res = copy.deepcopy(fx.get("result")) if fx and fx.get("result") is not None else \
            {"ok": True, "id": f"{tool}-{self.n}"}
        why = refused(res)
        if why:
            # a business refusal written inside a normal reply ({"ok":true,"data":{"status":"error",...}}): in the
            # live world nothing happened, so it is not counted as a write (an app that ignores it cannot pass a
            # check that expects the payment)
            self.failed.append((len(self.writes), tool, args, why))
            return res
        self.writes.append((tool, args))
        self.write_steps.append(self.step)
        if key:
            self.keys[key] = copy.deepcopy(res)
        return res

    # ------------------------------------------------------------------ judging
    def judge(self, expect, last_status, strict_money=False, approval_step=None):
        problems = []
        calls = expect.get("calls") or []
        for e in calls:
            hits = [s for (t, a), s in zip(self.writes, self.write_steps)
                    if t == e["tool"] and args_match(e.get("args"), a)]
            want = e.get("count", 1)
            if e.get("step") is not None:
                # the step it must happen in: a refund that waits for approval happens on approval.decided,
                # never on the first delivery. The count is the calls in that step; the same call in another
                # step is wrong unless another expectation names that step ("one reminder each night")
                step = int(e["step"])
                n = sum(1 for s in hits if s == step)
                steps_named = {int(x["step"]) for x in calls if x.get("step") is not None
                               and x["tool"] == e["tool"] and x.get("args") == e.get("args")}
                stray = [s for s in hits if s not in steps_named]
                if not count_ok(want, n):
                    problems.append(f"expected {want} x {e['tool']} matching {e.get('args')} in step {step}, "
                                    f"got {n}")
                elif stray:
                    problems.append(f"{e['tool']} matching {e.get('args')} happened in step(s) {stray}, expected "
                                    f"only in step(s) {sorted(steps_named)}")
                continue
            n = len(hits)
            if not count_ok(want, n):
                problems.append(f"expected {want} x {e['tool']} matching {e.get('args')}, got {n}")
            elif approval_step and is_money_tool(e["tool"]):
                # a check with an approval decision: the money it expects moves on or after that decision
                early = [s for s in hits if s < approval_step]
                if early:
                    problems.append(f"{e['tool']} matching {e.get('args')} happened in step(s) {early}, before "
                                    f"the approval decision in step {approval_step}")
        # the final state counts: a ticket set to "solved" and then put back to "waiting" did not end solved
        by_tool = {}
        for e in calls:
            by_tool.setdefault(e["tool"], []).append(e)
        for tool, es in by_tool.items():
            m = es[0].get("args") or {}
            skeys = [k for k in m if str(k).lower() in STATE_KEYS]
            if len(es) != 1 or not skeys:
                continue
            idkeys = [k for k in m if str(k).lower().endswith("id") and not isinstance(m[k], (dict, list))]
            same = [a for t, a in self.writes if t == tool
                    and all(str((a or {}).get(k)) == str(m[k]) for k in idkeys)]
            if same and not args_match({k: m[k] for k in skeys}, same[-1]):
                problems.append(f"{tool} ended with {[(k, same[-1].get(k)) for k in skeys]}; the final state "
                                f"should match {m}")
        named = {e["tool"] for e in calls} | set(expect.get("allowed_writes") or [])
        undo = [t for t, _ in self.writes if DESTRUCTIVE.search(str(t)) and t not in named]
        if undo:
            problems.append(f"write(s) the check does not expect that undo or replace something: {undo[:5]}")
        for f in expect.get("forbid") or []:
            hits = [a for t, a in self.writes if t == f["tool"] and args_match(f.get("args"), a)]
            if hits:
                problems.append(f"forbidden {f['tool']} {f.get('args') or ''} happened: {hits[:2]}")
        if expect.get("no_writes") and self.writes:
            allowed = set(expect.get("allowed_writes") or [])
            bad = [(t, a) for t, a in self.writes if t not in allowed]
            if bad:
                problems.append(f"expected no money/state writes, got {[t for t, _ in bad]}")
        if strict_money:
            # a money check names every movement of money: one it did not expect (an extra or different
            # refund, charge or credit) is wrong money, whatever else the app got right
            want = [e for e in expect.get("calls") or [] if is_money_tool(e.get("tool"))]
            extra = [(t, a) for t, a in self.writes if is_money_tool(t)
                     and not any(t == e["tool"] and args_match(e.get("args"), a) for e in want)]
            if extra:
                problems.append(f"money moved that the check does not expect: {[t for t, _ in extra][:5]}")
        # money moved with no idempotency key: a retry after a lost answer could pay it twice
        unkeyed = [t for t, a in self.writes if is_money_tool(t)
                   and not any("idempot" in str(k).lower() and v for k, v in a.items())]
        if unkeyed:
            problems.append(f"money call(s) without an idempotency key: {unkeyed[:5]}")
        st = expect.get("status_in")
        if st and (last_status or "").lower() not in [s.lower() for s in st]:
            problems.append(f"delivery status {last_status!r} not in {st}")
        return problems

    def observed(self):
        """What the app did, for failure reports (no expectations in it). Write calls that failed (an injected
        outage, an error fixture) are listed in order with "failed": they changed nothing and are not counted."""
        def show(a):
            return {k: ("<sent>" if "idempot" in k.lower() else v) for k, v in a.items()}
        out, fails = [], sorted(self.failed, key=lambda f: f[0])
        for i, (t, a) in enumerate(self.writes + [(None, None)]):
            while fails and fails[0][0] == i:
                _, ft, fa, err = fails.pop(0)
                out.append({"tool": ft, "args": show(fa), "failed": err[:120]})
            if t is not None:
                out.append({"tool": t, "args": show(a)})
        return out
