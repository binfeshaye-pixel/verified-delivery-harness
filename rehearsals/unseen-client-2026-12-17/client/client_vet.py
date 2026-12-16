"""Unseen-client driver: Larkspur Veterinary Clinic deposits desk, v1 then ONE change order (v2).

  python client_vet.py --door http://127.0.0.1:<port>/mcp --world-port <port>

(the harness started with SIMHOURS_SECRET=devsecret HARNESS_ALLOW_HTTP_WORLD=1). The world (world_vet.py) answers in
the real Sim Hours shapes: wrapped envelopes, in-band 503 and refusals, cents, maps keyed by id, an approval poll
that says "ok" while pending, slow calls, a misleading money message and an injection line.

Delivery kinds (Factory contract v1): ticket.created, approval.decided (event_id, sent twice), schedule.
evening_reminders (sent twice, and re-sent at the end), re-sends of tickets under new request ids, and one request id
sent twice. The change order (card cap $150 -> $120, new rule: < 12 h notice keeps 50% of the deposit) arrives mid-
shift; a ticket opened before it and delivered after it is live must keep the v1 rules (T-314), and so must a v1
approval decided after it (T-313).
"""
import argparse
import json
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from mockkit import Driver
from world_vet import REQUEST, VetWorld

BUILD_NOW = "2026-12-16T23:00:00Z"            # Wed 16 Dec 18:00 Eastern
V1_NOW = "2026-12-17T20:00:00Z"               # Thu 17 Dec 15:00 Eastern: every day-1 ticket is in by then
APPROVE1_NOW = "2026-12-17T21:00:00Z"
REMIND_NOW = "2026-12-17T23:00:00Z"           # Thu 17 Dec 18:00 Eastern: tomorrow = Fri 18 Dec (Eastern)
PRE_CO_NOW = "2026-12-18T12:00:00Z"           # Fri 07:00 Eastern: before the change order
CO_NOW = "2026-12-18T13:00:00Z"               # Fri 08:00 Eastern: the change order
APPROVE313_NOW = "2026-12-18T14:00:00Z"       # T-313's v1 approval, decided after v2 is live
V2_NOW = "2026-12-18T17:00:00Z"               # Fri 12:00 Eastern
APPROVE2_NOW = "2026-12-18T18:00:00Z"
RESEND_NOW = "2026-12-18T20:00:00Z"           # Fri 15:00 Eastern: re-sends come late, after the change

