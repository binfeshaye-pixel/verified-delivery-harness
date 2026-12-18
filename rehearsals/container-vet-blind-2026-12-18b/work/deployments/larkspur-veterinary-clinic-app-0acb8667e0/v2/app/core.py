import re

from . import config
from .reminders import send_reminders
from .rules import compute, parse_booking
from .util import (Transient, field, ids_in, is_transient, money, needs_person,
                   parse_dt, clinic_tz, unwrap)

APPROVED = ("approved", "approve", "granted", "accepted")
REJECTED = ("rejected", "reject", "denied", "deny", "declined", "refused")


class Refused(Exception):
    pass


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version = version
        self.world = world
        self.store = store
        self._log = log
        self.llm = llm

    # ---- plumbing -------------------------------------------------------
    def log(self, event, **f):
        if self._log:
            try:
                self._log(event, **f)
            except Exception:
                pass

    def call(self, tool, args):
        """Return (response, error). Outages raise; other failures are answers."""
        try:
            res = self.world.call(tool, args)
        except Exception as e:  # noqa: BLE001
            if is_transient(e):
                raise
            return {}, "refused: %s" % e
        resp, err = unwrap(res)
        if err and is_transient(err):
            raise Transient("503 service_unavailable: %s" % tool)
        return resp, err

    def write(self, tool, args):
        resp, err = self.call(tool, args)
        if err:
            raise Refused("%s: %s" % (tool, err))
        return resp

    # ---- entry ----------------------------------------------------------
    def handle(self, delivery):
        kind = str(delivery.get("kind") or "")
        payload = delivery.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        now = delivery.get("virtual_now")
        if kind == "approval.decided" or (payload.get("approval_id") and not self._ticket_id(payload)):
            return self.on_decision(payload)
        if kind.startswith("schedule.") and not self._ticket_id(payload):
            if kind == "schedule.evening_reminders":
                return send_reminders(self, now)
            return {"status": "handled", "summary": "nothing to do"}
        tid = self._ticket_id(payload)
        if tid:
            return self.guard(tid, lambda: self.on_ticket(tid, payload))
        return {"status": "rejected", "summary": "nothing to act on"}

    @staticmethod
    def _ticket_id(p):
        t = p.get("ticket_id")
        if not t and isinstance(p.get("ticket"), dict):
            t = p["ticket"].get("id")
        if not t and isinstance(p.get("ticket"), str):
            t = p["ticket"]
        return str(t) if t else None

    def guard(self, tid, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            if not is_transient(e):
                raise
            with self.store.named_lock("ticket:%s" % tid):
                n = (self.store.get("retries", tid, 0) or 0) + 1
                self.store.put("retries", tid, n)
                if n < config.MAX_RETRIES:
                    raise
                state = self.store.get("ticket", tid) or {"steps": {}}
                if state.get("phase") == "done":
                    raise
                state.update(action={"type": "handoff", "note": "Gave up after %d temporary failures (503); please check this ticket and the payments by hand." % n},
                             phase="run")
                self.store.put("ticket", tid, state)
                return self.run(tid, state)

    # ---- tickets --------------------------------------------------------
    def on_ticket(self, tid, payload):
        with self.store.named_lock("ticket:%s" % tid):
            state = self.store.get("ticket", tid)
            if state:
                return self.run(tid, state)
            resp, err = self.call("helpdesk_get_ticket", {"ticket_id": tid})
            if err or not resp:
                return {"status": "rejected", "summary": "ticket %s not readable (%s)" % (tid, err)}
            action = self.plan(tid, resp, payload)
            state = {"action": action, "phase": "run", "steps": {}}
            if action["type"] == "settle" and action.get("approval"):
                aid = action["approval"]["id"]
                state["phase"] = "pending"
                state["approval_id"] = aid
                self.store.put("approval", aid, tid)
            self.store.put("ticket", tid, state)
            return self.run(tid, state)

    def plan(self, tid, resp, payload):
        rec = resp.get("ticket") if isinstance(resp.get("ticket"), dict) else resp
        text = field(rec, resp, "text", "") or payload.get("text") or ""
        client = field(rec, resp, "client") or field(rec, resp, "client_id") or payload.get("client")
        bid = field(rec, resp, "booking_id") or payload.get("booking_id")
        created = field(rec, resp, "created_at")

        def handoff(why):
            return {"type": "handoff", "note": why}

        if needs_person(text):
            return handoff("Complaint or legal mention in the client's message; no money moved, nothing cancelled.")
        bookings = []
        if bid:
            r, e = self.call("bookings_get", {"booking_id": str(bid)})
            b = parse_booking(r) if not e and r else None
            if b is not None:
                b["id"] = b["id"] or str(bid)
                bookings = [b]
            else:
                return self.ask(tid, "We could not find booking %s." % bid)
        else:
            if not client:
                return handoff("Ticket has no client and no booking id.")
            r, e = self.call("bookings_find", {"query": str(client)})
            booked = []
            for i, _ in ids_in(r if not e else []):
                g, ge = self.call("bookings_get", {"booking_id": i})
                if ge or not g:
                    continue
                b = parse_booking(g)
                b["id"] = b["id"] or i
                if b["status"] == "booked":
                    booked.append(b)
            named = [b for b in booked if re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(b["id"]), text)]
            if named:
                bookings = named
            elif len(booked) == 1:
                bookings = booked
            else:
                return self.ask(tid, "Which booking would you like to cancel?" if booked else "We could not find an upcoming booking for you.")
        for b in bookings:
            if (client and b["client"] and str(b["client"]) != str(client)) or b["status"] != "booked":
                return handoff("Booking %s belongs to another client or is not bookable (status %s); no money moved." % (b["id"], b["status"]))
        if not created:
            return handoff("Ticket has no created_at; cannot work out the notice.")
        wellness = False
        cr, ce = self.call("clients_get", {"client": str(client or bookings[0]["client"])})
        if not ce:
            wellness = str(field(cr.get("client") if isinstance(cr, dict) and isinstance(cr.get("client"), dict) else cr, cr, "plan", "")).lower() == config.WELLNESS_PLAN
        items, passed = [], []
        for b in bookings:
            p = compute(b, created, wellness)
            if p is None:
                return handoff("Cannot read the dates of booking %s." % b["id"])
            if p["noshow"]:
                passed.append(b)
                continue
            owner = self.store.get("booking", b["id"])
            if owner and owner != tid:
                return handoff("Booking %s is already being settled by ticket %s." % (b["id"], owner))
            p.update(id=b["id"], pet=b["pet"], procedure=b["procedure"], starts_at=b["starts_at"])
            items.append(p)
        if not items:
            return {"type": "noshow", "text": self.sign("Your message arrived after the appointment started, so no refund is due and the booking stays as it is.")}
        for p in items:
            self.store.put("booking", p["id"], tid)
        total = sum(p["card"] + p["credit"] for p in items)
        act = {"type": "settle", "client": str(client or bookings[0]["client"]), "bookings": items, "total": total}
        act["reply"] = self.reply_text(items, passed)
        if total > config.APPROVAL_THRESHOLD_CENTS:
            r, e = self.call("approvals_request", {
                "channel": config.APPROVAL_CHANNEL, "subject": tid, "amount": total,
                "reason": "Cancellation refund %s for %s (ticket %s)" % (money(total), ", ".join(p["id"] for p in items), tid),
                "idempotency_key": "approval:%s" % tid})
            aid = None
            if not e and isinstance(r, dict):
                a = r.get("approval") if isinstance(r.get("approval"), dict) else {}
                aid = r.get("approval_id") or a.get("approval_id") or a.get("id") or r.get("id")
            if not aid:
                for p in items:
                    self.store.put("booking", p["id"], None)
                return handoff("Approval for %s could not be requested (%s); no money moved." % (money(total), e))
            act["approval"] = {"id": str(aid)}
        return act

    def ask(self, tid, question):
        return {"type": "ask", "text": self.sign(question + " Please reply with the booking id.")}

    @staticmethod
    def sign(text):
        return "%s\n%s" % (text, config.SIGNATURE)

    def reply_text(self, items, passed):
        lines = ["Your cancellation is confirmed."]
        for p in items:
            d = parse_dt(p["starts_at"])
            when = d.astimezone(clinic_tz()).strftime("%b %d") if d else ""
            s = "%s %s %s: card refund %s, clinic credit %s" % (p["pet"], p["procedure"], when, money(p["card"]), money(p["credit"]))
            if p["fee"]:
                s += " (late fee kept %s)" % money(p["fee"])
            lines.append(s.replace("  ", " "))
        for b in passed:
            lines.append("%s: appointment already started, nothing refunded, booking unchanged." % b["pet"])
        if len(items) > 1:
            lines.append("Total card %s, total clinic credit %s." % (money(sum(p["card"] for p in items)), money(sum(p["credit"] for p in items))))
        return self.sign("\n".join(lines))

    # ---- executing a stored plan ---------------------------------------
    def run(self, tid, state):
        ph = state.get("phase")
        act = state["action"]
        if ph == "done":
            return {"status": "handled", "summary": "already handled"}
        if ph == "pending":
            return {"status": "deferred", "summary": "waiting for approval %s" % state.get("approval_id")}
        steps = state["steps"]

        def do(name, fn):
            if steps.get(name):
                return
            fn()
            steps[name] = True
            self.store.put("ticket", tid, state)

        def note(text):
            do("note", lambda: self.write("helpdesk_note", {"ticket_id": tid, "text": text, "idempotency_key": "note:%s:%s" % (tid, act["type"])}))

        def status(s):
            do("status:" + s, lambda: self.write("helpdesk_set_status", {"ticket_id": tid, "status": s, "idempotency_key": "status:%s:%s" % (tid, s)}))

        def reply(text, tag="reply"):
            do(tag, lambda: self.write("helpdesk_reply", {"ticket_id": tid, "text": text, "idempotency_key": "%s:%s" % (tag, tid)}))

        t = act["type"]
        try:
            if t in ("handoff", "reject"):
                note(act["note"])
                status("with_person")
                summary = "handed to the team: %s" % act["note"]
            elif t == "ask":
                reply(act["text"], "ask")
                status("waiting_on_client")
                summary = "asked the client which booking"
            elif t == "noshow":
                reply(act["text"], "noshow")
                status("solved")
                summary = "no-show: nothing refunded"
            else:
                for p in sorted(act["bookings"], key=lambda x: x["id"]):
                    with self.store.named_lock("order:%s" % p["id"]):
                        for l in p["lines"]:
                            for kind, amt in (("refund", l["card"]), ("credit", l["credit"])):
                                if amt <= 0:
                                    continue
                                key = "%s:%s:%s" % (kind, p["id"], l["line"])
                                args = {"booking_id": p["id"], "line_id": l["line"], "amount": int(amt),
                                        "reason": "Cancellation requested in ticket %s" % tid, "idempotency_key": key}
                                if kind == "refund":
                                    do(key, lambda a=args: self.write("payments_refund", a))
                                else:
                                    args["client"] = act["client"]
                                    do(key, lambda a=args: self.write("payments_credit", a))
                        do("cancel:" + p["id"], lambda p=p: self.write("bookings_cancel", {"booking_id": p["id"], "idempotency_key": "cancel:%s" % p["id"]}))
                reply(act["reply"])
                status("solved")
                summary = "cancelled %s: card %s, credit %s" % (
                    ",".join(p["id"] for p in act["bookings"]), money(sum(p["card"] for p in act["bookings"])),
                    money(sum(p["credit"] for p in act["bookings"])))
        except Refused as e:
            self.log("refused", ticket=tid, error=str(e))
            state["action"] = {"type": "handoff", "note": "A step was refused (%s); check the payments and booking by hand." % e}
            state["steps"] = {k: v for k, v in steps.items() if k.split(":")[0] not in ("note", "status")}
            self.store.put("ticket", tid, state)
            return self.run(tid, state)
        state["phase"] = "done"
        self.store.put("ticket", tid, state)
        return {"status": "handled", "summary": summary}

    # ---- approvals ------------------------------------------------------
    @staticmethod
    def _word(v):
        v = str(v).strip().lower()
        if v in APPROVED:
            return "approved"
        if v in REJECTED:
            return "rejected"
        return None

    def on_decision(self, p):
        a = p.get("approval") if isinstance(p.get("approval"), dict) else {}
        aid = p.get("approval_id") or a.get("id") or a.get("approval_id")
        if not aid:
            return {"status": "rejected", "summary": "decision without approval id"}
        aid = str(aid)
        tid = self.store.get("approval", aid)
        if not tid:
            return {"status": "rejected", "summary": "unknown approval %s" % aid}
        return self.guard(tid, lambda: self._decide(tid, aid, p))

    def _decide(self, tid, aid, p):
        with self.store.named_lock("ticket:%s" % tid):
            state = self.store.get("ticket", tid)
            if not state or state.get("approval_id") != aid:
                return {"status": "rejected", "summary": "unknown approval %s" % aid}
            if state["phase"] != "pending":
                return self.run(tid, state)
            word = None
            for k in ("decision", "outcome", "result", "status"):
                word = word or self._word(p.get(k, ""))
            if not word:
                r, e = self.call("approvals_get", {"approval_id": aid})
                if not e and isinstance(r, dict):
                    ap = r.get("approval") if isinstance(r.get("approval"), dict) else r
                    word = self._word(ap.get("status", "")) or self._word(ap.get("decision", ""))
            if not word:
                return {"status": "handled", "summary": "decision unclear: nothing moved"}
            if word == "rejected":
                for b in state["action"]["bookings"]:
                    if self.store.get("booking", b["id"]) == tid:
                        self.store.put("booking", b["id"], None)
                state["action"] = {"type": "reject", "note": "Approval %s was rejected: no refund, credit or cancellation." % aid}
            state["phase"] = "run"
            self.store.put("ticket", tid, state)
            return self.run(tid, state)
