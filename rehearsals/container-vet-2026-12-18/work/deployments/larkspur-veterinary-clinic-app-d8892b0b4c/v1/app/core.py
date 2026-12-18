"""Delivery handling for the vet cancellation desk."""
from datetime import timedelta

from . import config as C
from . import rules
from .worldio import call, write, Refused


def _h(summary):
    return {"status": "handled", "summary": summary}


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version, self.world, self.store, self._log, self.llm = version, world, store, log, llm

    # ------------------------------------------------------------ plumbing
    def log(self, event, **f):
        if self._log:
            try:
                self._log(event, **f)
            except Exception:  # noqa: BLE001
                pass

    def handle(self, delivery):
        delivery = delivery if isinstance(delivery, dict) else {}
        kind = str(delivery.get("kind") or "")
        payload = delivery.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        with self.store.lock():
            if kind == "approval.decided" or (payload.get("approval_id") and "decision" in payload):
                return self.on_decision(payload)
            if kind == "schedule.evening_reminders":
                return self.reminders(delivery.get("virtual_now"))
            if kind.startswith("schedule."):
                return _h("nothing to do")
            tid = self.ticket_id(payload)
            if tid:
                return self.on_ticket(tid)
            return {"status": "rejected", "summary": "nothing to act on in %s" % (kind or "delivery")}

    @staticmethod
    def ticket_id(p):
        t = p.get("ticket_id") or p.get("ticket")
        if isinstance(t, dict):
            t = t.get("id")
        return str(t) if t else None

    # ------------------------------------------------------------ tickets
    def on_ticket(self, tid):
        plan = self.store.get("plan", tid)
        if plan:
            return self.resume(tid, plan)
        res = call(self.world, "helpdesk_get_ticket", {"ticket_id": tid})
        t = res.get("ticket", res) if isinstance(res, dict) else {}
        if not isinstance(res, dict) or res.get("error") or not isinstance(t, dict) or not t:
            return {"status": "rejected", "summary": "ticket %s unknown" % tid}
        plan = self.make_plan(tid, t)
        self.store.put("plan", tid, plan)
        return self.resume(tid, plan)

    def make_plan(self, tid, t):
        text = t.get("text") or ""
        client = t.get("client")
        kind = rules.classify(text)
        if kind == "legal_care":
            return self.handoff_plan("complaint or legal mention", reply=False)
        if kind == "unclear":
            return self.handoff_plan("not a clear cancellation request")
        bid = t.get("booking_id") or ""
        if not bid:
            bid = self.find_booking(client)
            if not bid:
                return self.handoff_plan("no booking named and not exactly one booked booking")
        bres = call(self.world, "bookings_get", {"booking_id": bid})
        b = bres.get("booking", bres) if isinstance(bres, dict) else None
        if not isinstance(b, dict) or bres.get("error") or not b.get("lines") and not b.get("starts_at"):
            return {"type": "ask_booking", "state": "new", "booking": bid}
        if b.get("status") != "booked" or b.get("client") != client:
            return self.handoff_plan("booking %s is %s / belongs to another client" % (bid, b.get("status")))
        plan_name = ""
        if self.fee_possible(t, b):
            cl = call(self.world, "clients_get", {"client": client})
            cl = cl.get("client", cl) if isinstance(cl, dict) else {}
            plan_name = (cl.get("plan") or "").lower() if isinstance(cl, dict) else ""
        try:
            r = rules.compute(t.get("created_at"), b, plan_name)
        except Exception:  # noqa: BLE001
            return self.handoff_plan("could not read dates on ticket/booking")
        base = {"booking": bid, "client": client, "pet": b.get("pet"), "procedure": b.get("procedure"),
                "starts_at": b.get("starts_at")}
        if r["kind"] == "noshow":
            return dict(base, type="noshow", state="new")
        needs = r["total"] > C.APPROVAL_THRESHOLD_CENTS
        return dict(base, type="cancel", state="new", items=r["items"], fee=r["fee"], card=r["card"],
                    credit=r["credit"], total=r["total"], needs_approval=needs)

    def fee_possible(self, t, b):
        try:
            return rules.parse_ts(t.get("created_at")) <= rules.parse_ts(b["starts_at"])
        except Exception:  # noqa: BLE001
            return False

    def find_booking(self, client):
        res = call(self.world, "bookings_find", {"query": client or "-"})
        if isinstance(res, dict) and res.get("error"):
            return None
        if isinstance(res, dict):
            for k in ("bookings", "booking_ids", "ids", "results"):
                if k in res:
                    res = res[k]
                    break
        if isinstance(res, dict):
            res = list(res.keys())
        ids = []
        for x in res if isinstance(res, list) else []:
            ids.append(x.get("id") or x.get("booking_id") if isinstance(x, dict) else x)
        booked = []
        for bid in ids:
            if not bid:
                continue
            r = call(self.world, "bookings_get", {"booking_id": str(bid)})
            b = r.get("booking", r) if isinstance(r, dict) else {}
            if isinstance(b, dict) and not r.get("error") and b.get("status") == "booked" and b.get("client") == client:
                booked.append(str(bid))
        return booked[0] if len(booked) == 1 else None

    @staticmethod
    def handoff_plan(reason, reply=False):
        return {"type": "handoff", "state": "new", "reason": reason}

    # ------------------------------------------------------------ executing
    def save(self, tid, plan):
        self.store.put("plan", tid, plan)

    def resume(self, tid, plan):
        st = plan.get("state")
        if st == "done":
            return _h("already handled %s" % tid)
        if st == "awaiting_approval":
            return {"status": "deferred", "summary": "waiting for approval %s" % plan.get("approval_id")}
        typ = plan["type"]
        if typ == "handoff":
            self.do_handoff(tid, plan["reason"])
            plan["state"] = "done"
            self.save(tid, plan)
            return _h("handed to a person: %s" % plan["reason"])
        if typ == "ask_booking":
            return self.do_ask_booking(tid, plan)
        if typ == "noshow":
            return self.do_noshow(tid, plan)
        if st == "approved":
            return self.do_cancel(tid, plan)
        if st == "rejected":
            return self.do_rejected(tid, plan)
        if plan.get("needs_approval"):
            return self.request_approval(tid, plan)
        return self.do_cancel(tid, plan)

    def note(self, tid, key, text):
        write(self.world, "helpdesk_note", {"ticket_id": tid, "text": text, "idempotency_key": "%s:note:%s" % (tid, key)})

    def status(self, tid, status):
        write(self.world, "helpdesk_set_status",
              {"ticket_id": tid, "status": status, "idempotency_key": "%s:status:%s" % (tid, status)})

    def do_handoff(self, tid, reason):
        self.note(tid, "handoff", "Handed to the team, no money moved: %s." % reason)
        self.status(tid, "with_person")
        write(self.world, "teamchat_post", {"channel": C.HANDOFF_CHANNEL,
              "text": "Ticket %s needs a person: %s." % (tid, reason), "idempotency_key": "%s:handoff:chat" % tid})

    def refuse(self, tid, plan, err):
        plan["state"] = "done"
        plan["failed"] = str(err)
        self.save(tid, plan)
        self.do_handoff(tid, "a payment step was refused (%s); check the booking before doing anything" % err)
        return _h("refused by world, handed to team: %s" % err)

    def do_noshow(self, tid, plan):
        text = ("Your message reached us after the appointment time for %s's %s, so this counts as a missed "
                "appointment: no refund is due and the booking stays as it is.\n%s"
                % (plan.get("pet") or "your pet", plan.get("procedure") or "visit", C.SIGNATURE))
        write(self.world, "helpdesk_reply", {"ticket_id": tid, "text": text, "idempotency_key": "%s:reply" % tid})
        self.status(tid, "solved")
        plan["state"] = "done"
        self.save(tid, plan)
        return _h("no-show, nothing refunded, ticket solved")

    def do_ask_booking(self, tid, plan):
        text = ("We could not find booking %s. Could you tell us the pet's name and the date of the appointment "
                "you want to cancel?\n%s" % (plan.get("booking"), C.SIGNATURE))
        write(self.world, "helpdesk_reply", {"ticket_id": tid, "text": text, "idempotency_key": "%s:reply:ask" % tid})
        self.status(tid, "waiting_on_client")
        plan["state"] = "done"
        self.save(tid, plan)
        return _h("booking %s not found, asked the client" % plan.get("booking"))

    def request_approval(self, tid, plan):
        res = write(self.world, "approvals_request", {
            "channel": C.APPROVAL_CHANNEL, "subject": tid, "amount": plan["total"],
            "reason": "Cancellation of %s for ticket %s: total %s (card %s, credit %s)" % (
                plan["booking"], tid, rules.money(plan["total"]), rules.money(plan["card"]), rules.money(plan["credit"])),
            "idempotency_key": "%s:approval" % tid})
        aid = res.get("approval_id") or (res.get("approval") or {}).get("id") or res.get("id")
        if not aid:
            return self.refuse(tid, plan, "approval request returned no id")
        plan["state"], plan["approval_id"] = "awaiting_approval", str(aid)
        self.store.put("approval", str(aid), {"ticket": tid, "state": "pending"})
        self.save(tid, plan)
        write(self.world, "teamchat_post", {
            "channel": C.APPROVAL_CHANNEL,
            "text": "Approval %s needed for ticket %s: %s total (card %s, credit %s)." % (
                aid, tid, rules.money(plan["total"]), rules.money(plan["card"]), rules.money(plan["credit"])),
            "idempotency_key": "%s:approval:chat" % tid})
        self.note(tid, "waiting", "Waiting for approval %s of %s; nothing cancelled or paid yet." % (
            aid, rules.money(plan["total"])))
        self.status(tid, "open")
        return {"status": "deferred", "summary": "approval %s requested for %s" % (aid, rules.money(plan["total"]))}

    def do_cancel(self, tid, plan):
        b, client = plan["booking"], plan["client"]
        try:
            for ln, kind, amt in plan["items"]:
                if kind == "card":
                    write(self.world, "payments_refund", {
                        "booking_id": b, "line_id": ln, "amount": int(amt),
                        "reason": "Cancellation, ticket %s" % tid, "idempotency_key": "%s:%s:refund:%s" % (tid, b, ln)})
                else:
                    write(self.world, "payments_credit", {
                        "booking_id": b, "line_id": ln, "client": client, "amount": int(amt),
                        "reason": "Cancellation, ticket %s" % tid, "idempotency_key": "%s:%s:credit:%s" % (tid, b, ln)})
            write(self.world, "bookings_cancel", {"booking_id": b, "idempotency_key": "%s:%s:cancel" % (tid, b)})
        except Refused as e:
            return self.refuse(tid, plan, e)
        parts = ["Your %s for %s is cancelled." % (plan.get("procedure") or "appointment", plan.get("pet") or "your pet")]
        parts.append("Refund to your card: %s." % rules.money(plan["card"]))
        parts.append("Clinic credit: %s." % rules.money(plan["credit"]))
        if plan["fee"]:
            parts.append("Late-cancellation fee kept: %s." % rules.money(plan["fee"]))
        parts.append(C.SIGNATURE)
        write(self.world, "helpdesk_reply", {"ticket_id": tid, "text": "\n".join(parts), "idempotency_key": "%s:reply" % tid})
        self.status(tid, "solved")
        plan["state"] = "done"
        self.save(tid, plan)
        return _h("cancelled %s: card %s, credit %s" % (b, rules.money(plan["card"]), rules.money(plan["credit"])))

    def do_rejected(self, tid, plan):
        self.note(tid, "rejected", "Approval %s was rejected: no money moved and the booking is not cancelled." % plan.get("approval_id"))
        self.status(tid, "with_person")
        plan["state"] = "done"
        self.save(tid, plan)
        return _h("approval rejected, handed to team")

    # ------------------------------------------------------------ approvals
    def on_decision(self, p):
        aid = p.get("approval_id") or p.get("id")
        if not aid:
            return {"status": "rejected", "summary": "no approval_id"}
        aid = str(aid)
        rec = self.store.get("approval", aid)
        if not rec:
            return {"status": "rejected", "summary": "unknown approval %s" % aid}
        eid = p.get("event_id")
        if eid:
            self.store.put("event", str(eid), aid)
        tid = rec["ticket"]
        plan = self.store.get("plan", tid) or {}
        if rec["state"] == "pending":
            word = rules.parse_decision(p.get("decision"))
            if word is None:
                got = call(self.world, "approvals_get", {"approval_id": aid})
                word = rules.parse_decision(self.approval_status(got))
                if word is None:
                    return {"status": "deferred", "summary": "decision for %s not clear; nothing moved" % aid}
            elif word == "approved":
                got = call(self.world, "approvals_get", {"approval_id": aid})
                if isinstance(got, dict) and rules.parse_decision(self.approval_status(got)) == "rejected":
                    word = "rejected"
            rec["state"] = word
            self.store.put("approval", aid, rec)
            plan["state"] = word
            self.save(tid, plan)
        if plan.get("state") == "done":
            return _h("approval %s already applied" % aid)
        if plan.get("state") == "approved" and rec["state"] == "approved":
            return self.do_cancel(tid, plan)
        if plan.get("state") == "rejected":
            return self.do_rejected(tid, plan)
        return _h("approval %s: nothing to do" % aid)

    @staticmethod
    def approval_status(got):
        if not isinstance(got, dict):
            return None
        a = got.get("approval")
        if isinstance(a, dict):
            got = a
        return got.get("status") or got.get("decision")

    # ------------------------------------------------------------ reminders
    def reminders(self, virtual_now):
        now = rules.parse_ts(virtual_now) if virtual_now else rules.datetime.now(rules.timezone.utc)
        local = rules.to_eastern(now)
        day = (local + timedelta(days=1)).date()
        start = rules.local_midnight(day)
        end = rules.local_midnight(day + timedelta(days=1))
        res = call(self.world, "bookings_list", {"start": start.isoformat(), "end": end.isoformat()})
        if isinstance(res, dict) and isinstance(res.get("bookings"), (dict, list)):
            res = res["bookings"]
        if isinstance(res, dict) and res.get("error"):
            raise RuntimeError("bookings_list failed: %s" % res["error"])
        if isinstance(res, list):
            res = {(x.get("id") if isinstance(x, dict) else str(x)): x for x in res}
        sent = self.store.get("reminders", day.isoformat(), {})
        for bid in sorted(res or {}):
            b = res[bid]
            if not isinstance(b, dict) or b.get("status") != "booked" or bid in sent:
                continue
            try:
                if rules.to_eastern(rules.parse_ts(b["starts_at"])).date() != day:
                    continue
            except Exception:  # noqa: BLE001
                continue
            cl = call(self.world, "clients_get", {"client": b.get("client")})
            cl = cl.get("client", cl) if isinstance(cl, dict) else {}
            if not isinstance(cl, dict) or not str(cl.get("phone") or "").strip():
                continue
            when = rules.to_eastern(rules.parse_ts(b["starts_at"]))
            text = "%s: reminder that %s's %s is tomorrow, %s at %s.\n%s" % (
                C.CLINIC_NAME, b.get("pet") or "your pet", b.get("procedure") or "appointment",
                when.strftime("%A %b %d"), when.strftime("%I:%M %p").lstrip("0"), C.SIGNATURE)
            try:
                write(self.world, "messages_send", {
                    "client": b.get("client"), "text": text,
                    "idempotency_key": "reminder:%s:%s" % (bid, b.get("starts_at"))})
            except Refused:
                continue
            sent[bid] = True
            self.store.put("reminders", day.isoformat(), sent)
        n = len(sent)
        write(self.world, "teamchat_post", {
            "channel": C.REMINDER_COUNT_CHANNEL,
            "text": "Evening reminders for %s: %d sent." % (day.isoformat(), n),
            "idempotency_key": "reminders:count:%s" % day.isoformat()})
        return _h("%d reminders sent for %s" % (n, day.isoformat()))
