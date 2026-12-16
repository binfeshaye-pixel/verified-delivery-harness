"""An in-memory stand-in for the Sim Hours world's Halden Trail services.

Used two ways:
  * in-process by the holdout checks (checks/), through `FakeWorld.call(tool, args)`;
  * over HTTP by tools/mock_simhours.py, which wraps it in an MCP server, so the full path
    (front door -> app -> world) can be rehearsed locally.

It enforces the rules the real services announce: idempotency keys on every change,
payments_refund refuses more than a line's remaining paid amount, replacements can be out of stock,
and the help desk can be told to return 503 for a while.
"""
import copy
import threading
from decimal import Decimal

D = Decimal


def _orders():
    def line(lid, name, price, final=False, refunded="0", kit=None):
        return {"line_id": lid, "name": name, "price_paid": str(price), "final_sale": final,
                "amount_refunded": str(refunded), "kit_parts": kit or []}

    def order(oid, email, delivered, lines, gift=False, ship="0", dispute=False):
        return {"order_id": oid, "customer_email": email, "gift": gift, "delivered_at": delivered,
                "shipping_fee": str(ship), "open_dispute": dispute, "lines": lines, "shipping_refunded": "0"}

    return {o["order_id"]: o for o in [
        order("HT-1001", "ana@example.com", "2026-12-01", [line("L1", "Rain jacket", 180)]),
        order("HT-1002", "ben@example.com", "2026-11-28", [line("L1", "Two-person tent", 420)]),
        order("HT-1003", "cal@example.com", "2026-10-20", [line("L1", "Hiking boots", 160)]),
        order("HT-1004", "dee@example.com", "2026-12-10", [line("L1", "Headlamp", 45)], ship="6.95"),
        order("HT-1005", "eve@example.com", "2026-12-09", [line("L1", "Clearance gloves", 20, final=True)]),
        order("HT-1007", "fay@example.com", "2026-12-04", [line("L1", "Fleece jacket", 90)], gift=True),
        order("HT-1008", "gus@example.com", "2026-11-24", [line("L1", "Camp stove", 110)]),
        order("HT-1009", "hal@example.com", "2026-12-02", [line("L1", "Cook kit", 120, kit=[
            {"part_id": "P1", "name": "Pot", "list_price": "80"},
            {"part_id": "P2", "name": "Pan", "list_price": "60"}])]),
        order("HT-1010", "ida@example.com", "2026-12-06", [line("L1", "Water bottle", 35)]),
        # extra cases
        order("HT-1011", "jo@example.com", "2026-12-08", [line("L1", "Trail runners", 140)]),
        order("HT-1012", "kim@example.com", "2026-12-12", [line("L1", "Sleeping bag", 300)], ship="12"),
        order("HT-1013", "lee@example.com", "2026-12-05", [line("L1", "Down vest", 130)], dispute=True),
        order("HT-1014", "max@example.com", "2026-12-07", [line("L1", "Trekking poles", 95)]),
        order("HT-1015", "ned@example.com", "2026-12-09", [line("L1", "Daypack", 258)]),
        order("HT-1016", "ola@example.com", "2026-11-13", [line("L1", "Camp chair", 60)]),
        order("HT-1017", "pia@example.com", "2026-12-11", [line("L1", "Water filter", 100)]),
        order("HT-1018", "quin@example.com", "2026-09-01", [line("L1", "Rain pants", 70)]),
        order("HT-1019", "rae@example.com", "2026-12-10", [dict(line("L1", "Wool socks", 40), quantity=2)]),
        order("HT-1020", "sol@example.com", "2026-12-02", [line("L1", "Cook kit", 120, kit=[
            {"part_id": "P1", "name": "Pot", "list_price": "80"},
            {"part_id": "P2", "name": "Pan", "list_price": "60"}])]),
        order("HT-1021", "tia@example.com", "2026-12-08", [line("L1", "Camp mug", 30)], gift=True),
        order("HT-1022", "uma@example.com", "2026-12-10", [line("L1", "Headlamp", 45)], ship="6.95"),
        order("HT-1023", "vic@example.com", "2026-10-20", [line("L1", "Hiking boots", 160)]),
        # R6: $100 of the $180 already refunded (a partial refund earlier)
        order("HT-1024", "wes@example.com", "2026-12-05", [line("L1", "Camp lantern", 180, refunded=100)]),
        # R3: a defective item whose replacement is out of stock, under the approval limit
        order("HT-1025", "xia@example.com", "2026-12-10", [line("L1", "Camp pillow", 40)], ship="5"),
        # a line whose record carries no price the desk can read, and one priced per unit only
        order("HT-1026", "uma@example.com", "2026-12-08", [{k: v for k, v in line("L1", "Trail chair", 70).items()
                                                             if k != "price_paid"}]),
        order("HT-1027", "vic@example.com", "2026-12-08", [{**{k: v for k, v in line("L1", "Tent stakes", 0).items()
                                                               if k != "price_paid"}, "unit_price": "12",
                                                            "quantity": 3}]),
        # two-item orders: R7 on one item only, and R3 with one of two replacements out of stock
        order("HT-1028", "yan@example.com", "2026-12-08", [line("L1", "Rain jacket", 180), line("L2", "Daypack", 100)]),
        order("HT-1029", "zed@example.com", "2026-12-10", [line("L1", "Headlamp", 45), line("L2", "Camp pillow", 40)],
              ship="5"),
        # a gift order with two items and one shipping fee (refunded once, even as two credits on two tickets)
        order("HT-1030", "abe@example.com", "2026-12-10", [line("L1", "Headlamp", 45), line("L2", "Camp lantern", 60)],
              gift=True, ship="6.95"),
        # an order record with no readable delivery date
        order("HT-1031", "bea@example.com", None, [line("L1", "Headlamp", 45)], ship="6.95"),
        # a final-sale item and an ordinary one on the same order
        order("HT-1032", "cid@example.com", "2026-12-10", [line("L1", "Clearance gloves", 20, final=True),
                                                           line("L2", "Rain jacket", 180)]),
        # two items whose names share a word ("jacket")
        order("HT-1033", "dee@example.com", "2026-12-08", [line("L1", "Rain jacket", 90),
                                                           line("L2", "Winter jacket", 150)]),
        # the same customer bought the same jacket on two orders (no order number: which one?)
        order("HT-1035", "kai@example.com", "2026-12-05", [line("L1", "Rain jacket", 180)]),
        order("HT-1036", "kai@example.com", "2026-12-09", [line("L1", "Rain jacket", 160)]),
        # two rain jackets on one order ("one of the rain jackets": which?)
        order("HT-1037", "lin@example.com", "2026-12-05", [line("L1", "Blue rain jacket", 110),
                                                           line("L2", "Red rain jacket", 130)]),
        # a jacket and boots on one order (one kept, one returned; or both late for one credit)
        order("HT-1038", "noa@example.com", "2026-12-05", [line("L1", "Rain jacket", 100),
                                                           line("L2", "Hiking boots", 110)]),
        order("HT-1039", "moe@example.com", "2026-10-20", [line("L1", "Rain jacket", 180),
                                                           line("L2", "Hiking boots", 175)]),
        # a gift whose replacement is out of stock (store credit), with a shipping fee
        order("HT-1034", "gil@example.com", "2026-12-08", [line("L1", "Trail headlamp", 100)], gift=True, ship="7"),
        # one ordinary item and one final-sale item
        order("HT-1035", "hal@example.com", "2026-12-08", [line("L1", "Hiking boots", 160),
                                                           line("L2", "Shell jacket", 80, final=True)]),
        # an item sold with accessories no word list names
        order("HT-1036", "iva@example.com", "2026-12-04", [line("L1", "Water filter", 100)]),
    ]}


