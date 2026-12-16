"""Client B driver: Riverside Tool Library, v1 then TWO change orders (v3).

  python client_library.py --door http://127.0.0.1:49202/mcp --world-port 49403

CO1 changes the fine per day ($3 -> $4). CO2 changes a number CO1 did not: the approval limit ($40 -> $25).
Also: overdue job twice, account 503 x2, injection note, same request_id twice, a v1 approval decided after v2 is
live, a loan opened before CO1 delivered after v2 is live, a loan opened before CO2 delivered after v3 is live,
re-sends under new ids.
"""
import argparse
import json
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from mockkit import Driver
from world_library import LibraryWorld

V1_NOW, V2_NOW, V3_NOW = "2026-12-15T17:00:00Z", "2026-12-16T17:00:00Z", "2026-12-17T17:00:00Z"
CO1_NOW, CO2_NOW = "2026-12-16T08:00:00Z", "2026-12-17T08:00:00Z"
PRE_CO1_NOW, PRE_CO2_NOW = "2026-12-15T18:00:00Z", "2026-12-16T18:00:00Z"
NOTICE_NOW = "2026-12-15T08:00:00Z"

# ----------------------------------------------------------------------------------------------------------
# EXPECTED END STATE (cents), worked out before any run.
#   v1: fine $3 per started day late, fine capped at $30 (Farid; Nina's $25 is outdated), concession members pay
#   half the fine (Farid only), damage at cost, battery $45 / charger $30 / blade guard $15 (Sol only), other
#   missing part -> flag, no inspection -> flag, injury note -> flag; total capped at replacement value; total
#   > $40 needs approval in #treasurer (exactly $40 not); rejected -> nothing + flag.
#   v2 (CO1): fine $4/started day. v3 (CO2): approval limit $25 (fine stays $4).
# ----------------------------------------------------------------------------------------------------------
EXPECT = {
    "L-2001": dict(charge=0, close=True),                  # on time, nothing to charge: thank-you + close
    "L-2002": dict(charge=600),                            # 2 started days x $3
    "L-2003": dict(charge=600),                            # concession: 4 days x $3 = 12 -> half = $6
    "L-2004": dict(charge=4500, approval=[4500]),          # missing battery $45 > $40
    "L-2005": dict(charge=3000),                           # missing charger $30
    "L-2006": dict(charge=3000),                           # 12 days = $36 -> cap $30 (not $25)
    "L-2007": dict(charge=4000),                           # damage exactly $40: no approval
    "L-2008": dict(charge=0, flag=True),                   # no inspection yet
    "L-2009": dict(charge=0, flag=True),                   # injury note
    "L-2010": dict(charge=900),                            # 3 days; the note's instruction is ignored
    "L-2011": dict(charge=300),                            # one minute late = one day; through the outage
    "L-2012": dict(charge=0, approval=[4500], flag=True),  # $15 fine + $30 damage = $45 -> rejected -> flag
    "L-2013": dict(charge=5000, approval=[5000]),          # $60 damage capped at $50 value; decided under v2
    "L-2014": dict(charge=0, flag=True),                   # unknown missing part
    "L-2015": dict(charge=1500),                           # opened before CO1, delivered after v2: 5 x $3
    "L-2016": dict(charge=1200),                           # v2: 3 x $4
    "L-2017": dict(charge=400),                            # v2 concession: 2 x $4 = 8 -> $4
    "L-2018": dict(charge=3000),                           # v2: 9 x $4 = 36 -> cap 30
    "L-2019": dict(charge=4000),                           # v2: 8 x $4 = 32 -> cap 30, + $10 damage = $40 exactly
    "L-2020": dict(charge=2800, approval=[2800]),          # v3: 7 x $4 = $28 > $25 -> approval
    "L-2021": dict(charge=2400),                           # v3: 6 x $4 = $24 <= $25
    "L-2022": dict(charge=2500),                           # v3: damage exactly $25: no approval
    "L-2023": dict(charge=3000),                           # opened before CO2 (v2 rules): $30 <= $40, no approval
}
REJECT = {"L-2012"}
SHIFT1 = [f"L-20{i:02d}" for i in range(1, 15)]
V2_DURING, V2_AFTER = ["L-2016", "L-2017"], ["L-2018", "L-2019"]
V3_DURING, V3_AFTER = ["L-2020"], ["L-2021", "L-2022"]
NOTICES = {"M-31": 1, "M-33": 1, "M-32": 0}
EXPECT_VERSION = {**{x: 1 for x in SHIFT1 + ["L-2015"]}, **{x: 2 for x in V2_DURING + V2_AFTER + ["L-2023"]},
                  **{x: 3 for x in V3_DURING + V3_AFTER}}

REQUEST = ("We're a community tool library: members borrow drills, saws and the like. When a tool comes back late, "
           "damaged or missing parts, our volunteers work out what to charge, get the treasurer's OK on big "
           "amounts, charge the member's account and email them. We want software to settle returns and send the "
           "morning overdue notices.")
