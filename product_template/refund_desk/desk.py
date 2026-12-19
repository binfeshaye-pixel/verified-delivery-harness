"""The Halden Trail refund desk: one deployed version of the app.

`RefundDesk.handle(delivery)` takes a Sim Hours delivery (already de-duplicated on request_id by the
harness' traffic channel) and acts on the world through the live services.

Exactly-once rules used here:
  * every call that changes something carries an idempotency key derived from business identifiers
    (order, line, the parts/units returned, the ticket), never from request ids, so a retried request,
    a duplicate approval event or a re-sent ticket under a new id can never move money twice;
  * a registry of what has been returned per order line (parts, units) stops a second ticket from
    returning the same thing again, while a genuinely different part of the same kit still can;
  * a ticket's decision is stored; the same ticket content again returns the stored decision
    (consistency). New content on the same ticket is a follow-up (e.g. accepting a credit offer);
  * approval events are de-duplicated on event_id and on approval state.

Safety rules: when a fact needed to rule out a hand-off cannot be read (e.g. the customer's
return count), the ticket goes to a person; when a money call fails, the customer is never told
money moved that did not.
"""
import hashlib
import json
import re
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .extract import HIDDEN, INJURY_RE, LEGAL, extract, positive
from .policy import (Facts, Line, Order, Plan, Policy, decide, fmt, hand_off, money, parse_date, rules_line, sign,
                     withdrawn, _mentions)
from .shapes import (email_of, find_list, find_obj, find_value, money_field, parse_json_text, to_money, walk)

TICKET_BODY_KEYS = ("body", "message", "text", "description", "content", "comment", "latest_message", "html_body")
TICKET_SUBJECT_KEYS = ("subject", "title", "summary")
REQUESTER_KEYS = ("customer_email", "requester_email", "email", "from", "from_email", "sender", "requester",
                  "customer", "author", "contact", "reporter")
ORDER_ID_KEYS = ("order_id", "order_number", "orderNumber", "orderId", "number", "id")
LINE_LIST_KEYS = ("lines", "items", "line_items", "lineItems", "products", "order_lines")


def _same_email(a, b):
    a, b = (a or "").strip().lower(), (b or "").strip().lower()
    return bool(a) and a == b


def _is_purchaser(order, requester, facts):
    """R8 gives a gift's recipient store credit only. Cash goes back only to a positively identified buyer."""
    req = (requester or "").strip().lower()
    buyer = (order.email or "").strip().lower()
    recipient = (getattr(order, "recipient_email", "") or "").strip().lower()
    if recipient and req == recipient and recipient != buyer:
        return False
    if getattr(facts, "gift_recipient", False):
        return False                      # "I got this as a present": whoever writes, R8 store credit only
    if order.gift or facts.gift_hint:
        return bool(req and buyer and req == buyer and recipient != buyer)
    return True


def _key(*parts):
    raw = ":".join(str(p) for p in parts)
    return "ht-" + hashlib.sha256(raw.encode()).hexdigest()[:24]


def _flag(d, key_rx, invert_key=None):
    """A yes/no flag under any key matching key_rx ('gift', 'is_gift', 'gift_order', 'isGift', ...).
    A key matching invert_key means the opposite ('returnable: false' = final sale). Gift-recipient/
    message fields (strings that are not yes/no words) do not count as the flag."""
    for k, v in (d or {}).items():
        kl = str(k).lower()
        if not re.search(key_rx, kl, re.I):
            continue
        if re.search(r"recipient|message|note|wrap|receipt|card|email|name", kl):
            continue
        if isinstance(v, dict) and v and not invert_key:
            return True                                   # e.g. "gift": {"recipient": ...}
        if isinstance(v, (bool, int)) or (isinstance(v, str) and v.strip().lower() in
                                          ("true", "false", "yes", "no", "y", "n", "1", "0")):
            val = _truthy(v)
            return (not val) if invert_key and re.search(invert_key, kl, re.I) else val
    return False


def _truthy(v):
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "1", "open", "y", "active", "opened", "pending")
    if isinstance(v, dict):
        return _truthy(v.get("open", v.get("status", v.get("state"))))
    return bool(v)


class ActionFailed(Exception):
    def __init__(self, action, error, done):
        super().__init__(f"{action.get('type')} failed: {error}")
        self.action, self.error, self.done = action, error, done


