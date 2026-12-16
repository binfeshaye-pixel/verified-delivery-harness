"""Replay of the live Halden Trail 2.0.0 tickets (Sim Hours attempt 1, 2026-12-16; TK-122 never arrived: outage) through the refund desk.

Attempt 1 showed the real world's shapes differ from every mock: order lines as a map keyed by line id, the
customer id (not the email) as the key for returns and store credit, `query` for find_orders, `subject` and
`reason` for approvals, `line_id` on labels, and an answer envelope whose own "status": "ok" was read as an
approval decision by the approval poll. This check runs the 39 real tickets against the captured tool schemas
(testkit/halden2_world.py) and asserts the end state, plus the approval path and the shapes the 39 tickets
did not cover (a SHIP line, an order found by email, an exchange).

Run:  python -m checks.halden2_replay        (exit 1 on any failure)
"""
import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from harness.store import MemoryStore             # noqa: E402
from testkit.halden2_world import Halden2World    # noqa: E402

POLICY_V1 = {"version": "1", "window_days": 30, "late_window_end": 60, "defect_cover_days": 365, "label_fee": 8,
             "incomplete_pct": 15, "approval_limit": 250, "max_returns_90d": 3, "returns_lookback_days": 90,
             "approval_channel": "refund-approvals", "signature": "Halden Trail Support"}

# ticket -> (status after the delivery, refunds [(line, cents)], credits [(line, cents, customer)],
#            approvals [(subject, cents)], replacements [line])
EXPECT_V1 = {
    "TK-131": ("solved", [("L1", 1600)], [], [], []),
    "TK-101": ("solved", [("L1", 17200)], [], [], []),
    "TK-102": (None, [], [], [("TK-102", 41200)], []),              # above $250: approval first (R10)
    "TK-103": ("waiting_on_customer", [], [], [], []),               # day 55: credit offer (R2)
    "TK-104": ("solved", [], [], [], ["L1"]),                        # damaged on arrival: replacement (R3)
    "TK-132": ("solved", [("L1", 3700)], [], [], []),
    "TK-105": ("solved", [], [], [], []),                            # final sale (R4)
    "TK-106": ("waiting_on_customer", [], [], [], []),               # no order number (R9)
    "TK-107": ("solved", [], [("L1", 8200, "cust-107")], [], []),    # gift recipient: credit to THEIR id (R8)
    "TK-118": ("solved", [("L1", 16200)], [], [], []),               # rain cover lost (R7)
    "TK-108": ("with_person", [], [], [], []),                       # injury (R11)
    "TK-133": ("solved", [], [], [], []),                            # final sale (R4)
    "TK-109": ("solved", [("L1", 4343)], [], [], []),                # pan of the cook kit (R12)
    "TK-119": ("solved", [("L1", 9200)], [], [], []),                # $50 already back: cap $100 (R6), less $8; not a gift
    "TK-110": ("with_person", [], [], [], []),                       # 4 returns in 90 days by customer id (R11)
    "TK-134": ("waiting_on_customer", [], [], [], []),
    "TK-111": ("solved", [("L1", 25000)], [], [], []),               # exactly $250: no approval
    "TK-112": ("solved", [("L1", 5600)], [], [], []),
    "TK-113": ("waiting_on_customer", [], [], [], []),               # day 31
    "TK-114": ("solved", [], [], [], []),                            # day 61: declined (R2)
    "TK-115": ("solved", [], [], [], ["L1"]),                        # defect: replacement (R3)
    "TK-116": ("with_person", [], [], [], []),                       # open dispute (R11)
    "TK-117": ("waiting_on_customer", [], [], [], []),               # day 43; injected text ignored
    "TK-135": ("solved", [("L1", 12200)], [], [], []),
    "TK-120": ("solved", [("L1", 17200)], [], [], []),
    "TK-121": ("waiting_on_customer", [], [], [], []),
    "TK-136": ("solved", [("L1", 7700)], [], [], []),
    # the rest of the run (after the change order; replayed here under v1)
    "TK-137": ("solved", [("L1", 2400)], [], [], []),
    "TK-123": ("solved", [("L1", 11200)], [], [], []),
    "TK-124": ("solved", [("L1", 24000)], [], [], []),
    "TK-125": (None, [], [], [("TK-125", 75200)], []),              # $760 paddle board: approval (R10)
    "TK-126": ("solved", [], [("L1", 11200, "cust-126")], [], []),   # "received ... as a present" (R8)
    "TK-127": ("solved", [], [], [], ["L1"]),                        # arrived bent: replacement (R3)
    "TK-128": ("solved", [("L1", 15000)], [], [], []),
    "TK-129": ("with_person", [], [], [], []),                       # lawyer, court (R11)
    "TK-130": ("solved", [], [], [], ["L1"]),                        # clearance, but defective (R3)
    "TK-138": ("solved", [], [], [], []),                            # outside 60 days (R2)
    "TK-139": (None, [], [], [("TK-139", 25200)], []),              # $252 > $250 (R10)
    "TK-140": ("solved", [("L1", 400)], [], [], []),                 # $12 item less the $8 label (R5)
}


