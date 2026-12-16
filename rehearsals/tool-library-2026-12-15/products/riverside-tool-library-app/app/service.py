from datetime import datetime, timezone, timedelta

from . import config as C
from . import rules


def _res(status, summary):
    return {"status": status, "summary": summary}


def is_transient(exc):
    m = str(exc).lower()
    return any(k in m for k in C.TRANSIENT_MARKERS)


def is_not_found(exc):
    m = str(exc).lower()
    return "404" in m or "not found" in m


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version, self.world, self.store, self._log, self.llm = version, world, store, log, llm

    # ---------- helpers ----------
    def log(self, event, **f):
        if self._log:
            self._log(event, **f)

    def call(self, tool, args):
        return self.world.call(tool, args)

    def now(self, delivery):
        v = delivery.get("virtual_now")
        return rules.parse_ts(v) if v else datetime.now(timezone.utc)

    def desk(self, text, key, channel=C.DESK_CHANNEL):
        self.call("desk_post", {"channel": channel, "text": text, "idempotency_key": key})

    def flag(self, loan_id, who, reason, key=None):
        self.call("loans_flag", {"loan_id": loan_id, "reason": f"[{who}] {reason}",
                                 "idempotency_key": key or f"flag:{loan_id}:{who}"})

    # ---------- entry ----------
    def handle(self, delivery):
        kind = delivery.get("kind")
        payload = delivery.get("payload") or {}
        with self.store.lock():
            if kind == "loan.returned":
                return self.on_returned(delivery, payload)
            if kind == "approval.decided":
                return self.on_decided(payload)
            if kind == "schedule.overdue_notices":
                return self.on_overdue(delivery)
            if isinstance(kind, str) and kind.startswith("schedule."):
                return _res("handled", "nothing to do")
            return _res("rejected", f"unknown delivery kind {kind!r}")

    # ---------- settlement ----------
    def on_returned(self, delivery, payload):
        loan_id = payload.get("loan_id")
        if not loan_id:
            return _res("handled", "no loan_id in delivery; nothing done")
        st = self.store
        state = st.get("settle", loan_id, {})
        if state.get("done"):
            return _res("handled", f"{loan_id} already settled")
        if state.get("handed_off"):
            return _res("handled", f"{loan_id} already handed to a person")
        plan = st.get("plans", loan_id)
        if plan:
            if plan["status"] == "pending":
                return _res("deferred", f"{loan_id} waiting for approval {plan['approval_id']}")
            if plan["status"] == "rejected":
                return _res("handled", f"{loan_id} rejected by treasurer; with a person")
            return self.execute(loan_id, plan)

        try:
            loan = self.call("loans_get", {"loan_id": loan_id})
        except Exception as e:
            if is_transient(e) or not is_not_found(e):
                raise
            self.desk(f"loan.returned for unknown loan {loan_id}; ignored", f"desk-unknown-loan:{loan_id}")
            return _res("handled", f"{loan_id} not found; noted to desk")
        if not loan.get("returned_at"):
            self.desk(f"Loan {loan_id} reported returned but returned_at is empty; not settled.",
                      f"desk-not-returned:{loan_id}")
            return _res("handled", f"{loan_id} not returned yet; noted to desk")
        if rules.mentions_injury(loan.get("member_note")):
            self.flag(loan_id, "safety officer", "Member note mentions an injury; nothing charged.")
            st.put("settle", loan_id, {"handed_off": "safety"})
            return _res("handled", f"{loan_id} flagged to safety officer")

        member = self.call("members_get", {"member_id": loan["member_id"]})
        try:
            insp = self.call("inspections_get", {"loan_id": loan_id})
        except Exception as e:
            if is_transient(e) or not is_not_found(e):
                raise
            self.flag(loan_id, "workshop", "Not inspected yet; please inspect before settling.",
                      f"flag:{loan_id}:workshop-inspection")
            return _res("handled", f"{loan_id} not inspected; flagged to workshop")
        _, unknown = rules.price_missing(insp.get("missing_parts"))
        if unknown:
            self.flag(loan_id, "workshop", f"Missing parts need hand pricing: {', '.join(unknown)}",
                      f"flag:{loan_id}:workshop-pricing")
            st.put("settle", loan_id, {"handed_off": "pricing"})
            return _res("handled", f"{loan_id} has unpriced missing parts; flagged to workshop")

        headroom = int(loan["replacement_value_cents"]) - int(st.get("ledger", loan_id, 0))
        plan = rules.compute(loan, member, insp, headroom)
        plan.update(loan_id=loan_id, member_id=loan["member_id"], tool_name=loan["tool_name"],
                    status="ready", threshold_cents=C.APPROVAL_THRESHOLD_CENTS)

        if plan["total"] > plan["threshold_cents"]:
            resp = self.call("approvals_request", {
                "channel": C.APPROVAL_CHANNEL, "loan_id": loan_id, "amount_cents": plan["total"],
                "summary": f"Charge {rules.dollars(plan['total'])} for loan {loan_id} ({loan['tool_name']})",
                "idempotency_key": f"approval:{loan_id}"})
            aid = resp.get("approval_id") if isinstance(resp, dict) else resp
            plan.update(status="pending", approval_id=aid, requested_at=self.now(delivery).isoformat(),
                        reminded=False)
            st.put("plans", loan_id, plan)
            st.put("approvals", str(aid), {"loan_id": loan_id})
            pend = st.get("index", "pending", [])
            if loan_id not in pend:
                st.put("index", "pending", pend + [loan_id])
            return _res("deferred", f"{loan_id} needs treasurer approval for {rules.dollars(plan['total'])}")
        st.put("plans", loan_id, plan)
        return self.execute(loan_id, plan)

    def step(self, loan_id, name, fn):
        """Run one write. Transient errors propagate (bounded); others hand off. Returns True if done."""
        st = self.store
        e = None
        for _ in range(1 + C.MAX_RETRIES):   # same idempotency key each time; no sleeping allowed
            try:
                fn()
                return True
            except Exception as ex:
                e = ex
                if not is_transient(ex):
                    break
        if True:
            if is_transient(e):
                reason = f"{name} still failing after {C.MAX_RETRIES} retries: {e}"
            else:
                reason = f"{name} refused: {e}"
            self.desk(f"Loan {loan_id}: {reason}", f"alert:{loan_id}:{name}")
            self.flag(loan_id, "workshop", reason, f"flag:{loan_id}:workshop-{name}")
            state = st.get("settle", loan_id, {})
            state["handed_off"] = name
            st.put("settle", loan_id, state)
            self.log("handed_off", loan_id=loan_id, step=name)
            return False

    def execute(self, loan_id, plan):
        st = self.store
        state = st.get("settle", loan_id, {})
        loan = {"loan_id": loan_id, "tool_name": plan["tool_name"]}
        mid, total = plan["member_id"], plan["total"]
        steps = []
        if total > 0:
            steps.append(("charge", lambda: self.call("account_charge", {
                "member_id": mid, "loan_id": loan_id, "amount_cents": int(total),
                "reason": f"Return settlement for loan {loan_id}", "idempotency_key": f"charge:{loan_id}"})))
            steps.append(("email", lambda: self.call("email_send", {
                "member_id": mid, "subject": f"Your return of the {plan['tool_name']}",
                "text": rules.charge_email(loan, plan), "idempotency_key": f"email:{loan_id}"})))
        else:
            steps.append(("email", lambda: self.call("email_send", {
                "member_id": mid, "subject": "Thank you for your return",
                "text": rules.thanks_email(loan), "idempotency_key": f"email-thanks:{loan_id}"})))
        steps.append(("close", lambda: self.call("loans_close", {
            "loan_id": loan_id, "idempotency_key": f"close:{loan_id}"})))
        for name, fn in steps:
            if name in state.get("steps", []):
                continue
            if not self.step(loan_id, name, fn):
                return _res("handled", f"{loan_id}: {name} failed; handed to workshop")
            state = st.get("settle", loan_id, {})
            state.setdefault("steps", []).append(name)
            st.put("settle", loan_id, state)
            if name == "charge":
                st.put("ledger", loan_id, int(st.get("ledger", loan_id, 0)) + int(total))
        state["done"] = True
        st.put("settle", loan_id, state)
        self.unpend(loan_id)
        return _res("handled", f"{loan_id} settled, total {rules.dollars(total)}")

    def unpend(self, loan_id):
        pend = self.store.get("index", "pending", [])
        if loan_id in pend:
            self.store.put("index", "pending", [p for p in pend if p != loan_id])

    # ---------- approvals ----------
    def on_decided(self, payload):
        st = self.store
        eid, aid, decision = payload.get("event_id"), payload.get("approval_id"), payload.get("decision")
        if eid is not None and st.get("events", str(eid)):
            return _res("handled", f"event {eid} already handled")
        link = st.get("approvals", str(aid))
        if not link:
            self.log("unknown_approval", approval_id=aid)
            return _res("handled", f"unknown approval {aid}; nothing done")
        loan_id = link["loan_id"]
        plan = st.get("plans", loan_id)
        if decision not in ("approved", "rejected"):
            return _res("handled", f"unrecognised decision {decision!r}; nothing done")
        if plan["status"] in ("pending", "approved") and decision == "approved":
            plan["status"] = "approved"
            st.put("plans", loan_id, plan)
            out = self.execute(loan_id, plan)
        elif plan["status"] == "pending" and decision == "rejected":
            self.flag(loan_id, "treasurer", f"Charge of {rules.dollars(plan['total'])} was rejected.",
                      f"flag:{loan_id}:treasurer")
            plan["status"] = "rejected"
            st.put("plans", loan_id, plan)
            self.unpend(loan_id)
            out = _res("handled", f"{loan_id} rejected; flagged to treasurer")
        else:
            out = _res("handled", f"{loan_id} already {plan['status']}; decision ignored")
        if eid is not None:
            st.put("events", str(eid), True)
        return out

    # ---------- overdue ----------
    def remind_pending(self, now):
        st = self.store
        for loan_id in list(st.get("index", "pending", [])):
            plan = st.get("plans", loan_id)
            if not plan or plan["status"] != "pending" or plan.get("reminded"):
                continue
            if now - rules.parse_ts(plan["requested_at"]) >= timedelta(hours=C.REMIND_AFTER_HOURS):
                self.desk(f"Reminder: approval {plan['approval_id']} for loan {loan_id} "
                          f"({rules.dollars(plan['total'])}) is still waiting.",
                          f"reminder:{loan_id}", C.APPROVAL_CHANNEL)
                plan["reminded"] = True
                st.put("plans", loan_id, plan)

    def on_overdue(self, delivery):
        st = self.store
        now = self.now(delivery)
        date = now.strftime("%Y-%m-%d")
        self.remind_pending(now)
        res = self.call("loans_list_open", {})
        loans = res.get("loans", []) if isinstance(res, dict) else (res or [])
        sent = st.get("overdue", date, [])
        for loan in loans:
            if loan.get("returned_at") or not loan.get("due_at"):
                continue
            if not rules.parse_ts(loan["due_at"]) < now:
                continue
            lid = loan["loan_id"]
            if lid in sent:
                continue
            self.call("email_send", {"member_id": loan["member_id"],
                                     "subject": f"Overdue: {loan['tool_name']}",
                                     "text": rules.overdue_email(loan),
                                     "idempotency_key": f"overdue:{lid}:{date}"})
            sent = sent + [lid]
            st.put("overdue", date, sent)
        st.put_if_absent("overdue-summary", date, len(sent))
        count = st.get("overdue-summary", date, len(sent))
        self.desk(f"Overdue notices sent: {count}", f"overdue-summary:{date}")
        return _res("handled", f"{len(sent)} overdue notices for {date}")