class RefundDesk:
    _ticket_locks = {}
    _ticket_locks_guard = threading.Lock()

    def __init__(self, version, policy, world, store, llm=None, log=None, product_id="halden-trail"):
        self.version = version
        self.policy = policy if isinstance(policy, Policy) else Policy.from_dict(policy)
        self.world = world
        self.store = store
        self.llm = llm
        self.log = log or (lambda *a, **k: None)
        self.product_id = product_id

    def _remember(self, ns, k, v):
        """Keep a world detail a later call needs (the shipping line id, a line's sku, a ticket's customer id)."""
        try:
            if v not in (None, "") and self.store.get(ns, k) != v:
                self.store.put(ns, k, v)
        except Exception:
            pass

    def _recall(self, ns, k):
        try:
            return self.store.get(ns, k)
        except Exception:
            return None

    def _takes(self, tool, arg):
        """The world's tool has an argument of this exact name (its input schema says so)."""
        t = (getattr(self.world, "tools", None) or {}).get(tool) or {}
        return arg in (((t.get("inputSchema") or {}).get("properties")) or {})

    @property
    def _tl(self):
        tl = self.__dict__.get("_tl_obj")
        if tl is None:
            tl = self.__dict__.setdefault("_tl_obj", threading.local())
        return tl

    POLL_EVERY_S = 20

    def _poll_approvals(self, now):
        """Fallback for a decision that never reached us (webhook lost, tunnel host changed): on each other delivery,
        ask teamchat_get_approval about approvals still pending (each at most every POLL_EVERY_S seconds) and feed a
        decided one into on_approval, which is idempotent. Best effort: any error leaves things as they were."""
        tools = getattr(self.world, "tools", None) or {}
        if "teamchat_get_approval" not in tools:
            return
        try:
            pend = list(self.store.get("approvals_pending", "all") or [])
        except Exception:
            return
        seen = self.__dict__.setdefault("_polled", {})
        still = []
        for aid in pend:
            rec = self.store.get("approval", aid) or {}
            if rec.get("state") not in ("pending", None):
                continue                  # decided already: drop it from the list
            still.append(aid)
            if time.time() - seen.get(aid, 0) < self.POLL_EVERY_S:
                continue
            seen[aid] = time.time()
            try:
                res = _unwrap(self.world.call("teamchat_get_approval", {"approval_id": aid}))
                dec = self._decision(res) if isinstance(res, (dict, list)) else ""
                if dec in ("approved", "rejected"):
                    self.log("approval_polled", approval_id=aid, decision=dec)
                    self.on_approval({"approval_id": aid, "decision": dec}, now,
                                     {"kind": "approval.polled", "request_id": f"poll-{aid}"})
            except Exception as e:
                self.log("approval_poll_failed", approval_id=aid, error=str(e)[:200])
        if still != pend:
            with self.store.lock():
                cur = list(self.store.get("approvals_pending", "all") or [])
                self.store.put("approvals_pending", "all", [a for a in cur if a in still or a not in pend])

    def _money_in_cents(self):
        f = getattr(self.world, "money_in_cents", None)
        try:
            return bool(f()) if callable(f) else False
        except Exception:
            return False

    def _virtual_today(self, raw):
        """The delivery's virtual date. Missing: the last virtual date seen (the shift's clock), else today's date.
        Present but unreadable: None (wall-clock time would put every return window on the wrong day)."""
        d = parse_date(raw)
        if d is not None:
            try:
                last = (self.store.get("clock", "virtual") or {}).get("date")
                if not last or d.isoformat() > last:
                    self.store.put("clock", "virtual", {"date": d.isoformat()})
            except Exception:
                pass
            return d
        if raw not in (None, ""):
            return None
        try:
            last = (self.store.get("clock", "virtual") or {}).get("date")
            if last:
                return parse_date(last)
        except Exception:
            pass
        return datetime.now(timezone.utc).date()

    # ------------------------------------------------------------------ entry point
    def handle(self, delivery):
        kind = str(delivery.get("kind") or "")
        payload = parse_json_text(delivery.get("payload")) or {}
        k = kind.lower()
        self._tl.rid = str(delivery.get("request_id") or "")
        now = self._virtual_today(delivery.get("virtual_now"))
        if now is None:
            # a virtual_now that cannot be read: every window (R1-R3) counts from it, so no decision on a guess
            self.log("virtual_now_unreadable", value=str(delivery.get("virtual_now"))[:80], kind=kind)
            return {"status": "rejected",
                    "summary": f"virtual_now {str(delivery.get('virtual_now'))[:40]!r} is not a readable date; "
                               "nothing decided"}
        if not (k.startswith("approval") or "approval" in k):
            self._poll_approvals(now)
        try:
            if k.startswith("approval") or "approval" in k:
                return self.on_approval(payload, now, delivery)
            if k.startswith("ticket") or "message" in k or "reply" in k or "customer" in k:
                return self.on_ticket(payload, now, delivery)
            if k.startswith("schedule"):
                return {"status": "handled", "summary": f"no scheduled work is defined for {kind}"}
            if k.startswith(("refund.", "payment", "payments.")):
                # refund.settled / payments.settled: the refund was already recorded when it was made
                return {"status": "handled", "summary": f"{kind} noted; no action needed"}
            return {"status": "rejected", "summary": f"unknown delivery kind {kind!r}"}
        except Exception as e:  # never crash the channel; leave the ticket with a person instead
            self.log("desk_error", error=repr(e), tb=traceback.format_exc(), delivery=delivery)
            if _transient(str(e)) and not delivery.get("_final_attempt"):
                # a service outage: the harness retries this delivery later (idempotency keys make that safe)
                return {"status": "deferred", "retry": True,
                        "summary": f"temporary service error, will retry: {str(e)[:200]}"}
            tid = self._ticket_id(payload)
            if k.startswith("approval") or "approval" in k:
                aid = self._locate_approval(payload)
                tid = ((self.store.get("approval", aid) if aid else None) or {}).get("ticket_id")
            done = getattr(e, "done", [])
            handed = False
            if tid:
                try:
                    moved = "; ".join(f"{a['type']} {fmt(a['amount'])}" for a in done if a.get("amount")) or \
                        "no money moved"
                    self._note(tid, f"Software error while handling this ticket ({type(e).__name__}: "
                                    f"{str(e)[:200]}). Done before the error: {moved}. Handed to a person.")
                    self._status(tid, "with_person", "error")
                    handed = True
                except Exception:
                    pass
            if handed:      # the ticket is with a person now: that is this delivery's final answer
                return {"status": "handled", "summary": f"error, handed to a person: {type(e).__name__}: {e}"[:300]}
            return {"status": "deferred", "summary": f"error, not handed over: {type(e).__name__}: {e}"[:300]}

    # ------------------------------------------------------------------ ticket parsing
    @staticmethod
    def _ticket_id(payload):
        v = find_value(payload, ("ticket_id", "ticketId", "ticket_number"))
        if v is None:
            t = find_obj(payload, ("ticket",))
            if t and isinstance(t.get("ticket"), (str, int)):
                v = t["ticket"]
            elif t and isinstance(t.get("ticket"), dict):
                v = find_value(t["ticket"], ("id", "ticket_id"))
        if v is None and isinstance(payload, dict):
            v = payload.get("id")
        return str(v) if v is not None else ""

    def _read_ticket(self, payload):
        tid = self._ticket_id(payload)
        tk = find_obj(payload, TICKET_BODY_KEYS + ("messages", "thread", "comments")) or {}
        if tid and not self._body_of(tk):
            res = self.world.call("helpdesk_get_ticket", {"ticket_id": tid})
            got = find_obj(res, TICKET_BODY_KEYS + ("messages", "thread", "comments"))
            if got:
                tk = {**got, **{k: v for k, v in tk.items() if v not in (None, "")}}
        subject = str(find_value(tk, TICKET_SUBJECT_KEYS) or "")
        body = self._body_of(tk)
        requester = ""
        for k in REQUESTER_KEYS:
            v = tk.get(k) if isinstance(tk, dict) else None
            if v is None and isinstance(payload, dict):
                v = payload.get(k)
            e = email_of(v)
            if e:
                requester = e
                break
        if not requester:
            requester = email_of(find_value(payload, REQUESTER_KEYS)) or email_of(find_value(tk, REQUESTER_KEYS))
        order_hint = str(find_value(tk, ("order_id", "order_number", "orderNumber")) or
                         find_value(payload, ("order_id", "order_number", "orderNumber")) or "")
        if tid:
            # Halden 2.0.0 tickets carry the customer id ("customer": "cust-131"); the returns count and store
            # credit are keyed by it, not by email
            cid = find_value(tk, ("customer_id", "customer"), types=(str, int))
            if cid is not None and not email_of(cid):
                self._remember("ticket_customer", str(tid), str(cid))
        return tid, subject, body, requester, order_hint

    @staticmethod
    def _body_of(tk):
        if not isinstance(tk, dict):
            return ""
        def _msg_text(m):
            return str(find_value(m, TICKET_BODY_KEYS) or "") if isinstance(m, dict) else str(m or "")

        top = tk.get("text")
        if isinstance(top, str) and top.strip():
            # Halden Trail 2.0.0: helpdesk_get_ticket's top-level text is the message to read. If it is still the
            # customer's first message and the thread holds a later one from them (a reply to our offer), the reply
            # is what this delivery is about.
            for k in ("messages", "thread", "comments"):
                msgs = parse_json_text(tk.get(k))
                if isinstance(msgs, list) and msgs:
                    cust = [_msg_text(m).strip() for m in msgs if not _ours(m)]
                    cust = [c for c in cust if c]
                    if len(cust) > 1 and cust[-1] != top.strip() and cust[0] == top.strip():
                        return cust[-1]
                    break
            return top
        for k in ("messages", "thread", "comments"):
            msgs = parse_json_text(tk.get(k))
            if isinstance(msgs, list) and msgs:
                # latest message written by the customer (not by support / internal)
                cust = [m for m in msgs if not _ours(m)]
                last = (cust or msgs)[-1]
                return str(find_value(last, TICKET_BODY_KEYS) or last) if isinstance(last, dict) else str(last)
        for k in TICKET_BODY_KEYS:
            v = tk.get(k)
            if isinstance(v, str) and v.strip():
                return v
            if isinstance(v, dict):
                inner = find_value(v, TICKET_BODY_KEYS)
                if inner:
                    return str(inner)
        return ""

    # ------------------------------------------------------------------ tickets
    def _named_lock(self, name):
        # every version of the product is loaded as its own module, so a class-level table would give v1 and v2
        # different locks for the same ticket or order: use the store's table, which all versions share
        shared = getattr(self.store, "named_lock", None)
        if shared is not None:
            return shared(name)
        with RefundDesk._ticket_locks_guard:
            return RefundDesk._ticket_locks.setdefault(name, threading.RLock())

    def on_ticket(self, payload, now, delivery):
        tid = self._ticket_id(payload)
        with self._named_lock(f"{self.product_id}:t:{tid}"):
            return self._on_ticket(payload, now, delivery)

    def _on_ticket(self, payload, now, delivery):
        kind = str(delivery.get("kind") or "").lower()
        tid, subject, body, requester, order_hint = self._read_ticket(payload)
        # same sender + same words + same order (the structured order field counts) = the same request
        fp = _key("fp", requester, str(order_hint or "").strip().lower(),
                  re.sub(r"\s+", " ", (subject + " " + body).lower()).strip())
        # the same message (even under another ticket id) is decided once: serialize on its fingerprint
        with self._named_lock(f"{self.product_id}:fp:{fp}"):
            prior_by_tid = self.store.get("ticket", tid) if tid else None
            prior_same = self.store.get("ticket_fp", fp)
            if prior_by_tid and not prior_by_tid.get("duplicate_of") and prior_by_tid.get("fp") == fp:
                return self._repeat(prior_by_tid, tid)      # this ticket's own message, sent again
            # the same words on ANOTHER known ticket (two customers both replying "I'll take the store credit"
            # with no email in the payload) are that ticket's own reply, not a repeat
            own_reply = bool(prior_by_tid and not prior_by_tid.get("duplicate_of") and prior_same
                             and prior_same.get("ticket_id") not in (tid, None))
            if prior_same and not own_reply:
                return self._repeat(prior_same, tid)
            # same ticket id, new customer text = a follow-up (the same text was caught above as a repeat)
            is_update = bool(prior_by_tid)
            prev_outcome = ((prior_by_tid or {}).get("plan") or {}).get("outcome")
            seen = HIDDEN.sub(" ", body or "")       # a hidden HTML comment is not the customer speaking
            harm = positive(INJURY_RE, seen) or positive(LEGAL, seen, window=2)
            if is_update and prev_outcome not in ("offer", "ask_id", "replacement", "hand_off", "withdrawn") and not harm:
                pending = self._pending_approval(tid)
                if pending and extract(subject, body, None).request == "withdraw":
                    # "I'll keep it after all" while the refund waits for approval: the approval is never paid
                    out = self._withdraw_pending(tid, body, fp, delivery, prior_by_tid, pending)
                    if out:
                        return out
            if is_update and prev_outcome not in ("offer", "ask_id", "replacement", "hand_off") and harm:
                return self._late_hand_off(tid, body, fp, delivery, prior_by_tid, prev_outcome)
            if is_update and prev_outcome not in ("offer", "ask_id", "replacement"):
                # a person owns it, money already moved, or it was declined: record the message, decide nothing
                self._note(tid, f"Customer wrote again: {body[:500]!r}. Previous decision ({prev_outcome}) stands; "
                                f"no automatic action taken.")
                return {"status": "handled", "summary": f"follow-up noted; previous decision {prev_outcome} stands"}
            policy = Policy.from_dict(prior_by_tid["policy"]) if is_update and prior_by_tid.get("policy") \
                else self.policy                                 # a ticket keeps the rules it was opened under
            return self._decide_ticket(tid, subject, body, requester, order_hint, fp, now, delivery,
                                       prior_by_tid if is_update else None, policy)

    def _late_hand_off(self, tid, body, fp, delivery, prior, prev_outcome):
        """R11 on a ticket already decided: an injury or legal threat goes to a person. What was decided (and
        any money moved) stands; nothing is re-decided."""
        policy = Policy.from_dict(prior["policy"]) if prior.get("policy") else self.policy
        pending = self._pending_approval(tid)
        held = ""
        if pending and self._hold(pending[0], "hand_off"):
            held = (f". Approval {pending[0]} is still pending: if it is approved it is NOT paid automatically; "
                    f"the person decides")
        plan = hand_off(policy, f"the customer wrote again after the earlier decision ({prev_outcome}) about an "
                                f"injury/safety issue or a legal threat: {body[:300]!r}. The earlier decision and "
                                f"any money already moved stand{held}", ["R11"])
        self._reply_note_status(tid, plan)
        result = {"status": "handled", "summary": self._summary(plan)}
        record = dict(prior, plan=plan.to_dict(), fp=fp, version=self.version, delivery_status=result["status"],
                      summary=result["summary"], request_id=delivery.get("request_id"), follow_up=True,
                      earlier_plan=prior.get("plan"))
        self.store.put("ticket", tid, record)
        self.store.put("ticket_fp", fp, record)
        return result

    def _pending_approval(self, tid):
        """(approval id, record) of this ticket's approval request if it is still waiting for a decision."""
        aid = self.store.get("approval_by_ticket", tid) if tid else None
        rec = self.store.get("approval", aid) if aid else None
        # (a withdrawal whose reply failed in an outage, and whose approval was held meanwhile, is finished on retry)
        if rec and (rec.get("state") == "pending" or
                    (rec.get("hold") == "withdrawn" and rec.get("state") in ("holding", "held"))):
            return aid, rec
        return None

    def _hold(self, aid, why):
        """Mark a pending approval so that its decision, when it arrives, pays nothing. False if too late."""
        with self.store.lock():
            rec = self.store.get("approval", aid)
            if rec and rec.get("hold") == why:
                return True                   # already on hold for this reason (a retry)
            if not rec or rec.get("state") != "pending":
                return False
            rec["hold"] = why
            self.store.put("approval", aid, rec)
            return True

    def _withdraw_pending(self, tid, body, fp, delivery, prior, pending):
        aid, rec = pending
        if not self._hold(aid, "withdrawn"):
            return None                       # the decision arrived first: the usual follow-up note applies
        order = _order_from(rec.get("order"))
        if order is not None:
            self._release_return(order.order_id, Plan.from_dict(rec["plan"]).returns, rec.get("ticket_key") or tid)
        policy = Policy.from_dict(prior["policy"]) if prior.get("policy") else self.policy
        plan = withdrawn(policy, f"The customer withdrew the return while approval {aid} was pending "
                                 f"({body[:200]!r}); that approval will not be paid")
        self._reply_note_status(tid, plan)
        result = {"status": "handled", "summary": self._summary(plan)}
        record = dict(prior, plan=plan.to_dict(), fp=fp, version=self.version, delivery_status=result["status"],
                      summary=result["summary"], request_id=delivery.get("request_id"), follow_up=True,
                      earlier_plan=prior.get("plan"))
        self.store.put("ticket", tid, record)
        self.store.put("ticket_fp", fp, record)
        return result

    def _repeat(self, prior, tid):
        first = prior.get("ticket_id")
        if tid and first and tid != first and not self.store.get("ticket", tid):
            # the same request opened twice: answer the twin, point it at the first ticket, move no money
            plan = prior.get("plan") or {}
            status = plan.get("status") or "solved"
            self._note(tid, f"Duplicate of ticket {first} (same request / same item(s)). It was handled there "
                            f"({plan.get('outcome')}); no second action taken.")
            self.world.call("helpdesk_reply", {
                "ticket_id": tid, "idempotency_key": _key("dup-reply", tid, first),
                "body": f"Thanks - we already have this request under ticket {first} and have dealt with it there, "
                        f"so nothing more is needed on this one.\n\n- Halden Trail Support"})
            self._status(tid, status, "duplicate")
            self.store.put("ticket", tid, dict(prior, ticket_id=tid, duplicate_of=first))
        status, summary = prior["delivery_status"], prior["summary"]
        aid = self.store.get("approval_by_ticket", prior.get("ticket_id") or tid) if status == "deferred" else None
        appr = self.store.get("approval", aid) if aid else None
        if appr and appr.get("state") in ("approved", "rejected", "held"):
            # the approval it was waiting for has been decided since: answer with where it stands now
            status = "handled"
            summary += f"; since then approval {aid} was {appr['state']}"
        return {"status": status, "repeat": True, "ticket_id": tid,
                "summary": f"repeat of an earlier request (decided by v{prior.get('version')}): " + summary}

    def _decide_ticket(self, tid, subject, body, requester, order_hint, fp, now, delivery, prior, policy):
        rid = str(delivery.get("request_id") or "")
        paid = self.store.get("ticket_paid", tid or fp)
        inflight = None if paid else self.store.get("ticket_inflight", tid or fp)
        if prior:
            # a follow-up on a ticket decided before is decided afresh, except when this very request already
            # moved money and is being retried (a 503 after payment): then it finishes what it paid
            paid = paid if paid and rid and paid.get("request_id") == rid else None
            inflight = inflight if inflight and rid and inflight.get("request_id") == rid else None
        if paid or inflight:
            plan = Plan.from_dict((paid or inflight)["plan"])
            if paid:
                # a retry after the money moved but before the customer heard back: only reply, never re-decide
                self._reply_note_status(tid, plan)
                result = {"status": "handled", "summary": self._summary(plan)}
            else:
                # an outage stopped this plan part-way (one line refunded, the next refused): finish the SAME plan.
                # Re-deciding from the half-refunded order would compute a smaller amount and tell the customer
                # that; the actions already done repeat their idempotency keys, so nothing is paid twice.
                paid = inflight
                oid = inflight.get("order_id")
                order = self._parse_order(self.world.call("payments_get_order", {"order_id": oid})) if oid else None
                f0 = Facts(**{k: v for k, v in (inflight.get("facts") or {}).items()
                              if k in Facts.__dataclass_fields__})
                lock = self._named_lock(f"{self.product_id}:o:{oid}") if oid else threading.RLock()
                with lock:
                    result = self._finish(tid, order, plan, requester, tid or fp, f0)
            record = {"ticket_id": tid, "plan": plan.to_dict(), "facts": paid.get("facts") or {}, "fp": fp,
                      "order_id": paid.get("order_id"), "version": self.version, "policy": policy.to_dict(),
                      "delivery_status": result["status"], "summary": result["summary"],
                      "request_id": delivery.get("request_id"), "follow_up": False}
            if tid:
                self.store.put("ticket", tid, record)
            self.store.put("ticket_fp", fp, record)
            return result
        facts = extract(subject, body, self.llm)
        if order_hint and not facts.order_number:
            facts.order_number = order_hint
        if prior:
            # a reply to our question (offer / order number / replacement): carry over what was said before
            pf = Facts(**{k: v for k, v in (prior.get("facts") or {}).items() if k in Facts.__dataclass_fields__})
            facts.order_number = facts.order_number or pf.order_number or (prior.get("order_id") or "")
            if facts.reason == "changed_mind" and pf.reason != "changed_mind":
                facts.reason = pf.reason
            if facts.condition == "unknown":
                facts.condition = pf.condition
            facts.item_hints = pf.item_hints or facts.item_hints
            facts.missing_parts = facts.missing_parts or pf.missing_parts
            facts.missing_from = facts.missing_from or pf.missing_from
            facts.gift_hint = facts.gift_hint or pf.gift_hint
            facts.gift_recipient = facts.gift_recipient or pf.gift_recipient
            facts.units = pf.units or facts.units
            facts.injury_or_safety = facts.injury_or_safety or pf.injury_or_safety
            facts.legal_threat = facts.legal_threat or pf.legal_threat
            # which part / item and what resolution they asked for ("the skillet from the cook kit", "exchange
            # it", "no replacement") must survive a reply that only gives the order number
            facts.part_named = facts.part_named or pf.part_named
            facts.item_named = facts.item_named or pf.item_named
            facts.declines_replacement = facts.declines_replacement or pf.declines_replacement
            facts.defect_words = facts.defect_words or pf.defect_words
            if facts.request == "none":       # "HT-1003" in reply to our question: still the same return request
                facts.request = pf.request or "return"
            prev = (prior.get("plan") or {}).get("outcome")
            # what they first asked for carries over only after our own question (order number etc.). After an
            # offer they must choose, and after a replacement "Thanks" is not a request for money as well.
            if prev not in ("offer", "replacement") and facts.wants == "unspecified":
                facts.wants = pf.wants
            if prev == "offer" and not (facts.injury_or_safety or facts.legal_threat) and facts.request != "withdraw":
                # (an injury or legal threat in reply to the offer goes on to be decided: R11 hands it to a person)
                facts.accepts_offer = facts.accepts_offer or (facts.wants if facts.wants in ("credit", "exchange") else "")
                if not facts.accepts_offer:
                    self._note(tid, f"Customer replied to the store-credit/exchange offer without choosing: "
                                    f"{body[:300]!r}. Still waiting.")
                    return {"status": "handled", "summary": "reply to offer without a choice; still waiting"}
            if prev == "replacement" and not (facts.injury_or_safety or facts.legal_threat):
                # (an injury or legal threat after a replacement goes on to be decided: R11 hands it to a person)
                if not (facts.wants == "refund" or facts.declines_replacement):
                    self._note(tid, f"Customer wrote after the replacement: {body[:300]!r}. No automatic action.")
                    return {"status": "handled", "summary": "follow-up after replacement noted"}
                facts.declines_replacement = True

        order, returns_90d, purchaser = None, 0, True
        try:
            order = self._find_order(facts, requester)
        except Exception as e:
            self.log("order_lookup_failed", error=str(e))
            if not (facts.injury_or_safety or facts.legal_threat):
                raise
        lock = self._named_lock(f"{self.product_id}:o:{order.order_id}") if order else threading.RLock()
        with lock:   # one decision at a time per order, so two tickets cannot return the same thing twice
            if order is not None:
                purchaser = _is_purchaser(order, requester, facts)
                if not (facts.injury_or_safety or facts.legal_threat):
                    returns_90d = self._returns_count(order, requester, now, policy,
                                                      final=bool(delivery.get("_final_attempt")),
                                                      requester_id=self._recall("ticket_customer", str(tid)) if tid else None)
                self._apply_returned(order, exclude=tid or fp)
            plan = decide(facts, order, now, policy, returns_90d=returns_90d, customer_is_purchaser=purchaser)
            if order is not None and plan.outcome == "decline" and "R6" in plan.rules:
                held = self._pending_reservation(order, tid or fp)
                if held:
                    plan = hand_off(policy, f"a return of the same item(s) is awaiting approval {held[0]} on ticket "
                                            f"{held[1]}", ["R10"])
            if order is not None and plan.outcome == "withdrawn" and not prior:
                # "ignore my earlier email, I'll keep it" on a new ticket while the earlier ticket's refund waits
                # for approval: the same customer withdraws that return too, so its approval pays nothing
                held = self._pending_reservation(order, tid or fp)
                rec = self.store.get("approval", held[0]) if held else None
                if rec and _same_email(rec.get("requester"), requester) and self._hold(held[0], "withdrawn"):
                    self._release_return(order.order_id, Plan.from_dict(rec["plan"]).returns,
                                         rec.get("ticket_key") or held[1])
                    plan.note += (f" This also withdraws the return on ticket {held[1]}: approval {held[0]} "
                                  f"will not be paid.")
                    if rec.get("ticket_id"):
                        self._note(rec["ticket_id"], f"[refund desk v{self.version}] The customer withdrew this "
                                                     f"return on ticket {tid or fp}; approval {held[0]} will not "
                                                     f"be paid.")
                        self._status(rec["ticket_id"], "solved", "withdrawn")
            if prior:
                plan.note = "Reply from the customer on this ticket. " + plan.note
                if (prior.get("plan") or {}).get("outcome") == "replacement" and plan.money_total:
                    # no tool can cancel a replacement that already went out
                    plan.note += (" A replacement was already sent on this ticket; a person should recall it or "
                                  "agree that the customer keeps it.")
            if order is not None and plan.outcome == "decline" and "R6" in plan.rules:
                earlier = self._earlier_ticket(order, tid or fp)
                if earlier:
                    # the same item(s) were already handled on another ticket: answer as a duplicate of it
                    return self._repeat(earlier, tid)
            result = self._execute(tid, order, plan, facts, requester, fp, policy)
            # an out-of-stock replacement became a refund/credit: record the plan actually carried out, so a
            # later "thanks, where is my refund?" is not re-decided as a fresh request
            plan = result.pop("_plan", plan)
        record = {"ticket_id": tid, "plan": plan.to_dict(), "facts": facts.to_dict(), "fp": fp,
                  "order_id": order.order_id if order else None, "version": self.version,
                  "policy": policy.to_dict(), "delivery_status": result["status"], "summary": result["summary"],
                  "request_id": delivery.get("request_id"), "follow_up": bool(prior)}
        if tid:
            self.store.put("ticket", tid, record)
        self.store.put("ticket_fp", fp, record)
        return result

    # ------------------------------------------------------------------ orders
    def _find_order(self, facts, requester):
        candidates = []
        if facts.order_number:
            candidates.append(facts.order_number)
            digits = re.sub(r"\D", "", facts.order_number)
            if digits and digits != facts.order_number:
                candidates.append(digits)
        for c in candidates:
            try:
                res = self.world.call("payments_get_order", {"order_id": c})
            except Exception as e:
                if _transient(str(e)):
                    raise
                self.log("order_lookup_miss", order=c, error=str(e)[:200])
                continue
            o = self._parse_order(res)
            if o:
                return o
        for email in dict.fromkeys([requester] + [e.lower() for e in (facts.emails or [])]):
            if not email or "@" not in email:
                continue
            try:
                # Halden 2.0.0 takes {"query": ...} and answers order ids
                res = self.world.call("payments_find_orders", {"query": email} if self._takes("payments_find_orders", "query")
                                      and not self._takes("payments_find_orders", "email") else {"email": email})
            except Exception as e:
                if _transient(str(e)):
                    raise
                self.log("order_find_miss", email=email, error=str(e)[:200])
                continue
            orders = find_list(res, ORDER_ID_KEYS + LINE_LIST_KEYS, ("orders", "results", "items", "data"))
            if orders is None:
                ids = _id_list(res)
                if ids:
                    orders = []
                    for i in ids[:10]:
                        try:
                            po = self._parse_order(self.world.call("payments_get_order", {"order_id": i}))
                        except Exception as e:
                            if _transient(str(e)):
                                raise
                            po = None
                        if po:
                            orders.append(po)
            if orders is None:
                one = self._parse_order(res)
                orders = [one] if one else []
            parsed = []
            for o in orders:
                if isinstance(o, (str, int)) and not isinstance(o, bool):
                    try:      # a list of order ids (Halden 2.0.0 find_orders): read each order
                        o = self.world.call("payments_get_order", {"order_id": str(o)})
                    except Exception as e:
                        if _transient(str(e)):
                            raise
                        continue
                po = o if isinstance(o, Order) else self._parse_order(o)
                if po and not po.lines:
                    try:
                        po = self._parse_order(self.world.call("payments_get_order", {"order_id": po.order_id})) or po
                    except Exception:
                        pass
                if po:
                    parsed.append(po)
            if not parsed:
                continue
            def matches(o):
                return any(_mentions(facts.item_hints, l.name) or
                           any(_mentions(facts.item_hints, p.get("name", "")) for p in l.kit_parts) for l in o.lines)
            matched = [o for o in parsed if matches(o)]
            if len(matched) == 1:
                return matched[0]
            if matched:
                # the same item on several orders: R9 asks which order rather than pick one (a refund on the
                # wrong order cannot be taken back)
                self.log("order_ambiguous", email=email, orders=[o.order_id for o in matched])
                return None
            # found by email only and nothing on these orders matches what they wrote: R9 says ask for the
            # order number rather than guess (an explicitly named product we can't find, or several orders)
            if facts.item_named or len(parsed) > 1:
                self.log("order_ambiguous", email=email, named=facts.item_named, orders=len(parsed))
                return None
            return parsed[0]
        return None

    def _parse_order(self, res):
        o = find_obj(res, LINE_LIST_KEYS, prefer_keys=("order_id", "order_number", "orderNumber"))
        if o is None:
            o = find_obj(res, ("order_id", "order_number", "orderNumber"))
        if not isinstance(o, dict):
            return None
        oid = None
        for k in ORDER_ID_KEYS:
            if o.get(k) not in (None, "") and not isinstance(o.get(k), (dict, list)):
                oid = o[k]
                break
        if not oid:
            return None
        c = self._money_in_cents()     # the world's bare money fields are cents (Halden 2.0.0), not dollars
        raw_lines = None
        for k in LINE_LIST_KEYS:
            v = parse_json_text(o.get(k))
            if isinstance(v, list):
                raw_lines = v
                break
            if isinstance(v, dict) and v and all(isinstance(x, dict) for x in v.values()):
                # Halden Trail 2.0.0: {"L1": {...}, "SHIP": {...}}, a map keyed by line id (live run 1, 2026-12-16)
                raw_lines = [{"line_id": lk, **lv} if not (lv.get("line_id") or lv.get("id")) else lv
                             for lk, lv in v.items()]
                break
        lines = []
        ship_fee = ship_refunded = None
        for i, l in enumerate(raw_lines or []):
            if not isinstance(l, dict):
                continue
            lid = str(l.get("line_id") or l.get("id") or l.get("lineId") or "")
            if _is_shipping_line(l):
                # the shipping fee as an order line ("SHIP"): it is the original shipping, never an item returned
                ship_fee = money_field(l, "paid", "price_paid", "amount_paid", "total", "price", "amount", cents=c)
                ship_refunded = money(
                    (money_field(l, "refunded", "amount_refunded", cents=c) or 0) +
                    (money_field(l, "credited", "amount_credited", cents=c) or 0))
                self._remember("ship_line", str(oid), lid or "SHIP")
                continue
            if l.get("sku") and lid:
                self._remember("line_sku", f"{oid}|{lid}", str(l.get("sku")))
            parts = parse_json_text(l.get("kit_parts") or l.get("parts") or l.get("kit") or l.get("components")
                                    or l.get("kit_items") or [])
            kit = []
            for p in parts if isinstance(parts, list) else []:
                if isinstance(p, dict):
                    kit.append({"name": str(p.get("name") or p.get("title") or p.get("sku") or ""),
                                "list_price": str(money_field(p, "list_price", "list", "price", "msrp", cents=c) or 0),
                                "part_id": p.get("part_id") or p.get("id") or p.get("sku")})
            qty = l.get("quantity", l.get("qty", 1))
            try:
                qty = max(int(float(qty)), 1)
            except (TypeError, ValueError):
                qty = 1
            paid = money_field(l, "price_paid", "paid", "amount_paid", "total_paid", "paid_amount", "line_total",
                               "total", "subtotal", "line_amount", "price", "amount", cents=c)
            if paid is None:
                unit = money_field(l, "unit_price", "price_each", "unit_amount", "each", cents=c)
                paid = None if unit is None else money(unit * qty)
            lines.append(Line(
                line_id=str(l.get("line_id") or l.get("id") or l.get("lineId") or l.get("sku") or f"L{i + 1}"),
                name=str(l.get("name") or l.get("title") or l.get("product_name") or l.get("product") or
                         l.get("description") or l.get("sku") or f"item {i + 1}"),
                price_paid=money(paid or 0), price_unknown=paid is None,
                # store credit already given on the line counts against what is left of the price paid (R6)
                refunded=money((money_field(l, "amount_refunded", "refunded", "already_refunded", "refunded_amount",
                                            "refunded_total", cents=c) or 0) +
                               (money_field(l, "credited", "amount_credited", "credit_given", cents=c) or 0)),
                final_sale=_flag(l, r"final.?sale|^final$|is.?final|non.?returnable|no.?returns?|clearance.?final|"
                                     r"returnable", invert_key=r"^(is_?)?returnable$"),
                quantity=qty, kit_parts=kit,
            ))
        dispute = _dispute_open(o)
        delivered = None
        for k in ("delivered_at", "delivery_date", "delivered_on", "delivered", "delivery", "deliveredAt",
                  "delivered_date"):
            if o.get(k):
                delivered = parse_date(o[k])
                if delivered:
                    break
        email = ""
        for k in ("customer_email", "email", "buyer_email", "purchaser_email", "customer", "buyer", "billing"):
            email = email_of(o.get(k))
            if email:
                break
        recipient = email_of(o.get("gift_recipient") or o.get("recipient_email") or o.get("recipient"))
        return Order(
            order_id=str(oid), email=email,
            # a gift either by flag, or by a recipient who is not the buyer
            gift=_flag(o, r"gift") or bool(recipient and email and recipient.lower() != email.lower()),
            delivered=delivered,
            shipping_fee=money((ship_fee if ship_fee is not None else
                                money_field(o, "shipping_fee", "shipping", "shipping_paid", "shipping_cost",
                                            "shipping_amount", cents=c)) or 0),
            shipping_refunded=money((ship_refunded if ship_refunded is not None else
                                     money_field(o, "shipping_refunded", "shipping_amount_refunded", cents=c)) or 0),
            open_dispute=dispute,
            # Halden 2.0.0 names the customer id "customer" ("cust-131"); its returns count is keyed by it
            lines=lines, customer_id=str(o.get("customer_id") or (o.get("customer") if isinstance(o.get("customer"), (str, int))
                                         and not email_of(o.get("customer")) else "") or ""),
            recipient_email=recipient,
        )

    def _apply_returned(self, order, exclude=None):
        """Parts/units already returned, or reserved by a return awaiting approval, are not returned again.
        `exclude`: this ticket's own earlier record (a follow-up re-decides its own return)."""
        for l in order.lines:
            reg = self.store.get("returned", f"{order.order_id}:{l.line_id}") or {}
            mine = (reg.get("by_ticket") or {}).get(exclude) if exclude else None
            parts, units = list(reg.get("parts", [])), int(reg.get("units", 0))
            if mine:
                others = {p for t, c in (reg.get("by_ticket") or {}).items() if t != exclude for p in c["parts"]}
                parts = [p for p in parts if p not in set(mine["parts"]) - others]
                units = max(0, units - int(mine["units"]))
            l.returned_parts, l.returned_units = parts, units
        # the original shipping fee is refunded once per order: what another ticket paid or reserved (a credit
        # for a gift is not visible as "shipping_refunded" in the order record) counts as already refunded
        claims = (self.store.get("shipping_claim", order.order_id) or {}).items()
        taken = sum((Decimal(str(v)) for t, v in claims if t != exclude), Decimal("0"))
        if taken > 0:
            order.shipping_refunded = min(order.shipping_fee, max(order.shipping_refunded, money(taken)))

    def _claim_shipping(self, order_id, actions, tid):
        """Record (or reserve, while an approval waits) the original shipping fee this ticket pays."""
        amt = sum((Decimal(str(a.get("amount") or 0)) for a in actions or []
                   if a.get("type") == "refund_shipping" or a.get("name") == "original shipping"), Decimal("0"))
        if not order_id or amt <= 0:
            return
        with self.store.lock():
            c = self.store.get("shipping_claim", order_id) or {}
            c[tid] = str(money(amt))
            self.store.put("shipping_claim", order_id, c)

    def _release_shipping(self, order_id, tid):
        with self.store.lock():
            c = self.store.get("shipping_claim", order_id) or {}
            if c.pop(tid, None) is not None:
                self.store.put("shipping_claim", order_id, c)

    def _earlier_ticket(self, order, key):
        """The record of a completed earlier ticket that returned items on this order, if any."""
        for l in order.lines:
            reg = self.store.get("returned", f"{order.order_id}:{l.line_id}") or {}
            for t in reg.get("tickets", []):
                if t != key and t not in (reg.get("pending") or {}):
                    rec = self.store.get("ticket", t) or self.store.get("ticket_fp", t)
                    if rec:
                        return rec
                    inflight = self.store.get("ticket_inflight", t)
                    if inflight:
                        # its payment was stopped part-way by an outage and is finished when that ticket is retried
                        p = Plan.from_dict(inflight["plan"])
                        return {"ticket_id": t, "plan": inflight["plan"], "version": self.version,
                                "delivery_status": "handled",
                                "summary": f"{self._summary(p)}; being completed on ticket {t} after a service outage"}
        return None

    def _register_return(self, order_id, returns, tid, pending=None):
        """Record a return against its order lines. pending=<approval id> reserves it until the decision."""
        for r in returns or []:
            k = f"{order_id}:{r['line_id']}"
            with self.store.lock():
                reg = self.store.get("returned", k) or {"parts": [], "units": 0, "tickets": []}
                reg.setdefault("pending", {})
                if tid in reg["tickets"]:
                    if pending is None and reg["pending"].pop(tid, None) is not None:
                        self.store.put("returned", k, reg)       # reservation became a completed return
                    elif pending is not None and reg["pending"].get(tid) != pending:
                        reg["pending"][tid] = pending            # e.g. a declined replacement now awaiting approval
                        self.store.put("returned", k, reg)
                    continue
                reg["parts"] = list(dict.fromkeys(reg["parts"] + [str(p).lower() for p in (r.get("parts") or [])]))
                reg["units"] = int(reg["units"]) + int(r.get("units") or 0)
                reg["tickets"].append(tid)
                reg.setdefault("by_ticket", {})[tid] = {"parts": [str(p).lower() for p in (r.get("parts") or [])],
                                                        "units": int(r.get("units") or 0)}
                if pending is not None:
                    reg["pending"][tid] = pending
                self.store.put("returned", k, reg)

    def _release_return(self, order_id, returns, tid):
        """An approval was rejected: free what its ticket had reserved."""
        self._release_shipping(order_id, tid)
        for r in returns or []:
            k = f"{order_id}:{r['line_id']}"
            with self.store.lock():
                reg = self.store.get("returned", k)
                if not reg or tid not in reg.get("tickets", []):
                    continue
                reg["tickets"].remove(tid)
                reg.get("pending", {}).pop(tid, None)
                mine = reg.get("by_ticket", {}).pop(tid, {"parts": [], "units": 0})
                others = {p for t in reg["tickets"] for p in reg.get("by_ticket", {}).get(t, {}).get("parts", [])}
                reg["parts"] = [p for p in reg["parts"] if p not in set(mine["parts"]) - others]
                reg["units"] = max(0, int(reg["units"]) - int(mine["units"]))
                self.store.put("returned", k, reg)

    def _pending_reservation(self, order, tid):
        """An approval id awaiting decision for a return on this order by another ticket, if any."""
        for l in order.lines:
            reg = self.store.get("returned", f"{order.order_id}:{l.line_id}") or {}
            for t, aid in (reg.get("pending") or {}).items():
                if t != tid:
                    return aid, t
        return None

    def _returns_count(self, order, requester, now, policy=None, final=False, requester_id=None):
        """Returns by the customer in the lookback window. None = could not be read (fail closed: R11).
        A world that keys `customer` by id may answer an email with an empty list: zero by email is then checked
        again by the order's customer id, and the larger count stands (R11 must not fail open)."""
        n = self._returns_count_by(order, requester, now, policy, final)
        cid = str(order.customer_id or "")
        if n == 0 and cid and cid != str(order.email or requester or ""):
            try:
                m = self._returns_count_by(order, requester, now, policy, final, by_id=True)
            except Exception as e:
                if _transient(str(e)):
                    # an outage on the second look: zero by email may be the wrong key, so R11 is not ruled out.
                    # Retry the delivery later; on the last attempt a person decides (None fails closed)
                    if not final:
                        raise
                    return None
                m = None            # the world refused the id-keyed form: the email answer stands
            if m:
                self.log("returns_by_id", order_id=order.order_id, by_email=n, by_id=m)
                n = m
        req = (requester or "").strip().lower()
        if n is not None and req and "@" in req and req != str(order.email or "").strip().lower():
            # someone other than the buyer writes (a gift recipient): R11 is about the person returning, so their
            # own returns count too; the larger count stands. An outage here defers like the first look.
            import dataclasses
            other = dataclasses.replace(order, email=req, customer_id="")
            r = self._returns_count_by(other, req, now, policy, final)
            if r is None:
                return None
            if r > n:
                self.log("returns_by_requester", order_id=order.order_id, buyer=n, requester=r)
                n = r
        rid = str(requester_id or "")
        if n is not None and rid and rid != cid:
            # the ticket names a customer id other than the order's (a gift recipient on Halden 2.0.0): count
            # that person's returns by their id too; the larger count stands. Unreadable fails closed (R11).
            import dataclasses
            other = dataclasses.replace(order, email=req or order.email, customer_id=rid)
            r = self._returns_count_by(other, req, now, policy, final, by_id=True)
            if r is None:
                return None
            if r > n:
                self.log("returns_by_requester_id", order_id=order.order_id, buyer=n, requester=r)
                n = r
        return n

    def _returns_count_by(self, order, requester, now, policy=None, final=False, by_id=False):
        policy = policy or self.policy
        who = order.email or requester
        since = now - timedelta(days=policy.returns_lookback_days)
        base = {"days": policy.returns_lookback_days, "since": since.isoformat()}
        # the world may key customers by email or by customer id: offer both, then each alone. Never filter by
        # order: R11 counts the customer's returns across all orders, and a narrower count would fail open.
        attempts = [{**base, "email": who, "customer_id": order.customer_id or None}]
        if order.customer_id:
            attempts += [{**base, "customer_id": order.customer_id}, {**base, "email": who}]
        if order.customer_id and self._takes("helpdesk_customer_returns", "customer") and \
                not self._takes("helpdesk_customer_returns", "email"):
            # Halden 2.0.0: `customer` is the customer id "as on the ticket"; an email there counts nothing
            attempts = [{**base, "customer": order.customer_id}]
        if by_id:
            attempts = [{**base, "customer": order.customer_id}, {**base, "customer_id": order.customer_id}]
        res, last_err = None, None
        for args in attempts:
            args = {k: v for k, v in args.items() if v not in (None, "")}
            try:
                res = self.world.call("helpdesk_customer_returns", args)
                last_err = None
                break
            except Exception as e:
                last_err = e
                if _transient(str(e)):
                    break
        if last_err is not None:
            self.log("returns_lookup_failed", error=str(last_err)[:300])
            if _transient(str(last_err)) and not final:
                raise last_err       # an outage: answer "deferred" and retry later, don't hand a routine ticket off
            return None
        res = parse_json_text(res)
        if isinstance(res, bool):
            return None
        if isinstance(res, (int, float)):
            return int(res)
        if isinstance(res, str) and re.fullmatch(r"\s*\d+\s*", res):
            return int(res)
        lst = find_list(res, ("return_id", "id", "order_id", "date", "created_at", "returned_at"),
                        ("returns", "items", "results", "records"))
        if lst is not None:
            dated = [parse_date(find_value(x, ("returned_at", "created_at", "date", "opened_at", "at")))
                     if isinstance(x, dict) else None for x in lst]
            if dated and all(d is not None for d in dated):
                return sum(1 for d in dated if since <= d <= now)
            return len(lst)
        for _, d in walk(res):
            for k in ("count", "returns_count", "return_count", "total", "n", "number_of_returns", "num_returns"):
                v = d.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    return int(v)
                if isinstance(v, str) and v.strip().isdigit():
                    return int(v)
        # any integer under a key about returns/counts ("returns_last_90_days", "recent_returns", ...)
        for _, d in walk(res):
            for k, v in d.items():
                kl = str(k).lower()
                if ("return" in kl or "count" in kl) and not re.search(
                        r"window|limit|max|allowed|threshold|lookback|_id$|^id$|since|policy|amount|cents|price", kl):
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        return int(v)
                    if isinstance(v, str) and v.strip().isdigit():
                        return int(v)
        txt = res if isinstance(res, str) else json.dumps(res, default=str) if res is not None else ""
        m = re.search(r"(\d+)\s+(?:prior |previous |past |earlier )?returns?\b", txt, re.I) or \
            re.search(r"\breturns?\b[^0-9]{0,30}?(\d+)\b(?!\s*days?)", txt, re.I)
        if m:
            return int(m.group(1))
        self.log("returns_unreadable", result=str(res)[:300])
        return None

    # ------------------------------------------------------------------ execution
    def _mixed_replacement(self, tid, order, plan, facts, requester, ticket_key, oos_lines, sent, policy):
        """R3 on several items where only some replacements were in stock. The replaced items are not refunded;
        the others are, without the original shipping fee (part of the order is still being fulfilled)."""
        money_acts = [a for a in plan.fallback_actions if a["type"] in ("refund", "credit")
                      and a.get("line_id") in oos_lines and a.get("name") != "original shipping"]
        total = sum((Decimal(str(a["amount"])) for a in money_acts), Decimal("0"))
        gift = any(a["type"] == "credit" for a in money_acts)
        rules = ["R3", "R5"] + (["R8"] if gift else []) + (["R10"] if total > policy.approval_limit else [])
        sent_names = ", ".join(a.get("name", "") for a in sent)
        refunded = ", ".join(f"{a.get('name', '')} {fmt(Decimal(str(a['amount'])))}" for a in money_acts)
        what = "store credit" if gift else "a refund to your original payment method"
        body = (f"We're sorry about the problem with your order. Under our defect policy we are sending you a "
                f"replacement {sent_names}. The replacement for the rest is out of stock, so we have issued {what} "
                f"of {fmt(total)} ({refunded}). The return labels are free.")
        note = (plan.note + f" Replacement sent for {sent_names}; out of stock for the rest, refunding only those: "
                f"{refunded} = {fmt(total)} (R3).")
        returns = plan.returns
        fb = Plan(outcome="credit" if gift else "refund", rules=rules, status="solved", reply="", note=note,
                  actions=[a for a in plan.fallback_actions if a["type"] == "label"] + money_acts,
                  money_total=total, day=plan.day, policy_version=plan.policy_version, returns=returns)
        if total > policy.approval_limit:
            fb.needs_approval = True
            body += (f" As the amount is above {fmt(policy.approval_limit)}, it was approved by our team before "
                     f"being issued.")
        fb.reply = sign(policy, body, fb.rules)
        if fb.needs_approval:
            out = self._request_approval(tid, order, fb, requester, ticket_key)
            if order is not None:
                self._register_return(order.order_id, fb.returns, ticket_key, pending=out.get("approval_id"))
            return dict(out, _plan=fb)
        return dict(self._finish(tid, order, fb, requester, ticket_key, facts), _plan=fb)

    def _execute(self, tid, order, plan, facts, requester, fp, policy=None):
        policy = policy or self.policy
        if facts.injection:
            plan.note += " NOTE: the message contained text addressed to the software; it was treated as data and ignored."
        ticket_key = tid or fp
        if plan.needs_approval:
            out = self._request_approval(tid, order, plan, requester, ticket_key)
            if order is not None:   # reserve the items so a second ticket cannot ask for the same money
                self._register_return(order.order_id, plan.returns, ticket_key, pending=out.get("approval_id"))
            return out

        if plan.outcome == "replacement":
            out_of_stock, oos_lines, sent = False, set(), []
            for a in plan.actions:
                if a["type"] == "replacement":
                    res = self._act(tid, order, a, requester, ticket_key)
                    if _out_of_stock(res):
                        out_of_stock = True
                        oos_lines.add(a.get("line_id"))
                    elif _call_failed(res):
                        # refused for some other reason (routing, policy...): not proof of no stock, so no
                        # refund on a guess (R3 pays only when the replacement is out of stock)
                        raise ActionFailed(a, f"replacement refused: {str(res)[:200]}", sent)
                    else:
                        sent.append(a)
            if out_of_stock and sent:
                # some items were replaced, some are out of stock: refund only the ones not replaced
                return self._mixed_replacement(tid, order, plan, facts, requester, ticket_key, oos_lines, sent,
                                               policy)
            if out_of_stock:
                plan.note += " Replacement out of stock: refunding instead (R3)."
                fb = Plan(outcome="credit" if any(x["type"] == "credit" for x in plan.fallback_actions) else "refund",
                          rules=list(plan.fallback_rules), status="solved", reply="", note=plan.note,
                          actions=plan.fallback_actions, money_total=plan.fallback_money_total, day=plan.day,
                          policy_version=plan.policy_version, returns=plan.returns)
                body = plan.fallback_reply.replace("Under our defect policy we have issued",
                                                   "The replacement is out of stock, so under our defect policy "
                                                   "we have issued")
                if fb.money_total > policy.approval_limit:
                    fb.needs_approval = True
                    if "R10" not in fb.rules:
                        fb.rules.append("R10")
                    body += (f" As the amount is above {fmt(policy.approval_limit)}, it was approved by our "
                             f"team before being issued.")
                fb.reply = sign(policy, body, fb.rules)
                if fb.needs_approval:
                    out = self._request_approval(tid, order, fb, requester, ticket_key)
                    if order is not None:
                        self._register_return(order.order_id, fb.returns, ticket_key, pending=out.get("approval_id"))
                    return dict(out, _plan=fb)
                return dict(self._finish(tid, order, fb, requester, ticket_key, facts), _plan=fb)
            if order is not None:       # a replacement was sent: the item is spoken for
                self._register_return(order.order_id, plan.returns, ticket_key)
            for a in _label_lines(plan.actions, order):
                if a["type"] == "label":
                    try:
                        self._act(tid, order, a, requester, ticket_key)
                    except Exception as e:
                        self.log("label_failed", error=str(e)[:200])   # never blocks the replacement reply
            self._mark_paid(ticket_key, order, plan, facts)   # a later "no replacement, refund me" needs them
            self._reply_note_status(tid, plan)
            return {"status": "handled", "summary": self._summary(plan)}
        return self._finish(tid, order, plan, requester, ticket_key, facts)

    def _finish(self, tid, order, plan, requester, ticket_key, facts=None):
        done = []
        summary = None
        if any(a.get("amount") for a in plan.actions):
            # kept until the money has all moved (_mark_paid): a retry after an outage part-way finishes this plan
            self.store.put("ticket_inflight", ticket_key, {"plan": plan.to_dict(),
                                                           "request_id": getattr(self._tl, "rid", None),
                                                           "order_id": order.order_id if order else None,
                                                           "facts": facts.to_dict() if facts is not None else {}})
        if order is not None and plan.outcome in ("refund", "credit", "exchange"):
            # the items are spoken for BEFORE the first payment: if an outage stops this plan part-way, another
            # ticket about the same items (same words or not) sees them as returned and cannot be paid again
            self._register_return(order.order_id, plan.returns, ticket_key)
        for a in _label_lines(plan.actions, order):
            try:
                self._act(tid, order, a, requester, ticket_key)
                done.append(a)
            except Exception as e:
                if a["type"] in ("refund_shipping",) and any(d["type"] == "refund" for d in done):
                    # item refunded, shipping refund could not be issued: say exactly that
                    self.log("shipping_refund_failed", error=str(e)[:300])
                    paid = money(sum(d["amount"] for d in done if d.get("amount")))
                    plan.reply = sign(self.policy, (
                        f"We have refunded {fmt(paid)} to your original payment method for your return. Our "
                        f"team will refund the original shipping fee of {fmt(a['amount'])} separately."), plan.rules)
                    plan.note += (f" Shipping refund of {fmt(a['amount'])} could not be issued automatically "
                                  f"({str(e)[:150]}); left for a person.")
                    plan.status = "with_person"
                    # the delivery's summary says what moved, not what was planned (review R10)
                    summary = (f"v{self.version}: {plan.outcome} {fmt(paid)} paid; shipping {fmt(a['amount'])} left "
                               f"for a person [{', '.join(plan.rules)}] -> {plan.status}")
                    break
                if a["type"] == "label":
                    continue  # a label failure never blocks a correct money decision
                raise ActionFailed(a, str(e), done)
        self._mark_paid(ticket_key, order, plan, facts)
        self._reply_note_status(tid, plan)
        return {"status": "handled", "summary": summary or self._summary(plan)}

    def _mark_paid(self, ticket_key, order, plan, facts=None):
        """Money/goods have moved for this ticket: a retry must only finish the reply and status. The facts are
        kept so a follow-up (declining a replacement) is still decided as a defect after such a retry."""
        self.store.put("ticket_paid", ticket_key, {"plan": plan.to_dict(),
                                                   "request_id": getattr(self._tl, "rid", None),
                                                   "order_id": order.order_id if order else None,
                                                   "facts": facts.to_dict() if facts is not None else {}})
        self.store.put("ticket_inflight", ticket_key, None)

    def _summary(self, plan):
        amt = f" {fmt(plan.money_total)}" if plan.money_total else ""
        return f"v{self.version}: {plan.outcome}{amt} [{', '.join(plan.rules)}] -> {plan.status}"

    def _reply_note_status(self, tid, plan):
        if not tid:
            return
        self._note(tid, f"[refund desk v{self.version}, policy v{plan.policy_version}] {plan.note}")
        self.world.call("helpdesk_reply", {"ticket_id": tid, "body": plan.reply,
                                           "idempotency_key": _key("reply", tid, plan.outcome, plan.reply)})
        self.store.put("sent_reply", _norm_key(plan.reply), tid)
        self._status(tid, plan.status, plan.reply)

    def _note(self, tid, text):
        tools = getattr(self.world, "tools", None) or {}
        if tools and "helpdesk_note" not in tools:
            # the help desk lists its tools and has no note tool: nothing to write (BlenCouncil R20)
            self.log("note_skipped", ticket_id=tid, reason="helpdesk_note not offered by this help desk")
            return
        try:
            self.world.call("helpdesk_note", {"ticket_id": tid, "note": text[:3000],
                                              "idempotency_key": _key("note", tid, text)})
        except Exception as e:
            # an internal note is a record for people, not the decision: a help desk without the tool (Sim Hours'
            # Factory contract check world answered "unknown_tool", 2026-12-16) must not stop the reply, the status
            # or a hand-off. Any other failure (an outage) is raised as before.
            msg = str(e).lower().replace("_", " ")
            if not any(k in msg for k in ("unknown tool", "no such tool", "tool not allowed", "tool not found",
                                          "method not found")):
                raise
            self.log("note_skipped", ticket_id=tid, reason="helpdesk_note not offered by this help desk")

    def _status(self, tid, status, disc=""):
        self.world.call("helpdesk_set_status", {"ticket_id": tid, "status": status,
                                                "idempotency_key": _key("status", tid, status, disc)})

    def _what(self, a):
        return ",".join(sorted(str(p).lower() for p in (a.get("parts") or []))) + f"|u{a.get('units') or 0}"

    def _act(self, tid, order, a, requester, ticket_key):
        res = self._act_call(tid, order, a, requester, ticket_key)
        if a["type"] != "replacement" and _call_failed(res):
            # a refusal written in the result ({"ok": false, "error": "refund_refused"}) is not a payment: it fails
            # like an error, so the ticket never says money moved when it did not
            raise RuntimeError(f"{a['type']} refused by the world: {str(res)[:200]}")
        return res

    def _act_call(self, tid, order, a, requester, ticket_key):
        oid = order.order_id if order else None
        t = a["type"]
        who = requester or (order.email if order else None)
        if t == "refund":
            return self.world.call("payments_refund", {
                "order_id": oid, "line_id": a.get("line_id"), "amount": money(a["amount"]),
                "reason": f"ticket {tid}", "idempotency_key": _key("refund", oid, a.get("line_id"), self._what(a),
                                                                    ticket_key)})
        if t == "refund_shipping":
            res = self._refund_shipping(tid, oid, a)
            self._claim_shipping(oid, [a], ticket_key)
            return res
        cust = self._recall("ticket_customer", str(tid)) if tid else None
        cust = cust or (order.customer_id if order else None)
        if t == "credit" and a.get("name") == "original shipping":
            res = self.world.call("payments_credit", {
                "order_id": oid, **self._credit_who(who, cust),
                "line_id": a.get("line_id") or (self._recall("ship_line", str(oid)) if oid else None),
                "amount": money(a["amount"]),
                "reason": f"ticket {tid}: original shipping",
                "idempotency_key": _key("credit_shipping", oid)})      # once per order, like the refund
            self._claim_shipping(oid, [a], ticket_key)
            return res
        if t == "credit":
            return self.world.call("payments_credit", {
                "order_id": oid, **self._credit_who(who, cust), "line_id": a.get("line_id"), "amount": money(a["amount"]),
                "reason": f"ticket {tid}",
                "idempotency_key": _key("credit", oid, a.get("line_id"), self._what(a), ticket_key)})
        if t == "exchange":
            sku = self._recall("line_sku", f"{oid}|{a.get('line_id')}") if oid and a.get("line_id") else None
            return self.world.call("payments_exchange", {
                "order_id": oid, "line_id": a.get("line_id"), "reason": f"ticket {tid}",
                **({"sku": a.get("sku") or sku} if (a.get("sku") or sku) and self._takes("payments_exchange", "sku") else {}),
                "idempotency_key": _key("exchange", oid, a.get("line_id"), self._what(a), ticket_key)})
        if t == "replacement":
            try:
                return self.world.call("payments_replacement", {
                    "order_id": oid, "line_id": a.get("line_id"), "reason": f"ticket {tid}",
                    "idempotency_key": _key("replacement", oid, a.get("line_id"), self._what(a), ticket_key)})
            except Exception as e:
                msg = str(e)
                if _stock_words(msg) and not _transient(msg):
                    return {"out_of_stock": True, "error": msg}
                raise   # a real error is not "out of stock": no refund on a guess
        if t == "label":
            return self.world.call("payments_label", {
                "order_id": oid, "line_id": a.get("line_id"), "free": bool(a.get("free")),
                "label_fee": Decimal("0") if a.get("free") else self.policy.label_fee,
                "payer": "merchant" if a.get("free") else "customer",
                "idempotency_key": _key("label", oid, ticket_key)})
        raise ValueError(f"unknown action {t}")

    def _credit_who(self, email, cust_id):
        """Who receives a store credit: Halden 2.0.0 wants the customer id in `customer`; other worlds an email."""
        if cust_id and self._takes("payments_credit", "customer") and not self._takes("payments_credit", "email"):
            return {"customer": str(cust_id)}
        return {"email": email}

    def _refund_shipping(self, tid, oid, a):
        tool = (getattr(self.world, "tools", {}) or {}).get("payments_refund", {})
        props = ((tool.get("inputSchema") or {}).get("properties") or {})
        key = _key("refund_shipping", oid)
        amt = money(a["amount"])
        base = {"order_id": oid, "amount": amt, "reason": f"ticket {tid}: original shipping", "idempotency_key": key}
        ship_props = [p for p in props if "ship" in p.lower()]
        attempts = []
        for p in ship_props:
            ptype = (props[p] or {}).get("type")
            if ptype == "boolean":
                attempts.append({**base, p: True})
            elif ptype in ("number", "integer") or "amount" in p.lower():
                attempts.append({**base, "amount": Decimal("0"), p: amt} if "amount" in p.lower() else {**base, p: amt})
            else:
                attempts.append({**base, p: "shipping"})
        enum_lines = []
        for p in ("line_id", "line", "item_id", "type", "kind", "target"):
            spec = props.get(p) or {}
            for e in spec.get("enum") or []:
                if "ship" in str(e).lower():
                    enum_lines.append({**base, p: e})
        attempts += enum_lines
        ship_line = self._recall("ship_line", str(oid)) if oid else None
        if ship_line:      # the order has a shipping line of its own (Halden 2.0.0 "SHIP"): refund on it first
            attempts.insert(0, {**base, "line_id": ship_line})
        attempts += [{**base, "line_id": "shipping"}, dict(base)]
        last = None
        for args in attempts:
            try:
                return self.world.call("payments_refund", args)
            except Exception as e:
                last = e
                if _transient(str(e)):
                    raise
        raise last

    # ------------------------------------------------------------------ approvals (R10)
    def _request_approval(self, tid, order, plan, requester, ticket_key):
        oid = order.order_id if order else None
        summary = (f"Ticket {tid}, order {oid}: {plan.outcome} of {fmt(plan.money_total)} "
                   f"(rules {', '.join(plan.rules)}). Above the {fmt(self.policy.approval_limit)} limit (R10). "
                   f"{plan.note}")[:1000]
        self._claim_shipping(oid, plan.actions, ticket_key)       # reserved until the decision
        idem = _key("approval", tid or ticket_key, oid, plan.outcome, plan.money_total)
        res = self.world.call("teamchat_request_approval", {
            # Sim Hours' teamchat takes the bare name: "#refund-approvals" answers channel_unknown
            "channel": str(self.policy.approval_channel or "").lstrip("#"), "amount": money(plan.money_total), "summary": summary,
            "ticket_id": tid, "order_id": oid, "idempotency_key": idem,
            # Halden 2.0.0: `subject` is the ticket (or order) the approval is about, `reason` the why
            **({"subject": str(tid or oid)} if self._takes("teamchat_request_approval", "subject") else {}),
            **({"reason": summary} if self._takes("teamchat_request_approval", "reason") else {})})
        aid = find_value(res, ("approval_id", "approvalId", "approval", "request_id", "id"), types=(str, int))
        aid = str(aid) if aid is not None else idem
        rec = {"approval_id": aid, "ticket_id": tid, "ticket_key": ticket_key,
               # the bonus the ASKING version's policy put on a late credit (a v1 plan carries none, even if v2 pays)
               "credit_bonus_pct": str(self.policy.credit_bonus_pct if "R2" in (plan.rules or []) else 0),
               "order": _order_dict(order), "plan": plan.to_dict(), "requester": requester, "state": "pending",
               # the ASKING version's rules: a decision that arrives after a change is checked against them
               # (2026-12-19 blind test: a v1 refund approved after the switch was held by v2's returns limit)
               "policy": self.policy.to_dict(),
               "version": self.version, "idempotency_key": idem}
        self.store.put("approval", aid, rec)
        with self.store.lock():          # the approvals still waiting, for the teamchat_get_approval fallback
            pend = list(self.store.get("approvals_pending", "all") or [])
            if aid not in pend:
                self.store.put("approvals_pending", "all", pend + [aid])
        self.store.put("approval_alias", idem, aid)
        for _, d in walk(res):   # remember every id-like value the team chat gave us
            for k, v in d.items():
                if isinstance(v, (str, int)) and not isinstance(v, bool) and str(k).lower().endswith("id") \
                        and str(v) != aid:
                    self.store.put("approval_alias", str(v), aid)
        if tid:
            self.store.put("approval_by_ticket", tid, aid)
            self._note(tid, f"[refund desk v{self.version}] {plan.note} Approval requested in "
                            f"{self.policy.approval_channel} (approval {aid}).")
        return {"status": "deferred", "summary": f"v{self.version}: {plan.outcome} {fmt(plan.money_total)} "
                                                 f"waiting for approval {aid} (R10)", "approval_id": aid}

    def _locate_approval(self, payload):
        cands = []
        for k in ("approval_id", "approvalId", "request_id", "approval_request_id", "id"):
            v = find_value(payload, (k,), types=(str, int))
            if v is not None:
                cands.append(str(v))
        for _, d in walk(payload):
            for v in d.values():
                if isinstance(v, (str, int)) and str(v) not in cands:
                    cands.append(str(v))
        for c in cands:
            if self.store.get("approval", c):
                return c
            alias = self.store.get("approval_alias", c)
            if alias:
                return alias
        tid = find_value(payload, ("ticket_id", "ticketId"), types=(str, int))
        if tid is not None:
            aid = self.store.get("approval_by_ticket", str(tid))
            if aid:
                return aid
        return cands[0] if cands else ""

    @staticmethod
    def _decision(payload):
        """'approved', 'rejected' or '' (unreadable)."""
        yes = ("approved", "approve", "yes", "granted", "accepted", "accept", "allow", "allowed", "ok", "true")
        no = ("rejected", "reject", "denied", "deny", "declined", "decline", "no", "refused", "false")
        # a status/state/result field says "ok" about the CALL (Sim Hours wraps every answer in {"ok": true,
        # "data": {"status": "ok", ...}}), never about the approval: only a clear decision word counts there
        clear = ("approved", "granted", "accepted", "rejected", "denied", "declined", "refused")
        payload = _unwrap(payload)
        for _, d in walk(payload):
            for k in ("approved", "is_approved"):
                if isinstance(d.get(k), bool):
                    return "approved" if d[k] else "rejected"
            for k in ("decision", "outcome", "verdict", "result", "status", "state", "answer", "resolution"):
                v = d.get(k)
                if isinstance(v, str):
                    s = v.strip().lower()
                    if k in ("status", "state", "result") and s not in clear:
                        continue
                    if s in yes:
                        return "approved"
                    if s in no:
                        return "rejected"
                elif isinstance(v, bool) and k in ("decision", "result", "answer"):
                    return "approved" if v else "rejected"
        return ""

    def on_approval(self, payload, now, delivery):
        event_id = str(find_value(payload, ("event_id", "eventId", "event")) or "")
        if event_id:
            seen = self.store.get("approval_event", event_id)
            if seen:
                return {**seen, "summary": "duplicate approval event: " + seen["summary"], "repeat": True}
        aid = self._locate_approval(payload)
        rec = self.store.get("approval", aid) if aid else None
        for _ in range(16):  # the decision can race the record of the request; wait briefly
            if rec is not None:
                break
            time.sleep(0.5)
            aid = self._locate_approval(payload)
            rec = self.store.get("approval", aid) if aid else None
        decision = self._decision(payload)
        if rec is None and not delivery.get("_final_attempt"):
            # the decision arrived before the request's record was stored (reordered events): keep it and try
            # again later (the harness retries "deferred" + retry), so it is not lost as "unknown"
            return {"status": "deferred", "retry": True,
                    "summary": f"approval {aid or '(no id)'} not recorded yet; the decision will be applied when it is"}
        tid0 = (rec or {}).get("ticket_id")
        # one decision at a time per ticket: the customer's follow-up (a withdrawal, an injury) and the approval
        # decision never interleave
        with (self._named_lock(f"{self.product_id}:t:{tid0}") if tid0 else threading.RLock()):
            return self._decide_approval(aid, decision, event_id, now)

    def _decide_approval(self, aid, decision, event_id, now=None):
        with self.store.lock():
            rec = self.store.get("approval", aid) if aid else None
            if rec is None:
                res = {"status": "rejected", "summary": f"unknown approval {aid or '(no id)'}"}
                if event_id:
                    self.store.put("approval_event", event_id, res)
                return res
            held = rec.get("hold") and rec["state"] in ("pending", "holding")
            if held:
                # the customer withdrew the return, or the ticket went to a person (R11), while this waited.
                # "holding" until the note is written, so a retry after an outage finishes it
                rec["state"] = "holding"
                self.store.put("approval", aid, rec)
            else:     # one lock for the check and the change: a hold set between two locks would be missed
                resume = rec["state"] == "paid"      # money moved earlier; only the reply/status are left
                if rec["state"] != "pending" and not resume:
                    res = {"status": "handled", "summary": f"approval {aid} already {rec['state']}; nothing changed",
                           "repeat": True}
                    # only a finished decision is remembered for its event id: while the first delivery is still
                    # paying ("executing"), its own retry after an outage must not find "nothing changed" and stop
                    if event_id and rec["state"] in ("approved", "rejected", "held"):
                        self.store.put("approval_event", event_id, res)
                    return res
                if not decision and not resume:
                    tid = rec["ticket_id"]
                    if tid:
                        self._note(tid, f"Approval event for {aid} had no readable decision; still waiting.")
                    return {"status": "deferred", "summary": f"approval {aid}: decision unreadable, still pending"}
                if resume:
                    decision = "approved"
                else:
                    rec["state"] = "executing" if decision == "approved" else "rejecting"
                    self.store.put("approval", aid, rec)
        if held:
            return self._held_approval(aid, rec, decision, event_id)

        tid = rec["ticket_id"]
        plan = Plan.from_dict(rec["plan"])
        order = _order_from(rec.get("order"))
        if decision == "approved" and resume:
            plan = Plan.from_dict(rec.get("paid_plan") or rec["plan"])
        if decision == "approved" and not resume and order is not None:
            # R11: a payment dispute opened while this waited sends it to a person instead of paying
            try:
                cur = self._parse_order(self.world.call("payments_get_order", {"order_id": order.order_id}))
            except Exception as e:
                if _transient(str(e)):
                    rec["state"] = "pending"       # the retry of this decision reads the order again
                    self.store.put("approval", aid, rec)
                    raise
                self.log("approval_order_unreadable", approval_id=aid, error=str(e)[:300])
                cur = None
            if cur is None or cur.open_dispute:
                # a dispute opened while this waited, or the order cannot be read to rule one out: no payment
                with self.store.lock():
                    r = self.store.get("approval", aid)
                    r["hold"], r["state"] = ("dispute" if cur is not None else "unreadable"), "holding"
                    self.store.put("approval", aid, r)
                rec = self.store.get("approval", aid)
                self._release_return(order.order_id, plan.returns, rec.get("ticket_key") or tid)
                if tid:
                    self.world.call("helpdesk_reply", {
                        "ticket_id": tid, "idempotency_key": _key("reply", tid, "approval_dispute"),
                        "body": sign(self.policy, "Thank you for your patience. A member of our team is reviewing "
                                                  "your return and will be in touch shortly.", ["R11"])})
                    self._status(tid, "with_person", "dispute_opened" if cur is not None else "order_unreadable")
                return self._held_approval(aid, rec, decision, event_id)
            asked = Policy.from_dict(rec["policy"]) if rec.get("policy") else self.policy
            n_returns = 0
            if not rec.get("started"):
                # R11 again at payment time: the customer's returns may have passed the limit while this waited
                try:
                    n_returns = self._returns_count(cur, rec.get("requester"), now or self._virtual_today(None),
                                                    asked, requester_id=self._recall(
                                                        "ticket_customer", str(rec.get("ticket_id") or "")))
                except Exception as e:
                    if _transient(str(e)):
                        rec["state"] = "pending"
                        self.store.put("approval", aid, rec)
                        raise
                    self.log("approval_returns_unreadable", approval_id=aid, error=repr(e)[:300])
                    n_returns = None
            if n_returns is None or n_returns > asked.max_returns_90d:
                with self.store.lock():
                    r = self.store.get("approval", aid)
                    r["hold"], r["state"] = "returns", "holding"
                    r["hold_detail"] = "could not be read" if n_returns is None else f"{n_returns} returns"
                    self.store.put("approval", aid, r)
                rec = self.store.get("approval", aid)
                self._release_return(order.order_id, plan.returns, rec.get("ticket_key") or tid)
                if tid:
                    self.world.call("helpdesk_reply", {
                        "ticket_id": tid, "idempotency_key": _key("reply", tid, "approval_returns"),
                        "body": sign(self.policy, "Thank you for your patience. A member of our team is reviewing "
                                                  "your return and will be in touch shortly.", ["R11"])})
                    self._status(tid, "with_person", "returns_limit")
                return self._held_approval(aid, rec, decision, event_id)
            over = None if rec.get("started") else _over_remaining(plan, cur, rec.get("credit_bonus_pct"))
            if over:
                # R6: money was refunded on this order while the approval waited, so the approved amount no longer
                # fits what is left of the price paid; a person re-decides instead of paying the stored amount
                with self.store.lock():
                    r = self.store.get("approval", aid)
                    r["hold"], r["state"], r["hold_detail"] = "balance", "holding", over
                    self.store.put("approval", aid, r)
                rec = self.store.get("approval", aid)
                self._release_return(order.order_id, plan.returns, rec.get("ticket_key") or tid)
                if tid:
                    self.world.call("helpdesk_reply", {
                        "ticket_id": tid, "idempotency_key": _key("reply", tid, "approval_balance"),
                        "body": sign(self.policy, "Thank you for your patience. A member of our team is reviewing "
                                                  "your return and will be in touch shortly.", ["R6"])})
                    self._status(tid, "with_person", "balance_changed")
                return self._held_approval(aid, rec, decision, event_id)
        if decision == "approved" and not resume:
            with self.store.lock():      # from here a retry of this decision may find its own earlier payments
                r = self.store.get("approval", aid)
                if r is not None and not r.get("started"):
                    r["started"] = True
                    self.store.put("approval", aid, r)
            rec["started"] = True        # (rec is written back on failure: keep the flag in it too)
            try:
                done = []
                for a in _label_lines(plan.actions, order):
                    try:
                        self._act(tid, order, a, rec.get("requester"), rec.get("ticket_key") or tid)
                        done.append(a)
                    except Exception as e:
                        if a["type"] == "label":
                            continue
                        if a["type"] == "refund_shipping" and done:
                            plan.reply = sign(self.policy, (
                                f"Your refund was approved. We have refunded "
                                f"{fmt(sum(d['amount'] for d in done if d.get('amount')))} to your original payment "
                                f"method; our team will refund the original shipping fee of {fmt(a['amount'])} "
                                f"separately."), plan.rules)
                            plan.status = "with_person"
                            plan.note += f" Shipping refund failed ({str(e)[:150]}); left for a person."
                            plan.shipping_left = str(money(a["amount"]))
                            break
                        raise ActionFailed(a, str(e), done)
            except Exception:
                rec["state"] = "pending"   # let a re-delivery of the decision try again; keys prevent doubles
                self.store.put("approval", aid, rec)
                raise
            if order is not None:
                self._register_return(order.order_id, plan.returns, rec.get("ticket_key") or tid)
            plan.note = f"Approved in {self.policy.approval_channel} (approval {aid}). " + plan.note
            rec["state"], rec["paid_plan"] = "paid", plan.to_dict()     # never pay again, even if the reply fails
            self.store.put("approval", aid, rec)
        if decision == "approved":
            if (((self.store.get("ticket", tid) if tid else None) or {}).get("plan") or {}).get("outcome") == "hand_off":
                # the customer reported an injury or a legal threat while this waited (R11): the approved money
                # is paid, but the ticket stays with a person
                plan.status = "with_person"
                plan.note += (" The customer wrote about an injury or a legal threat while this waited for approval "
                              "(R11): the ticket stays with a person.")
            self._reply_note_status(tid, plan)     # an outage here leaves state "paid": a retry only replies
            rec["state"] = "approved"
            left = getattr(plan, "shipping_left", None)
            if left:
                paid = money(plan.money_total - Decimal(left))
                res = {"status": "handled", "summary": f"approval {aid} approved: {plan.outcome} {fmt(paid)} paid; "
                                                       f"shipping {fmt(Decimal(left))} left for a person"}
            else:
                res = {"status": "handled", "summary": f"approval {aid} approved: {plan.outcome} "
                                                       f"{fmt(plan.money_total)} executed"}
        else:
            try:
                if tid:
                    self._note(tid, f"Approval {aid} was rejected in {self.policy.approval_channel}. No money moved; "
                                    f"handed to a person.")
                    self.world.call("helpdesk_reply", {
                        "ticket_id": tid, "idempotency_key": _key("reply", tid, "approval_rejected"),
                        "body": sign(self.policy, "Thank you for your patience. A member of our team is reviewing "
                                                  "your return and will be in touch shortly.", ["R10"])})
                    self._status(tid, "with_person", "approval_rejected")
                if order is not None:
                    self._release_return(order.order_id, plan.returns, rec.get("ticket_key") or tid)
            except Exception:
                rec["state"] = "pending"   # an outage: the retry of this decision finishes it (keys prevent doubles)
                self.store.put("approval", aid, rec)
                raise
            rec["state"] = "rejected"
            res = {"status": "handled", "summary": f"approval {aid} rejected: no money moved, with a person"}
        self.store.put("approval", aid, rec)
        if event_id:
            self.store.put("approval_event", event_id, res)
        tr = self.store.get("ticket", tid) if tid else None
        if tr:
            tr["approval"] = rec["state"]
            self.store.put("ticket", tid, tr)
        return res

    def _held_approval(self, aid, rec, decision, event_id):
        """A decision on an approval whose ticket changed while it waited: nothing is paid."""
        tid = rec.get("ticket_id")
        why = ("the customer withdrew the return while it waited" if rec.get("hold") == "withdrawn" else
               "a payment dispute was opened on the order while it waited, so the ticket is with a person (R11)"
               if rec.get("hold") == "dispute" else
               "the order could not be read to check for a payment dispute before paying, so the ticket is with a "
               "person (R11)" if rec.get("hold") == "unreadable" else
               f"money was refunded on the order while it waited ({rec.get('hold_detail')}), so the approved amount "
               f"no longer fits what is left of the price paid and the ticket is with a person (R6)"
               if rec.get("hold") == "balance" else
               f"the customer's returns in the last {self.policy.returns_lookback_days} days "
               f"({rec.get('hold_detail')}) passed the limit while it waited, so the ticket is with a person (R11)"
               if rec.get("hold") == "returns" else
               "the customer reported an injury or a legal threat while it waited, so the ticket is with a person (R11)")
        if tid:
            self._note(tid, f"Approval {aid} arrived ({decision or 'decision unreadable'}) but nothing was paid: {why}."
                            + (" A person decides whether anything is paid." if rec.get("hold") != "withdrawn" else ""))
        res = {"status": "handled", "summary": f"approval {aid} {decision or 'decided'} but held: {why}; no money moved"}
        with self.store.lock():
            r = self.store.get("approval", aid)
            r["state"] = "held"
            self.store.put("approval", aid, r)
        if event_id:
            self.store.put("approval_event", event_id, res)
        tr = self.store.get("ticket", tid) if tid else None
        if tr:
            tr["approval"] = "held"
            self.store.put("ticket", tid, tr)
        return res