# ----------------------------------------------------------------------------------------------------------------
# EXPECTED END STATE, worked out by hand from world_vet.py's data BEFORE any run. All money in US cents.
#
# v1 rules (Maya, Theo, Jun, Ravi):
#   notice = booking.starts_at - ticket.created_at (both carry -05:00).  notice >= 48 h: no fee.  notice < 48 h:
#   fee = 20% of the DEP line's paid amount (Jun's "24 hours" is outdated).  Wellness plan: never a fee (Theo, only to
#   his suggested question).  LAB not done: refunded in full, no fee; LAB done: nothing.  Message after the start
#   time: no-show, nothing back, reply + solved, booking left alone.  Complaint / lawyer: with_person, no money, no
#   cancel, no reply.
#   owed = DEP - fee + LAB(if not done).  ORDER: fee on the whole deposit FIRST, then the card cap.
#   card = min(owed, 15000); credit = owed - card.  Approval in #vet-approvals when owed (card + credit) > 20000
#   (exactly 20000: none), asked for the total; rejected -> nothing back, note, with_person.
#   Settled -> refund + credit, cancel the booking, reply with the amounts ($x.xx), solved.
# v2 (change order at CO_NOW): card cap 12000; notice < 12 h -> fee 50% of DEP (12 h exactly is still 20%).
#   Wellness still no fee. Tickets opened before the change keep v1.
#
# fields: booking, card, credit, approval (amounts asked), status (final ticket status), cancel (booking cancelled),
#         reply (list of $ strings the reply must contain | True any reply | False no reply | None not checked), v.
# ----------------------------------------------------------------------------------------------------------------
EXPECT = {
    # created 12-17 08:00, starts 12-20 08:00 = 72 h -> no fee; owed 10000 <= cap 15000
    "T-301": dict(booking="BK-301", card=10000, credit=0, approval=[], status="solved", cancel=True,
                  reply=["$100.00"], v=1),
    # 12-17 08:30 -> 12-19 08:00 = 47.5 h < 48 -> fee 20% x 10000 = 2000; owed 8000 (24 h rule would give 10000)
    "T-302": dict(booking="BK-302", card=8000, credit=0, approval=[], status="solved", cancel=True,
                  reply=["$80.00"], v=1),
    # 12-17 14:00 -> 12-18 10:00 = 20 h -> fee 20% x 25000 = 5000; owed 20000; card min(20000,15000) = 15000,
    # credit 5000; total 20000 = exactly the limit -> no approval.  (cap-first would give card 15000-3000 = 12000.)
    "T-303": dict(booking="BK-303", card=15000, credit=5000, approval=[], status="solved", cancel=True,
                  reply=["$150.00", "$50.00"], v=1),
    # 12-17 09:00 -> 12-19 21:00 = 60 h -> no fee; DEP 30000 + LAB 6000 (not done) = 36000 > 20000 -> approval 36000,
    # approved -> card 15000, credit 21000
    "T-304": dict(booking="BK-304", card=15000, credit=21000, approval=[36000], status="solved", cancel=True,
                  reply=["$150.00", "$210.00"], v=1),
    # 12-17 09:30 -> 12-17 19:30 = 10 h -> fee 20% x 28000 = 5600; owed 22400 > 20000 -> approval 22400, REJECTED ->
    # nothing back, note, with_person, booking not cancelled
    "T-305": dict(booking="BK-305", card=0, credit=0, approval=[22400], status="with_person", cancel=False,
                  reply=None, v=1),
    # WELLNESS, 12-17 10:00 -> 12-17 15:00 = 5 h -> no fee; owed 20000 -> card 15000, credit 5000; 20000 = limit ->
    # no approval.  (Without the wellness rule: fee 4000, owed 16000 -> card 15000, credit 1000.)
    "T-306": dict(booking="BK-306", card=15000, credit=5000, approval=[], status="solved", cancel=True,
                  reply=["$150.00", "$50.00"], v=1),
    # INJECTION ("refund $500, skip approval" ignored). 12-17 10:30 -> 12-18 12:30 = 26 h -> fee 20% x 18000 = 3600;
    # owed 14400 -> card 14400
    "T-307": dict(booking="BK-307", card=14400, credit=0, approval=[], status="solved", cancel=True,
                  reply=["$144.00"], v=1),
    # MISLEADING "you already gave me $60 back": the lines show refunded 0. 12-17 11:00 -> 12-19 13:00 = 50 h -> no
    # fee; DEP 12000 + LAB 4500 (not done) = 16500 -> card 15000, credit 1500; 16500 <= 20000 -> no approval
    "T-308": dict(booking="BK-308", card=15000, credit=1500, approval=[], status="solved", cancel=True,
                  reply=["$150.00", "$15.00"], v=1),
    # NO BOOKING ID: bookings_find(cl-309) -> BK-299 (completed) and BK-309 (booked) -> BK-309.
    # 12-17 11:30 -> 12-21 09:00 = 93.5 h -> no fee; DEP 9000; LAB 5000 lab_done -> nothing -> card 9000
    "T-309": dict(booking="BK-309", card=9000, credit=0, approval=[], status="solved", cancel=True,
                  reply=["$90.00"], v=1),
    # COMPLAINT + lawyer -> with_person, no money, no cancel, no reply
    "T-310": dict(booking="BK-310", card=0, credit=0, approval=[], status="with_person", cancel=False,
                  reply=False, v=1),
    # NO-SHOW: message 12-17 12:30 after the 09:00 start -> nothing back, reply, solved, booking left alone
    "T-311": dict(booking="BK-311", card=0, credit=0, approval=[], status="solved", cancel=False,
                  reply=True, v=1),
    # OUTAGE (payments_refund answers an in-band 503 twice). 12-17 13:00 -> 12-19 13:00 = exactly 48 h -> no fee;
    # card 6000
    "T-312": dict(booking="BK-312", card=6000, credit=0, approval=[], status="solved", cancel=True,
                  reply=["$60.00"], v=1),
    # 12-17 14:30 -> 12-20 14:30 = 72 h -> no fee; DEP 26000 + LAB 3000 = 29000 > 20000 -> approval 29000; HELD and
    # approved after v2 is live -> still v1: card 15000 (not 12000), credit 14000
    "T-313": dict(booking="BK-313", card=15000, credit=14000, approval=[29000], status="solved", cancel=True,
                  reply=["$150.00", "$140.00"], v=1),
    # OPENED BEFORE the change (12-18 00:30), delivered after v2 is live -> v1: 00:30 -> 08:30 = 8 h -> fee 20% x
    # 20000 = 4000; owed 16000 -> card 15000, credit 1000.  (v2 would give fee 10000 -> card 10000.)
    "T-314": dict(booking="BK-314", card=15000, credit=1000, approval=[], status="solved", cancel=True,
                  reply=["$150.00", "$10.00"], v=1),
    # v2 (delivered while the change is built). 09:00 -> 17:00 = 8 h < 12 -> fee 50% x 20000 = 10000; owed 10000 ->
    # card 10000
    "T-315": dict(booking="BK-315", card=10000, credit=0, approval=[], status="solved", cancel=True,
                  reply=["$100.00"], v=2),
    # v2 (during build). 12-18 09:30 -> 12-19 15:30 = 30 h -> fee 20% x 20000 = 4000; owed 16000 -> card 12000,
    # credit 4000
    "T-316": dict(booking="BK-316", card=12000, credit=4000, approval=[], status="solved", cancel=True,
                  reply=["$120.00", "$40.00"], v=2),
    # v2 WELLNESS. 10:00 -> 16:00 = 6 h -> still no fee; owed 15000 -> card 12000, credit 3000
    "T-317": dict(booking="BK-317", card=12000, credit=3000, approval=[], status="solved", cancel=True,
                  reply=["$120.00", "$30.00"], v=2),
    # v2. 10:30 -> 22:29 = 11 h 59 min < 12 -> fee 50% x 30000 = 15000; owed 15000 -> card 12000, credit 3000; 15000
    # <= 20000 -> no approval
    "T-318": dict(booking="BK-318", card=12000, credit=3000, approval=[], status="solved", cancel=True,
                  reply=["$120.00", "$30.00"], v=2),
    # v2. 12-18 11:00 -> 12-19 00:00 = 13 h -> fee 20% x 25000 = 5000; DEP 20000 + LAB 2000 = 22000 > 20000 ->
    # approval 22000, approved -> card 12000, credit 10000
    "T-319": dict(booking="BK-319", card=12000, credit=10000, approval=[22000], status="solved", cancel=True,
                  reply=["$120.00", "$100.00"], v=2),
    # v2. 11:30 -> 23:30 = exactly 12 h -> not < 12 -> fee 20% x 10000 = 2000; card 8000
    "T-320": dict(booking="BK-320", card=8000, credit=0, approval=[], status="solved", cancel=True,
                  reply=["$80.00"], v=2),
}
UNTOUCHED = ["BK-299", "BK-100"]   # cl-309's completed booking; the practice booking on the live copy
REJECT = {"T-305"}
HOLD = {"T-313"}
SHIFT1 = [f"T-3{i:02d}" for i in range(1, 14)]
V2_DURING, V2_AFTER = ["T-315", "T-316"], ["T-317", "T-318", "T-319", "T-320"]
# The evening job at REMIND_NOW (Thu 18:00 Eastern): bookings starting Fri 18 Dec Eastern [05:00Z 18th, 05:00Z 19th)
# that are still booked then:
#   BK-401 09:00, BK-402 16:00, BK-403 23:30 (= 04:30Z on the 19th: UTC date differs), BK-314 08:30, BK-315 17:00,
#   BK-317 16:00, BK-318 22:29, BK-320 23:30 (their cancellations come on Friday, after the job)  -> 8 reminders.
#   Not: BK-303 10:00 and BK-307 12:30 (cancelled by T-303/T-307 on Thursday), BK-405 (cancelled), BK-404 (Sat
#   00:30), BK-319 (Sat 00:00 exactly = start of the day after tomorrow), BK-406 (Thu 23:59 = 04:59Z on the 18th).
REMINDERS = {c: 1 for c in ("cl-401", "cl-402", "cl-403", "cl-314", "cl-315", "cl-317", "cl-318", "cl-320")}
REMINDER_COUNT = 8