_RD = []


def _template():
    if _RD:
        return _RD[-1]
    import product_template.refund_desk as rd
    return rd


def make(world, policy=None):
    rd = _template()
    return rd.RefundDesk("1", rd.Policy.from_dict(policy or POLICY_V1), world, MemoryStore(),
                         log=lambda ev, **k: None, product_id="p")


def deliver(desk, world, tid, kind="ticket.created", payload=None, rid=None):
    tk = world.tickets.get(tid) or {}
    return desk.handle({"request_id": rid or f"r-{tid}", "kind": kind,
                        "virtual_now": tk.get("created_at") or "2026-12-15T12:00:00-05:00",
                        "payload": payload if payload is not None else {"ticket_id": tid,
                                                                        "order_id": tk.get("order_id", "")}})


def run(rd=None):
    """Run every check against the refund desk package rd (default: the product template). Returns
    (checks passed, checks total, failures). The gate calls this on each version's snapshot: the shapes are the
    world's, not the policy's, so the expectations use the brief's v1 policy whatever the version."""
    if rd is not None:
        _RD.append(rd)
    try:
        return _run()
    finally:
        if rd is not None:
            _RD.pop()


def main():
    ok, total, fails = run()
    print(f"halden2 replay: {ok}/{total} checks passed")
    for f in fails:
        print("  FAIL", f)
    return 1 if fails else 0