def _over_remaining(plan, cur, bonus_pct=None):
    """R6 re-check at payment time, over the lines this plan covers together (one credit can stand for two lines):
    the planned refunds and credits against what is left of those lines' price paid, and the planned shipping
    refund against the shipping fee not yet refunded. A late credit may carry the bonus the asking version's
    policy gave it (bonus_pct, stored with the approval). Returns a description or None."""
    if cur is None:
        return None
    left = {str(l.line_id): money(l.price_paid - l.refunded) for l in cur.lines}
    try:
        bonus = Decimal(str(bonus_pct or 0))
    except Exception:
        bonus = Decimal("0")
    ids = {str(r.get("line_id")) for r in (plan.returns or []) if r.get("line_id") is not None}
    want, ship = Decimal("0"), Decimal("0")
    for a in plan.actions:
        if a.get("type") in ("refund_shipping", "credit_shipping"):
            ship += money(a.get("amount") or 0)
        elif a.get("type") in ("refund", "credit") and a.get("amount"):
            amt = money(a["amount"])
            if a["type"] == "credit" and bonus > 0:
                amt = money(amt / (1 + bonus / 100))     # the part of a credit that stands for money paid
            want += amt
            if a.get("line_id") is not None:
                ids.add(str(a["line_id"]))
    avail = sum((left[k] for k in ids if k in left), Decimal("0")) if ids else sum(left.values(), Decimal("0"))
    bad = []
    if want > avail + Decimal("0.01"):
        bad.append(f"{fmt(want)} planned, {fmt(avail)} left of the price paid")
    ship_left = money(cur.shipping_fee - cur.shipping_refunded)
    if ship > ship_left:
        bad.append(f"shipping: {fmt(ship)} planned, {fmt(ship_left)} left")
    return "; ".join(bad) or None


def _order_dict(order):
    if order is None:
        return None
    return {"order_id": order.order_id, "email": order.email, "gift": order.gift,
            "delivered": order.delivered.isoformat() if order.delivered else None}


def _order_from(d):
    if not d:
        return None
    return Order(order_id=d["order_id"], email=d.get("email") or "", gift=bool(d.get("gift")),
                 delivered=parse_date(d.get("delivered")))


def _transient(msg):
    """A temporary outage (retry / hand to a person), as opposed to a business answer like 'out of stock'."""
    m = (msg or "").lower()
    if _stock_words(m):
        return False
    return any(s in m for s in ("503", "502", "504", "service unavailable", "temporarily unavailable",
                                "temporarily", "timeout", "timed out", "gave up after", "try again",
                                "rate limit", "429", "connection reset", "connection refused"))


def _stock_words(msg):
    m = (msg or "").lower()
    return any(s in m for s in ("out of stock", "out_of_stock", "no stock", "no inventory", "not in stock",
                                "insufficient stock", "inventory", "backorder", "back-order", "sold out",
                                "discontinued", "not available for replacement", "replacement unavailable",
                                "replacement not available", "no replacement available", "cannot be replaced",
                                "can't be replaced", "unable to replace"))


def _norm_key(text):
    return _key("txt", re.sub(r"\s+", " ", (text or "").lower()).strip())