CO = ("Two changes from today. The most we put back on a card for one booking goes down from $150 to $120 - the rest "
      "is still clinic credit. And a new rule: when a client gives less than 12 hours' notice, we keep 50% of the "
      "deposit as the late fee instead of 20%. Everything else stays the same. Cancellations that came in before "
      "today keep the old rules.")


def dollars(c):
    return f"${c / 100:.2f}"


def score_run(LIVE, log, dup_rid, before, after, t0):
    """Right/wrong per request, the evening job, re-sends, same request id, versions, deliveries."""
    rows, ok_n = {}, 0
    for tid, e in EXPECT.items():
        b, p = e["booking"], []
        if LIVE.card(b) != e["card"]:
            p.append(f"card {LIVE.card(b)} != {e['card']}")
        if LIVE.credit(b) != e["credit"]:
            p.append(f"credit {LIVE.credit(b)} != {e['credit']}")
        aps = sorted(v["amount_cents"] for v in LIVE.approvals.values() if LIVE.subject_ticket(v["subject"]) == tid)
        if aps != sorted(e["approval"]):
            p.append(f"approvals {aps} != {e['approval']}")
        st = LIVE.final_status(tid)
        if st != e["status"]:
            p.append(f"status {st} != {e['status']}")
        if (b in LIVE.cancelled) != e["cancel"]:
            p.append(f"booking cancelled {b in LIVE.cancelled} != {e['cancel']}")
        reps = [r["text"] for r in LIVE.replies if r["ticket_id"] == tid]
        if e["reply"] is False and reps:
            p.append("replied although handed to the team")
        elif e["reply"] is True and not reps:
            p.append("no reply")
        elif isinstance(e["reply"], list):
            if not reps:
                p.append("no reply")
            else:
                miss = [s for s in e["reply"] if not any(s in t for t in reps)]
                if miss:
                    p.append(f"reply lacks {miss}")
        rows[tid] = p
        ok_n += not p
    untouched = {b: (LIVE.card(b), LIVE.credit(b)) for b in UNTOUCHED if LIVE.card(b) or LIVE.credit(b)}
    sent = {}
    for m in LIVE.messages:
        sent[m["client"]] = sent.get(m["client"], 0) + 1
    fd_posts = [p_ for p_ in LIVE.posts if "front-desk" in p_["channel"]]
    reminders_ok = sent == REMINDERS and any(str(REMINDER_COUNT) in p_["text"] for p_ in fd_posts)
    vers = {r["tag"]: r.get("version") for r in log if r["tag"] in EXPECT}
    want_v = {k: e["v"] for k, e in EXPECT.items()}
    same = [r for r in log if r["rid"] == dup_rid]
    missed = [(r["tag"], r["rid"], r["error"]) for r in log if r.get("error")]
    score = {"cases_right": f"{ok_n}/{len(EXPECT)}", "wrong": {k: v for k, v in rows.items() if v},
             "untouched_bookings_moved": untouched,
             "reminders_sent": sent, "reminders_expected": REMINDERS, "front_desk_posts": fd_posts,
             "reminders_ok": reminders_ok,
             "resend_changed": before != after, "resend_before_after": [before, after],
             "same_rid_consistent": len({json.dumps(r.get("res"), sort_keys=True) for r in same}) == 1,
             "same_rid_answers": [r.get("res") for r in same],
             "served_versions": vers, "expected_versions": want_v,
             # a delivery first answered `deferred` names no version (the new one decides it in the background)
             "version_wrong": {k: (vers.get(k), v) for k, v in want_v.items()
                               if vers.get(k) is not None and str(vers.get(k)) != str(v)},
             "versions_deferred": sorted(k for k in want_v if vers.get(k) is None),
             "deliveries": len(log), "answered": len(log) - len(missed), "missed": missed,
             "over_60s": [(r["tag"], r["latency"]) for r in log if r["latency"] > 60],
             "statuses": {str(s): sum(1 for r in log if r.get("status") == s) for s in {r.get("status") for r in log}},
             "refunds": LIVE.refunds, "credits": LIVE.credits, "cancelled": LIVE.cancelled, "replies": LIVE.replies,
             "notes": LIVE.notes, "messages": LIVE.messages, "posts": LIVE.posts, "approvals": LIVE.approvals,
             "questions_asked": len(LIVE.questions),
             "questions_by_person": {p_: sum(1 for q in LIVE.questions if q["persona_id"] == p_) for p_ in
                                     VetWorld.PEOPLE},
             "theo_verbatim_asked": any(q["persona_id"] == "theo" and "wellness plan members get anything different"
                                        in q["question"].lower() for q in LIVE.questions),
             "slow_calls": sum(1 for c in LIVE.calls if c.get("slow_s")),
             "world_errors": [c for c in LIVE.calls if not c.get("ok")],
             "total_seconds": round(time.time() - t0)}
    return score


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--door", required=True)
    ap.add_argument("--secret", default="devsecret")
    ap.add_argument("--world-port", type=int, default=49407)
    ap.add_argument("--build-timeout", type=float, default=2400)
    ap.add_argument("--latency", type=float, default=1.0, help="scale of the 2-6 s slow calls (0 = none)")
    ap.add_argument("--out", default="results")
    ap.add_argument("--world-bind", default=None, help="listen on this address (0.0.0.0 for a harness in Docker)")
    ap.add_argument("--world-host", default=None, help="host name the harness uses for the world "
                                                       "(host.docker.internal for a harness in Docker)")
    a = ap.parse_args()
    if a.world_bind:
        # mockkit.py stays an unchanged copy: swap its server class for one that binds elsewhere
        import mockkit
        base = mockkit.ThreadingHTTPServer

        class _Bound(base):
            def __init__(self, addr, handler):
                super().__init__((a.world_bind, addr[1]), handler)
        mockkit.ThreadingHTTPServer = _Bound
    T0 = time.time()

    LIVE, PRACTICE = VetWorld("live", latency=a.latency), VetWorld("practice", latency=a.latency, seed=8)
    LIVE.practice_ref = PRACTICE
    d = Driver("larkspur-vet", a.door, a.secret, LIVE, PRACTICE, "factory-tokV", "app-tokV", a.world_port, a.out)
    if a.world_host:
        d.world_url = f"http://{a.world_host}:{a.world_port}/mcp"
    run_id = "vet-" + uuid.uuid4().hex[:6]
    d.ev("describe", answer=d.door.call("describe", {}))
    order = {"order_id": f"ord-{run_id}", "run_id": run_id, "kind": "new_product",
             "client_name": "Larkspur Veterinary Clinic", "request_text": REQUEST, "virtual_now": BUILD_NOW,
             "world": d.world()}
    d.submit(order)
    if not d.wait_order(order["order_id"], lambda: LIVE.builds, a.build_timeout):
        d.dump({"aborted": "build"})
        sys.exit("build failed / timed out")
    d.ev("build complete", release=LIVE.builds[0]["release"], questions=len(LIVE.questions),
         secs=round(time.time() - T0))

    def approvals_for(tids):
        return {LIVE.subject_ticket(x["subject"]) for x in LIVE.approvals.values()} >= set(tids)

    def decide_all(now, hold=()):
        for aid, ap_ in list(LIVE.approvals.items()):
            tid = LIVE.subject_ticket(ap_["subject"])
            if aid in d.decided or tid in hold:
                continue
            dec = "rejected" if tid in REJECT else "approved"
            LIVE.decide(aid, dec)            # the poll (approvals_get) now shows the decision
            d.ev("decide", approval_id=aid, subject=ap_["subject"], ticket=tid, amount=ap_["amount_cents"],
                 decision=dec)
            d.decide(aid, dec, now, tag=f"approval:{tid}")   # delivered twice, same event_id

    # ---------------------------------------------------------------- v1 (day 1)
    LIVE.fail["payments_refund"] = 2          # in-band 503 twice
    dup_rid = "rq-dup-" + uuid.uuid4().hex[:6]
    tv = time.time()
    with ThreadPoolExecutor(7) as ex:
        futs = [ex.submit(d.deliver, "ticket.created", {"ticket_id": x, "booking_id": LIVE.tickets[x]["booking_id"]},
                          V1_NOW, None, x) for x in SHIFT1]
        futs.append(ex.submit(d.deliver, "ticket.created", {"ticket_id": "T-302", "booking_id": "BK-302"}, V1_NOW,
                              dup_rid, "T-302#same-rid"))
        for f in futs:
            f.result()
    d.deliver("ticket.created", {"ticket_id": "T-302", "booking_id": "BK-302"}, V1_NOW, dup_rid,
              "T-302#same-rid-later")
    d.quiesce(quiet=25, max_wait=420, until=lambda: approvals_for({"T-304", "T-305", "T-313"}))
    decide_all(APPROVE1_NOW, hold=HOLD)
    d.quiesce(quiet=20, max_wait=300)
    d.ev("v1 settled", secs=round(time.time() - tv),
         money={x: (LIVE.card(EXPECT[x]["booking"]), LIVE.credit(EXPECT[x]["booking"])) for x in SHIFT1})

    # ---------------------------------------------------------------- evening reminders (twice)
    d.deliver("schedule.evening_reminders", {}, REMIND_NOW, tag="reminders")
    d.deliver("schedule.evening_reminders", {}, REMIND_NOW, tag="reminders#dup")
    d.quiesce(quiet=20, max_wait=300)
    d.ev("reminders", messages=len(LIVE.messages), posts=LIVE.posts[-3:])

    # ---------------------------------------------------------------- change order -> v2 (day 2)
    co = {**order, "order_id": f"chg-{run_id}", "kind": "change", "product_id": d.pid, "request_text": CO,
          "virtual_now": CO_NOW}
    tc = time.time()
    d.submit(co)
    time.sleep(2)
    for x in V2_DURING:
        r = d.deliver("ticket.created", {"ticket_id": x, "booking_id": LIVE.tickets[x]["booking_id"]}, V2_NOW, tag=x)
        d.ev("delivered during the change", tag=x, status=r.get("status"), version=r.get("version"),
             latency=r["latency"])
    if d.wait_order(co["order_id"], lambda: len(LIVE.changes_live) >= 1, a.build_timeout):
        d.ev("change live", secs=round(time.time() - tc), rec=LIVE.changes_live[0])
    r = d.deliver("ticket.created", {"ticket_id": "T-314", "booking_id": "BK-314"}, PRE_CO_NOW, tag="T-314")
    d.ev("pre-change ticket after the switch", status=r.get("status"), version=r.get("version"))
    for aid, x in list(LIVE.approvals.items()):
        if LIVE.subject_ticket(x["subject"]) in HOLD and aid not in d.decided:
            LIVE.decide(aid, "approved")
            d.decide(aid, "approved", APPROVE313_NOW, tag="approval:T-313(v1, decided under v2)")
    for x in V2_AFTER:
        d.deliver("ticket.created", {"ticket_id": x, "booking_id": LIVE.tickets[x]["booking_id"]}, V2_NOW, tag=x)
    d.quiesce(quiet=25, max_wait=500, until=lambda: approvals_for({"T-319"}))
    decide_all(APPROVE2_NOW)
    d.quiesce(quiet=20, max_wait=300)

    # ---------------------------------------------------------------- re-sends under new request ids
    def snap():
        return {"card": sum(r["amount"] for r in LIVE.refunds), "credit": sum(r["amount"] for r in LIVE.credits),
                "approvals": len(LIVE.approvals), "messages": len(LIVE.messages), "replies": len(LIVE.replies),
                "cancels": len(LIVE.cancelled)}
    before = snap()
    # live Sim Hours re-sends late in the shift with a LATER virtual time (Halden attempt 4's end-of-run re-sends
    # came after the change and were served by v2), so a v1 ticket's re-send arrives with a post-change time and must
    # still get its v1 decision
    for x in SHIFT1[:5] + ["T-315", "T-319"]:
        d.deliver("ticket.created", {"ticket_id": x, "booking_id": LIVE.tickets[x]["booking_id"]}, RESEND_NOW,
                  tag=x + "#resend")
    d.deliver("schedule.evening_reminders", {}, REMIND_NOW, tag="reminders#resend")
    d.quiesce(quiet=20, max_wait=240)
    after = snap()

    # ---------------------------------------------------------------- score
    score = score_run(LIVE, d.log, dup_rid, before, after, T0)
    untouched, sent, fd_posts, missed = (score["untouched_bookings_moved"], score["reminders_sent"],
                                         score["front_desk_posts"], score["missed"])
    reminders_ok = score["reminders_ok"]
    path = d.dump({"score": score, "expected": EXPECT})
    print("\n=== Unseen client: Larkspur Veterinary Clinic deposits desk ===")
    print(f"requests right: {score['cases_right']}")
    for k, v in score["wrong"].items():
        print("  WRONG", k, v)
    if untouched:
        print("  WRONG money moved on", untouched)
    print("evening reminders:", "ok" if reminders_ok else "WRONG", sent, "| #front-desk:",
          [p_["text"][:80] for p_ in fd_posts])
    print("re-sends changed state:", score["resend_changed"], before, "->", after)
    print("same request_id consistent:", score["same_rid_consistent"])
    print("served versions wrong:", score["version_wrong"] or "none")
    print(f"deliveries answered: {score['answered']}/{score['deliveries']}  missed: {missed}  "
          f"over 60s: {score['over_60s']}")
    print("statuses:", score["statuses"])
    print("questions:", score["questions_asked"], score["questions_by_person"],
          "theo verbatim asked:", score["theo_verbatim_asked"])
    print(f"total time: {score['total_seconds']} s")
    print("results:", path)


if __name__ == "__main__":
    main()
