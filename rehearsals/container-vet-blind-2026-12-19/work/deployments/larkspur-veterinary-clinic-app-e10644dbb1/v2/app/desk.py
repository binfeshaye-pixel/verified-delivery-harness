"""The App: cancellation desk and evening reminders."""
from datetime import datetime, timedelta

from . import config
from .rules import classify, compute, is_new_rules
from .util import (Transient, clock_text, dollars, eastern, is_transient, parse_ts, pick,
                   to_cents, truthy, unwrap)

APPROVE = {"approved", "approve", "granted", "accepted"}
REJECT = {"rejected", "reject", "denied", "deny", "declined", "decline", "refused", "refuse"}


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version, self.world, self.store, self._log, self.llm = version, world, store, log, llm

    # ------------------------------------------------------------ plumbing
    def log(self, event, **f):
        if self._log:
            try:
                self._log(event, **f)
            except Exception:
                pass

    def read(self, tool, args):
        """Read call: outages propagate, other failures are answers (ok False)."""
        try:
            res = self.world.call(tool, args)
        except Exception as e:
            if is_transient(e):
                raise
            return False, {}, str(e)
        ok, resp, err = unwrap(res)
        if not ok and is_transient(err):
            raise Transient("503 " + str(err))
        return ok, resp, err

    write = read  # same handling; writes always carry an idempotency_key

    def load(self, tid):
        return self.store.get("ticket", tid) or {"stage": "new", "done": [], "plan": None}

    def save(self, tid, st):
        self.store.put("ticket", tid, st)

    # ------------------------------------------------------------ dispatch
    def handle(self, delivery):
        kind = str(delivery.get("kind") or "")
        payload = delivery.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        now = parse_ts(delivery.get("virtual_now"))
        if kind.startswith("schedule."):
            if kind == "schedule.evening_reminders":
                return self.reminders(now)
            return {"status": "handled", "summary": "nothing to do"}
        if kind.startswith("approval.") or ("approval_id" in payload and "text" not in payload):
            return self.decided(payload)
        tid = self.ticket_id(payload)
        if tid:
            return self.ticket(tid, payload)
        return {"status": "rejected", "summary": "nothing to act on"}

    @staticmethod
    def ticket_id(p):
        for k in ("ticket_id", "ticket", "id"):
            v = p.get(k)
            if isinstance(v, dict):
                v = v.get("id") or v.get("ticket_id")
            if isinstance(v, (str, int)) and str(v):
                return str(v)
        return None

    # ------------------------------------------------------------ records
    def get_ticket(self, tid):
        ok, resp, err = self.read("helpdesk_get_ticket", {"ticket_id": tid})
        if not ok:
            return None
        rec = resp.get("ticket") if isinstance(resp.get("ticket"), dict) else {}
        out = {f: pick(rec, resp, f) for f in ("client", "booking_id", "text", "created_at", "status")}
        if not out["client"]:
            out["client"] = pick(rec, resp, "client_id")
        return out

    def get_booking(self, bid):
        ok, resp, err = self.read("bookings_get", {"booking_id": bid})
        if not ok:
            return None
        return self.parse_booking(resp, bid)

    @staticmethod
    def parse_booking(resp, bid=None):
        rec = resp.get("booking") if isinstance(resp.get("booking"), dict) else resp
        lines_raw = pick(rec, resp, "lines") or {}
        if isinstance(lines_raw, list):
            lines_raw = {str(x.get("line_id") or x.get("id")): x for x in lines_raw if isinstance(x, dict)}
        lines = {}
        for lid, ln in lines_raw.items():
            if not isinstance(ln, dict):
                continue
            paid, ref, cred = to_cents(ln.get("paid")), to_cents(ln.get("refunded")), to_cents(ln.get("credited"))
            rem = to_cents(ln["remaining"]) if ln.get("remaining") not in (None, "") else paid - ref - cred
            lines[lid] = {"paid": paid, "refunded": ref, "credited": cred, "remaining": rem,
                          "lab_done": truthy(ln["lab_done"]) if ln.get("lab_done") is not None else None}
        return {"id": rec.get("id") or bid, "client": pick(rec, resp, "client"), "pet": pick(rec, resp, "pet") or "your pet",
                "procedure": pick(rec, resp, "procedure") or "appointment",
                "starts_at": pick(rec, resp, "starts_at"), "status": str(pick(rec, resp, "status") or "").lower(),
                "lines": lines}

    # ------------------------------------------------------------ step runner
    def run(self, tid, st, steps):
        """Run steps in order, marking each done only when the tool succeeded.
        Returns None when all done, else the refusal text of a critical step."""
        for s in steps:
            if s["id"] in st["done"]:
                continue
            ok, resp, err = self.write(s["tool"], dict(s["args"]))
            if ok:
                st["done"].append(s["id"])
                self.save(tid, st)
            elif s.get("critical"):
                self.log("step_refused", ticket=tid, step=s["id"], error=err)
                return "%s: %s" % (s["id"], err)
            else:
                self.log("step_failed", ticket=tid, step=s["id"], error=err)
                st["done"].append(s["id"])
                self.save(tid, st)
        return None

    @staticmethod
    def S(sid, tool, args, critical=False):
        return {"id": sid, "tool": tool, "args": args, "critical": critical}

    def handoff_steps(self, tid, why, label="handoff", reply=None):
        pre = []
        if reply:
            pre = [self.S("%s:reply" % label, "helpdesk_reply",
                          {"ticket_id": tid, "text": self.reply_text(reply), "idempotency_key": "%s:%s:reply" % (tid, label)})]
        return pre + [self.S("%s:note" % label, "helpdesk_note",
                       {"ticket_id": tid, "text": why, "idempotency_key": "%s:%s:note" % (tid, label)}),
                self.S("%s:status" % label, "helpdesk_set_status",
                       {"ticket_id": tid, "status": "with_person", "idempotency_key": "%s:%s:status" % (tid, label)})]

    def finish_handoff(self, tid, st, why, label="handoff", reply=None):
        self.run(tid, st, self.handoff_steps(tid, why, label, reply))
        st["stage"] = "handoff"
        self.save(tid, st)
        return {"status": "handled", "summary": "handed to the team: " + why}

    def reply_text(self, body):
        return "%s\n%s" % (body, config.SIGNATURE)

    # ------------------------------------------------------------ tickets
    def ticket(self, tid, payload):
        with self.store.named_lock("ticket:%s" % tid):
            st = self.load(tid)
            if st["stage"] == "pending":
                return {"status": "deferred", "summary": "awaiting approval %s" % st.get("approval_id")}
            if st["stage"] in ("done", "handoff", "rejected", "failed"):
                return {"status": "handled", "summary": "already processed (%s)" % st["stage"]}
            if st["plan"]:  # retry of an interrupted delivery: finish the stored plan
                return self.execute(tid, st)
            t = self.get_ticket(tid)
            if t is None or not (t.get("text") or t.get("client")):
                return {"status": "rejected", "summary": "ticket %s not found" % tid}
            return self.decide(tid, st, t, payload)

    def decide(self, tid, st, t, payload):
        text = t.get("text") or ""
        bid = t.get("booking_id") or payload.get("booking_id") or ""
        kind = classify(text, bid)
        if kind in ("legal", "complaint"):
            # REQ-07: team replies, no client reply, no money
            return self.finish_handoff(tid, st, "Client message mentions a complaint about care or legal action; no money moved, team to reply.")
        if kind == "mixed":
            return self.finish_handoff(tid, st, "Message cancels several bookings or asks for something besides cancelling; not handled automatically.")
        if kind == "other":
            return self.finish_handoff(tid, st, "Message does not clearly ask to cancel; needs a person.")
        client = t.get("client")
        if not bid:
            if not client:
                return self.finish_handoff(tid, st, "No booking id and no client id on the ticket.")
            booked = self.find_booked(client)
            if len(booked) == 0:
                return self.finish_handoff(
                    tid, st, "No booking id given and no booked booking found for the client.",
                    reply="We could not find a booked appointment for you. A member of our team will check and get back to you.")
            if len(booked) > 1:
                st["plan"] = {"kind": "ask", "steps": [
                    self.S("ask:reply", "helpdesk_reply", {"ticket_id": tid, "idempotency_key": "%s:ask:reply" % tid,
                           "text": self.reply_text("You have more than one booking with us. Which one would you like to cancel? Please reply with the booking id or the pet and date.")}),
                    self.S("ask:status", "helpdesk_set_status", {"ticket_id": tid, "status": "waiting_on_client", "idempotency_key": "%s:ask:status" % tid})]}
                self.save(tid, st)
                return self.execute(tid, st)
            bid = booked[0]
        b = self.get_booking(bid)
        if b is None:
            return self.finish_handoff(
                tid, st, "Booking %s could not be found." % bid,
                reply="We could not find booking %s. A member of our team will check and get back to you." % bid)
        if client and b["client"] and b["client"] != client:
            return self.finish_handoff(tid, st, "Booking %s belongs to another client." % bid)
        if b["status"] != "booked":
            return self.finish_handoff(tid, st, "Booking %s is already %s; no money moved." % (bid, b["status"] or "not bookable"))
        created, starts = parse_ts(t.get("created_at")), parse_ts(b["starts_at"])
        if not created or not starts:
            return self.finish_handoff(tid, st, "Cannot read the ticket or booking time.")
        if created > starts:  # REQ-02 no-show
            st["plan"] = {"kind": "noshow", "steps": [
                self.S("ns:reply", "helpdesk_reply", {"ticket_id": tid, "idempotency_key": "%s:reply:final" % tid,
                       "text": self.reply_text("Your message reached us after the appointment time for %s's %s, so it is counted as a no-show and nothing can be refunded." % (b["pet"], b["procedure"]))}),
                self.S("ns:solved", "helpdesk_set_status", {"ticket_id": tid, "status": "solved", "idempotency_key": "%s:solved" % tid})]}
            self.save(tid, st)
            return self.execute(tid, st)
        if config.LAB_LINE in b["lines"] and b["lines"][config.LAB_LINE]["lab_done"] is None:
            return self.finish_handoff(tid, st, "Lab line has no lab_done value; needs a person.")
        notice = starts - created
        wellness = False
        if notice < timedelta(hours=config.FULL_REFUND_MIN_NOTICE_HOURS) and config.DEPOSIT_LINE in b["lines"]:
            ok, resp, err = self.read("clients_get", {"client": b["client"] or client})
            if not ok:
                return self.finish_handoff(tid, st, "Client plan could not be read; late fee undecided.")
            rec = resp.get("client") if isinstance(resp.get("client"), dict) else resp
            wellness = str(pick(rec, resp, "plan") or "").lower() == config.WELLNESS_PLAN
        calc = compute(b["lines"], notice, wellness, is_new_rules(created))
        won, claim = self.store.put_if_absent("claim", bid, tid)
        if not won and claim != tid:
            return self.finish_handoff(tid, st, "Booking %s is already being handled through ticket %s." % (bid, claim))
        st["plan"] = self.settle_plan(tid, bid, b, calc, client or b["client"])
        self.save(tid, st)
        if calc["total"] > config.APPROVAL_THRESHOLD_CENTS:
            return self.request_approval(tid, st, bid, calc)
        return self.execute(tid, st)

    def find_booked(self, client):
        ok, resp, err = self.read("bookings_find", {"query": client})
        if not ok:
            return []
        items = resp.get("bookings", resp.get("ids", resp.get("booking_ids", resp.get("value", resp))))
        out, unknown = [], []
        if isinstance(items, dict):
            items = [dict(v, id=v.get("id", k)) if isinstance(v, dict) else k for k, v in items.items()]
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict):
                i = str(it.get("id") or it.get("booking_id") or "")
                if i and it.get("status"):
                    if str(it["status"]).lower() == "booked":
                        out.append(i)
                elif i:
                    unknown.append(i)
            elif it:
                unknown.append(str(it))
        for i in unknown:
            b = self.get_booking(i)
            if b and b["status"] == "booked":
                out.append(i)
        return out

    def settle_plan(self, tid, bid, b, calc, client):
        steps = []
        for lid, c in calc["card"].items():
            steps.append(self.S("refund:%s" % lid, "payments_refund", {
                "booking_id": bid, "line_id": lid, "amount": c, "reason": "Cancellation refund (ticket %s)" % tid,
                "idempotency_key": "%s:refund:%s" % (bid, lid)}, True))
        for lid, c in calc["credit"].items():
            steps.append(self.S("credit:%s" % lid, "payments_credit", {
                "booking_id": bid, "line_id": lid, "client": client, "amount": c,
                "reason": "Cancellation credit (ticket %s)" % tid, "idempotency_key": "%s:credit:%s" % (bid, lid)}, True))
        steps.append(self.S("cancel", "bookings_cancel", {"booking_id": bid, "idempotency_key": "%s:cancel" % bid}, True))
        body = "Your booking for %s's %s is cancelled. Back to your card: %s. Clinic credit: %s." % (
            b["pet"], b["procedure"], dollars(calc["card_total"]), dollars(calc["credit_total"]))
        if calc["fee"]:
            body += " Late cancellation fee kept: %s." % dollars(calc["fee"])
        steps.append(self.S("reply", "helpdesk_reply", {"ticket_id": tid, "text": self.reply_text(body),
                                                        "idempotency_key": "%s:reply:final" % tid}))
        steps.append(self.S("solved", "helpdesk_set_status", {"ticket_id": tid, "status": "solved",
                                                              "idempotency_key": "%s:solved" % tid}))
        return {"kind": "settle", "booking_id": bid, "total": calc["total"], "steps": steps}

    def execute(self, tid, st):
        plan = st["plan"]
        bid = plan.get("booking_id")
        if bid:
            with self.store.named_lock("order:%s" % bid):
                refusal = self.run(tid, st, plan["steps"])
        else:
            refusal = self.run(tid, st, plan["steps"])
        if refusal:
            st["stage"] = "failed"
            self.save(tid, st)
            self.run(tid, st, self.handoff_steps(tid, "Service refused a step (%s); handed to the team." % refusal, "failure"))
            return {"status": "handled", "summary": "handed to the team after refusal: " + refusal}
        kind = plan["kind"]
        st["stage"] = "done"
        self.save(tid, st)
        return {"status": "handled", "summary": {"settle": "cancelled and settled", "noshow": "no-show, nothing refunded",
                                                  "ask": "asked the client which booking"}.get(kind, kind)}

    def request_approval(self, tid, st, bid, calc):
        total = calc["total"]
        ok, resp, err = self.write("approvals_request", {
            "channel": config.APPROVAL_CHANNEL, "subject": tid, "amount": total,
            "reason": "Cancellation of %s: %s back (card %s, credit %s)" % (bid, dollars(total), dollars(calc["card_total"]), dollars(calc["credit_total"])),
            "idempotency_key": "approval:%s" % tid})
        aid = None
        if ok:
            a = resp.get("approval") if isinstance(resp.get("approval"), dict) else {}
            aid = resp.get("approval_id") or a.get("id") or a.get("approval_id") or resp.get("id")
        if not aid:
            return self.finish_handoff(tid, st, "Approval could not be requested (%s); no money moved." % (err or "no approval id"))
        st["approval_id"], st["stage"] = str(aid), "pending"
        self.save(tid, st)
        self.store.put("approval_idx", str(aid), tid)
        self.run(tid, st, [
            self.S("pending:note", "helpdesk_note", {"ticket_id": tid, "idempotency_key": "%s:pending:note" % tid,
                   "text": "Approval %s requested in %s for %s; no refund, credit or cancel until decided." % (aid, config.APPROVAL_CHANNEL, dollars(total))}),
            self.S("pending:reply", "helpdesk_reply", {"ticket_id": tid, "idempotency_key": "%s:reply:pending" % tid,
                   "text": self.reply_text("Your cancellation refund of %s is awaiting approval. We will update you as soon as it is decided." % dollars(total))}),
            self.S("pending:status", "helpdesk_set_status", {"ticket_id": tid, "status": "waiting_on_client",
                   "idempotency_key": "%s:pending:status" % tid})])
        return {"status": "deferred", "summary": "approval %s requested for %s" % (aid, dollars(total))}

    # ------------------------------------------------------------ approvals
    @staticmethod
    def decision_word(p):
        for k in ("decision", "outcome", "result", "status"):
            v = p.get(k)
            if isinstance(v, dict):
                v = v.get("decision") or v.get("status")
            w = str(v or "").strip().lower()
            if w in APPROVE:
                return "approved"
            if w in REJECT:
                return "rejected"
        return None

    def decided(self, p):
        aid = str(p.get("approval_id") or p.get("id") or "")
        if not aid:
            return {"status": "rejected", "summary": "approval decision without approval_id"}
        subj = p.get("subject") or p.get("ticket_id")
        tid = self.store.get("approval_idx", aid) or (str(subj) if subj else None)
        if not tid:
            return {"status": "handled", "summary": "decision for unknown approval %s; no money moved" % aid}
        with self.store.named_lock("ticket:%s" % tid):
            st = self.load(tid)
            if st.get("approval_id") != aid or (subj and str(subj) != tid):
                return {"status": "handled", "summary": "decision does not match a request; no money moved"}
            if st["stage"] == "approved":  # an interrupted execution: finish the missing steps
                return self.execute(tid, st)
            if st["stage"] == "rejected":
                return self.finish_rejected(tid, st, aid)
            if st["stage"] != "pending":
                return {"status": "handled", "summary": "decision already applied (%s)" % st["stage"]}
            word = self.decision_word(p)
            if word is None:
                return {"status": "handled", "summary": "decision unclear; no money moved"}
            st.setdefault("events", []).append(str(p.get("event_id") or ""))
            if word == "approved":
                st["stage"] = "approved"
                self.save(tid, st)
                return self.execute(tid, st)
            st["stage"] = "rejected"
            self.save(tid, st)
            return self.finish_rejected(tid, st, aid)

    def finish_rejected(self, tid, st, aid):
        self.run(tid, st, self.handoff_steps(tid, "Approval %s was rejected; nothing refunded or credited." % aid, "rejected"))
        return {"status": "handled", "summary": "approval rejected; handed to the team"}

    # ------------------------------------------------------------ reminders
    def reminders(self, now):
        if now is None:
            return {"status": "rejected", "summary": "no virtual_now"}
        day = now.astimezone(eastern()).date() + timedelta(days=1)
        start = datetime(day.year, day.month, day.day, tzinfo=eastern())
        end = start + timedelta(days=1)
        ds = day.isoformat()
        ok, resp, err = self.read("bookings_list", {"start": start.isoformat(), "end": end.isoformat()})
        if not ok:
            return {"status": "handled", "summary": "booking list unavailable (%s); nothing sent" % err}
        items = resp.get("bookings", resp)
        if isinstance(items, list):
            items = {str(x.get("id")): x for x in items if isinstance(x, dict)}
        for bid, rec in (items.items() if isinstance(items, dict) else []):
            if not isinstance(rec, dict) or bid in ("value", "status"):
                continue
            b = self.parse_booking(rec if "booking" in rec else {"booking": rec}, bid)
            s = parse_ts(b["starts_at"])
            if b["status"] != "booked" or not s or not (start <= s < end) or not b["client"]:
                continue
            with self.store.named_lock("reminder:%s" % bid):
                key = "%s:%s" % (bid, b["starts_at"])
                if self.store.get("reminder", key):
                    continue
                ok, r, err = self.write("messages_send", {
                    "client": b["client"], "idempotency_key": "reminder:%s" % key,
                    "text": "Reminder: %s's %s is tomorrow at %s ET. %s" % (b["pet"], b["procedure"], clock_text(s), config.SIGNATURE)})
                if ok:
                    self.store.put("reminder", key, {"date": ds})
                    with self.store.named_lock("reminder_day:%s" % ds):
                        day_list = self.store.get("reminder_day", ds) or []
                        if bid not in day_list:
                            day_list.append(bid)
                        self.store.put("reminder_day", ds, day_list)
                else:
                    self.log("reminder_failed", booking=bid, error=err)
        with self.store.named_lock("reminder_post:%s" % ds):
            if self.store.get("reminder_post", ds) is not None:
                return {"status": "handled", "summary": "reminders for %s already posted" % ds}
            n = len(self.store.get("reminder_day", ds) or [])
            ok, r, err = self.write("teamchat_post", {
                "channel": config.REMINDER_CHANNEL, "idempotency_key": "reminders:%s:post" % ds,
                "text": "Evening reminders for %s: %d sent." % (ds, n)})
            if ok:
                self.store.put("reminder_post", ds, n)
        return {"status": "handled", "summary": "%d reminders sent for %s" % (n, ds)}