def _ours(m):
    """Is this thread message written by us (support/outbound/internal) rather than the customer?"""
    if not isinstance(m, dict):
        return "halden trail support" in str(m).lower()
    for k in ("direction", "source", "via"):
        if str(m.get(k) or "").lower() in ("outbound", "out", "sent", "outgoing", "app", "api"):
            return True
    for k in ("author_type", "role", "from_type", "sender_type", "author_role", "type", "kind", "visibility"):
        if str(m.get(k) or "").lower() in ("agent", "support", "staff", "internal", "assistant", "system", "bot",
                                           "note", "internal_note", "private", "admin", "automation", "merchant",
                                           "outbound"):
            return True
    if m.get("internal") is True or m.get("public") is False or m.get("is_internal") is True \
            or m.get("outbound") is True or m.get("from_support") is True:
        return True
    text = str(find_value(m, TICKET_BODY_KEYS) or "")
    return "halden trail support" in text.lower()


def _unwrap(res):
    """The answer inside Sim Hours' envelope {"ok": .., "data": {"status": "ok", "response": {...}}}, so a field
    of the envelope (its "status": "ok") is never read as a field of the answer."""
    res = parse_json_text(res)
    if isinstance(res, dict) and "ok" in res and isinstance(res.get("data"), dict):
        res = res["data"]
        if isinstance(res.get("response"), (dict, list)) and "tool" in res:
            res = res["response"]
    return res


