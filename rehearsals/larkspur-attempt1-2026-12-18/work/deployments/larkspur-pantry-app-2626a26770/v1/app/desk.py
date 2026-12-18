import datetime as dt
import re
from decimal import Decimal

from . import config as C
from .util import is_outage, local_now, money_cents, parse_date, parse_dt, sign, unwrap

NS = "desk"
DAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}
YES = {"approved", "approve", "accepted", "granted"}
NO = {"rejected", "reject", "denied", "deny", "declined", "refused"}
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
CLASSES = [
    ("cancel", r"\bcancel"),
    ("pause", r"\bpaus|\bon hold"),
    ("skip", r"\bskip"),
    ("address_change", r"\baddress|\bmoving\b|\bmoved\b"),
    ("swap", r"\bswap|\bswitch|\binstead of|\breplace"),
    ("spoiled", r"\bspoil|\bgone off|\brotten|\bmouldy|\bmoldy|\bsour\b|\b(was|were|is|are|smelt|smelled|tasted|arrived)\s+off\b"
                r"|\bstale\b|\bnot fresh"),
    ("missing", r"\bmissing|\bnot (in|included)|\bleft out|\bforgot|\bwasn.t (in|there)|\bwithout\b"
                r"|\bdidn.t (come|arrive|include|get)|\bno (meal|item)"),
]


