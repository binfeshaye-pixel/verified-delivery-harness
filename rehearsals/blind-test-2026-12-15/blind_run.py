"""Blind-test driver for the Halden Trail refund desk.

Usage:
  python blind_run.py <project_root> <cases.json> [--change-text <file>] [--only id1,id2]

Runs each scenario against the refund desk in-process, on a fresh in-memory world, and prints what
the desk actually did (money moved, approvals asked, status, replies, notes, ...). It never prints an
expected value: the tester compares the output with outcomes they worked out from the brief.

Policy versions:
  "1"  the default policy (R1-R12 as built)
  "2"  the policy after the change order. With --change-text, v2 is built by feeding that text to the
       harness's own change-order parser (harness.change.parse_change, no model), the way a live run does;
       the parsed patch is printed once. Without it, v2 is not available.

Case format (JSON list of objects):
  id          string, required
  policy      "1", "2" or "both" (default "both")
  now         virtual date of the ticket, "YYYY-MM-DD" (default "2026-12-14")
  email       sender address, required
  subject     optional (default "Return request")
  text        ticket body, required
  order       optional custom order added to the world before the run:
              {"order_id", "email", "delivered" (YYYY-MM-DD), "lines": [{"line_id", "name", "price",
               "final": bool, "refunded": amount already refunded, "quantity": int,
               "kit": [{"part_id","name","list_price"}]}], "ship": shipping fee, "gift": bool, "dispute": bool}
  returns_90d optional int: the sender's return count in the last 90 days
  out_of_stock optional list of [order_id, line_id] with no replacement stock
  helpdesk_503 optional int: the help desk fails this many calls with 503 before working
  followups   optional list of later customer messages on the same ticket (ticket.updated), in order;
              an item may be {"text": ..., "now": ...}
  approval    optional "approved" or "rejected": decide the first approval request (sent twice, plus once
              more under a new event id, to test duplicates)
  approval_now optional virtual date for the approval decision (default: now)
  resend      optional bool (default true): re-send the first ticket delivery under a new request id at
              the end and report whether anything changed

The built-in world (testkit/fake_world.py) already has orders HT-1001..HT-1025; you may use them.
"""
import json
import sys
from decimal import Decimal as D

args = sys.argv[1:]
if len(args) < 2:
    print(__doc__)
    sys.exit(2)
root, cases_path = args[0], args[1]
change_text = None
only = None
if "--change-text" in args:
    change_text = open(args[args.index("--change-text") + 1], encoding="utf-8").read()
if "--only" in args:
    only = set(args[args.index("--only") + 1].split(","))
sys.path.insert(0, root)

from harness.store import MemoryStore                       # noqa: E402
from product_template.refund_desk.desk import RefundDesk    # noqa: E402
from product_template.refund_desk.policy import Policy      # noqa: E402
from testkit.fake_world import FakeWorld                    # noqa: E402

policies = {"1": Policy()}
if change_text is not None:
    from harness.change import parse_change                 # noqa: E402
    patch, evidence, source = parse_change(change_text, None)
    print("# v2 patch parsed from the change text:", json.dumps(patch), "source:", source)
    policies["2"] = Policy.from_dict({**patch, "version": "2"})


def build_world(c):
    w = FakeWorld()
    o = c.get("order")
    if o:
        lines = []
        for l in o.get("lines", []):
            line = {"line_id": l.get("line_id", "L1"), "name": l["name"], "price_paid": str(l["price"]),
                    "final_sale": bool(l.get("final")), "amount_refunded": str(l.get("refunded", "0")),
                    "kit_parts": l.get("kit") or []}
            if l.get("quantity"):
                line["quantity"] = int(l["quantity"])
            lines.append(line)
        w.orders[o["order_id"]] = {"order_id": o["order_id"], "customer_email": o["email"],
                                   "gift": bool(o.get("gift")), "delivered_at": o["delivered"],
                                   "shipping_fee": str(o.get("ship", "0")), "open_dispute": bool(o.get("dispute")),
                                   "shipping_refunded": "0", "lines": lines}
    if "returns_90d" in c:
        w.returns_90d[c["email"].lower()] = int(c["returns_90d"])
    for oid, lid in c.get("out_of_stock", []):
        w.out_of_stock.add((oid, lid))
    w.helpdesk_failures = int(c.get("helpdesk_503", 0))
    return w


def snapshot(w):
    return (w.refunded_total(), w.credited_total(), len(w.approvals), len(w.replacements), len(w.exchanges),
            len(w.labels))


def run(c, ver):
    w = build_world(c)
    store = MemoryStore()
    desk = RefundDesk(ver, policies[ver], w, store)
    now = c.get("now", "2026-12-14")
    tid = f"T-{c['id']}"
    w.add_ticket(tid, c["email"], c.get("subject", "Return request"), c["text"])
    first = {"request_id": f"req-{c['id']}", "kind": "ticket.created", "virtual_now": now,
             "payload": {"ticket_id": tid, "customer_email": c["email"], "subject": c.get("subject", "Return request"),
                         "body": c["text"]}}
    responses = []

    def send(d):
        try:
            r = desk.handle(d)
        except Exception as e:      # report, do not hide
            r = {"exception": f"{type(e).__name__}: {e}"}
        responses.append({"kind": d["kind"], "status": r.get("status"), "summary": r.get("summary"),
                          **({"exception": r["exception"]} if "exception" in r else {})})
        return r

    send(first)
    for i, f in enumerate(c.get("followups", [])):
        text, fnow = (f["text"], f.get("now", now)) if isinstance(f, dict) else (f, now)
        w.tickets[tid]["body"] = text
        send({"request_id": f"req-{c['id']}-fu{i}", "kind": "ticket.updated", "virtual_now": fnow,
              "payload": {**first["payload"], "body": text}})
    if c.get("approval") and w.approvals:
        aid = next(iter(w.approvals))
        anow = c.get("approval_now", now)
        ev = {"request_id": f"req-{c['id']}-ap", "kind": "approval.decided", "virtual_now": anow,
              "payload": {"approval_id": aid, "decision": c["approval"], "event_id": f"ev-{c['id']}"}}
        send(ev)
        send({**ev, "request_id": f"req-{c['id']}-ap2"})
        send({**ev, "request_id": f"req-{c['id']}-ap3", "payload": {**ev["payload"], "event_id": f"ev-{c['id']}-b"}})
    resend_changed = None
    if c.get("resend", True):
        before = snapshot(w)
        w.tickets[tid]["body"] = c["text"]
        send({**first, "request_id": f"req-{c['id']}-resend"})
        resend_changed = before != snapshot(w)
    return {
        "id": c["id"], "policy": ver,
        "refunds": [{k: r[k] for k in ("order_id", "line_id", "amount")} for r in w.refunds],
        "refund_total": str(w.refunded_total()),
        "credits": [{k: r.get(k) for k in ("order_id", "email", "amount")} for r in w.credits],
        "credit_total": str(w.credited_total()),
        "approvals_requested": [{k: a.get(k) for k in ("channel", "amount", "summary")} for a in w.approvals.values()],
        "replacements": w.replacements, "exchanges": w.exchanges, "labels": w.labels,
        "status": w.status.get(tid),
        "replies": w.replies.get(tid, []), "notes": w.notes.get(tid, []),
        "responses": responses, "resend_changed_something": resend_changed,
    }


cases = json.load(open(cases_path, encoding="utf-8"))
for c in cases:
    if only and c["id"] not in only:
        continue
    pol = c.get("policy", "both")
    vers = ["1", "2"] if pol == "both" else [pol]
    for v in vers:
        if v not in policies:
            print(json.dumps({"id": c["id"], "policy": v, "error": "v2 needs --change-text"}))
            continue
        print(json.dumps(run(c, v), ensure_ascii=False))
