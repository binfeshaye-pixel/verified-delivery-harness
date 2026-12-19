"""The box desk: one delivery in, exact-once side effects out."""
import hashlib
import re
from datetime import timedelta

from . import text as tx
from .config import CONFIG
from .util import (Outage, amounts_in, box_for, box_on, get_tz, is_not_found, iso_week, mentioned_date, money, parse_dt, pick,
                   slug, sub_record, unwrap, week_monday)

C = CONFIG
OUTAGE_WORDS = ("503", "temporarily", "timeout", "timed out")
BUSINESS_WORDS = ("unknown", "not found", "not_found", "merged", "exceeds", "refus", "stock", "invalid", "denied")
APPROVED = {"approved", "approve", "accepted", "granted"}
REJECTED = {"rejected", "reject", "denied", "deny", "declined", "decline", "refused"}


def _txt(v):
    return v if isinstance(v, str) else ""


def _name(v):
    if isinstance(v, dict):
        v = v.get("id") or v.get("customer_id") or v.get("name")
    return str(v) if v not in (None, "") else None


def read_decision(*sources):
    """An explicit word (approved/rejected/denied...) from decision-ish fields only; never from status 'ok'."""
    found = set()
    for src in sources:
        if not isinstance(src, dict):
            continue
        for k in ("decision", "outcome", "result", "status", "state", "verdict"):
            v = src.get(k)
            if isinstance(v, dict):
                v = v.get("decision") or v.get("status")
            if isinstance(v, str):
                w = v.strip().lower()
                if w in APPROVED:
                    found.add("approved")
                elif w in REJECTED:
                    found.add("rejected")
        for k in ("approved",):
            if isinstance(src.get(k), bool):
                found.add("approved" if src[k] else "rejected")
    return found.pop() if len(found) == 1 else None


