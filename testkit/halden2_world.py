"""The Halden Trail 2.0.0 world as the live Sim Hours run showed it (attempt 1, 2026-12-16).

The mock worlds the harness was built against sent order lines as a list and took an email everywhere. The
real world does not:
  - order lines are a map keyed by line id ({"L1": {...}, "SHIP": {...}}), amounts in cents, the shipping fee
    is its own line SHIP, `credited` counts against what is left of a line;
  - `helpdesk_customer_returns` and `payments_credit` take the customer id ("cust-131"), not an email;
  - `payments_find_orders` takes `query` and answers order ids;
  - `teamchat_request_approval` needs `subject` and `reason`; `payments_label` and `payments_exchange` need
    `line_id` (and `sku`); every schema has additionalProperties false.

This world serves the captured tool list (halden2_tools.json) through the real MCPClient argument adapter
(adapt_args), rejects calls the real world would reject (missing required, unknown argument, wrong type), and
answers in the real envelope {"ok": true, "data": {"status": "ok", "replayed": false, "response": ..., "tool":
...}, "error": null, "grade": null}. The tickets and orders are the ones the live run sent (halden2_cases.json).
"""
import copy
import json
import os
import threading

from harness.mcp_client import MCPClient

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


class Halden2World(MCPClient):
    """An MCPClient whose transport is this in-process world (so adapt_args runs exactly as in production)."""

    def __init__(self, returns_by_customer=None, out_of_stock=()):
        super().__init__("http://halden2.invalid/mcp")
        tools = _load("halden2_tools.json")
        tools = tools.get("tools", tools) if isinstance(tools, dict) else tools
        self.tools = {t["name"]: t for t in (tools.values() if isinstance(tools, dict) else tools)}
        self._initialized = True
        cases = _load("halden2_cases.json")
        self.tickets = copy.deepcopy(cases["tickets"])
        self.orders = copy.deepcopy(cases["orders"])
        self.returns = dict(returns_by_customer or {})      # customer id -> returns in the last 90 days
        self.out_of_stock = set(out_of_stock)                # skus
        self.calls, self.rejected = [], []
        self.refunds, self.credits, self.approvals, self.labels, self.exchanges, self.replacements = [], [], [], [], [], []
        self.status, self.notes, self.replies = {}, {}, {}
        self._idem = {}
        self.outage = {}          # tool -> how many more calls answer the in-band 503 envelope (live run 1)
        self._wlock = threading.RLock()
        self._n = 0

    # ------------------------------------------------------------------ transport
    def _rpc(self, method, params=None):
        assert method == "tools/call", method
        tool, args = params["name"], params.get("arguments") or {}
        with self._wlock:
            self.calls.append((tool, copy.deepcopy(args)))
            if self.outage.get(tool, 0) > 0:
                # what the live world answered during its help desk outage: ok true, nothing done
                self.outage[tool] -= 1
                return {"content": [{"type": "text", "text": json.dumps(
                    {"ok": True, "data": {"status": "unavailable", "replayed": False,
                                          "response": {"error": "service_unavailable", "status": 503}, "tool": tool},
                     "error": None, "grade": None})}], "isError": False}
            bad = self._check(tool, args)
            if bad:
                self.rejected.append((tool, args, bad))
                return self._err("invalid_args", f"{tool}: check arguments ({bad})")
            key = args.get("idempotency_key")
            if key and (tool, key) in self._idem:
                return self._idem[(tool, key)]
            try:
                resp = getattr(self, "t_" + tool)(**args)
                out = {"content": [{"type": "text", "text": json.dumps(
                    {"ok": True, "data": {"status": "ok", "replayed": False, "response": resp, "tool": tool},
                     "error": None, "grade": None})}], "isError": False}
            except _WorldError as e:
                out = self._err(e.code, f"{tool}: {e.msg}")
            if key:
                self._idem[(tool, key)] = out
            return out

    @staticmethod
    def _err(code, msg):
        return {"content": [{"type": "text", "text": json.dumps(
            {"ok": False, "data": None, "error": {"code": code, "message": msg}, "grade": None})}], "isError": True}

    def _check(self, tool, args):
        t = self.tools.get(tool)
        if t is None:
            return "unknown tool"
        s = t.get("inputSchema") or {}
        props = s.get("properties") or {}
        for r in s.get("required") or []:
            if r not in args:
                return f"missing {r}"
        for k, v in args.items():
            if k not in props:
                return f"unknown argument {k}"
            typ = (props[k] or {}).get("type")
            if typ == "string" and not isinstance(v, str):
                return f"{k} must be a string"
            if typ == "integer" and (not isinstance(v, int) or isinstance(v, bool)):
                return f"{k} must be an integer"
            if typ == "boolean" and not isinstance(v, bool):
                return f"{k} must be a boolean"
        return None

    # ------------------------------------------------------------------ helpdesk
    def t_helpdesk_get_ticket(self, ticket_id):
        tk = self.tickets.get(ticket_id)
        if tk is None:
            raise _WorldError("not_found", "no such ticket")
        return {"merged_into": "", "notes": len(self.notes.get(ticket_id, [])),
                "replies": len(self.replies.get(ticket_id, [])), "text": tk["text"], "ticket": tk,
                "ticket_id": ticket_id}

    def t_helpdesk_customer_returns(self, customer, days):
        # the real world keys returns by customer id: an email counts nothing
        n = 0 if "@" in str(customer) else self.returns.get(customer, 0)
        return {"count": n, "customer": customer, "days": days, "returns": [{"n": i} for i in range(n)]}

    def t_helpdesk_note(self, ticket_id, text, idempotency_key):
        self.notes.setdefault(ticket_id, []).append(text)
        return {"ok": True, "note_no": len(self.notes[ticket_id])}

    def t_helpdesk_reply(self, ticket_id, text, idempotency_key):
        self.replies.setdefault(ticket_id, []).append(text)
        return {"ok": True, "reply_no": len(self.replies[ticket_id])}

    def t_helpdesk_set_status(self, ticket_id, status, idempotency_key):
        self.status[ticket_id] = status
        return {"ok": True, "status": status}

    # ------------------------------------------------------------------ payments
    def _order(self, order_id):
        o = self.orders.get(order_id)
        if o is None:
            raise _WorldError("not_found", "no such order")
        return o

    def _line(self, order_id, line_id):
        l = self._order(order_id)["lines"].get(line_id)
        if l is None:
            raise _WorldError("not_found", f"no line {line_id} on {order_id}")
        return l

    def t_payments_get_order(self, order_id):
        return {"order": self._order(order_id)}

    def t_payments_find_orders(self, query):
        q = str(query).strip().lower()
        return {"orders": [o["id"] for o in self.orders.values()
                           if q in (str(o.get("email", "")).lower(), str(o.get("customer", "")).lower())]}

    def t_payments_refund(self, order_id, line_id, amount, reason, idempotency_key):
        l = self._line(order_id, line_id)
        if amount <= 0 or amount > l["remaining"]:
            raise _WorldError("exceeds_remaining", f"{amount} above the remaining {l['remaining']}")
        l["refunded"] += amount
        l["remaining"] -= amount
        self.refunds.append((order_id, line_id, amount))
        return {"refund_id": f"RF-{len(self.refunds)}", "amount": amount, "status": "pending"}

    def t_payments_credit(self, order_id, line_id, amount, customer, reason, idempotency_key):
        o = self._order(order_id)
        l = self._line(order_id, line_id)
        if "@" in customer or not customer.startswith("cust-"):
            raise _WorldError("invalid_customer", "customer must be a customer id")
        if amount <= 0 or amount > l["remaining"] * 1.2:
            raise _WorldError("exceeds_remaining", f"{amount} above the remaining {l['remaining']}")
        l["credited"] += amount
        l["remaining"] = max(0, l["remaining"] - amount)
        self.credits.append((order_id, line_id, amount, customer))
        return {"credit_id": f"CR-{len(self.credits)}", "amount": amount}

    def t_payments_label(self, order_id, line_id, free, idempotency_key):
        self._line(order_id, line_id)
        self.labels.append((order_id, line_id, free))
        return {"label_id": f"LB-{len(self.labels)}", "free": free}

    def t_payments_exchange(self, order_id, line_id, sku, idempotency_key):
        self._line(order_id, line_id)
        if sku in self.out_of_stock:
            raise _WorldError("out_of_stock", f"{sku} is out of stock")
        self.exchanges.append((order_id, line_id, sku))
        return {"exchange_id": f"EX-{len(self.exchanges)}"}

    def t_payments_replacement(self, order_id, line_id, idempotency_key):
        l = self._line(order_id, line_id)
        if l.get("sku") in self.out_of_stock:
            raise _WorldError("out_of_stock", f"{l.get('sku')} is out of stock")
        self.replacements.append((order_id, line_id))
        return {"replacement_id": f"RP-{len(self.replacements)}"}

    # ------------------------------------------------------------------ team chat
    def t_teamchat_request_approval(self, channel, subject, amount, reason, idempotency_key):
        if channel.lstrip("#") != "refund-approvals":
            raise _WorldError("channel_unknown", channel)
        self.approvals.append((subject, amount))
        return {"approval_id": f"AP-{len(self.approvals)}", "status": "pending"}

    def t_teamchat_get_approval(self, approval_id):
        return {"approval_id": approval_id, "status": "pending"}

    def t_teamchat_post(self, channel, text, idempotency_key):
        return {"ok": True}


class _WorldError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg
