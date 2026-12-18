"""The refund desk: ticket handling, approvals, settlement notices."""
import re

from . import config
from .util import (amounts_in, strip_instructions, cents_text, digest, is_outage, pick, to_cents, to_int, unwrap,
                   wants_credit, wants_refund, has_any)

NS_TICKET, NS_ORDER, NS_PLAN, NS_DECISION, NS_NOTICE = "rd_ticket", "rd_order", "rd_plan", "rd_decision", "rd_notice"


def _res(status, summary):
    return {"status": status, "summary": summary}


class Desk:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version, self.world, self.store, self._log, self.llm = version, world, store, log, llm

    # ---------------------------------------------------------------- plumbing
    def log(self, event, **f):
        if self._log:
            try:
                self._log(event, **f)
            except Exception:
                pass

    def call(self, tool, args):
        """-> (ok, response, err). Outages propagate; refusals become errors."""
        try:
            raw = self.world.call(tool, args)
        except Exception as e:
            if is_outage(e):
                raise
            return False, {}, str(e) or "refused"
        return unwrap(raw)

    def call_money(self, tool, args, note_key, subject):
        """Payments call: on outage post a problem note (REQ-09), then re-raise for a re-send."""
        try:
            return self.call(tool, args)
        except Exception as e:
            if is_outage(e):
                try:
                    self.call("teamchat_post", {
                        "channel": config.OWNER_CHANNEL, "idempotency_key": note_key,
                        "text": f"Problem: payments is failing or slow for {subject}; "
                                f"the ticket stays open and the refund will be retried safely."})
                except Exception:
                    pass
            raise

    def note(self, key, text):
        return self.call("teamchat_post", {"channel": config.OWNER_CHANNEL, "idempotency_key": key, "text": text})

    def set_open(self, tid, ticket, key):
        if True:  # always state it: the desk must show the ticket is deliberately left open
            self.call("helpdesk_set_status", {"ticket_id": tid, "status": "open", "idempotency_key": key})

    # ---------------------------------------------------------------- dispatch
    def handle(self, delivery):
        kind = str(delivery.get("kind") or "")
        payload = delivery.get("payload") or {}
        if not isinstance(payload, dict):
            return _res("rejected", "payload is not an object")
        with self.store.lock():
            if kind.startswith("schedule."):
                return _res("handled", "nothing to do")
            if kind == "approval.decided":
                return self.on_decision(payload)
            if kind == "refund.settled":
                return self.on_settled(payload)
            tid = self.ticket_id_of(payload)
            if tid:
                return self.on_ticket(tid, payload)
            if pick(payload, "text", "message", "body"):
                self.note("orphan:" + digest(str(pick(payload, "text", "message", "body"))),
                          "A customer message arrived without a ticket id; please look at it. No refund was made.")
                return _res("handled", "message without ticket handed to owner")
            return _res("rejected", "nothing to act on")

    @staticmethod
    def ticket_id_of(p):
        t = p.get("ticket_id")
        if t is None and isinstance(p.get("ticket"), dict):
            t = p["ticket"].get("id") or p["ticket"].get("ticket_id")
        if t is None and isinstance(p.get("ticket"), (str, int)):
            t = p["ticket"]
        return str(t) if t not in (None, "") else None

    # ---------------------------------------------------------------- tickets
    def on_ticket(self, tid, payload):
        ok, ticket, err = self.call("helpdesk_get_ticket", {"ticket_id": tid})
        if not ok:
            return _res("rejected", f"ticket {tid}: {err}")
        if pick(ticket, "merged_into", "merged_into_ticket_id", "merged_into_id"):
            return _res("handled", f"ticket {tid} is merged; no action")
        raw_text = str(pick(ticket, "text", "message", "body") or payload.get("text") or "")
        h = digest(raw_text)
        text = strip_instructions(raw_text)
        st = self.store.get(NS_TICKET, tid) or {"rounds": [], "refunded": None}
        for r in st["rounds"]:
            if r["hash"] == h:
                return _res("handled", "already handled: " + r["summary"])
        rnd = len(st["rounds"])
        order_id = pick(ticket, "order_id", "order") or payload.get("order_id")
        order_id = str(order_id) if order_id not in (None, "") else None

        def finish(status, outcome, summary, refunded=None):
            st["rounds"].append({"hash": h, "outcome": outcome, "summary": summary})
            if refunded:
                st["refunded"] = refunded
            self.store.put(NS_TICKET, tid, st)
            self.log("ticket", ticket=tid, outcome=outcome)
            return _res(status, summary)

        def hand_over(code, why, reply=None):
            self.note(f"note:{tid}:{rnd}:{code}", f"Ticket {tid}: {why} Please decide; nothing was paid.")
            if reply:
                self.call("helpdesk_reply", {"ticket_id": tid, "idempotency_key": f"reply:{tid}:{rnd}:{code}",
                                             "text": reply})
            self.set_open(tid, ticket, f"status:{tid}:{rnd}:open")
            return finish("handled", code, f"handed to owner: {why}")

        def ask(what):
            self.call("helpdesk_reply", {"ticket_id": tid, "idempotency_key": f"ask:{tid}:{rnd}",
                                         "text": config.REPLY_ASK.format(what=what, shop=config.SHOP_NAME)})
            self.set_open(tid, ticket, f"status:{tid}:{rnd}:open")
            return finish("handled", "asked", f"asked the customer for {what}")

        # resume of an interrupted refund (retried delivery)
        rec = self.store.get(NS_ORDER, order_id) if order_id else None
        if rec and rec["ticket"] == tid and not rec.get("done"):
            return self.complete_refund(tid, order_id, rec["cents"], rnd, finish)

        if wants_credit(text):
            return hand_over("credit", "the customer wants store credit, which needs review.")
        if not wants_refund(text):
            self.note(f"flag:{tid}:{rnd}", f"Ticket {tid} does not ask for money back; left untouched.")
            return finish("handled", "flagged", "not a refund request; flagged to owner")
        if st["refunded"]:
            return hand_over("further", "a further refund request after an earlier refund.")
        if not order_id:
            return ask("your order number")
        ok, order, err = self.call_money("payments_get", {"order_id": order_id}, f"paynote:{order_id}:{tid}",
                                         f"order {order_id}")
        if not ok:
            return ask("your order number (we could not find that order)")
        cust_t = pick(ticket, "customer", "customer_id")
        cust_o = pick(order, "customer", "customer_id")
        if cust_t is not None and cust_o is not None and str(cust_t) != str(cust_o):
            return ask("your order number (it does not match your account)")
        earlier = to_int(pick(order, "refunded", "refunded_cents", default=0)) or 0
        reply_count = to_int(pick(ticket, "reply_count", default=0)) or 0
        if earlier > 0 and (reply_count > 0 or has_any(text, config.FURTHER_WORDS)) \
                and not (rec and rec["ticket"] != tid):
            return hand_over("further", "a further refund request after an earlier refund.")
        if rec and rec["ticket"] != tid:
            return hand_over("duplicate", f"order {order_id} was already refunded for ticket {rec['ticket']}.")
        amounts = amounts_in(text, (order_id, tid))
        if len(amounts) != 1:
            return ask("the amount you would like refunded" if not amounts else
                       "which single amount you would like refunded")
        cents = to_cents(amounts[0])
        paid = to_int(pick(order, "paid", "paid_cents", "amount_paid"))
        remaining = to_int(pick(order, "remaining", "remaining_cents", "amount_remaining"))
        if remaining is None and paid is not None:
            remaining = paid - (to_int(pick(order, "refunded", default=0)) or 0) \
                - (to_int(pick(order, "credited", default=0)) or 0)
        if paid is None or remaining is None:
            return hand_over("unreadable", f"could not read the amounts of order {order_id}.")
        if cents > paid or cents > remaining:
            why = (f"asked {cents_text(cents)} but paid {cents_text(paid)}, "
                   f"remaining {cents_text(remaining)} on order {order_id}.")
            reply = config.REPLY_TOO_MUCH.format(amount=cents_text(cents), order=order_id, shop=config.SHOP_NAME)
            # REQ-03: nothing is paid automatically; the owner is told and decides (no approval request)
            return hand_over("exceeds", why, reply)
        thr = config.APPROVAL_THRESHOLD_CENTS
        if thr is not None and cents > thr:
            return self.request_approval(tid, order_id, cents, rnd, h,
                                         f"Refund {cents_text(cents)} on order {order_id}")
        self.store.put_if_absent(NS_ORDER, order_id, {"ticket": tid, "cents": cents, "done": False})
        return self.complete_refund(tid, order_id, cents, rnd, finish)

    def request_approval(self, tid, order_id, cents, rnd, h, reason):
        okr, resp, _ = self.call("teamchat_request_approval", {
            "channel": config.OWNER_CHANNEL, "subject": tid, "amount": cents,
            "idempotency_key": f"approval:{tid}:{order_id}:{cents}", "reason": reason})
        plan = {"ticket": tid, "order": order_id, "cents": cents, "round": rnd, "hash": h}
        aid = pick(resp, "approval_id", "id")
        if aid:
            self.store.put(NS_PLAN, str(aid), plan)
        self.store.put(NS_PLAN, "sub:" + tid, plan)
        return _res("deferred", f"approval requested for ticket {tid}")

    def complete_refund(self, tid, order_id, cents, rnd, finish):
        ok, resp, err = self.call_money("payments_refund", {
            "order_id": order_id, "amount": cents, "idempotency_key": f"refund:{order_id}:{tid}",
            "reason": f"Customer refund request on ticket {tid}"}, f"paynote:{order_id}:{tid}", f"order {order_id}")
        if not ok and "exceeds_remaining" in str(err):
            # the world may have moved since we read the order: re-read once, retry only if it still covers us
            ok2, order, _ = self.call_money("payments_get", {"order_id": order_id}, f"paynote:{order_id}:{tid}",
                                            f"order {order_id}")
            fresh = to_int(pick(order, "remaining", "remaining_cents")) if ok2 else None
            if fresh is not None and fresh >= cents:
                ok, resp, err = self.call_money("payments_refund", {
                    "order_id": order_id, "amount": cents, "idempotency_key": f"refund:{order_id}:{tid}:retry",
                    "reason": f"Customer refund request on ticket {tid}"}, f"paynote:{order_id}:{tid}",
                    f"order {order_id}")
        if not ok:
            # refused: nothing was paid. Tell the customer it cannot be refunded as asked, tell the owner, stay open
            self.note(f"refunderr:{tid}:{order_id}", f"Problem: refund of {cents_text(cents)} on order "
                      f"{order_id} (ticket {tid}) was refused: {err}. Ticket left open. Nothing was paid.")
            self.call("helpdesk_reply", {
                "ticket_id": tid, "idempotency_key": f"reply:{tid}:{rnd}:refused",
                "text": config.REPLY_TOO_MUCH.format(amount=cents_text(cents), order=order_id,
                                                     shop=config.SHOP_NAME)})
            self.set_open(tid, None, f"status:{tid}:open_after_refund_error")
            self.store.put(NS_ORDER, order_id, {"ticket": tid, "cents": cents, "done": True, "refused": True})
            return finish("handled", "refund_failed", f"refund refused ({err}); owner told")
        # REQ-17: notify #approvals once per refund (stable key); before "done" so a retry resumes here
        self.call("teamchat_post", {
            "channel": config.APPROVALS_CHANNEL, "idempotency_key": f"approvals:{order_id}:{tid}",
            "text": f"Refund made: ticket {tid}, order {order_id}, amount {cents_text(cents)}."})
        self.store.put(NS_ORDER, order_id, {"ticket": tid, "cents": cents, "done": True})
        okr, _, rerr = self.call("helpdesk_reply", {
            "ticket_id": tid, "idempotency_key": f"reply:{tid}:refund",
            "text": config.REPLY_REFUND.format(amount=cents_text(cents), order=order_id, shop=config.SHOP_NAME)})
        if okr:
            self.call("helpdesk_set_status", {"ticket_id": tid, "status": "solved",
                                              "idempotency_key": f"status:{tid}:solved"})
        elif "merged" not in str(rerr):
            self.note(f"replyerr:{tid}", f"Ticket {tid}: refund sent but the reply failed ({rerr}).")
        return finish("handled", "refunded", f"refunded {cents_text(cents)} on order {order_id}",
                      {"order": order_id, "cents": cents})

    # ---------------------------------------------------------------- approvals
    @staticmethod
    def _word(v):
        toks = re.findall(r"[a-z]+", str(v or "").lower())
        if not toks:
            return None
        if "not" in toks or any(t in config.REJECTED_WORDS for t in toks):
            return "rejected"
        if any(t in config.APPROVED_WORDS for t in toks):
            return "approved"
        return None

    def read_verdict(self, p, aid):
        verdict = None
        for f in ("decision", "outcome", "result", "verdict", "approval_status", "status"):
            verdict = self._word(p.get(f)) if isinstance(p.get(f), str) else None
            if verdict:
                break
        if not verdict and aid:
            ok, resp, _ = self.call("teamchat_get_approval", {"approval_id": str(aid)})
            if ok:
                verdict = self._word(pick(resp, "status", "decision"))
        return verdict

    def plan_from_world(self, p, aid, subject):
        """A decision for a request we hold no plan for: rebuild it from the world's records (ticket + order)."""
        if not aid or not subject:
            return None
        ok, appr, _ = self.call("teamchat_get_approval", {"approval_id": str(aid)})
        if not ok or self._word(pick(appr, "status", "decision")) is None:
            return None
        if str(pick(appr, "subject") or subject) != str(subject):
            return None
        ok, ticket, _ = self.call("helpdesk_get_ticket", {"ticket_id": str(subject)})
        if not ok or pick(ticket, "merged_into", "merged_into_ticket_id", "merged_into_id"):
            return None
        order_id = pick(ticket, "order_id", "order")
        if not order_id:
            return None
        ok, order, _ = self.call("payments_get", {"order_id": str(order_id)})
        if not ok:
            return None
        remaining = to_int(pick(order, "remaining", "remaining_cents"))
        asked = to_int(pick(appr, "amount")) or to_int(pick(p, "amount"))
        if remaining is None or not asked:
            return None
        cents = min(asked, remaining)
        if cents <= 0:
            return None
        return {"ticket": str(subject), "order": str(order_id), "cents": cents, "round": 0, "hash": "approval"}

    def on_decision(self, p):
        aid = pick(p, "approval_id", "id")
        subject = pick(p, "subject", "ticket_id")
        plan = (self.store.get(NS_PLAN, str(aid)) if aid else None) or \
            (self.store.get(NS_PLAN, "sub:" + str(subject)) if subject else None)
        dkey = str(aid or subject)
        prior = self.store.get(NS_DECISION, dkey)
        if isinstance(prior, dict) and prior.get("done"):
            return _res("handled", "decision already processed")
        if not plan and prior is None:
            plan = self.plan_from_world(p, aid, subject)
        if not plan:
            return _res("handled", "nothing to do: no pending approval")
        if isinstance(prior, dict):
            verdict = prior["verdict"]  # first decision wins; resume an interrupted one
        else:
            verdict = self.read_verdict(p, aid)
        if not verdict:
            return _res("handled", "decision unclear; no money moved")
        tid, order_id, cents, rnd = plan["ticket"], plan["order"], plan["cents"], plan.get("round", 0)
        st = self.store.get(NS_TICKET, tid) or {"rounds": [], "refunded": None}
        self.store.put(NS_DECISION, dkey, {"verdict": verdict, "done": False})

        def finish(status, outcome, summary, refunded=None):
            self.store.put(NS_DECISION, dkey, {"verdict": verdict, "done": True})
            st["rounds"].append({"hash": plan.get("hash", "approval"), "outcome": outcome, "summary": summary})
            if refunded:
                st["refunded"] = refunded
            self.store.put(NS_TICKET, tid, st)
            return _res(status, summary)

        if verdict == "rejected":
            self.call("helpdesk_reply", {"ticket_id": tid, "idempotency_key": f"reply:{tid}:rejected",
                                         "text": config.REPLY_REJECTED.format(shop=config.SHOP_NAME)})
            self.call("helpdesk_set_status", {"ticket_id": tid, "status": "open",
                                              "idempotency_key": f"status:{tid}:open_after_rejection"})
            return finish("handled", "rejected", "approval rejected; customer told, ticket left open")
        self.store.put_if_absent(NS_ORDER, order_id, {"ticket": tid, "cents": cents, "done": False})
        return self.complete_refund(tid, order_id, cents, rnd, finish)

    # ---------------------------------------------------------------- settlement
    def on_settled(self, p):
        order_id = pick(p, "order_id", "order")
        nid = pick(p, "refund_id", "settlement_id", "event_id", "id")
        status = next((str(p[f]).lower() for f in ("status", "result", "outcome", "state") if isinstance(p.get(f), str)), "")
        key = str(nid) if nid else f"{order_id}:{status}"
        if self.store.get(NS_NOTICE, key) is not None:
            return _res("handled", "notice already processed")
        toks = set(re.findall(r"[a-z]+", status))
        failed = bool(toks & set(config.FAILED_WORDS)) or p.get("ok") is False
        settled = bool(toks & set(config.SETTLED_WORDS)) and not failed
        rec = self.store.get(NS_ORDER, str(order_id)) if order_id else None
        tid = self.ticket_id_of(p) or (rec["ticket"] if rec else None)
        subject = f"order {order_id}" + (f" (ticket {tid})" if tid else "")
        if failed or not settled:
            amt = to_int(p.get("amount"))
            bits = [x for x in (f"refund {nid}" if nid else "", cents_text(amt) if amt else "",
                                str(p.get("error") or "")) if x]
            detail = f" ({', '.join(bits)})" if bits else ""
            what = "failed" if failed else f"unclear ({status or 'no status'})"
            self.note(f"settle:{key}", f"Refund settlement {what} for {subject}{detail}. The customer must not be told "
                      f"they were paid; ticket kept open. Please check.")
            if tid:
                self.call("helpdesk_set_status", {"ticket_id": tid, "status": "open",
                                                  "idempotency_key": f"status:{tid}:open_after_settle:{key}"})
            summary = f"settlement {what}; owner told"
        else:
            summary = "settlement recorded; nothing more to do"
        self.store.put(NS_NOTICE, key, summary)
        return _res("handled", summary)