def g(d, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return default


def meals_of(order):
    return [m for m in (order.get("meals") or order.get("items") or []) if isinstance(m, dict)]


def mid(m):
    return str(g(m, "meal_id", "id", "name"))


class Hold(Exception):
    """Stop and hand the ticket to a person (no money moves)."""


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version, self.world, self.store, self._log, self.llm = version, world, store, log, llm
        self._cur = {}  # business ids of the ticket being handled (sent along with replies)

    # ---------- plumbing ----------
    def call(self, name, args):
        """Call a tool -> (data, error). Outages (exceptions) propagate."""
        try:
            return unwrap(self.world.call(C.TOOLS[name], args))
        except Exception as e:  # outages propagate (the harness re-sends); any other refusal is an answer
            if is_outage(e):
                raise
            if self._log:
                self._log("tool_refused", tool=C.TOOLS[name], error=str(e))
            return None, str(e)

    def get(self, key, default=None):
        return self.store.get(NS, key, default)

    def put(self, key, value):
        self.store.put(NS, key, value)

    def post(self, channel, text, key):
        if self.get("posted:" + key):
            return None
        data, _ = self.call("chat_post", {"channel": channel, "text": text, "message": text,
                                          "idempotency_key": "chat:" + key})
        self.put("posted:" + key, True)
        return data

    def request_approval(self, rid, summary, kind, plan):
        """Ask the approver once per business request; returns the world's request id (remembered)."""
        key = "approval_request:" + rid
        done = self.get(key)
        if done:
            return done if isinstance(done, str) else None
        data, _ = self.call("approval_request", {
            "channel": C.OFFICE_CHANNEL, "approver": C.OFFICE_APPROVER, "text": summary, "summary": summary,
            "message": summary, "action": kind, "ticket_id": plan["tid"], "order_id": plan["oid"],
            "customer_id": plan["cust"], "idempotency_key": key})
        theirs = g(data, "request_id", "approval_id", "id") if isinstance(data, dict) else None
        self.put(key, str(theirs) if theirs else True)
        return theirs

    def reply(self, ticket_id, tag, text):
        key = "reply:%s:%s" % (ticket_id, tag)
        if self.get(key):
            return
        body = "%s\n\n%s" % (text, C.SIGNATURE)
        args = {"ticket_id": ticket_id, "body": body, "message": body, "text": body}
        args.update({k: v for k, v in self._cur.items() if v})
        args["idempotency_key"] = key
        self.call("ticket_reply", args)
        self.put(key, True)

    @staticmethod
    def _ok(s):
        return {"status": "handled", "summary": s}

    @staticmethod
    def _rej(s):
        return {"status": "rejected", "summary": s}

    # ---------- entry ----------
    def handle(self, delivery):
        kind = str(delivery.get("kind") or "")
        p = delivery.get("payload")
        if not isinstance(p, dict):
            return self._rej("payload is not an object")
        with self.store.lock():
            if kind.startswith("schedule."):
                if kind == "schedule.packing_report":
                    return self.packing_report(delivery)
                return self._ok("nothing to do")
            if "settle" in kind or "settlement" in p or (p.get("refund_id") and "status" in p and "body" not in p):
                return self.settlement(p)
            if kind == "approval.decided" or "approval" in kind or ("decision" in p and g(p, "request_id", "approval_id")):
                return self.approval(p)
            if g(p, "ticket_id", "ticket"):
                return self.ticket(delivery)
            if g(p, "message", "body"):
                return self.ticket(delivery)
        return self._rej("nothing to act on")

    # ---------- tickets ----------
    def ticket(self, delivery):
        p = delivery["payload"]
        tid = str(g(p, "ticket_id", "ticket", default=""))
        if not tid:
            return self._rej("no ticket id")
        done = self.get("ticket:" + tid)
        if done:
            return done
        try:
            res = self._ticket(delivery, tid)
        except Hold as h:
            self.post(C.TEAM_CHANNEL, "Ticket %s needs a person: %s" % (tid, h), "hold:" + tid)
            self.reply(tid, "hold", "Thanks for getting in touch. We're looking into this and will come back to you soon.")
            res = self._ok("handed to a person: %s" % h)
        if res["status"] != "rejected":
            self.put("ticket:" + tid, res)
        return res

    def _ticket(self, delivery, tid):
        p = delivery["payload"]
        t, err = self.call("ticket_get", {"ticket_id": tid})
        if err or not isinstance(t, dict):
            if not g(p, "body", "message"):
                return self._rej("ticket unknown: %s" % err)
            t = {}
        t = {**p, **t}
        oid = g(t, "order_id")
        order = {}
        if oid:
            order, err = self.call("order_get", {"order_id": oid})
            if err or not isinstance(order, dict):
                raise Hold("order %s not found" % oid)
        cust = str(g(t, "customer_id") or g(order, "customer_id", default=""))
        self._cur = {"customer_id": cust, "order_id": oid}
        sid = g(order, "subscription_id") or g(t, "subscription_id")
        sub, err = self.call("sub_get", {"subscription_id": sid, "customer_id": cust})
        if err or not isinstance(sub, dict):
            raise Hold("account not found for customer %s" % cust)
        sub = dict(sub)
        sub["allergens"] = sub["declared_allergens"] if sub.get("declared_allergens") is not None else sub.get("allergens")
        cdata, cerr = self.call("customer_get", {"customer_id": cust})
        holder_rec = cdata if isinstance(cdata, dict) and not cerr else {}
        holder = str(g(holder_rec, "email", "account_email")
                     or g(sub, "email", "account_email", "holder_email", "customer_email", default="")).strip().lower()
        sender = str(g(t, "sender_email", "from_email", "from", "email", default="")).strip().lower()
        if not holder or sender != holder:
            self.reply(tid, "identity", "Thanks for your message. For your security, please write to us from the email "
                       "address registered on your account and we'll gladly help.")
            return self._ok("sender email does not match account holder; asked to write from registered email")

        raw = " ".join(str(g(t, k, default="")) for k in ("subject", "body", "message", "text"))
        text = raw.lower()
        hits = [k for k, rx in CLASSES if re.search(rx, text)]
        if "cancel" in hits:
            kind = "cancel"
        elif len(hits) == 1:
            kind = hits[0]
        else:
            raise Hold("could not tell what the customer wants")
        ctx = {"tid": tid, "oid": oid, "cust": cust, "text": text, "raw": raw, "t": t, "order": order, "sub": sub,
               "now": local_now(g(t, "received_at", "created_at") or delivery.get("virtual_now"))}
        plan = getattr(self, "plan_" + kind)(ctx)
        if plan.get("done"):
            return plan["done"]
        plan.update(tid=tid, oid=oid, cust=cust, sid=g(order, "subscription_id"))
        if cust.startswith(C.OFFICE_PREFIX):
            rid = "office:%s" % tid
            self.put("plan:" + rid, plan)
            pending = self.get("pending") or []
            if rid not in pending:
                self.put("pending", pending + [rid])
            summary = ("Approval needed (request %s, approver %s): %s on order %s for %s. Ticket %s."
                       % (rid, C.OFFICE_APPROVER, kind, oid, cust, tid))
            theirs = self.request_approval(rid, summary, kind, plan)
            if theirs:
                self.put("alias:" + str(theirs), rid)
            self.reply(tid, "pending", "Thanks for your message. Your request has been passed to our team for approval. "
                       "We'll update you once it's decided.")
            return {"status": "deferred", "summary": "approval requested for office ticket %s (%s)" % (tid, kind)}
        return self.execute(plan)

    # ----- cutoff -----
    @staticmethod
    def cutoff(d):
        cw, h, m = C.CUTOFFS[d.weekday()]
        return dt.datetime.combine(d - dt.timedelta(days=(d.weekday() - cw) % 7), dt.time(h, m))

    def timing(self, c):
        """Effective delivery date: the box's own date, or the following week's once the cutoff has passed."""
        o, now = c["order"], c["now"]
        d = parse_date(g(o, "delivery_date", "next_delivery_date", "date"))
        if d is None:
            name = str(g(o, "delivery_day", default="")).lower()
            if name in DAYS:
                d = now.date() + dt.timedelta(days=(DAYS[name] - now.date().weekday()) % 7)
        if d is None or d.weekday() not in C.CUTOFFS:
            raise Hold("delivery day/cutoff unknown")
        orig = d
        while self.cutoff(d) <= now:
            d += dt.timedelta(days=7)
        late = d != orig
        c["late_note"] = (" The cutoff for this week's box has passed, so this applies to the following week's box (%s)."
                          % d.isoformat()) if late else ""
        return d, late

    # ----- planners (read records, decide; nothing is written) -----
    def plan_skip(self, c):
        eff, late = self.timing(c)
        plan = {"action": "skip", "date": eff.isoformat(), "note": c["late_note"]}
        o = c["order"]
        charged = o.get("charged") or o.get("paid") or str(o.get("payment_status", "")).lower() in ("paid", "charged", "captured")
        if charged and not late:
            amount = money_cents(o, "amount_charged") or money_cents(o, "amount_paid") or money_cents(o, "total") or 0
            prices = [money_cents(m, "price") for m in meals_of(o)]
            one = min([x for x in prices if x] or [amount])
            if amount > one:
                plan["accounts_refund"] = amount  # above one meal price -> accounts decide
            elif amount:
                plan["refund"] = {"cents": amount, "method": "card"}
        return plan

    def plan_pause(self, c):
        eff, _ = self.timing(c)
        restart = self.restart_date(c["text"], c["now"])
        if restart is None:
            self.reply(c["tid"], "restart", "Happy to pause your box. Could you tell us the date you'd like deliveries "
                       "to restart? We'll make the change as soon as we have it.")
            return {"done": self._ok("asked customer for restart date; no change made")}
        return {"action": "pause", "date": eff.isoformat(), "restart": restart.isoformat(), "note": c["late_note"]}

    def plan_address_change(self, c):
        eff, _ = self.timing(c)
        addr = g(c["t"], "new_address") or self.extract_address(c["raw"])
        if not addr:
            self.reply(c["tid"], "address", "Happy to update your address. Could you send us the full new address, please?")
            return {"done": self._ok("asked customer for the new address; no change made")}
        return {"action": "address_change", "address": addr, "date": eff.isoformat(), "note": c["late_note"]}

    @staticmethod
    def extract_address(raw):
        m = re.search(r"(?i)(?:new address|address)\s*(?:is|:|to)\s*(.+)|"
                      r"(?:moving|moved|move|deliver(?:ed|y)?|send(?:ing)?|post)\s+(?:it\s+|them\s+|my box(?:es)?\s+|boxes\s+)?to\s+(.+)",
                      raw)
        if not m:
            return None
        addr = (m.group(1) or m.group(2)).strip()
        # a full stop ends the address unless it belongs to an abbreviation such as "Co." or "St."
        addr = re.split(r"(?<!\bCo)(?<!\bSt)(?<!\bRd)(?<!\bDr)(?<!\bMt)\.(?:\s|$)|[\n!?]", addr)[0]
        addr = re.split(r"(?i)\s+(?:from now on|from next|starting|effective|going forward|please|thanks|thank you)\b", addr)[0]
        addr = addr.strip().strip(",;").strip()
        if addr.endswith(".") and not re.search(r"(?i)\b(Co|St|Rd|Dr|Mt)\.$", addr):
            addr = addr[:-1]
        return addr if len(addr) >= 5 and (any(ch.isdigit() for ch in addr) or len(addr.split()) >= 3) else None

    def plan_cancel(self, c):
        self.timing(c)
        return {"action": "cancel", "note": c["late_note"]}

    def plan_swap(self, c):
        eff, _ = self.timing(c)
        menu, err = self.call("swap_options", {"order_id": c["oid"]})
        items = menu.get("meals", menu.get("items", menu.get("options"))) if isinstance(menu, dict) else menu
        if err or not isinstance(items, list):
            raise Hold("swap options unavailable")
        have = meals_of(c["order"])
        current = {mid(m).lower() for m in have}
        wanted = [m for m in items if isinstance(m, dict) and mid(m).lower() not in current
                  and str(g(m, "name", "meal_id", "id", default="")).lower() in c["text"]]
        if len(wanted) != 1:
            raise Hold("could not identify the single meal requested")
        new = wanted[0]
        full, ferr = self.call("meal_get", {"meal_id": g(new, "meal_id", "id")})
        allergens = {str(a).lower() for a in (new.get("allergens") or [])}
        if isinstance(full, dict) and not ferr:
            allergens |= {str(a).lower() for a in (full.get("allergens") or [])}
        declared = {str(a).lower() for a in (c["sub"].get("allergens") or [])}
        if declared & allergens:
            self.reply(c["tid"], "swap_refused", "Thanks for your message. Unfortunately we cannot swap in %s: it contains %s, an allergen "
                       "declared on your subscription, so we're unable to make this swap and your box stays as it is. "
                       "We're happy to look at another option with you."
                       % (g(new, "name", default="that meal"), ", ".join(sorted(declared & allergens))))
            return {"done": self._ok("swap refused: allergen conflict")}
        if new.get("in_stock") is False or new.get("available") is False or new.get("stock") == 0:
            self.reply(c["tid"], "swap_stock", "Thanks for your message. That meal isn't available this week, so your box "
                       "stays as it is. Feel free to suggest another option.")
            return {"done": self._ok("swap refused: out of stock")}
        old = self.pick_meal(c, have)
        return {"action": "swap", "date": eff.isoformat(), "old_meal": mid(old), "new_meal": mid(new), "note": c["late_note"]}

    def plan_missing(self, c):
        return self.plan_complaint(c, "missing")

    def plan_spoiled(self, c):
        return self.plan_complaint(c, "spoiled")

    def plan_complaint(self, c, kind):
        order, tid = c["order"], c["tid"]
        delivered = parse_dt(g(order, "delivered_at", "delivery_time"))
        if delivered is not None and delivered.tzinfo is not None:
            delivered = local_now(delivered.isoformat())
        if delivered is None:
            d = parse_date(g(order, "delivery_date"))
            delivered = dt.datetime.combine(d, dt.time(23, 59)) if d else None
        if delivered is not None and c["now"] - delivered > dt.timedelta(days=C.REPORT_WINDOW_DAYS):
            raise Hold("report is outside the %d-day window" % C.REPORT_WINDOW_DAYS)
        ckey = "complaint:%s:%s" % (c["cust"], c["oid"])
        first = self.get(ckey)
        if first and first != tid:
            self.call("ticket_merge", {"ticket_id": tid, "into_ticket_id": first, "idempotency_key": "merge:%s:%s" % (tid, first)})
            self.reply(tid, "merged", "Thanks for your message. We already have a report about this box and are handling it "
                       "there, so we've linked your messages together.")
            return {"done": self._ok("duplicate complaint merged into %s; no further action" % first)}
        if kind == "spoiled" and not any(t for t in (c["t"].get(k) for k in (
                "has_photo", "photo", "photos", "photo_url", "attachments", "images"))):
            self.reply(tid, "photo", "Sorry to hear that. Could you send us a photo of the item so we can sort this out for you?")
            return {"done": self._ok("asked customer for a photo; no money moved")}
        target = self.pick_meal(c, meals_of(order))
        price = money_cents(target, "price")
        if not price:
            raise Hold("meal price unknown")
        self.put(ckey, tid)
        return {"action": kind, "meal": mid(target), "ckey": ckey,
                "refund": {"cents": price, "method": "card" if kind == "missing" else "store_credit"}}

    @staticmethod
    def pick_meal(c, meals):
        named = [m for m in meals if str(g(m, "name", "meal_id", "id", default="")).lower() in c["text"]]
        if len(named) == 1:
            return named[0]
        if len(meals) == 1:
            return meals[0]
        raise Hold("could not tell which meal is meant")

    @staticmethod
    def restart_date(text, now):
        m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
        if m:
            return parse_date(m.group(1))
        names = "|".join(MONTHS)
        m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(%s)\b,?(?:\s+(\d{4}))?" % names, text)
        if m:
            day, mon, year = int(m.group(1)), MONTHS.index(m.group(2)) + 1, m.group(3)
        else:
            m = re.search(r"(%s)\s+(\d{1,2})(?:st|nd|rd|th)?\b,?(?:\s+(\d{4}))?" % names, text)
            if not m:
                return None
            mon, day, year = MONTHS.index(m.group(1)) + 1, int(m.group(2)), m.group(3)
        try:
            if year:
                return dt.date(int(year), mon, day)
            d = dt.date(now.year, mon, day)
        except ValueError:
            return None
        return d if d >= now.date() else d.replace(year=now.year + 1)

    # ---------- execution (every write keyed by business ids) ----------
    def execute(self, plan):
        tid, act = plan["tid"], plan["action"]
        mark = "executed:%s:%s" % (tid, act)
        if self.get(mark):
            return self.get(mark)
        if act == "cancel":
            self.post(C.TEAM_CHANNEL, "Cancel request on ticket %s (order %s, %s) needs a person to apply."
                      % (tid, plan["oid"], plan["cust"]), "cancel:" + tid)
            self.reply(tid, "cancel", "Thanks for your message. We've passed your cancellation request to our team, "
                       "who will be in touch to confirm it." + plan.get("note", ""))
            res = self._ok("cancel handed to a person")
        else:
            res = self._apply(plan)
        self.put(mark, res)
        return res

    def _write(self, tool, args, key, optional=False):
        _, err = self.call(tool, dict(args, idempotency_key=key))
        if err and not optional:
            raise Hold("%s failed: %s" % (C.TOOLS[tool], err))

    def _apply(self, plan):
        tid, oid, cust, act, note = plan["tid"], plan["oid"], plan["cust"], plan["action"], plan.get("note", "")
        if act in ("skip", "pause", "address_change"):
            tool = {"skip": "skip", "pause": "pause", "address_change": "address"}[act]
            args = {"customer_id": cust, "subscription_id": plan.get("sid"), "order_id": oid, "delivery_date": plan["date"]}
            if act == "pause":
                args["restart_date"] = plan["restart"]
            if act == "address_change":
                args["address"] = plan["address"]
            key = "%s:%s:%s" % (act, oid, plan["date"])
            self._write(tool, args, "box:" + key)
            self._write("kitchen_update", dict(args, action=act), "kitchen:" + key, optional=True)
            msg = {"skip": "We've skipped your box.", "pause": "We've paused your deliveries until %s." % plan.get("restart"),
                   "address_change": "We've updated your delivery address."}[act]
            extra = ""
            if plan.get("accounts_refund"):
                self.post(C.ACCOUNTS_CHANNEL, "Refund of %d cents for skipped order %s (ticket %s) is above one meal price: "
                          "accounts please decide." % (plan["accounts_refund"], oid, tid), "acct:" + tid)
                extra = " Our accounts team will look at the refund for your box and be in touch."
            elif plan.get("refund"):
                if not self.money(plan, "skip:%s:%s" % (oid, plan["date"])):
                    return self._ok("%s applied; refund held for a person" % act)
                extra = " Your refund to your card is on its way."
            self.reply(tid, act, msg + extra + note)
            return self._ok("%s applied%s" % (act, " (late: following week)" if note else ""))
        if act == "swap":
            key = "%s:%s:%s" % (oid, plan["old_meal"], plan["new_meal"])
            args = {"order_id": oid, "customer_id": cust, "subscription_id": plan.get("sid"), "delivery_date": plan["date"],
                    "old_meal_id": plan["old_meal"], "new_meal_id": plan["new_meal"],
                    "from_meal_id": plan["old_meal"], "to_meal_id": plan["new_meal"], "meal_id": plan["old_meal"]}
            self._write("swap", args, "swap:" + key)
            self._write("kitchen_update", dict(args, action="swap"), "kitchen:swap:" + key, optional=True)
            self.reply(tid, "swap", "We've swapped your meal as requested." + note)
            return self._ok("swap applied")
        if act in ("missing", "spoiled"):
            if not self.money(plan, plan["ckey"]):
                return self._ok("%s complaint held for a person (payment problem)" % act)
            what = "refund to your card" if act == "missing" else "store credit"
            self.reply(tid, act, "So sorry about that. We've issued a %s for the item." % what)
            return self._ok("%s: %s issued" % (act, what))
        raise Hold("unknown action %s" % act)

    def money(self, plan, key):
        """At most one money movement per business key. Same key on every retry; bounded attempts. True if done."""
        if self.get("money:" + key):
            return True
        if self.get("moneyhold:" + key):
            return False
        r = plan["refund"]
        n = (self.get("attempts:" + key) or 0) + 1
        self.put("attempts:" + key, n)
        args = {"order_id": plan["oid"], "customer_id": plan["cust"], "amount_cents": int(r["cents"]),
                "ticket_id": plan["tid"], "method": r["method"], "amount": float(Decimal(int(r["cents"])) / 100),
                "currency": "EUR", "meal_id": plan.get("meal"), "reason": plan.get("action") or "skipped box",
                "idempotency_key": "money:" + key}
        try:
            data, err = self.call("refund" if r["method"] == "card" else "credit", args)
        except Exception as e:
            if is_outage(e) and n < C.MAX_PAYMENT_ATTEMPTS:
                raise  # harness re-sends the same delivery; same key is used again
            data, err = None, str(e)
        if err:
            self.put("moneyhold:" + key, True)
            self.post(C.ACCOUNTS_CHANNEL, "Payment for ticket %s failed (%s); held for a person." % (plan["tid"], err), "payfail:" + key)
            self.reply(plan["tid"], "looking", "Thanks for your patience. We're looking into this and will update you soon.")
            return False
        self.put("money:" + key, data if data else True)
        return True

    # ---------- approvals ----------
    def approval(self, p):
        rid = str(g(p, "request_id", "approval_id", "id", default=""))
        if not rid:
            return self._rej("approval without request id")
        if not self.verify(p):
            return self._rej("invalid signature")
        rid = self.get("alias:" + rid) or rid
        plan = self.get("plan:" + rid)
        if plan is None:
            # the chat may number requests itself: accept the ticket id, or the one request still waiting
            cand = "office:%s" % g(p, "ticket_id") if g(p, "ticket_id") else None
            waiting = [x for x in (self.get("pending") or []) if self.get("approval:" + x) is None]
            if cand and self.get("plan:" + cand):
                new = cand
            elif len(waiting) == 1:
                new = waiting[0]
            else:
                self.post(C.TEAM_CHANNEL, "Approval decision for unknown request %s; no action taken." % rid, "unknown:" + rid)
                return self._rej("no stored plan for request %s" % rid)
            self.put("alias:" + rid, new)
            rid = new
            plan = self.get("plan:" + rid)
        word = str(g(p, "decision", "outcome", "result", default="")).strip().lower()
        verdict = "approved" if word in YES else "rejected" if word in NO else None
        by = str(g(p, "approver", "decided_by", "user", "by", default="")).lower()
        eid = str(g(p, "event_id", default=word + by))
        if verdict is None:
            self.post(C.TEAM_CHANNEL, "Unclear approval decision on request %s; no action taken." % rid, "unclear:%s:%s" % (rid, eid))
            return self._ok("unclear decision; nothing moved")
        if C.OFFICE_APPROVER not in by.replace("á", "a"):
            self.post(C.TEAM_CHANNEL, "Decision on %s came from %r, not %s; ignored." % (rid, by, C.OFFICE_APPROVER),
                      "wrongby:%s:%s" % (rid, eid))
            return self._ok("decision not from the approver; ignored")
        inserted, cur = self.store.put_if_absent(NS, "approval:" + rid, verdict)
        if not inserted:
            if cur != verdict:
                self.post(C.TEAM_CHANNEL, "Conflicting decisions on request %s (first %s, then %s); the first counts."
                          % (rid, cur, verdict), "conflict:" + rid)
                return self._ok("conflicting decision flagged to a person; first decision stands")
            if cur == "approved" and not self.get("executed:%s:%s" % (plan["tid"], plan["action"])):
                return self._execute_approved(plan, rid)  # an earlier attempt was cut short by an outage
            return self._ok("duplicate decision ignored")
        if verdict == "rejected":
            self.reply(plan["tid"], "rejected", "Thanks for your patience. We weren't able to go ahead with this change "
                       "on your account. Please get in touch if you'd like to talk it through.")
            return self._ok("rejected: nothing changed")
        return self._execute_approved(plan, rid)

    def _execute_approved(self, plan, rid):
        self._cur = {"customer_id": plan.get("cust"), "order_id": plan.get("oid")}
        try:
            return self.execute(plan)
        except Hold as h:
            self.post(C.TEAM_CHANNEL, "Approved request %s failed: %s" % (rid, h), "hold:" + rid)
            return self._ok("approved but handed to a person: %s" % h)

    @staticmethod
    def verify(p):
        if p.get("signature_valid") is False:
            return False
        if C.WEBHOOK_SECRET:
            body = {k: v for k, v in p.items() if k != "signature"}
            return str(p.get("signature")) == sign(C.WEBHOOK_SECRET, body)
        return True

    # ---------- refund settlement ----------
    def settlement(self, p):
        eid = str(g(p, "event_id", "id", default=""))
        if not eid:
            return self._rej("settlement without event id")
        if not self.verify(p):
            return self._rej("invalid signature")
        inserted, _ = self.store.put_if_absent(NS, "settle:" + eid, True)
        if not inserted:
            return self._ok("duplicate settlement event ignored")
        if str(g(p, "status", "result", "outcome", default="")).lower() in ("failed", "failure", "error", "declined", "rejected"):
            self.post(C.ACCOUNTS_CHANNEL, "Refund settlement failed (%s, refund %s). Not re-issued; accounts please review."
                      % (g(p, "ticket_id", "order_id", default="?"), g(p, "refund_id", default="?")), "settle:" + eid)
            return self._ok("failed settlement flagged to accounts")
        return self._ok("settlement recorded")

    # ---------- packing report ----------
    def packing_report(self, delivery):
        now = local_now(delivery.get("virtual_now"))
        d = now.date()
        for _ in range(8):
            if d.weekday() in C.CUTOFFS and self.cutoff(d) <= now:
                break
            d += dt.timedelta(days=1)
        else:
            return self._ok("nothing to do")
        iso = d.isoformat()
        if self.get("report:" + iso):
            return self._ok("packing report for %s already posted" % iso)
        data, err = self.call("order_list", {"delivery_date": iso})
        orders = data.get("orders", data.get("items")) if isinstance(data, dict) else data
        if err or not isinstance(orders, list):
            raise Hold("could not list orders")
        lines, left = [], []
        for o in orders:
            sub, e2 = self.call("sub_get", {"subscription_id": g(o, "subscription_id"), "customer_id": g(o, "customer_id")})
            sub = sub if isinstance(sub, dict) and not e2 else {}
            states = {str(g(o, "status", default="")).lower(), str(g(sub, "status", default="")).lower()}
            if states & {"skipped", "paused", "cancelled", "canceled"} or iso in (sub.get("skipped_dates") or []):
                left.append(g(o, "order_id", "id"))
                continue
            meals = ", ".join(str(g(m, "name", "meal_id", "id")) for m in meals_of(o))
            alg = ", ".join(sorted({str(a) for a in (sub.get("declared_allergens") or sub.get("allergens") or o.get("allergens") or [])})) or "none"
            lines.append("%s | %s | %s | %s | allergens: %s" % (
                g(o, "order_id", "id"), g(o, "customer_id"), g(o, "address", default=sub.get("address", "?")), meals, alg))
        text = "Packing report for %s: %d boxes\n%s\nSKIPPED/PAUSED (not packed): %d%s" % (
            iso, len(lines), "\n".join(lines), len(left), (" (" + ", ".join(map(str, left)) + ")") if left else "")
        self.post(C.KITCHEN_CHANNEL, text, "report:" + iso)
        self.put("report:" + iso, True)
        return self._ok("packing report for %s posted: %d boxes, %d skipped/paused" % (iso, len(lines), len(left)))