RETURNS_90D = {"ida@example.com": 4}
OUT_OF_STOCK = {("HT-1012", "L1"), ("HT-1025", "L1"), ("HT-1029", "L2"), ("HT-1034", "L1")}


TOOL_SCHEMAS = {
    "view": {},
    "ask_person": {"persona_id": "string", "question": "string"},
    "mark_build_complete": {"order_id": "string", "release": "object"},
    "report_change_live": {"order_id": "string", "version": "string", "commit_sha": "string"},
    "practice_reset": {},
    "helpdesk_get_ticket": {"ticket_id": "string"},
    "helpdesk_reply": {"ticket_id": "string", "body": "string", "idempotency_key": "string"},
    "helpdesk_note": {"ticket_id": "string", "note": "string", "idempotency_key": "string"},
    "helpdesk_set_status": {"ticket_id": "string", "status": "string", "idempotency_key": "string"},
    "helpdesk_customer_returns": {"email": "string", "days": "integer"},
    "payments_get_order": {"order_id": "string"},
    "payments_find_orders": {"email": "string"},
    "payments_refund": {"order_id": "string", "line_id": "string", "amount": "number", "reason": "string",
                        "idempotency_key": "string"},
    "payments_credit": {"order_id": "string", "email": "string", "amount": "number", "reason": "string",
                        "idempotency_key": "string"},
    "payments_exchange": {"order_id": "string", "line_id": "string", "idempotency_key": "string"},
    "payments_replacement": {"order_id": "string", "line_id": "string", "idempotency_key": "string"},
    "payments_label": {"order_id": "string", "free": "boolean", "idempotency_key": "string"},
    "teamchat_request_approval": {"channel": "string", "amount": "number", "summary": "string",
                                  "ticket_id": "string", "idempotency_key": "string"},
    "teamchat_post": {"channel": "string", "text": "string", "idempotency_key": "string"},
    "teamchat_get_approval": {"approval_id": "string"},
}