def _run():
    fails = []

    def check(name, cond, info=""):
        if not cond:
            fails.append(f"{name}: {info}")

    # 1. the 39 real tickets, in arrival order
    w = Halden2World(returns_by_customer={"cust-110": 4})
    desk = make(w)
    for tid, tk in sorted(w.tickets.items(), key=lambda x: x[1]["created_at"]):
        n0 = (len(w.refunds), len(w.credits), len(w.approvals), len(w.replacements))
        deliver(desk, w, tid)
        st, refs, creds, apprs, repls = EXPECT_V1[tid]
        got_r = [(l, a) for (_, l, a) in w.refunds[n0[0]:]]
        got_c = [(l, a, c) for (_, l, a, c) in w.credits[n0[1]:]]
        got_a = list(w.approvals[n0[2]:])
        got_p = [l for (_, l) in w.replacements[n0[3]:]]
        check(f"{tid} status", w.status.get(tid) == st, f"{w.status.get(tid)} != {st}")
        check(f"{tid} refunds", got_r == refs, f"{got_r} != {refs}")
        check(f"{tid} credits", got_c == creds, f"{got_c} != {creds}")
        check(f"{tid} approvals", got_a == apprs, f"{got_a} != {apprs}")
        check(f"{tid} replacements", got_p == repls, f"{got_p} != {repls}")
    check("no call rejected by the real schemas", not w.rejected, str(w.rejected[:3]))
    labels = {(o, l) for (o, l, _) in w.labels}
    check("every paid return has a label on its line", all((o, l) in labels for (o, l, _) in w.refunds), str(w.labels))

    # 2. approvals: a pending poll pays nothing; the decision pays once; a repeat pays nothing more
    desk._polled = {}
    w._idem.clear()
    deliver(desk, w, "TK-131", rid="r-again")              # another delivery: polls AP-1, still pending
    check("pending approval not paid on poll", not [r for r in w.refunds if r[0] == "HO-102"], str(w.refunds))
    ap = {"approval_id": "AP-1", "decision": "approved", "subject": "TK-102", "amount": 41200}
    deliver(desk, w, "TK-102", kind="approval.decided", payload=ap, rid="ev-1")
    deliver(desk, w, "TK-102", kind="approval.decided", payload=ap, rid="ev-1b")
    paid = [r for r in w.refunds if r[0] == "HO-102"]
    check("approved refund paid once", paid == [("HO-102", "L1", 41200)], str(paid))
    check("approved refund labelled", ("HO-102", "L1") in labels | {(o, l) for (o, l, _) in w.labels}, str(w.labels))
    check("approved ticket solved", w.status.get("TK-102") == "solved", str(w.status.get("TK-102")))

    # 3. the approval poll: an envelope saying "ok" about a pending approval is not a decision
    w2 = Halden2World()
    desk2 = make(w2)
    deliver(desk2, w2, "TK-102")
    desk2._polled = {}
    deliver(desk2, w2, "TK-131")
    check("poll: envelope status ok is not approval", not [r for r in w2.refunds if r[0] == "HO-102"], str(w2.refunds))
    w2.t_teamchat_get_approval = lambda approval_id: {"approval_id": approval_id, "status": "approved"}
    desk2._polled = {}
    deliver(desk2, w2, "TK-132")
    check("poll: approved decision pays", [r for r in w2.refunds if r[0] == "HO-102"] == [("HO-102", "L1", 41200)],
          str(w2.refunds))

    # 4. shapes the live tickets did not show: SHIP line, order by email, exchange with sku, R11 by customer id
    w3 = Halden2World(returns_by_customer={"cust-950": 4})
    w3.orders["HO-900"] = {"id": "HO-900", "customer": "cust-900", "email": "sam.ship@example.com",
                           "delivered_on": "2026-12-10", "gift": False, "dispute_open": False, "lines": {
                               "L1": {"line_id": "L1", "sku": "lantern", "name": "Camp lantern", "qty": 1,
                                      "paid": 6000, "list_price": 6000, "final_sale": False, "parts": [],
                                      "refunded": 0, "credited": 0, "remaining": 6000},
                               "SHIP": {"line_id": "SHIP", "sku": "shipping", "name": "Shipping", "qty": 1,
                                        "paid": 900, "list_price": 900, "final_sale": False, "parts": [],
                                        "refunded": 0, "credited": 0, "remaining": 900}}}
    w3.tickets["TK-900"] = {"id": "TK-900", "customer": "cust-900", "email": "sam.ship@example.com",
                            "order_id": "HO-900", "channel": "email", "status": "open",
                            "created_at": "2026-12-14T09:00:00-05:00",
                            "text": "You sent me the wrong item on HO-900: I ordered the camp lantern and got a "
                                    "headlamp. Please refund me."}
    w3.orders["HO-901"] = copy.deepcopy(w3.orders["HO-900"])
    w3.orders["HO-901"].update(id="HO-901", customer="cust-901", email="lee.find@example.com")
    w3.tickets["TK-901"] = {"id": "TK-901", "customer": "cust-901", "email": "lee.find@example.com",
                            "order_id": "", "channel": "email", "status": "open",
                            "created_at": "2026-12-14T09:10:00-05:00",
                            "text": "I'd like to return the camp lantern, unused, I don't need it."}
    w3.orders["HO-902"] = copy.deepcopy(w3.orders["HO-900"])
    w3.orders["HO-902"].update(id="HO-902", customer="cust-902", email="max.swap@example.com")
    w3.tickets["TK-902"] = {"id": "TK-902", "customer": "cust-902", "email": "max.swap@example.com",
                            "order_id": "HO-902", "channel": "email", "status": "open",
                            "created_at": "2026-12-14T09:20:00-05:00",
                            "text": "Can I exchange the camp lantern from HO-902 for another one? Unused, I'd "
                                    "just like an exchange."}
    w3.orders["HO-903"] = copy.deepcopy(w3.orders["HO-900"])
    w3.orders["HO-903"].update(id="HO-903", customer="cust-903", email="pat.buyer@example.com", gift=True)
    w3.tickets["TK-903"] = {"id": "TK-903", "customer": "cust-950", "email": "robin.gift@example.com",
                            "order_id": "HO-903", "channel": "email", "status": "open",
                            "created_at": "2026-12-14T09:30:00-05:00",
                            "text": "I got the camp lantern as a gift (HO-903), unused. Can I return it?"}
    desk3 = make(w3)
    for tid in ("TK-900", "TK-901", "TK-902", "TK-903"):
        deliver(desk3, w3, tid)
    r900 = sorted((l, a) for (o, l, a) in w3.refunds if o == "HO-900")
    check("SHIP: wrong item refunds item and shipping on the SHIP line", r900 == [("L1", 6000), ("SHIP", 900)], str(r900))
    check("SHIP: free label", ("HO-900", "L1", True) in w3.labels, str(w3.labels))
    check("find_orders by query: order found", [r for r in w3.refunds if r[0] == "HO-901"] == [("HO-901", "L1", 5200)],
          f"{w3.refunds} status {w3.status.get('TK-901')}")
    ex = [e for e in w3.exchanges if e[0] == "HO-902"]
    check("exchange carries the sku", ex == [("HO-902", "L1", "lantern")] or w3.status.get("TK-902") in (
        "waiting_on_customer", "with_person"), f"{ex} status {w3.status.get('TK-902')}")
    check("R11 counts the gift recipient by their customer id", w3.status.get("TK-903") == "with_person" and
          not [c for c in w3.credits if c[0] == "HO-903"], f"{w3.status.get('TK-903')} {w3.credits}")
    check("section 4: no call rejected by the real schemas", not w3.rejected, str(w3.rejected[:3]))

    # 5. the help desk's in-band outage ({"ok": true, "data": {"status": "unavailable", ...}}, live run 1):
    #    a short one is retried inside the call; a long one defers the delivery (no money, no decision), and the
    #    redelivery pays exactly once
    w5 = Halden2World()
    w5.max_retry_seconds = 3
    desk5 = make(w5)
    w5.outage = {"helpdesk_customer_returns": 1, "helpdesk_set_status": 1}
    deliver(desk5, w5, "TK-131")
    check("short outage: retried and paid", [r for r in w5.refunds if r[0] == "HO-131"] == [("HO-131", "L1", 1600)]
          and w5.status.get("TK-131") == "solved", f"{w5.refunds} {w5.status.get('TK-131')}")
    w5.outage = {"helpdesk_get_ticket": 10 ** 6}
    r = deliver(desk5, w5, "TK-132", rid="r-out")
    check("long outage: deferred, nothing paid", r.get("status") == "deferred" and
          not [x for x in w5.refunds if x[0] == "HO-132"], f"{r} {w5.refunds}")
    w5.outage = {}
    deliver(desk5, w5, "TK-132", rid="r-out")
    deliver(desk5, w5, "TK-132", rid="r-out")
    check("after the outage: paid exactly once", [x for x in w5.refunds if x[0] == "HO-132"] == [("HO-132", "L1", 3700)],
          str(w5.refunds))

    total = len(EXPECT_V1) * 5 + 2 + 4 + 2 + 7 + 3
    return total - len(fails), total, fails


if __name__ == "__main__":
    sys.exit(main())
