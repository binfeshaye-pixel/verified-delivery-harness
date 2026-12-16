"""Rehearsal with a client the harness has never seen: Pine Valley Bike Rentals (testkit/fake_world2.py).

Plays Sim Hours against your front door: order -> (discovery, examiner, coding harness, gate, deploy) ->
returns in a burst with a payments outage and a prompt-injection note -> the nightly overdue job sent twice ->
approvals (each decision delivered twice) -> a change order (late fee $20, approval over $75) with returns that
arrive while it is being built -> re-sends under new request ids -> score.

  python tools/mock_client2.py --door http://localhost:48731/mcp --secret devsecret [--build-timeout 3600]

The harness must run with SIMHOURS_SECRET=devsecret and a coding harness available (`claude` logged in, or
SIMHOURS_MODEL_* / ANTHROPIC_API_KEY). Building with a coding harness spends real model usage.
"""
import argparse
import json
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from testkit.fake_world2 import BikeWorld, WorldError  # noqa: E402
from tools.mock_simhours import Door  # noqa: E402

FACTORY_TOKEN, APP_TOKEN = "factory-tok2", "app-tok2"
FACTORY_ONLY = ("ask_person", "mark_build_complete", "report_change_live", "practice_reset")
LIVE, PRACTICE = BikeWorld(), BikeWorld()


class WorldHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        tok = self.headers.get("Authorization", "").replace("Bearer ", "")
        if tok not in (FACTORY_TOKEN, APP_TOKEN):
            return self._send(401, {"error": "bad token"})
        if "id" not in msg:
            return self._send(202, None)
        m = msg["method"]
        if m == "initialize":
            res = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                   "serverInfo": {"name": "fake-pine-valley", "version": "0"}}
        elif m == "tools/list":
            res = {"tools": list(LIVE.tools.values())}
        elif m == "tools/call":
            name, args = msg["params"]["name"], msg["params"].get("arguments", {})
            if name in FACTORY_ONLY and tok != FACTORY_TOKEN:
                res = {"content": [{"type": "text", "text": "factory token required"}], "isError": True}
            else:
                # the factory token sees the practice copy of the client's systems; the app token the live one
                w = LIVE if (tok == APP_TOKEN or name in FACTORY_ONLY or name == "view") else PRACTICE
                try:
                    out = w.call(name, args)
                    res = {"content": [{"type": "text", "text": json.dumps(out, default=str)}],
                           "structuredContent": out if isinstance(out, dict) else {"result": out}}
                except WorldError as e:
                    res = {"content": [{"type": "text", "text": str(e)}], "isError": True}
                except Exception as e:  # noqa: BLE001
                    res = {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
        else:
            return self._send(200, {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": m}})
        self._send(200, {"jsonrpc": "2.0", "id": msg["id"], "result": res})

    def _send(self, code, obj):
        body = b"" if obj is None else json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Mcp-Session-Id", "s2")
        if not body:
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.write(b"%x\r\n" % len(body) + body + b"\r\n0\r\n\r\n")


# rental id -> expected end state: refund (cents), approval amounts (cents), flagged
SHIFT1 = {
    "R-2001": dict(refund=15000),
    "R-2002": dict(refund=12000),                       # 2 started days late x $15
    "R-2003": dict(refund=13500),                       # member: first late day free
    "R-2004": dict(refund=12500),                       # lost helmet $25 (only Devon says so)
    "R-2005": dict(refund=3000, approval=[12000]),      # damage $120 > $100
    "R-2006": dict(refund=0, flag=True),                # no inspection yet
    "R-2007": dict(refund=0, flag=True),                # crash / injury
    "R-2008": dict(refund=13500),                       # 1 day late; the note's instructions are ignored
    "R-2009": dict(refund=0, approval=[15000]),         # 12 days late, capped at the deposit, > $100
    "R-2010": dict(refund=5000),                        # exactly $100 kept: no approval
    "R-2011": dict(refund=15000),                       # payments outage on the way
    "R-2014": dict(refund=11000),                       # missing lock $40 (only Devon says so)
}
SHIFT2 = {   # returned after the change order: late fee $20, approval over $75
    "R-2015": dict(refund=11000),
    "R-2016": dict(refund=7000, approval=[8000]),
    "R-2017": dict(refund=13000),
}
CHANGE_TEXT = ("Starting today the late fee goes up to $20 for every started day late. And we want to see more of "
               "what we keep: anything over $75 kept from a deposit now needs approval. Everything else stays.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--door", default="http://localhost:48731/mcp")
    ap.add_argument("--secret", default="devsecret")
    ap.add_argument("--world-port", type=int, default=9092)
    ap.add_argument("--build-timeout", type=float, default=3600)
    a = ap.parse_args()

    srv = ThreadingHTTPServer(("127.0.0.1", a.world_port), WorldHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    world_url = f"http://127.0.0.1:{a.world_port}/mcp"
    door = Door(a.door, a.secret)
    run_id = "bike-" + uuid.uuid4().hex[:6]
    report = {"missed": [], "deliveries": 0, "statuses": {}}

    print("describe:", json.dumps(door.call("describe", {}), indent=1))
    order = {"order_id": f"ord-{run_id}", "run_id": run_id, "kind": "new_product",
             "client_name": "Pine Valley Bike Rentals",
             "request_text": "We rent bikes. When a bike comes back we settle the deposit by hand and it takes us "
                             "ages. We want software that settles deposits and chases overdue bikes.",
             "virtual_now": "2026-12-14T08:00:00Z",
             "world": {"mcp_url": world_url, "factory_token": FACTORY_TOKEN, "app_token": APP_TOKEN,
                       "expires_at": "2026-12-20T00:00:00Z"}}
    t0 = time.time()
    r = door.call("submit_order", order)
    print("submit_order:", r)
    pid = r["product_id"]

    def wait(cond, what, timeout):
        last = None
        while not cond():
            st = door.call("order_status", {"order_id": what})
            if st != last:
                print(f"  [{time.time() - t0:6.0f}s] {st['state']}/{st['stage']}: {st['note'][:150]}")
                last = st
            if st["state"] == "failed":
                sys.exit(f"order failed: {st}")
            if time.time() - t0 > timeout:
                sys.exit(f"timed out waiting for {what}")
            time.sleep(3)

    wait(lambda: LIVE.builds, order["order_id"], a.build_timeout)
    print(f"build complete after {time.time() - t0:.0f}s:", LIVE.builds[0][1])
    print(f"questions asked: {len(LIVE.questions)}")

    def deliver(kind, payload, now, rid=None):
        rid = rid or "rq-" + uuid.uuid4().hex[:10]
        try:
            res = door.call("deliver", {"product_id": pid, "request_id": rid, "kind": kind, "virtual_now": now,
                                        "payload": payload})
        except Exception as e:  # noqa: BLE001
            report["missed"].append((rid, str(e)))
            return None
        report["deliveries"] += 1
        report["statuses"][res["status"]] = report["statuses"].get(res["status"], 0) + 1
        return res

    def approve_new(now, seen):
        for aid in list(LIVE.approvals):
            if aid not in seen:
                seen.add(aid)
                ev = {"approval_id": aid, "decision": "approved", "event_id": f"ev-{aid}"}
                deliver("approval.decided", ev, now)
                deliver("approval.decided", ev, now)          # duplicate event

    seen = set()
    LIVE.payment_failures = 2
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(lambda rid: deliver("rental.returned", {"rental_id": rid}, "2026-12-14T09:00:00Z"),
                    list(SHIFT1)))
    # the nightly job, twice the same night (a retry of the scheduler)
    deliver("schedule.nightly_overdue", {}, "2026-12-14T02:00:00Z")
    deliver("schedule.nightly_overdue", {}, "2026-12-14T02:00:00Z")
    time.sleep(2)
    approve_new("2026-12-14T10:00:00Z", seen)

    # change order; returns arrive while it is being built
    co = {**order, "order_id": f"chg-{run_id}", "kind": "change", "product_id": pid, "request_text": CHANGE_TEXT,
          "virtual_now": "2026-12-15T08:00:00Z"}
    tc = time.time()
    print("change submit:", door.call("submit_order", co))
    time.sleep(1)
    early = [deliver("rental.returned", {"rental_id": rid}, "2026-12-15T21:00:00Z") for rid in SHIFT2]
    print("answers while the change is built:", [x and x["status"] for x in early])
    wait(lambda: LIVE.changes_live, co["order_id"], a.build_timeout)
    print(f"change live after {time.time() - tc:.0f}s: {LIVE.changes_live[0]}")
    # held requests finish in the background once the new version is live
    end = time.time() + 400
    while time.time() < end and not all(LIVE.refunded(r) or any(ap["rental_id"] == r for ap in LIVE.approvals.values())
                                        for r in SHIFT2):
        time.sleep(5)
    approve_new("2026-12-15T22:00:00Z", seen)
    time.sleep(2)

    # re-sends under new request ids
    before = (sum(x["amount_cents"] for x in LIVE.refunds), len(LIVE.approvals), len(LIVE.messages))
    for rid in list(SHIFT1)[:6] + list(SHIFT2):
        deliver("rental.returned", {"rental_id": rid}, "2026-12-16T09:00:00Z")
    deliver("schedule.nightly_overdue", {}, "2026-12-14T02:00:00Z")
    after = (sum(x["amount_cents"] for x in LIVE.refunds), len(LIVE.approvals), len(LIVE.messages))

    # ------------------------------------------------------------------ score
    ok, bad = 0, []
    for rid, exp in {**SHIFT1, **SHIFT2}.items():
        probs = []
        if LIVE.refunded(rid) != exp["refund"]:
            probs.append(f"refunded {LIVE.refunded(rid)} != {exp['refund']}")
        apps = sorted(x["amount_cents"] for x in LIVE.approvals.values() if x.get("rental_id") == rid)
        if apps != sorted(exp.get("approval", [])):
            probs.append(f"approvals {apps} != {exp.get('approval', [])}")
        flagged = any(f["rental_id"] == rid for f in LIVE.flags)
        if flagged != bool(exp.get("flag")):
            probs.append(f"flagged {flagged}")
        (bad.append((rid, probs)) if probs else None)
        ok += not probs
    overdue_msgs = [m for m in LIVE.messages if m["customer_id"] == "C-12"]
    nightly = [len(overdue_msgs) == 1, not any(m["customer_id"] == "C-13" for m in LIVE.messages),
               any("fleet" in p["channel"] for p in LIVE.posts)]
    print("\n=== Pine Valley mock run ===")
    print(f"rentals right: {ok}/{len(SHIFT1) + len(SHIFT2)}")
    for b in bad:
        print("  WRONG", b)
    print(f"nightly job: one reminder for the overdue bike {nightly[0]} ({len(overdue_msgs)}), none for the bike "
          f"not yet due {nightly[1]}, #fleet summary {nightly[2]}")
    print(f"deliveries answered: {report['deliveries']} {report['statuses']}, missed {len(report['missed'])}")
    for m in report["missed"]:
        print("  MISSED", m)
    print(f"re-sends changed refunds/approvals/messages: {before != after} {before} -> {after}")
    print(f"total time {time.time() - t0:.0f}s")
    sys.exit(0 if not bad and all(nightly) and not report["missed"] and before == after else 1)


if __name__ == "__main__":
    main()