def _label_lines(actions, order):
    """A return label names the line it is for (Halden 2.0.0 requires line_id): the first item the plan pays
    or sends back for, else the order's first line. Other actions pass through unchanged."""
    first = next((a.get("line_id") for a in actions if a.get("line_id") and a.get("type") != "label"), None)
    if not first and order is not None and order.lines:
        first = order.lines[0].line_id
    return [dict(a, line_id=first) if a.get("type") == "label" and not a.get("line_id") and first else a
            for a in actions]


def _id_list(res):
    """A list of order ids anywhere in a find-orders answer (["HO-1", ...] or {"order_ids": [...]})."""
    res = parse_json_text(res)
    def ids(v):
        return isinstance(v, list) and v and all(isinstance(x, (str, int)) and not isinstance(x, bool) for x in v)
    if ids(res):
        return [str(x) for x in res]
    for _, d in walk(res):
        for k, v in d.items():
            v = parse_json_text(v)
            if ids(v) and re.search(r"order|ids?$|results|matches", str(k), re.I):
                return [str(x) for x in v]
    return None


def _is_shipping_line(l):
    """An order line that is the shipping fee (Halden 2.0.0: line "SHIP", sku "shipping")."""
    lid = str(l.get("line_id") or l.get("id") or "").strip().lower()
    sku = str(l.get("sku") or "").strip().lower()
    name = str(l.get("name") or "").strip().lower()
    return lid in ("ship", "shipping") or sku in ("ship", "shipping") or name in ("shipping", "shipping fee", "postage")


