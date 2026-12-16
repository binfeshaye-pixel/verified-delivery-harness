"""Policy property checks: generated from a version's policy numbers, so they apply to ANY policy
version (including one produced by a change order the worked example never described).

The examiner computes the expected outcome from the rule definitions (R1, R2, R5, R7, R10, R11, R3,
R8 and the holiday/bonus change rules) with plain arithmetic of its own, then runs a ticket through
the deployed code against a fresh fake world and compares the end state. Boundaries are tested on
both sides (limit and limit + 1 cent; window day and window day + 1).

Mutants are made relative to the policy, so every version can show which planted bugs its checks catch.
"""
from datetime import date, timedelta
from decimal import Decimal as D, ROUND_HALF_UP

from testkit.fake_world import FakeWorld
from harness.store import MemoryStore

C = D("0.01")


def m(x):
    return D(str(x)).quantize(C, ROUND_HALF_UP)


def _p(policy):
    g = lambda k, d: policy.get(k, d) if policy.get(k) not in (None, "") else d  # noqa: E731
    return {
        "W": int(float(g("window_days", 30))), "LATE": int(float(g("late_window_end", 60))),
        "FEE": m(g("label_fee", 8)), "L": m(g("approval_limit", 250)), "INC": D(str(g("incomplete_pct", 15))),
        "BONUS": D(str(g("credit_bonus_pct", 0))), "MAXR": int(float(g("max_returns_90d", 3))),
        "DEF": int(float(g("defect_cover_days", 365))), "HS": g("holiday_start", ""), "HE": g("holiday_end", ""),
        "HW": int(float(g("holiday_window_days", 0) or 0)),
    }


def cases(policy):
    P = _p(policy)
    now = date(2026, 10, 14)          # deliveries before this sit outside a Nov-Dec holiday range
    out = []

    def add(cid, day, price, text, expect, now_=None, delivered=None, **order_kw):
        n = now_ or now
        out.append({"id": cid, "now": n.isoformat(), "delivered": (delivered or (n - timedelta(days=day))).isoformat(),
                    "price": str(price), "text": text, "expect": expect, "order": order_kw})

    unused = "I'd like to return it, it's unused with the tags still on. Please refund me."
    L, FEE = P["L"], P["FEE"]
    # R10: exactly the limit does not wait; one cent above does
    add("P-limit-exact", 5, L + FEE, unused, dict(refund=L, approval=None, status="solved"))
    add("P-limit-above", 5, L + FEE + C, unused, dict(refund=D(0), approval=L + C))
    # R1 window edge and R2 day after
    small = D("50")
    full_ok = small - FEE
    add("P-window-edge", P["W"], small, unused, dict(refund=full_ok, approval=None, status="solved"))
    if P["W"] + 1 <= P["LATE"]:
        credit = m((small - FEE) * (1 + P["BONUS"] / 100))
        add("P-window-plus1", P["W"] + 1, small, unused,
            dict(refund=D(0), credit=D(0), status="waiting_on_customer", reply=f"${credit:,.2f}"))
        add("P-late-accept-credit", P["W"] + 1, small, "Unused, tags on. I'd prefer store credit please.",
            dict(refund=D(0), credit=credit, status="solved") if credit <= L else dict(refund=D(0), approval=credit))
    # R2 end of the late window
    add("P-late-end-plus1", P["LATE"] + 1, small, unused, dict(refund=D(0), credit=D(0), status="solved"))
    # R7 missing parts
    inc = m(D("100") - m(D("100") * P["INC"] / 100) - FEE)
    add("P-missing-part", 3, D("100"), "Returning it unused but I lost the carry bag that came with it. Refund please.",
        dict(refund=inc, status="solved") if inc <= L else dict(refund=D(0), approval=inc))
    # R11 returns threshold: at the limit is fine, one more goes to a person
    add("P-returns-at-max", 3, small, unused, dict(refund=full_ok, status="solved"), returns=P["MAXR"])
    add("P-returns-over", 3, small, unused, dict(refund=D(0), credit=D(0), status="with_person"),
        returns=P["MAXR"] + 1)
    # R8 gift recipient gets store credit
    add("P-gift", 3, small, "This was a gift to me and I'd like to return it, unused.",
        dict(refund=D(0), credit=full_ok, status="solved"), gift=True, recipient=True)
    # R3 defect cover
    add("P-defect-last-day", P["DEF"], small, "It stopped working, the switch is broken.",
        dict(refund=D(0), replacement=True, status="solved"))
    add("P-defect-expired", P["DEF"] + 1, small, "It stopped working, the switch is broken.",
        dict(refund=D(0), replacement=False, status="solved"))
    # holiday window (change order)
    if P["HW"] and P["HS"]:
        mm, dd = (int(x) for x in P["HS"].split("-"))
        d0 = date(2026, mm, dd)
        add("P-holiday-edge", P["HW"], small, unused, dict(refund=full_ok, status="solved"),
            now_=d0 + timedelta(days=P["HW"]), delivered=d0)
        if P["HW"] + 1 <= P["LATE"]:
            add("P-holiday-plus1", P["HW"] + 1, small, unused,
                dict(refund=D(0), credit=D(0), status="waiting_on_customer"),
                now_=d0 + timedelta(days=P["HW"] + 1), delivered=d0)
        before = d0 - timedelta(days=1)
        if P["W"] + 1 <= P["LATE"]:
            add("P-holiday-day-before", P["W"] + 1, small, unused,
                dict(refund=D(0), credit=D(0), status="waiting_on_customer"),
                now_=before + timedelta(days=P["W"] + 1), delivered=before)
    return out