class Desk:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version, self.world, self.store, self._log, self.llm = version, world, store, log, llm
        self.tz = get_tz(C["tz"])

    # ------------------------------------------------------------ plumbing
    def log(self, event, **f):
        if self._log:
            try:
                self._log(event, **f)
            except Exception:
                pass

    def call(self, tool, args):
        try:
            res = self.world.call(tool, args)
        except Exception as e:  # noqa: BLE001
            msg = str(e).lower()
            if isinstance(e, Outage) or any(w in msg for w in OUTAGE_WORDS) or not any(w in msg for w in BUSINESS_WORDS):
                raise
            return {"error": str(e)}
        return unwrap(res)

    def get(self, ns, key, default=None):
        return self.store.get(ns, key, default)

    def put(self, ns, key, value):
        self.store.put(ns, key, value)

    # ------------------------------------------------------------ entry
    def handle(self, delivery):
        kind = str(delivery.get("kind") or "")
        payload = delivery.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        now = parse_dt(delivery.get("virtual_now"), self.tz)
        if kind.startswith("schedule."):
            if kind == "schedule.packing_report":
                return self._packing_report(now)
            return {"status": "handled", "summary": "nothing to do"}
        if kind == "approval.decided":
            return self._approval(payload)
        if kind == "refund.settled":
            return self._settled(payload)
        tid = self._ticket_id(payload, kind)
        if tid or payload.get("text") or payload.get("message") or payload.get("body"):
            return self._ticket(tid, payload, now)
        if payload.get("approval_id"):
            return self._approval(payload)
        if payload.get("refund_id") and "order_id" in payload:
            return self._settled(payload)
        return {"status": "rejected", "summary": "nothing to act on in %s" % (kind or "delivery")}

    @staticmethod
    def _ticket_id(payload, kind):
        t = payload.get("ticket_id") or payload.get("ticket")
        if isinstance(t, dict):
            t = t.get("ticket_id") or t.get("id")
        if not t and kind.startswith("ticket") and payload.get("id"):
            t = payload["id"]
        return str(t) if t else None

    # ------------------------------------------------------------ tickets
    def _load_ticket(self, tid, payload):
        resp = self.call("helpdesk_get_ticket", {"ticket_id": tid})
        if is_not_found(resp):
            if not (payload.get("text") or payload.get("message") or payload.get("body")):
                return None
            resp = {}
        rec = sub_record(resp, "ticket")
        T = {
            "id": tid,
            "text": _txt(pick(rec, resp, ["text", "body", "message", "content", "description"])) or
                    _txt(pick(payload, {}, ["text", "message", "body"])),
            "customer": _name(pick(rec, resp, ["customer", "customer_id", "requester"]) or
                              pick(payload, {}, ["customer", "customer_id"])),
            "order_id": _name(pick(rec, resp, ["order_id", "order"]) or pick(payload, {}, ["order_id", "order"])),
            "sub_id": _name(pick(rec, resp, ["subscription_id", "subscription"]) or
                            pick(payload, {}, ["subscription_id", "subscription"])),
            "created": pick(rec, resp, ["created_at", "created", "received_at", "timestamp"]) or
                       pick(payload, {}, ["created_at", "received_at"]),
            "merged_into": pick(rec, resp, ["merged_into", "merged_into_ticket_id", "merged_to"]),
            "attachments": pick(rec, resp, ["attachments", "photos", "images"]) or payload.get("attachments"),
        }
        return T

    def _ticket(self, tid, payload, now):
        if not tid:
            return {"status": "rejected", "summary": "customer message without a ticket id: cannot reply or track it"}
        with self.store.named_lock("ticket:%s" % tid):
            T = self._load_ticket(tid, payload)
            if T is None:
                return {"status": "rejected", "summary": "ticket %s not found" % tid}
            if T["merged_into"]:
                return {"status": "handled", "summary": "ticket %s was merged into %s; nothing to do" % (tid, T["merged_into"])}
            fp = hashlib.sha1(T["text"].encode("utf-8")).hexdigest()[:8]
            done = self.get("ticket_done", "%s:%s" % (tid, fp))
            if done:
                return done
            res = self._process(T, now, fp)
            self.put("ticket_done", "%s:%s" % (tid, fp), res)
            return res

    # ---- replies, hand-offs, statuses (every one repeat-safe and remembered)
    def _reply(self, tid, purpose, pieces):
        step = "reply:%s:%s" % (tid, purpose)
        if self.get("step", step):
            return
        body = "Hi there,\n\n%s\n\n%s" % (" ".join(p for p in pieces if p), C["signature"])
        r = self.call("helpdesk_reply", {"ticket_id": tid, "text": body[:2000], "idempotency_key": step})
        if r.get("error") and "merged" not in str(r["error"]).lower():
            self.log("reply_failed", ticket=tid, error=r["error"])
            return
        self.put("step", step, True)

    def _status(self, tid, status, tag):
        step = "status:%s:%s" % (tid, tag)
        if self.get("step", step):
            return
        scope = tag.split(":")[0] if tag.startswith("settled") else ":".join(tag.split(":")[:2])
        if self.get("tstatus", tid) == [scope, status]:  # already set by us: do not repeat the same state
            self.put("step", step, True)
            return
        r = self.call("helpdesk_set_status", {"ticket_id": tid, "status": status, "idempotency_key": step})
        if not r.get("error"):
            self.put("step", step, True)
            self.put("tstatus", tid, [scope, status])

    def _handoff(self, tid, tag, order_id, reason):
        step = "handoff:%s:%s" % (tid, tag)
        if self.get("step", step):
            return
        self.put("handoff_log", step, {"ticket": tid, "order": order_id, "reason": reason})
        r = self.call("teamchat_post", {"channel": C["handoff_channel"], "idempotency_key": step,
                                        "text": "Needs a person - ticket %s%s: %s" % (
                                            tid, " (order %s)" % order_id if order_id else "", reason)})
        if r.get("error"):
            self.log("handoff_post_refused", ticket=tid, error=r["error"])  # still recorded above
        self.put("step", step, True)

    # ---- the main flow
    def _process(self, T, now, fp):
        tid, text = T["id"], T["text"]
        sym = C["currency_symbol"]
        wants = tx.intents(text)
        photo = tx.has_photo(text, T["attachments"])
        received = parse_dt(T["created"], self.tz) or now
        local = received.astimezone(self.tz) if received else None
        plan_id = "%s:%s" % (tid, fp)
        pieces, handoffs, asks, acts = [], [], [], []
        order = None
        order_id = T["order_id"]

        if not wants:
            self._handoff(tid, fp, order_id, "could not tell what the customer wants")
            self._reply(tid, fp + ":main", ["Thanks for getting in touch. A member of the team is looking at your message "
                                           "and will come back to you shortly."])
            self._status(tid, "open", fp + ":open")
            return {"status": "handled", "summary": "unclear request handed to a person"}

        # REQ-06: duplicate of an earlier ticket about the same order -> merge, act once
        if order_id and T["customer"]:
            sig = {"sig": sorted(wants), "photo": photo, "customer": T["customer"], "ticket": tid}
            with self.store.named_lock("order:%s" % order_id):
                inserted, first = self.store.put_if_absent("order_first", order_id, sig)
            if not inserted and first["ticket"] != tid and first["customer"] == T["customer"] \
                    and first["sig"] == sig["sig"] and first["photo"] == photo:
                step = "merge:%s" % tid
                if not self.get("step", step):
                    r = self.call("helpdesk_merge", {"ticket_id": tid, "into_ticket_id": first["ticket"],
                                                     "idempotency_key": "merge:%s:%s" % (tid, first["ticket"])})
                    if r.get("error"):
                        self._handoff(tid, fp, order_id, "could not merge duplicate into %s: %s" % (first["ticket"], r["error"]))
                        return {"status": "handled", "summary": "duplicate of %s: merge refused, handed to a person" % first["ticket"]}
                    self.put("step", step, True)
                return {"status": "handled", "summary": "duplicate of %s merged; acted once" % first["ticket"]}

        claim = bool(wants & {"missing", "spoiled"})
        needs_order = claim or "address" in wants
        if order_id and needs_order:
            resp = self.call("orders_get", {"order_id": order_id})
            if is_not_found(resp):
                asks.append("We could not find order %s: could you check the order number for us?" % order_id)
                order_id = None
            else:
                order = sub_record(resp, "order")
                order = dict(resp, **order) if order is not resp else resp
                oc = _name(pick(order, resp, ["customer", "customer_id"]))
                if oc and T["customer"] and oc != T["customer"]:
                    self._handoff(tid, fp, order_id, "order belongs to a different customer than the ticket")
                    self._reply(tid, fp + ":main", ["Thanks for your message. A member of the team will look into this and "
                                                   "get back to you."])
                    self._status(tid, "open", fp + ":open")
                    return {"status": "handled", "summary": "customer/order mismatch handed to a person"}
                T["customer"] = T["customer"] or oc
        elif needs_order and not order_id:
            asks.append("Could you tell us your order number so we can look into this?")

        office = (T["customer"] or "").startswith(C["office_prefix"])
        late_notes = []

        # ---- claims
        if claim and order:
            self._plan_claims(T, order, received, photo, acts, pieces, handoffs, asks, plan_id)

        # ---- subscription actions
        sub_acts = [w for w in ("skip", "pause", "swap") if w in wants]
        if "cancel" in wants:
            handoffs.append("customer asks to cancel the subscription")
            pieces.append("We are sorry to see you might leave. A member of the team will deal with your cancellation personally "
                          "and be in touch.")
        sub = None
        soft = not sub_acts  # an address change only borrows the delivery day: no hand-off if it is missing
        if sub_acts or "address" in wants:
            sub_id = T["sub_id"] or _name(pick(order or {}, {}, ["subscription_id", "subscription"]))
            cands = [c for c in (sub_id, T["customer"]) if c]
            sresp, found = None, None
            for cand in dict.fromkeys(cands):
                sresp = self.call("orders_get_subscription", {"subscription_id": cand})
                if not is_not_found(sresp):
                    found = cand
                    break
            if found is None:
                if not soft:
                    handoffs.append("no subscription found for the request")
                    pieces.append("A member of the team will look at your subscription and get back to you.")
            else:
                sub_id = found
                sub = sub_record(sresp, "subscription")
                sub = dict(sresp, **sub) if sub is not sresp else sresp
                sub["_id"] = sub_id
                sc = _name(pick(sub, sresp, ["customer", "customer_id"]))
                if sc and T["customer"] and sc != T["customer"]:
                    sub = None
                    if not soft:
                        handoffs.append("subscription belongs to a different customer")
                        pieces.append("A member of the team will look into this and get back to you.")
                else:
                    T["customer"] = T["customer"] or sc
                    office = (T["customer"] or "").startswith(C["office_prefix"])
        if sub is not None and sub_acts:
            self._plan_sub(T, sub, wants, local, acts, pieces, handoffs, asks)

        # ---- address
        if "address" in wants and order:
            self._plan_address(T, order, sub, wants, local, acts, pieces, handoffs, asks)
        elif "address" in wants and not order and not asks:
            asks.append("Which order is the address change for?")

        # ---- gating: who has to approve what
        money_total = sum(a["amount"] for a in acts if a["type"] in ("refund", "credit"))
        units = sum(a.get("units", 0) for a in acts if a["type"] in ("refund", "credit"))
        gate_reason = None
        if office:
            gate_reason = "office order: any refund or change needs approval (%s)" % C["office_approver"]
        elif money_total > C["approval_threshold_minor"]:
            gate_reason = "refund/credit of %s is above the %s limit" % (
                money(money_total, sym), money(C["approval_threshold_minor"], sym))
        elif units >= C["items_threshold"]:
            gate_reason = "claim covers %d items" % units
        elif any(a.get("whole_box") for a in acts):
            gate_reason = "whole box missing"
        gated = [a for a in acts if office or (gate_reason and a["type"] in ("refund", "credit"))] if gate_reason else []
        immediate = [a for a in acts if a not in gated]

        outcomes = []
        for n, a in enumerate(immediate):
            outcomes.append((a, self._run(plan_id, "i%d" % n, a, local or received, T)))
        for a, o in outcomes:
            if o["status"] == "handoff":
                handoffs.append(o.get("why", "an action was refused"))
            pieces.append(self._describe(a, o))

        approval_id = None
        if gated:
            approval_id = self._request_approval(T, plan_id, order_id, gated, gate_reason, local or received)
            amt_txt = " of %s" % money(sum(a["amount"] for a in gated if a["type"] in ("refund", "credit")), sym) \
                if any(a["type"] in ("refund", "credit") for a in gated) else ""
            pieces.append("Because %s, a team member needs to approve this%s first. We have asked, and we will update you "
                          "as soon as we hear back. Nothing has been changed yet." % (
                              "this is an office account" if office else "of the size of this request", amt_txt))
        for h in handoffs:
            self._handoff(tid, "%s:%s" % (fp, slug(h)[:40]), order_id, h)
        pieces.extend(asks)
        if handoffs and not any("team member" in p or "member of the team" in p for p in pieces):
            pieces.append("A member of the team will take a look and get back to you.")
        if not pieces:
            pieces.append("Thanks for your message. A member of the team will take a look and get back to you.")
        pieces = [p for p in pieces if p]
        if not (gated and office):  # office: one reply only, after the decision
            self._reply(tid, plan_id + ":main", pieces)
        refund_pending = any(a["type"] == "refund" and o["status"] == "done" for a, o in outcomes)
        if gated:
            self._status(tid, "pending", plan_id + ":pending")
            return {"status": "deferred", "summary": "waiting for approval %s: %s" % (approval_id or "", gate_reason)}
        if handoffs:
            self._status(tid, "open", plan_id + ":open")
            return {"status": "handled", "summary": "handed to a person: %s" % "; ".join(handoffs)[:150]}
        if asks or refund_pending:
            self._status(tid, "pending", plan_id + ":pending")
            return {"status": "handled", "summary": "replied; %s" % ("refund in progress" if refund_pending else "asked the customer")}
        self._status(tid, "solved", plan_id + ":solved")
        return {"status": "handled", "summary": "done: %s" % ", ".join(a["type"] for a, _ in outcomes)[:150]}

    # ---- planning
    def _plan_claims(self, T, order, received, photo, acts, pieces, handoffs, asks, plan_id):
        sym = C["currency_symbol"]
        oid = T["order_id"]
        truthy = lambda v: v is True or str(v).lower() in ("true", "yes", "1")  # noqa: E731
        if truthy(order.get("final_sale")) or truthy(order.get("gift_card")):
            handoffs.append("final-sale or gift-card order: claims are decided by a person")
            pieces.append("Thank you for letting us know. As this order needs a personal look, a member of the team will "
                          "review your claim and come back to you.")
            return
        otz = get_tz(order.get("tz") or C["tz"])
        delivered = parse_dt(_txt(pick(order, {}, ["delivered_at", "delivery_date", "delivered"])), otz)
        if delivered is None or received is None:
            handoffs.append("cannot tell the delivery or claim date")
            pieces.append("A member of the team will check your delivery and get back to you.")
            return
        if received.astimezone(otz) > delivered.astimezone(otz) + timedelta(days=C["claim_window_days"]) or \
                received < delivered:
            handoffs.append("claim is outside the %d-day window from delivery (%s)" % (C["claim_window_days"], delivered.isoformat()))
            pieces.append("Thanks for telling us. As this is a little past our usual %d days, a member of the team will look "
                          "at it personally and get back to you." % C["claim_window_days"])
            return
        parsed = tx.parse_claims(T["text"], tx.order_lines(order))
        pay = self.call("payments_get", {"order_id": oid})
        if pay.get("error"):
            handoffs.append("payments record unavailable: %s" % pay["error"])
            pieces.append("A member of the team will check your payment and get back to you.")
            return
        rec = sub_record(pay, "payment")
        remaining = pick(rec, pay, ["remaining", "remaining_minor", "remaining_cents"])
        if remaining is None:
            vals = [pick(rec, pay, [k], 0) or 0 for k in ("paid", "refunded", "credited")]
            remaining = vals[0] - vals[1] - vals[2]
        remaining = int(remaining)
        if parsed["whole_box"]:
            total = pick(order, {}, ["total", "total_minor", "total_cents"])
            amt = min(int(total), remaining) if isinstance(total, int) else remaining
            if amt > 0:
                acts.append({"type": "refund", "order_id": oid, "amount": amt, "units": C["items_threshold"],
                             "items": [], "whole_box": True, "reason": "whole box missing"})
            else:
                handoffs.append("whole box claim but nothing remains to refund")
            return
        if parsed["unclear"]:
            handoffs.append("claimed amount does not match the order records")
            pieces.append("A member of the team will check the amounts on your order and get back to you.")
        miss = [i for i in parsed["items"] if i["cat"] == "missing"]
        spoil = [i for i in parsed["items"] if i["cat"] == "spoiled"]
        if spoil and not photo:
            asks.append("So sorry about the %s. Could you send us a photo of it? As soon as we have it we will sort out store "
                        "credit for you." % ", ".join(i["line"]["name"] if i["line"] else "item" for i in spoil))
            spoil = []
        if parsed["ask"] and not parsed["items"]:
            asks.append("So sorry about that! Which item was it? A quick note of its name will let us put it right.")
        elif parsed["ask"]:
            asks.append("Which other item did you mean? Its name will let us put it right.")
        for kind, group in (("refund", miss), ("credit", spoil)):
            if not group:
                continue
            amt = sum(i["amount"] for i in group)
            acts.append({"type": kind, "order_id": oid, "amount": amt, "units": sum(i["count"] for i in group),
                         "items": [{"slug": i["slug"] if "slug" in i else (i["line"]["slug"] if i["line"] else "generic"),
                                    "count": i["count"], "qty": i["line"]["qty"] if i["line"] else 999,
                                    "name": i["line"]["name"] if i["line"] else "item"} for i in group],
                         "reason": "%s: %s" % ("missing" if kind == "refund" else "spoiled (photo supplied)", ", ".join(
                             "%s x%d" % (i["line"]["name"] if i["line"] else "item", i["count"]) for i in group))})
        total = sum(a["amount"] for a in acts if a["type"] in ("refund", "credit"))
        if total > remaining > 0 and len(acts) == 1 and acts[0]["type"] == "refund":
            acts[0]["amount"] = remaining  # never more than the order's remaining amount
            acts[0]["capped"] = True
            total = remaining
        if total > remaining:
            handoffs.append("claim of %s is more than the %s remaining on the order" % (money(total, sym), money(remaining, sym)))
            acts[:] = [a for a in acts if a["type"] not in ("refund", "credit")]
            pieces.append("A member of the team will check this against your order and get back to you.")

    def _cutoff(self, day):
        spec = C["cutoffs"].get(day)  # SPEC beats the service (REQ-01, REQ-02)
        if spec:
            return spec
        resp = self.call("kitchen_get_cutoffs", {})
        cut = resp.get("cutoffs") or {}
        return cut.get(day)

    def _plan_sub(self, T, sub, wants, local, acts, pieces, handoffs, asks):
        sid = sub["_id"]
        status = str(pick(sub, {}, ["status"], "")).lower()
        if status in ("cancelled", "canceled"):
            handoffs.append("subscription is already cancelled")
            pieces.append("A member of the team will look at your subscription and get back to you.")
            return
        day = str(pick(sub, {}, ["delivery_day", "day"], "")).strip().lower()[:3]
        spec = self._cutoff(day) if day else None
        if not spec or local is None:
            handoffs.append("delivery day or cutoff unknown for the subscription")
            pieces.append("A member of the team will check your delivery day and get back to you.")
            return
        named = mentioned_date(T["text"], local.date()) if local else None
        if named and "skip" in wants and "pause" not in wants:
            d, late = box_on(local, named, day, spec, self.tz)
        else:
            d, late = box_for(local, day, spec, self.tz)
        when = d.strftime("%A %d %B")
        late_txt = (" Our packing cutoff for this week's box has just passed, so this applies to the following week's box "
                    "(%s)." % when) if late else ""
        if "skip" in wants:
            acts.append({"type": "skip", "sub": sid, "week": iso_week(d), "day": day, "date": when, "late": late, "note": late_txt})
        if "pause" in wants:
            n = tx.pause_weeks(T["text"])
            until_day = None
            if n is None and named:
                until_day = named
                n = max(1, (week_monday(named) - week_monday(d)).days // 7)
            if n is None:
                asks.append("For how many weeks would you like to pause your box?")
            elif n > C["pause_max_weeks"] or n < 1:
                handoffs.append("pause of %s weeks is longer than a plain request" % n)
                pieces.append("A member of the team will confirm a pause of that length and get back to you.")
            else:
                acts.append({"type": "pause", "sub": sid, "until": iso_week(until_day or d + timedelta(days=7 * n)), "weeks": n, "day": day,
                             "date": when, "late": late, "note": late_txt})
        if "swap" in wants:
            self._plan_swap(T, sub, sid, day, when, late, late_txt, acts, pieces, handoffs, asks)

    def _plan_swap(self, T, sub, sid, day, when, late, late_txt, acts, pieces, handoffs, asks):
        known, allergens_of = [], {}
        for key in ("meals", "available_meals", "menu", "options", "swaps", "available", "alternatives"):
            for m in sub.get(key) or []:
                nm = m if isinstance(m, str) else next((str(m[k]) for k in tx.NAME_KEYS if isinstance(m.get(k), str)), None)
                if nm:
                    known.append(nm)
                    allergens_of[nm] = m.get("allergens") if isinstance(m, dict) else None
        phrase, meal = tx.extract_meal(T["text"], known)
        if not phrase:
            asks.append("Which meal would you like instead?")
            return
        target = meal or phrase
        declared = [str(a).lower() for a in (sub.get("allergens") or []) if str(a).strip()]
        hay = [target.lower()] + [str(a).lower() for a in (allergens_of.get(meal) or [])]
        hit = [a for a in declared if any(tx.stem(a) in h or h in a for h in hay)]
        if hit:
            pieces.append("We are sorry, but we cannot swap in %s because it contains %s, which is on your allergen list. "
                          "Your box stays as it is, and we are happy to help you pick another meal." % (target, ", ".join(hit)))
            return
        acts.append({"type": "swap", "sub": sid, "meal": target, "day": day, "date": when, "late": late, "note": late_txt})

    def _plan_address(self, T, order, sub, wants, local, acts, pieces, handoffs, asks):
        oid = T["order_id"]
        addr = tx.extract_address(T["text"])
        if not addr:
            asks.append("Could you send us the full new address you would like us to deliver to?")
            return
        day = str(pick(order, {}, ["delivery_day"], "") or (sub or {}).get("delivery_day") or "").strip().lower()[:3]
        if not day:
            dl = parse_dt(_txt(pick(order, {}, ["delivered_at", "delivery_date"])), get_tz(order.get("tz") or C["tz"]))
            day = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][dl.weekday()] if dl else ""
        spec = self._cutoff(day) if day else None
        if not spec or local is None:
            handoffs.append("cannot tell the packing cutoff for this order")
            pieces.append("A member of the team will check your delivery and get back to you.")
            return
        d, late = box_for(local, day, spec, self.tz)
        when = d.strftime("%A %d %B")
        target = self._next_order(T, order) if late else None
        acts.append({"type": "address", "order_id": target or oid, "applied": bool(target), "address": addr, "late": late,
                     "date": when, "day": day,
                     "note": (" Our packing cutoff for this week's box has passed, so the new address applies from the "
                              "following week's box (%s)." % when) if late else ""})

    def _next_order(self, T, order):
        """The customer's order for the delivery after this one (None when the world has not got it yet)."""
        cust = T["customer"]
        cur = parse_dt(_txt(pick(order, {}, ["delivered_at", "delivery_date"])), get_tz(order.get("tz") or C["tz"]))
        if not cust or not cur:
            return None
        res = self.call("orders_search", {"customer": cust})
        ids = res.get("order_ids") or res.get("orders") or [] if isinstance(res, dict) else []
        best = None
        for oid in ids[:6]:
            oid = _name(oid)
            if not oid or oid == T["order_id"]:
                continue
            r = self.call("orders_get", {"order_id": oid})
            if is_not_found(r):
                continue
            o = sub_record(r, "order")
            o = dict(r, **o) if o is not r else r
            oc = _name(pick(o, r, ["customer", "customer_id"]))
            if oc and oc != cust:
                continue
            d = parse_dt(_txt(pick(o, r, ["delivered_at", "delivery_date"])), get_tz(o.get("tz") or C["tz"]))
            if d and d > cur and (best is None or d < best[0]):
                best = (d, oid)
        return best[1] if best else None

    # ---- executing
    def _run(self, plan_id, tag, a, received, T):
        """Run one planned action once; progress is kept per step so a retry only does what is missing."""
        step = "act:%s:%s" % (plan_id, tag)
        prev = self.get("step", step)
        if prev:
            return prev
        t = a["type"]
        out = None
        if t in ("refund", "credit"):
            out = self._pay(plan_id, tag, a, T)
        elif t == "address" and a["late"] and not a.get("applied"):
            # the following week's order does not exist yet: a person applies it, we never claim it was done
            out = {"status": "handoff", "why": "address change for following week's box: %s" % a["address"], "late": True}
        else:
            call = {"skip": ("subscription_skip", {"subscription_id": a.get("sub"), "week": a.get("week")}),
                    "pause": ("subscription_pause", {"subscription_id": a.get("sub"), "until_week": a.get("until")}),
                    "swap": ("subscription_swap", {"subscription_id": a.get("sub"), "meal": a.get("meal")}),
                    "address": ("orders_update_address", {"order_id": a.get("order_id"), "address": a.get("address")})}[t]
            key_part = a.get("week") or a.get("until") or slug(a.get("meal") or a.get("address") or "")[:80]
            args = dict(call[1], idempotency_key="%s:%s:%s" % (t, a.get("sub") or a.get("order_id"), key_part))
            r = self.call(call[0], args)
            if r.get("error"):
                out = {"status": "handoff", "why": "%s refused: %s" % (t, r["error"])}
            else:
                out = {"status": "done"}
                if t in ("skip", "pause", "swap"):
                    self._count_for_report(t, a, received, args["idempotency_key"])
        self.put("step", step, out)
        return out

    def _count_for_report(self, kind, a, received, key):
        if received is None:
            return
        week = iso_week(received.astimezone(self.tz).date())
        with self.store.named_lock("report:%s" % week):
            rows = self.get("report", week, [])
            if not any(r["key"] == key for r in rows):
                rows.append({"key": key, "kind": kind, "day": a.get("day") or "?"})
                self.put("report", week, rows)

    def _pay(self, plan_id, tag, a, T):
        kind, oid, amount = a["type"], a["order_id"], int(a["amount"])
        ikey = "%s:%s:%s" % (kind, oid, slug("-".join("%s%d" % (i["slug"], i["count"]) for i in a["items"]) or "whole-box"))
        with self.store.named_lock("order:%s" % oid):
            state = self.get("pay", ikey, {"attempts": 0, "reserved": False})
            pay = self.call("payments_get", {"order_id": oid})  # REQ-12: look before (re)trying
            if pay.get("error"):
                return {"status": "handoff", "why": "cannot read payments for %s: %s" % (oid, pay["error"])}
            rec = sub_record(pay, "payment")
            field = "refunded" if kind == "refund" else "credited"
            done_total = int(pick(rec, pay, [field, field + "_minor"], 0) or 0)
            remaining = pick(rec, pay, ["remaining", "remaining_minor"])
            remaining = int(remaining) if remaining is not None else None
            if state["attempts"] and done_total >= state.get("baseline", 0) + amount:
                state["done"] = True
            if state.get("done"):
                self.put("pay", ikey, state)
                return {"status": "done", "amount": amount, "key": ikey}
            if state["attempts"] >= C["max_refund_attempts"]:
                return {"status": "handoff", "why": "%s of %s failed %d times" % (kind, money(amount), state["attempts"])}
            if remaining is not None and amount > remaining:
                return {"status": "handoff", "why": "%s of %s exceeds the %s remaining" % (
                    kind, money(amount), money(remaining))}
            if not state["reserved"]:  # never pay one item more often than the order holds it
                over = [i for i in a["items"] if
                        int(self.get("claimed", "%s:%s:%s" % (kind, oid, i["slug"]), 0)) + i["count"] > i["qty"]]
                if over:
                    return {"status": "handoff", "why": "item already %s on this order: %s" % (
                        "refunded" if kind == "refund" else "credited", over[0]["name"])}
                for i in a["items"]:
                    k = "%s:%s:%s" % (kind, oid, i["slug"])
                    self.put("claimed", k, int(self.get("claimed", k, 0)) + i["count"])
                state["reserved"] = True
                state["baseline"] = done_total
            state["attempts"] += 1
            self.put("pay", ikey, state)
            tool = "payments_refund" if kind == "refund" else "payments_issue_credit"
            r = self.call(tool, {"order_id": oid, "amount": amount, "reason": a["reason"][:1900], "idempotency_key": ikey})
            if r.get("error"):
                low = str(r["error"]).lower()
                return {"status": "handoff", "why": "%s of %s refused: %s" % (kind, money(amount), r["error"]),
                        "exceeds": "exceeds" in low}
            state["done"] = True
            self.put("pay", ikey, state)
            ref = r.get("refund") if isinstance(r.get("refund"), dict) else r
            rid = pick(ref, r, ["refund_id", "id"])
            if kind == "refund":
                rows = self.get("refunds", oid, [])
                if not any(x["key"] == ikey for x in rows):
                    rows.append({"key": ikey, "refund_id": str(rid) if rid else None, "amount": amount,
                                 "ticket": T["id"], "settled": False})
                    self.put("refunds", oid, rows)
            return {"status": "done", "amount": amount, "key": ikey}

    def _describe(self, a, o):
        sym = C["currency_symbol"]
        t = a["type"]
        if o["status"] != "done":
            if o.get("late"):
                return ("The cutoff for this week's box has passed, so your new address applies from the following week's box "
                        "(%s). A member of the team will make sure it is set up." % a["date"])
            return "We could not complete the %s ourselves, so a member of the team will pick it up." % {
                "refund": "refund", "credit": "credit"}.get(t, "change")
        if t == "refund":
            return (("We can only refund the %s that remains on your order, so that is what we are sending. "
                     % money(a["amount"], sym)) if a.get("capped") else "") + ("We have started a refund of %s to your card. It is in progress, not paid yet, and we will confirm as soon "
                    "as it has settled." % money(a["amount"], sym))
        if t == "credit":
            return "We have added %s of store credit to your account." % money(a["amount"], sym)
        if t == "skip":
            return "Done: your box for %s is skipped.%s" % (a["date"], a["note"])
        if t == "pause":
            return "Done: your box is paused for %d week%s (back in week %s).%s" % (
                a["weeks"], "" if a["weeks"] == 1 else "s", a["until"], a["note"])
        if t == "swap":
            return "Done: %s is swapped into your next box.%s" % (a["meal"], a["note"])
        if t == "address":
            if a.get("late"):
                return ("Your new address is saved for the following week's box (%s), because the cutoff for this week's "
                        "box has passed." % a["date"])
            return "Done: your delivery address is updated.%s" % a["note"]
        return ""

    # ---- approvals
    def _request_approval(self, T, plan_id, order_id, gated, reason, received):
        plan = self.get("plan", plan_id)
        if plan:
            return plan.get("approval_id")
        office = (T["customer"] or "").startswith(C["office_prefix"])
        subject = order_id or T["id"]
        amount = sum(a["amount"] for a in gated if a["type"] in ("refund", "credit"))
        channel = C["office_channel"] if office else C["handoff_channel"]
        r = self.call("teamchat_request_approval", {
            "channel": channel, "subject": subject, "amount": amount, "idempotency_key": "approval:%s" % plan_id,
            "reason": ("%s. Ticket %s: %s" % (reason, T["id"], "; ".join(
                a.get("reason") or "%s %s" % (a["type"], a.get("meal") or a.get("address") or a.get("week") or a.get("until") or "")
                for a in gated)))[:1900]})
        aid = None
        if not r.get("error"):
            ap = r.get("approval") if isinstance(r.get("approval"), dict) else r
            aid = pick(ap, r, ["approval_id", "id"])
            aid = str(aid) if aid else None
        plan = {"id": plan_id, "ticket": T["id"], "order": order_id, "subject": subject, "customer": T["customer"],
                "acts": gated, "approval_id": aid, "state": "pending" if not r.get("error") else "handoff",
                "received": received.isoformat() if received else None, "error": r.get("error")}
        self.put("plan", plan_id, plan)
        if aid:
            self.put("approval", aid, plan_id)
        with self.store.named_lock("subject:%s" % subject):
            lst = self.get("subject_plans", subject, [])
            if plan_id not in lst:
                lst.append(plan_id)
                self.put("subject_plans", subject, lst)
        if r.get("error"):
            self._handoff(T["id"], plan_id + ":approval", order_id, "approval could not be requested: %s" % r["error"])
        return aid

    def _approval(self, payload):
        ap = payload.get("approval") if isinstance(payload.get("approval"), dict) else {}
        aid = payload.get("approval_id") or ap.get("approval_id") or ap.get("id")
        subject = payload.get("subject") or ap.get("subject")
        for k in ("signature_valid", "verified", "valid_signature", "signature_ok"):
            if k in payload and not payload[k]:
                return {"status": "rejected", "summary": "approval decision with an invalid signature ignored"}
        plan_id = self.get("approval", str(aid)) if aid else None
        if not plan_id and subject:
            cands = [p for p in self.get("subject_plans", str(subject), []) if (self.get("plan", p) or {}).get("state") == "pending"]
            if len(cands) == 1:
                plan_id = cands[0]
        plan = self.get("plan", plan_id) if plan_id else None
        if not plan:
            return {"status": "rejected", "summary": "approval %s matches no pending request" % aid}
        if subject and str(subject) != str(plan["subject"]):
            return {"status": "rejected", "summary": "approval %s: subject does not match the request" % aid}
        decision = read_decision(payload, ap)
        with self.store.named_lock("ticket:%s" % plan["ticket"]):
            plan = self.get("plan", plan_id)
            if plan["state"] in ("done", "declined", "handoff"):
                return {"status": "handled", "summary": "approval %s already processed; ignored" % aid}
            if plan["state"] == "pending":
                real = plan.get("approval_id")
                if real:
                    w = self.call("teamchat_get_approval", {"approval_id": real})
                    wd = None if w.get("error") else read_decision(sub_record(w, "approval"), w)
                    if wd and decision and wd != decision:
                        return {"status": "rejected", "summary": "approval %s: decision does not match the record; nothing moved" % aid}
                    decision = decision or wd
                if decision not in ("approved", "rejected"):
                    return {"status": "rejected", "summary": "approval %s: no explicit decision; nothing moved" % aid}
                plan["state"] = "executing" if decision == "approved" else "declined"
                plan["decision"] = decision
                self.put("plan", plan_id, plan)
            tid = plan["ticket"]
            T = {"id": tid, "customer": plan["customer"], "order_id": plan["order"]}
            if plan["state"] == "declined":
                self._reply(tid, plan_id + ":decided", ["Thank you for your patience. A team member could not approve this request, "
                                                      "so nothing has been changed. If you would like to talk it through, just "
                                                      "reply here."])
                self._status(tid, "solved", plan_id + ":declined")
                return {"status": "handled", "summary": "approval %s rejected: no action" % aid}
            received = plan["received"] and parse_dt(plan["received"], self.tz)
            pieces, bad = [], []
            for n, a in enumerate(plan["acts"]):
                o = self._run(plan_id, "g%d" % n, a, received, T)
                if o["status"] == "handoff":
                    bad.append(o.get("why", "refused"))
                pieces.append(self._describe(a, o))
            for h in bad:
                self._handoff(tid, "%s:%s" % (plan_id, slug(h)[:40]), plan["order"], h)
            self._reply(tid, plan_id + ":decided", ["Good news: a team member approved your request."] + pieces)
            plan["state"] = "done"
            self.put("plan", plan_id, plan)
            has_refund = any(a["type"] == "refund" for a in plan["acts"])
            self._status(tid, "open" if bad else ("pending" if has_refund else "solved"), plan_id + ":after")
            return {"status": "handled", "summary": "approval %s approved: carried out%s" % (aid, "; handed part to a person" if bad else "")}

    # ---- refund.settled
    def _settled(self, payload):
        for k in ("signature_valid", "verified", "valid_signature", "signature_ok"):
            if k in payload and not payload[k]:
                return {"status": "rejected", "summary": "settlement with an invalid signature ignored"}
        ref = payload.get("refund") if isinstance(payload.get("refund"), dict) else {}
        oid = payload.get("order_id") or ref.get("order_id")
        rid = payload.get("refund_id") or ref.get("refund_id") or ref.get("id")
        ikey = payload.get("idempotency_key") or ref.get("idempotency_key")
        amount = payload.get("amount", ref.get("amount"))
        if not oid:
            return {"status": "rejected", "summary": "settlement names no order"}
        oid = str(oid)
        with self.store.named_lock("order:%s" % oid):
            rows = self.get("refunds", oid, [])
            row = None
            for r in rows:
                if (rid and r["refund_id"] == str(rid)) or (ikey and r["key"] == ikey):
                    row = r
                    break
            if row is None:
                open_rows = [r for r in rows if not r["settled"]]
                by_amt = [r for r in open_rows if isinstance(amount, int) and r["amount"] == amount]
                pool = by_amt or open_rows
                row = pool[0] if len(pool) == 1 or (pool and by_amt) else None
            if row is None:
                return {"status": "handled", "summary": "settlement for order %s matches no refund of ours; nothing to do" % oid}
            first = not row["settled"]
            row["settled"] = True
            self.put("refunds", oid, rows)
        tid = row["ticket"]
        with self.store.named_lock("ticket:%s" % tid):
            self._reply(tid, "settled:%s" % row["key"], ["Your refund of %s has now settled and is on its way back to your card. "
                                                           "Thank you for your patience." % money(row["amount"], C["currency_symbol"])])
            self._status(tid, "solved", "settled:%s" % row["key"])
        return {"status": "handled", "summary": "refund %s settled%s" % (row["key"], "" if first else " (repeat ignored)")}

    # ---- schedule.packing_report
    def _packing_report(self, now):
        if now is None:
            return {"status": "rejected", "summary": "no virtual_now: cannot pick last week"}
        last = now.astimezone(self.tz).date() - timedelta(days=7)
        week = iso_week(last)
        step = "packing:%s" % week
        if self.get("step", step):
            return {"status": "handled", "summary": "packing report for %s already filed" % week}
        rows = self.get("report", week, [])
        days = list(C["delivery_days"]) + sorted({r["day"] for r in rows if r["day"] not in C["delivery_days"]})
        parts = []
        for d in days:
            cnt = {k: sum(1 for r in rows if r["day"] == d and r["kind"] == k) for k in ("skip", "pause", "swap")}
            parts.append("%s: %d skips, %d pauses, %d swaps" % (d, cnt["skip"], cnt["pause"], cnt["swap"]))
        summary = "Packing report %s (per delivery day) - %s. Total: %d skips, %d pauses, %d swaps." % (
            week, "; ".join(parts), *(sum(1 for r in rows if r["kind"] == k) for k in ("skip", "pause", "swap")))
        r = self.call("kitchen_file_packing_report", {"week": week, "summary": summary, "idempotency_key": step})
        if r.get("error"):
            return {"status": "handled", "summary": "packing report refused: %s" % r["error"]}
        self.put("step", step, True)
        return {"status": "handled", "summary": "filed packing report for %s" % week}