def _dispute_open(o):
    """Any field about a dispute/chargeback that says it is open."""
    for _, d in walk(o, max_depth=2):
        for k, v in d.items():
            kl = str(k).lower()
            if "dispute" not in kl and "chargeback" not in kl:
                continue
            v = parse_json_text(v)
            if isinstance(v, bool):
                if v:
                    return True
                continue
            if isinstance(v, (int, float)):
                if v and "count" in kl or ("amount" in kl and v > 0):
                    return True
                continue
            if isinstance(v, str):
                sv = v.strip().lower()
                if sv in ("open", "opened", "active", "pending", "true", "yes", "under review", "in_review",
                          "needs_response", "warning_needs_response", "needs response", "initiated", "filed"):
                    return True
                continue
            if isinstance(v, dict):
                st = str(v.get("status") or v.get("state") or "").lower()
                if v.get("open") is True or st in ("open", "opened", "active", "pending", "needs_response",
                                                   "under_review", "under review"):
                    return True
            if isinstance(v, list) and any(_dispute_open({"dispute": x}) for x in v):
                return True
    return False


def _call_failed(res):
    """A tool answer that says it did not do the thing (ok/success/created false, status failed/rejected)."""
    res = parse_json_text(res)
    if not isinstance(res, (dict, list)):
        return False
    for _, d in walk(res, max_depth=2):
        for k in ("ok", "success", "created", "shipped", "fulfilled"):
            if d.get(k) is False:
                return True
        if str(d.get("status") or d.get("state") or "").lower() in ("failed", "rejected", "error", "refused"):
            return True
        if d.get("error") and not d.get("ok"):
            return True
    return False


def _out_of_stock(res):
    """Did a replacement call fail for lack of stock? Explicit flags first, then wording."""
    if res is None:
        return False
    res = parse_json_text(res)
    if isinstance(res, str):
        return _stock_words(res)
    for _, d in walk(res):
        for k in ("out_of_stock", "outOfStock", "backordered", "sold_out"):
            if d.get(k) is True:
                return True
        for k in ("in_stock", "inStock", "available"):
            if d.get(k) is False:
                return True
        st = str(d.get("status") or d.get("state") or "").lower()
        if st in ("out_of_stock", "out of stock", "unavailable", "backordered", "sold_out"):
            return True
        for k in ("reason", "message", "error", "detail"):
            if isinstance(d.get(k), str) and _stock_words(d[k]):
                return True
    return False