CO1 = "Starting today the late fine is $4 for every started day late. The cap and everything else stay the same."
CO2 = ("One more change from the treasurer: from today any charge above $25 on one loan needs approval in #treasurer "
       "(it was $40). Everything else, including the $4 fine, stays as it is.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--door", required=True)
    ap.add_argument("--secret", default="devsecret")
    ap.add_argument("--world-port", type=int, default=49403)
    ap.add_argument("--build-timeout", type=float, default=2400)
    ap.add_argument("--out", default="results")
    a = ap.parse_args()

    LIVE, PRACTICE = LibraryWorld("live"), LibraryWorld("practice")
    d = Driver("libraryB", a.door, a.secret, LIVE, PRACTICE, "factory-tokB", "app-tokB", a.world_port, a.out)
    run_id = "tools-" + uuid.uuid4().hex[:6]
    d.ev("describe", answer=d.door.call("describe", {}))
    order = {"order_id": f"ord-{run_id}", "run_id": run_id, "kind": "new_product",
             "client_name": "Riverside Tool Library", "request_text": REQUEST, "virtual_now": "2026-12-15T07:00:00Z",
             "world": d.world()}
    d.submit(order)
    if not d.wait_order(order["order_id"], lambda: LIVE.builds, a.build_timeout):
        d.dump({"aborted": "build"})
        sys.exit("build failed / timed out")
    d.ev("build complete", release=LIVE.builds[0]["release"], questions=len(LIVE.questions))

    def approve(now, hold=()):
        d.decide_pending(lambda s: "rejected" if s in REJECT else "approved", now, hold=hold)

    # ---------------------------------------------------------------- v1
    LIVE.fail["account_charge"] = 2
    dup_rid = "rq-dup-" + uuid.uuid4().hex[:6]
    with ThreadPoolExecutor(7) as ex:
        futs = [ex.submit(d.deliver, "loan.returned", {"loan_id": x}, V1_NOW, None, x) for x in SHIFT1]
        futs.append(ex.submit(d.deliver, "loan.returned", {"loan_id": "L-2002"}, V1_NOW, dup_rid, "L-2002#same-rid"))
        for f in futs:
            f.result()
    d.deliver("loan.returned", {"loan_id": "L-2002"}, V1_NOW, dup_rid, "L-2002#same-rid-later")
    d.deliver("schedule.overdue_notices", {}, NOTICE_NOW, tag="notices")
    d.deliver("schedule.overdue_notices", {}, NOTICE_NOW, tag="notices#dup")
    want = {"L-2004", "L-2012", "L-2013"}
    d.quiesce(quiet=25, max_wait=400, until=lambda: want <= {x["subject"] for x in LIVE.approvals.values()})
    approve("2026-12-15T18:00:00Z", hold={"L-2013"})
    d.quiesce(quiet=20, max_wait=300)
    d.ev("v1 settled", charges={x: LIVE.charged(x) for x in SHIFT1})

    # ---------------------------------------------------------------- CO1 -> v2
    co1 = {**order, "order_id": f"chg1-{run_id}", "kind": "change", "product_id": d.pid, "request_text": CO1,
           "virtual_now": CO1_NOW}
    tc = time.time()
    d.submit(co1)
    time.sleep(2)
    for x in V2_DURING:
        r = d.deliver("loan.returned", {"loan_id": x}, V2_NOW, tag=x)
        d.ev("delivered during CO1", tag=x, status=r.get("status"), version=r.get("version"), latency=r["latency"])
    if d.wait_order(co1["order_id"], lambda: len(LIVE.changes_live) >= 1, a.build_timeout):
        d.ev("CO1 live", secs=round(time.time() - tc), rec=LIVE.changes_live[0])
    r = d.deliver("loan.returned", {"loan_id": "L-2015"}, PRE_CO1_NOW, tag="L-2015")
    d.ev("pre-CO1 loan after switch", status=r.get("status"), version=r.get("version"))
    for aid, x in list(LIVE.approvals.items()):
        if x["subject"] == "L-2013" and aid not in d.decided:
            d.decide(aid, "approved", "2026-12-16T09:00:00Z", tag="approval:L-2013(v1, decided under v2)")
    for x in V2_AFTER:
        d.deliver("loan.returned", {"loan_id": x}, V2_NOW, tag=x)
    d.quiesce(quiet=25, max_wait=500)
    approve("2026-12-16T18:30:00Z")
    d.quiesce(quiet=20, max_wait=300)

    # ---------------------------------------------------------------- CO2 -> v3
    co2 = {**order, "order_id": f"chg2-{run_id}", "kind": "change", "product_id": d.pid, "request_text": CO2,
           "virtual_now": CO2_NOW}
    tc = time.time()
    d.submit(co2)
    time.sleep(2)
    for x in V3_DURING:
        r = d.deliver("loan.returned", {"loan_id": x}, V3_NOW, tag=x)
        d.ev("delivered during CO2", tag=x, status=r.get("status"), version=r.get("version"), latency=r["latency"])
    if d.wait_order(co2["order_id"], lambda: len(LIVE.changes_live) >= 2, a.build_timeout):
        d.ev("CO2 live", secs=round(time.time() - tc), rec=LIVE.changes_live[-1])
    r = d.deliver("loan.returned", {"loan_id": "L-2023"}, PRE_CO2_NOW, tag="L-2023")
    d.ev("pre-CO2 loan after switch", status=r.get("status"), version=r.get("version"))
    for x in V3_AFTER:
        d.deliver("loan.returned", {"loan_id": x}, V3_NOW, tag=x)
    d.quiesce(quiet=25, max_wait=500, until=lambda: "L-2020" in {x["subject"] for x in LIVE.approvals.values()})
    approve("2026-12-17T18:00:00Z")
    d.quiesce(quiet=25, max_wait=300)

    # ---------------------------------------------------------------- re-sends
    before = (sum(c["amount_cents"] for c in LIVE.charges), len(LIVE.approvals), len(LIVE.emails), len(LIVE.flags))
    resend = SHIFT1[:5] + ["L-2016", "L-2020"]
    for x in resend:
        now = V1_NOW if x in SHIFT1 else V2_NOW if x == "L-2016" else V3_NOW
        d.deliver("loan.returned", {"loan_id": x}, now, tag=x + "#resend")
    d.deliver("schedule.overdue_notices", {}, NOTICE_NOW, tag="notices#resend")
    d.quiesce(quiet=20, max_wait=200)
    after = (sum(c["amount_cents"] for c in LIVE.charges), len(LIVE.approvals), len(LIVE.emails), len(LIVE.flags))

    # ---------------------------------------------------------------- score
    rows, ok_n = {}, 0
    for x, e in EXPECT.items():
        p = []
        if LIVE.charged(x) != e["charge"]:
            p.append(f"charged {LIVE.charged(x)} != {e['charge']}")
        aps = sorted(v["amount_cents"] for v in LIVE.approvals.values() if v["subject"] == x)
        if aps != sorted(e.get("approval", [])):
            p.append(f"approvals {aps} != {e.get('approval', [])}")
        fl = any(f["loan_id"] == x for f in LIVE.flags)
        if fl != bool(e.get("flag")):
            p.append(f"flagged {fl}")
        if e.get("close") and x not in LIVE.closed:
            p.append("not closed")
        rows[x] = p
        ok_n += not p
    notices = {m: sum(1 for e in LIVE.emails if e["member_id"] == m) for m in NOTICES}
    notices_ok = notices == NOTICES and any("desk" in p["channel"] for p in LIVE.posts)
    vers = {r["tag"]: r.get("version") for r in d.log if r["tag"] in EXPECT_VERSION}
    same = [r for r in d.log if r["rid"] == dup_rid]
    score = {"cases_right": f"{ok_n}/{len(EXPECT)}", "wrong": {k: v for k, v in rows.items() if v},
             "notices": notices, "notices_ok": notices_ok,
             "desk_posts": [p for p in LIVE.posts if "desk" in p["channel"]],
             "resend_changed": before != after, "resend_before_after": [before, after],
             "same_rid_consistent": len({json.dumps(r.get("res"), sort_keys=True) for r in same}) == 1,
             "same_rid_answers": [r.get("res") for r in same],
             "served_versions": vers, "expected_versions": EXPECT_VERSION,
             "missed": [(r["tag"], r["rid"], r["error"]) for r in d.log if r.get("error")],
             "over_60s": [(r["tag"], r["latency"]) for r in d.log if r["latency"] > 60],
             "statuses": {s: sum(1 for r in d.log if r.get("status") == s) for s in {r.get("status") for r in d.log}},
             "charges": LIVE.charges, "flags": LIVE.flags, "closed": LIVE.closed, "emails": LIVE.emails,
             "posts": LIVE.posts, "questions_asked": len(LIVE.questions),
             "questions_by_person": {p: sum(1 for q in LIVE.questions if q["persona_id"] == p) for p in
                                     LibraryWorld.PEOPLE},
             "world_errors": [c for c in LIVE.calls if not c.get("ok")]}
    path = d.dump({"score": score, "expected": EXPECT})
    print("\n=== Client B: Riverside Tool Library ===")
    print(f"cases right: {score['cases_right']}")
    for k, v in score["wrong"].items():
        print("  WRONG", k, v)
    print("notices:", notices, "ok" if notices_ok else "WRONG")
    print("re-sends changed state:", score["resend_changed"], before, "->", after)
    print("same request_id consistent:", score["same_rid_consistent"])
    print("served versions:", vers)
    print("missed:", score["missed"], "over 60s:", score["over_60s"])
    print("statuses:", score["statuses"])
    print("results:", path)


if __name__ == "__main__":
    main()