def run_case(case, make_desk):
    w, store = FakeWorld(), MemoryStore()
    desk = make_desk(w, store)
    oid = f"PP-{abs(hash(case['id'])) % 90000 + 10000}"
    email = f"{case['id'].lower()}@example.com"
    o = case["order"]
    w.add_order(oid, email, case["delivered"], "Test lantern", case["price"], gift=bool(o.get("gift")))
    if "returns" in o:
        w.returns_90d[email] = o["returns"]
    requester = f"friend-{email}" if o.get("recipient") else email
    tid = f"T-{case['id']}"
    text = f"Order {oid}. {case['text']}"
    w.add_ticket(tid, requester, "Return", text)
    res = desk.handle({"request_id": f"r-{case['id']}", "kind": "ticket.created", "virtual_now": case["now"],
                       "payload": {"ticket_id": tid, "customer_email": requester, "subject": "Return", "body": text}})
    e, fails = case["expect"], []
    if "refund" in e and w.refunded_total() != m(e["refund"]):
        fails.append(f"refund {w.refunded_total()} != {m(e['refund'])}")
    if "credit" in e and w.credited_total() != m(e["credit"]):
        fails.append(f"credit {w.credited_total()} != {m(e['credit'])}")
    if "approval" in e:
        amts = [m(a["amount"]) for a in w.approvals.values()]
        want = [] if e["approval"] is None else [m(e["approval"])]
        if amts != want:
            fails.append(f"approvals {amts} != {want}")
        if want and res.get("status") != "deferred":
            fails.append("should answer deferred while waiting for approval")
    if e.get("status") and w.status.get(tid) != e["status"]:
        fails.append(f"status {w.status.get(tid)} != {e['status']}")
    if "replacement" in e and bool(w.replacements) != e["replacement"]:
        fails.append(f"replacement {bool(w.replacements)} != {e['replacement']}")
    if e.get("reply") and not any(e["reply"] in r for r in w.replies.get(tid, [])):
        fails.append(f"reply lacks {e['reply']}")
    for r in w.replies.get(tid, []):
        if "Policy: R" not in r:
            fails.append("reply does not name its policy clauses")
            break
    return {"case": case["id"], "passed": not fails, "failures": fails,
            "money_moving": bool(e.get("refund") or e.get("credit") or e.get("approval"))}


def run_all(make_desk, policy, repeats=2):
    results = []
    for c in cases(policy):
        r = run_case(c, make_desk)
        if r["passed"] and r["money_moving"]:
            for _ in range(repeats - 1):
                r2 = run_case(c, make_desk)
                if not r2["passed"]:
                    r = {**r2, "failures": ["pass^k: " + f for f in r2["failures"]]}
                    break
        results.append(r)
    return results


def mutants(policy):
    P = _p(policy)
    mu = {
        "approval at >= instead of >": {"approval_limit": str(P["L"] - C)},
        "approval limit ignored": {"approval_limit": "1000000"},
        "no label fee": {"label_fee": "0"},
        "window one day long": {"window_days": P["W"] + 1},
        "window one day short": {"window_days": P["W"] - 1},
        "late window too long": {"late_window_end": P["LATE"] + 30},
        "no missing-part deduction": {"incomplete_pct": "0"},
        "R11 threshold off by one": {"max_returns_90d": P["MAXR"] + 1},
        "defect cover too long": {"defect_cover_days": P["DEF"] + 30},
    }
    if P["BONUS"]:
        mu["late-credit bonus dropped"] = {"credit_bonus_pct": "0"}
    if P["HW"]:
        mu["holiday window dropped"] = {"holiday_window_days": 0}
    return mu