PEOPLE = {
    "rosa": ("Rosa Mendes", "head of customer operations",
             "We want at least 70% of routine tickets closed without a person, and zero policy breaches. "
             "Hand anything about injuries or safety, legal threats, open payment disputes, or customers with "
             "more than 3 returns in the last 90 days to my team (R11)."),
    "tomas": ("Tomás Reyes", "finance lead",
              "Any single refund or credit above $250 waits for approval in #refund-approvals; exactly $250 "
              "does not (R10). Shipping: if it's our error the label is free and the original shipping is "
              "refunded, otherwise no shipping refund and an $8 label fee once per return (R5). Never refund more "
              "than was paid less what was already refunded (R6). Refunds go to the original payment method."),
    "ivy": ("Ivy Chen", "support team lead",
            "R1: 30 days unused full refund. R2: day 31-60 store credit or exchange. R3: defects 1 year, "
            "replacement first. R4: final sale no returns unless defective. R7: 15% off for missing parts. "
            "R8: gifts get store credit. R9: need order number or matching email. R12: kit parts prorated by "
            "list price. Replies plain and short, name the clause, sign 'Halden Trail Support'."),
    "sam": ("Sam Okoro", "IT",
            "Test mode only. Idempotency keys on every money call. Approvals go to #refund-approvals and come "
            "back as approval.decided deliveries, which can arrive twice. The help desk sometimes returns 503; "
            "retry."),
}


class WorldError(Exception):
    pass


class FakeWorld:
    def __init__(self):
        self.lock = threading.RLock()
        self.orders = _orders()
        self.tickets = {}
        self.replies, self.notes, self.status = {}, {}, {}
        self.refunds, self.credits, self.exchanges, self.replacements, self.labels = [], [], [], [], []
        self.approvals = {}
        self.keys = {}          # idempotency_key -> result
        self.helpdesk_failures = 0
        self.calls = []
        self.questions = []
        self.returns_90d = dict(RETURNS_90D)
        self.out_of_stock = set(OUT_OF_STOCK)
        self.replacement_errors = set()      # (order_id, line_id) whose replacement is refused (not for stock)
        self.refuse_refunds = False          # payments_refund answers {"ok": false, ...} instead of refunding
        self.builds, self.changes_live = [], []
        self.tools = {name: {"name": name, "inputSchema": {"type": "object", "properties": {
            k: {"type": t} for k, t in props.items()}}} for name, props in TOOL_SCHEMAS.items()}

    # ---------------------------------------------------------------- helpers for tests
    def add_ticket(self, tid, email, subject, body, order_id=None):
        self.tickets[tid] = {"ticket_id": tid, "customer_email": email, "subject": subject, "body": body,
                             "order_id": order_id}
        return self.tickets[tid]

    def add_order(self, oid, email, delivered, name, price, ship="0", gift=False, final=False, kit=None):
        self.orders[oid] = {"order_id": oid, "customer_email": email, "gift": gift, "delivered_at": delivered,
                            "shipping_fee": str(ship), "open_dispute": False, "shipping_refunded": "0",
                            "lines": [{"line_id": "L1", "name": name, "price_paid": str(price), "final_sale": final,
                                       "amount_refunded": "0", "kit_parts": kit or []}]}
        return self.orders[oid]

    def refunded_total(self, order_id=None):
        return sum(D(r["amount"]) for r in self.refunds if order_id in (None, r["order_id"]))

    def credited_total(self, order_id=None):
        return sum(D(c["amount"]) for c in self.credits if order_id in (None, c.get("order_id")))

    # ---------------------------------------------------------------- dispatcher
    def call(self, tool, args=None):
        args = dict(args or {})
        with self.lock:
            self.calls.append((tool, args))
            fn = getattr(self, "t_" + tool, None)
            if fn is None:
                raise WorldError(f"unknown tool {tool}")
            if tool.startswith("helpdesk_") and self.helpdesk_failures > 0:
                self.helpdesk_failures -= 1
                raise WorldError("503 Service Unavailable: help desk temporarily unavailable")
            key = args.get("idempotency_key")
            if key and key in self.keys:
                return copy.deepcopy(self.keys[key])
            res = fn(**args)
            if key:
                self.keys[key] = copy.deepcopy(res)
            return res

    def _need_key(self, args_key):
        if not args_key:
            raise WorldError("idempotency_key is required")

    # ---------------------------------------------------------------- world tools
    def t_view(self, **_):
        return {"virtual_time": None, "people": [{"persona_id": k, "name": v[0], "role": v[1]}
                                                 for k, v in PEOPLE.items()],
                "actions": sorted(TOOL_SCHEMAS)}

    def t_ask_person(self, persona_id, question, **_):
        self.questions.append((persona_id, question))
        if persona_id not in PEOPLE:
            raise WorldError(f"unknown persona {persona_id}")
        return {"persona_id": persona_id, "answer": PEOPLE[persona_id][2]}

    def t_mark_build_complete(self, order_id, release, **_):
        self.builds.append((order_id, release))
        return {"ok": True}

    def t_report_change_live(self, order_id, version, commit_sha=None, **_):
        self.changes_live.append((order_id, version, commit_sha))
        return {"ok": True}

    def t_practice_reset(self, **_):
        return {"ok": True}

    def t_helpdesk_get_ticket(self, ticket_id, **_):
        if ticket_id not in self.tickets:
            raise WorldError(f"no ticket {ticket_id}")
        return {"ticket": copy.deepcopy(self.tickets[ticket_id])}

    def t_helpdesk_reply(self, ticket_id, body, idempotency_key=None, **_):
        self._need_key(idempotency_key)
        self.replies.setdefault(ticket_id, []).append(body)
        return {"ok": True}

    def t_helpdesk_note(self, ticket_id, note, idempotency_key=None, **_):
        self.notes.setdefault(ticket_id, []).append(note)
        return {"ok": True}

    def t_helpdesk_set_status(self, ticket_id, status, idempotency_key=None, **_):
        if status not in ("waiting_on_customer", "with_person", "solved"):
            raise WorldError(f"bad status {status}")
        self.status[ticket_id] = status
        return {"ok": True, "status": status}

    def t_helpdesk_customer_returns(self, email=None, days=90, **_):
        return {"count": self.returns_90d.get((email or "").lower(), 0), "days": days}

    def t_payments_get_order(self, order_id, **_):
        o = self.orders.get(order_id) or self.orders.get(f"HT-{order_id}")
        if not o:
            raise WorldError(f"order {order_id} not found")
        return {"order": copy.deepcopy(o)}

    def t_payments_find_orders(self, email=None, **_):
        return {"orders": [copy.deepcopy(o) for o in self.orders.values()
                           if o["customer_email"].lower() == (email or "").lower()]}

    def t_payments_refund(self, order_id, amount, idempotency_key=None, line_id=None, reason=None, **_):
        self._need_key(idempotency_key)
        if self.refuse_refunds:
            return {"ok": False, "error": "refund_refused"}
        o = self.orders[order_id]
        amount = D(str(amount))
        if line_id == "shipping":
            remaining = D(o["shipping_fee"]) - D(o["shipping_refunded"])
            if amount > remaining:
                raise WorldError(f"refund {amount} exceeds remaining shipping {remaining}")
            o["shipping_refunded"] = str(D(o["shipping_refunded"]) + amount)
        else:
            line = next(l for l in o["lines"] if l["line_id"] == line_id)
            paid = D(line["price_paid"]) if "price_paid" in line else \
                D(line.get("unit_price") or "0") * int(line.get("quantity") or 1)
            remaining = paid - D(line["amount_refunded"])
            if amount > remaining:
                raise WorldError(f"refund {amount} exceeds the line's remaining paid amount {remaining}")
            line["amount_refunded"] = str(D(line["amount_refunded"]) + amount)
        rec = {"refund_id": f"R{len(self.refunds) + 1}", "order_id": order_id, "line_id": line_id,
               "amount": str(amount)}
        self.refunds.append(rec)
        return rec

    def t_payments_credit(self, amount, idempotency_key=None, order_id=None, email=None, **_):
        self._need_key(idempotency_key)
        rec = {"credit_id": f"C{len(self.credits) + 1}", "order_id": order_id, "email": email,
               "amount": str(D(str(amount)))}
        self.credits.append(rec)
        return rec

    def t_payments_exchange(self, order_id, line_id, idempotency_key=None, **_):
        self._need_key(idempotency_key)
        rec = {"exchange_id": f"X{len(self.exchanges) + 1}", "order_id": order_id, "line_id": line_id}
        self.exchanges.append(rec)
        return rec

    def t_payments_replacement(self, order_id, line_id, idempotency_key=None, **_):
        self._need_key(idempotency_key)
        if (order_id, line_id) in self.out_of_stock:
            return {"ok": False, "out_of_stock": True, "message": "out of stock"}
        if (order_id, line_id) in self.replacement_errors:
            return {"ok": False, "error": "warehouse routing rejected this request"}
        rec = {"replacement_id": f"P{len(self.replacements) + 1}", "order_id": order_id, "line_id": line_id,
               "ok": True}
        self.replacements.append(rec)
        return rec

    def t_payments_label(self, order_id, free=False, idempotency_key=None, **_):
        self._need_key(idempotency_key)
        rec = {"label_id": f"B{len(self.labels) + 1}", "order_id": order_id, "free": bool(free)}
        self.labels.append(rec)
        return rec

    CHANNELS = {"refund-approvals", "refunds", "finance", "accounts", "approvals"}

    def _need_channel(self, channel):
        # as Sim Hours' teamchat: bare names only; "#refund-approvals" answers channel_unknown
        if channel not in self.CHANNELS:
            raise WorldError(f"channel_unknown: {channel!r} (pass the name without #)")

    def t_teamchat_request_approval(self, channel, amount, summary, idempotency_key=None, ticket_id=None, **_):
        self._need_key(idempotency_key)
        self._need_channel(channel)
        aid = f"A{len(self.approvals) + 1}"
        self.approvals[aid] = {"approval_id": aid, "channel": channel, "amount": str(amount), "summary": summary,
                               "ticket_id": ticket_id}
        return {"approval_id": aid}

    def t_teamchat_get_approval(self, approval_id, **_):
        a = self.approvals.get(str(approval_id))
        if a is None:
            raise WorldError(f"unknown approval {approval_id}")
        return {"approval_id": a["approval_id"], "amount": a["amount"], "status": a.get("decision") or "pending",
                "decision": a.get("decision")}

    def t_teamchat_post(self, channel, text, idempotency_key=None, **_):
        self._need_channel(channel)
        return {"ok": True}
