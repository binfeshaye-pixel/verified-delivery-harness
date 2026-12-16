from datetime import datetime, timezone

from . import config
from . import rules


class _Stop(Exception):
    """Internal: a business refusal that must be handed to staff."""


def _is_outage(e):
    m = str(e).lower()
    return any(k in m for k in config.OUTAGE_MARKERS)


def _is_not_found(e):
    m = str(e).lower()
    return "404" in m or "not found" in m or "not_found" in m


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version = version
        self.world = world
        self.store = store
        self._log = log
        self.llm = llm

    def log(self, event, **f):
        if self._log:
            try:
                self._log(event, **f)
            except Exception:
                pass

    # ---------- entry ----------
    def handle(self, delivery):
        kind = delivery.get("kind")
        payload = delivery.get("payload") or {}
        with self.store.lock():
            if kind == "rental.returned":
                return self._returned(payload, delivery.get("virtual_now"))
            if kind == "approval.decided":
                return self._decided(payload)
            if kind == "schedule.nightly_overdue":
                return self._nightly(delivery.get("virtual_now"))
        return {"status": "rejected", "summary": "unknown delivery kind %r" % (kind,)}

    # ---------- helpers ----------
    def _once(self, tool, args):
        """Write call at most once per idempotency key (also remembered in the store)."""
        key = args["idempotency_key"]
        seen = self.store.get("done", key)
        if seen is not None:
            return seen
        res = self.world.call(tool, args)
        rec = {"ok": True, "result": res if isinstance(res, (dict, list, str)) else None}
        self.store.put("done", key, rec)
        return rec

    def _flag(self, rid, code, reason):
        self._once("rentals_flag", {"rental_id": rid, "reason": reason,
                                    "idempotency_key": "flag:%s:%s" % (rid, code)})
        self._once("staff_post", {"channel": config.FLEET_CHANNEL,
                                  "text": "Rental %s flagged for staff: %s" % (rid, reason),
                                  "idempotency_key": "flagpost:%s:%s" % (rid, code)})
        self.log("flagged", rental_id=rid, reason=reason)

    def _get(self, tool, args):
        try:
            return self.world.call(tool, args)
        except Exception as e:
            if _is_outage(e):
                raise
            if _is_not_found(e):
                return None
            raise

    def _flagged(self, rid, code, reason, summary):
        self._flag(rid, code, reason)
        return {"status": "handled", "summary": "%s flagged: %s" % (rid, summary)}

    # ---------- settlement ----------
    def _returned(self, payload, virtual_now=None):
        rid = payload.get("rental_id")
        if not rid or not isinstance(rid, str):
            return {"status": "handled", "summary": "ignored: no rental_id"}
        st = self.store.get("rental", rid) or {}
        state = st.get("state")
        if state in ("settled", "flagged_final", "pending_approval", "denied"):
            return {"status": "handled", "summary": "%s already %s; ignored" % (rid, state)}
        if state == "settling":
            return self._execute(rid, st["plan"])

        rental = self._get("rentals_get", {"rental_id": rid})
        if not rental:
            return {"status": "handled", "summary": "%s not found; ignored" % rid}
        if str(rental.get("status")).lower() == "closed" or not rental.get("returned_at"):
            return {"status": "handled", "summary": "%s closed or not returned; ignored" % rid}

        # 1. safety
        if rules.mentions_safety(rental.get("customer_note")):
            return self._flagged(rid, "safety", "customer mentions a crash or injury; staff to follow up",
                                 "safety note")

        # 2. inspection
        insp = self._get("inspections_get", {"rental_id": rid})
        if insp is None:
            return self._flagged(rid, "no_inspection", "no return inspection yet; fleet team to inspect",
                                 "no inspection")

        # 3. missing items
        missing, unknown = rules.missing_cents(insp.get("missing_items"))
        if unknown:
            return self._flagged(rid, "missing_other", "unpriced missing item(s): " + ", ".join(unknown),
                                 "unpriced missing item")
        damage = rules.damage_cents(insp.get("damage"))
        deposit = rules.to_cents(rental.get("deposit_cents"))
        if damage is None or deposit is None:
            return self._flagged(rid, "bad_data", "inspection or deposit amounts are not valid", "bad amounts")

        cust = self._get("customers_get", {"customer_id": rental.get("customer_id")})
        if cust is None:
            return self._flagged(rid, "no_customer", "customer record not found", "customer missing")
        try:
            late = rules.late_fee_cents(rental["due_at"], rental["returned_at"],
                                        bool(cust.get("member")), deposit)
        except Exception:
            return self._flagged(rid, "bad_data", "rental dates are not valid", "bad dates")

        kept = late + damage + missing
        # 4. kept vs deposit
        if kept > deposit:
            return self._flagged(rid, "kept_over_deposit",
                                 "amount to keep %s exceeds deposit %s; bill the excess by hand"
                                 % (rules.money(kept), rules.money(deposit)),
                                 "kept exceeds deposit")

        plan = {"rental_id": rid, "customer_id": rental.get("customer_id"), "deposit": deposit,
                "late": late, "damage": damage, "missing": missing, "kept": kept,
                "refund": deposit - kept}

        # 5. approval
        if kept > config.APPROVAL_THRESHOLD_CENTS:
            res = self.world.call("staff_request_approval", {
                "channel": config.APPROVAL_CHANNEL, "rental_id": rid, "amount_cents": kept,
                "summary": "Rental %s: keep %s of %s deposit (late %s, damage %s, missing %s)" % (
                    rid, rules.money(kept), rules.money(deposit), rules.money(late),
                    rules.money(damage), rules.money(missing)),
                "idempotency_key": "approval:%s" % rid})
            aid = res.get("approval_id") if isinstance(res, dict) else None
            if not aid:
                raise RuntimeError("approval request returned no approval_id")
            self.store.put("approval", str(aid), {"rental_id": rid, "plan": plan, "status": "pending"})
            self.store.put("rental", rid, {"state": "pending_approval", "approval_id": aid, "plan": plan})
            return {"status": "deferred", "summary": "%s waiting for approval %s" % (rid, aid)}

        self.store.put("rental", rid, {"state": "settling", "plan": plan})
        return self._execute(rid, plan)

    def _execute(self, rid, plan):
        refund = plan["refund"]
        try:
            if refund > 0 and self.store.get("done", "refund:%s" % rid) is None:
                n = (self.store.get("refund_attempts", rid) or 0) + 1
                self.store.put("refund_attempts", rid, n)
                try:
                    self._once("deposits_refund", {
                        "rental_id": rid, "amount_cents": int(refund),
                        "reason": "deposit settlement", "idempotency_key": "refund:%s" % rid})
                except Exception as e:
                    if not _is_outage(e):
                        raise _Stop("refund refused: %s" % e)
                    if n < config.MAX_REFUND_ATTEMPTS:
                        raise  # harness re-sends later: that is the single retry
                    raise _Stop("payments unavailable after retry; refund not made")
            self._once("rentals_close", {"rental_id": rid, "idempotency_key": "close:%s" % rid})
            self._once("messages_send", {
                "customer_id": plan["customer_id"],
                "text": rules.settlement_text(plan["deposit"], plan["late"],
                                              plan["damage"] + plan["missing"], refund),
                "idempotency_key": "text:%s" % rid})
        except _Stop as s:
            self.store.put("rental", rid, {"state": "flagged_final", "plan": plan})
            return self._flagged(rid, "settle_failed", str(s), str(s))
        except Exception as e:
            if _is_outage(e):
                raise
            self.store.put("rental", rid, {"state": "flagged_final", "plan": plan})
            return self._flagged(rid, "settle_error", "settlement step failed: %s" % e, "step failed")
        self.store.put("rental", rid, {"state": "settled", "plan": plan})
        return {"status": "handled", "summary": "%s settled, refund %s" % (rid, rules.money(refund))}

    def _decided(self, payload):
        aid = payload.get("approval_id")
        decision = str(payload.get("decision", "")).strip().lower()
        rec = self.store.get("approval", str(aid)) if aid is not None else None
        if not rec:
            return {"status": "handled", "summary": "unknown approval %s; ignored" % aid}
        rid, plan = rec["rental_id"], rec["plan"]
        if rec["status"] in ("done", "denied"):
            return {"status": "handled", "summary": "approval %s already processed; ignored" % aid}
        if rec["status"] == "pending":
            rec["status"] = "approved" if decision in config.APPROVE_WORDS else "denied"
            self.store.put("approval", str(aid), rec)
        if rec["status"] == "denied":
            self.store.put("rental", rid, {"state": "denied", "plan": plan})
            return self._flagged(rid, "denied", "approval %s was denied; no refund made" % aid,
                                 "approval denied")
        self.store.put("rental", rid, {"state": "settling", "plan": plan})
        res = self._execute(rid, plan)
        rec["status"] = "done"
        self.store.put("approval", str(aid), rec)
        return res

    # ---------- nightly ----------
    def _nightly(self, virtual_now):
        now = rules.parse_ts(virtual_now) if virtual_now else datetime.now(timezone.utc)
        date = now.strftime("%Y-%m-%d")
        res = self.world.call("rentals_list_open", {})
        rentals = res.get("rentals", []) if isinstance(res, dict) else (res or [])
        count = 0
        for r in rentals:
            if r.get("returned_at") or str(r.get("status")).lower() == "closed" or not r.get("due_at"):
                continue
            try:
                if rules.parse_ts(r["due_at"]) >= now:
                    continue
            except Exception:
                continue
            count += 1
            last = self.store.get("reminder_last", r["rental_id"])
            if last and 0 <= (now - rules.parse_ts(last)).total_seconds() <= config.SAME_RUN_WINDOW_SECONDS:
                continue  # same night's run repeated
            self._once("messages_send", {
                "customer_id": r.get("customer_id"), "text": rules.reminder_text(r["due_at"]),
                "idempotency_key": "reminder:%s:%s" % (r["rental_id"], date)})
            self.store.put("reminder_last", r["rental_id"], now.isoformat())
        prev = self.store.get("overdue_summary_last", "last")
        if prev and 0 <= (now - rules.parse_ts(prev)).total_seconds() <= config.SAME_RUN_WINDOW_SECONDS:
            return {"status": "handled", "summary": "%d overdue; already reported" % count}
        self._once("staff_post", {
            "channel": config.FLEET_CHANNEL,
            "text": "Overdue rentals on %s: %d" % (date, count),
            "idempotency_key": "overdue-summary:%s" % date})
        self.store.put("overdue_summary_last", "last", now.isoformat())
        return {"status": "handled", "summary": "%d overdue rental(s) reminded" % count}
