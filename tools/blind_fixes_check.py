"""Re-runs the 2026-12-19 blind-test reproductions (GPT 6.2 Sol, Gemini Hydrogen) against the harness, plus the
2026-12-20 row-grading findings (expected status in the repair report, given-up delivery, change-order mold).

Local, mock worlds only; no model is called.   python -B tools/blind_fixes_check.py   (exit 1 on any failure)
"""
import base64, hashlib, hmac, json, os, pathlib, sys, tempfile, threading, time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request, urlopen
sys.path.insert(0, os.getcwd())
os.environ["HARNESS_CHANGE_HOLD_S"] = "900"
from harness import discover, agents, server
from harness.factory import Factory
from harness.agent_gate import run_check, run_gate, failure_report, public_summary, _symptom
from harness.discovery import _answer_text, MAX_QUESTIONS
from harness.discover import probe, QUESTION_CAP
import harness.discover as D

R = {}
def ok(name, cond, info=""):
    R[name] = bool(cond)
    print(("PASS " if cond else "FAIL ") + name, info)

def close(fac):
    fac.pool.shutdown(wait=False)
    try: fac.store._db.close()
    except Exception: pass

# ---- 1. slow change report no longer blocks the next change; report is stored as pending
with tempfile.TemporaryDirectory() as temp:
    fac = Factory(temp); pid = "p"
    fac.live[pid] = "1"; fac.store.put("live", pid, {"track": "agent"}); fac.store.put("mold", pid, {"requirements": []})
    entered, release, second = threading.Event(), threading.Event(), threading.Event()
    def clarify(mold, request, backend, ask, conv, oid, **kw):
        if oid == "change-2": second.set()
        return [{"id": "req-1", "text": request}], ["req-1"], [], [], []
    def deploy(order, ctx, mold, checks, version, *a, **k):
        checks.result(timeout=2); fac.live[pid] = version
        return {"version": version, "commit_sha": f"c{version}"}
    def world_call(tool, params):
        if params["order_id"] == "change-1":
            entered.set(); release.wait(8)
        return {"ok": True}
    fac._change_world = lambda _: {"factory": SimpleNamespace(call=world_call)}
    fac._agent_build_gate_deploy = deploy; fac._write_checks = lambda *a, **k: {}; fac._policy_owner = lambda _: "o"
    sub = lambda n, h: fac.submit_order({"order_id": f"change-{n}", "kind": "change", "product_id": pid,
              "request_text": f"x {h}", "run_id": "r", "virtual_now": f"2026-12-18T{h}:00:00Z"})
    with patch.object(discover, "analyse_change", side_effect=clarify), patch.object(agents, "model_for", return_value=None):
        sub(1, 12); entered.wait(2); pend = fac.store.get("report_pending", "change-1")
        sub(2, 13)
        ok("second change runs while first report is slow", second.wait(2))
        release.set(); time.sleep(0.5)
        ok("pending report stored then cleared", pend is not None and fac.store.get("report_pending", "change-1") is None)
    close(fac)

# ---- 2. approval before launch is kept and served once live
pid = "rooms"; secret = "synthetic-signing-key"
class Desk:
    def __init__(self): self.calls = []
    def handle(self, d):
        self.calls.append(d["request_id"]); return {"status": "handled", "summary": "approval recorded"}
with tempfile.TemporaryDirectory() as root:
    fac = server.FACTORY = Factory(root)
    fac.store.put("world", pid, {"order": {"world": {"webhook_secret": secret}}})
    fac.store.put("order", "first", {"product_id": pid, "state": "building"})
    with server._Server(("127.0.0.1", 0), server.Handler) as srv:
        th = threading.Thread(target=srv.serve_forever); th.start()
        def send(a, env):
            raw = json.dumps({"type": "approval.decided", "data": {"approval_id": a, "decision": "approved"}}).encode()
            ts = str(int(time.time()))
            dg = hmac.digest(secret.encode(), b".".join((env.encode(), ts.encode(), raw)), hashlib.sha256)
            h = {"webhook-id": env, "webhook-timestamp": ts, "webhook-signature": "v1," + base64.b64encode(dg).decode()}
            with urlopen(Request(f"http://127.0.0.1:{srv.server_port}/webhook/{pid}", raw, h), timeout=30) as r:
                return r.status, json.load(r)
        try:
            first = send("a-1", "e-1")
            ok("early approval answered deferred, not rejected", first[1].get("status") == "deferred", first)
            desk = Desk(); fac.deployments[pid, "1"] = desk; fac.live[pid] = "1"
            fac.store.put("order", "first", {"product_id": pid, "state": "live"})
            t = time.time()
            while not desk.calls and time.time() - t < 10: time.sleep(0.2)
            ok("early approval processed after launch", desk.calls == ["webhook-approval.decided-a-1-approved"], desk.calls)
            ok("unfinished entry cleared", not list(fac.store.items("unfinished")))
        finally:
            srv.shutdown(); th.join(); close(fac)

# ---- 3. gate: unexpected cancellation, final status, uncovered requirement (apps keep re-sends idempotent)
kinds = {"helpdesk_note": "write", "bookings_cancel": "write", "helpdesk_set_status": "write"}
steps = [{"kind": "ticket.created", "payload": {"ticket_id": "T-x"}}]
class Base:
    def __init__(self, v, world, store, **k): self.world, self.store = world, store
    def handle(self, m):
        if not self.store.get("done", "t"):
            self.act(); self.store.put("done", "t", True)
        return {"status": "handled"}
class Good(Base):
    def act(self): self.world.call("helpdesk_note", {"ticket_id": "T-x", "body": "hours"})
class Bad(Base):
    def act(self):
        self.world.call("helpdesk_note", {"ticket_id": "T-x", "body": "hours"})
        self.world.call("bookings_cancel", {"booking_id": "B-unrelated"})
class Solve(Base):
    def act(self): self.world.call("helpdesk_set_status", {"ticket_id": "T-x", "status": "solved"})
class Flip(Base):
    def act(self):
        self.world.call("helpdesk_set_status", {"ticket_id": "T-x", "status": "solved"})
        self.world.call("helpdesk_set_status", {"ticket_id": "T-x", "status": "waiting"})
c1 = {"id": "c", "steps": steps, "expect": {"calls": [{"tool": "helpdesk_note", "args": {"ticket_id": "T-x"}}],
                                            "status_in": ["handled"]}}
c2 = {"id": "s", "steps": steps, "expect": {"calls": [{"tool": "helpdesk_set_status",
                                                       "args": {"ticket_id": "T-x", "status": "solved"}}]}}
ok("clean app passes", run_check(SimpleNamespace(App=Good), c1, kinds)["passed"])
ok("unexpected cancellation fails the check", not run_check(SimpleNamespace(App=Bad), c1, kinds)["passed"])
ok("solved stays solved passes", run_check(SimpleNamespace(App=Solve), c2, kinds)["passed"])
ok("solved then reopened fails", not run_check(SimpleNamespace(App=Flip), c2, kinds)["passed"])
# row grading 2026-12-20 (GPT 6.2 Sol): the final-state line carried the expected status to the builder. The app
# leaves the ticket "open"; the check wants "pending"; neither the repair report nor the gate summary may say "pending"
class Open(Base):
    def act(self): self.world.call("helpdesk_set_status", {"ticket_id": "T-x", "status": "open"})
c3 = {"id": "p", "steps": steps, "expect": {"calls": [{"tool": "helpdesk_set_status",
                                                       "args": {"ticket_id": "T-x", "status": "pending"}}]}}
r3 = run_check(SimpleNamespace(App=Open), c3, kinds)
v3 = {"passed": False, "failures": [], "results": [{**r3, "money": False}], "total": 1, "passed_count": 0}
shown = json.dumps(failure_report({"checks": [c3]}, v3, {"requirements": []})) + json.dumps(public_summary(v3))
ok("final-state line raised", any("final state" in p for p in r3["problems"]), r3["problems"])
ok("expected status kept from the builder", "pending" not in shown and "should match" not in shown, shown[:300])
ok("app's own final state still shown", "ended with [('status', 'open')]" in shown)
ok("unknown problem line withheld", _symptom("a new line: the record should be {'status': 'x'}").startswith("the app's"))
ok("app's own error passes", _symptom("step 1 (ticket.created): raised KeyError: 'id'").endswith("KeyError: 'id'"))
chk = {"steps": steps}
with tempfile.TemporaryDirectory() as root:
    pkg = pathlib.Path(root, "app"); pkg.mkdir()
    (pkg / "__init__.py").write_text("class App:\n    def __init__(self,*a,**k): pass\n    def handle(self,d): return {'status':'handled'}\n")
    v = run_gate(root, {"uncovered": ["R-new"], "checks": [{"id": "o", "requirements": ["R-old"], "steps": chk["steps"],
                 "expect": {"status_in": ["handled"]}}]}, n_mutants=0)
    ok("uncovered requirement reported as unjudged", "R-new" in v["requirements_unjudged"], v["requirements_unjudged"])

# ---- 4. probe: optional filter, nine pages
def schema(n, props=None, req=None):
    s = {"type": "object", "properties": props or {}}
    if req is not None: s["required"] = req
    return {"name": n, "inputSchema": s}
class PW:
    def __init__(self, n): self.n, self.calls = n, []
    def call(self, t, a):
        self.calls.append(t)
        if t == "policy_list": return {"ok": True, "data": {"response": {"pages": [{"page_id": f"p{i}"} for i in range(1, self.n + 1)]}}}
        return {"ok": True, "data": {"response": {"page_id": a["page_id"], "body": "rule"}}}
w = PW(9); s = probe(w, [schema("policy_list", {"category": {"type": "string"}}, []), schema("policy_read", {"page_id": {"type": "string"}}, ["page_id"])], {}, lambda *a, **k: None)
ok("optional-filter list is read and all 9 pages sampled", w.calls.count("policy_read") == 9, w.calls.count("policy_read"))

# ---- 4b. probe: a search tool finds real ids; a get tool asked with a placeholder is asked again with a real one
class SW:
    def __init__(self): self.calls = []
    def call(self, t, a):
        self.calls.append((t, dict(a)))
        env = lambda r: {"ok": True, "data": {"status": "ok", "response": r}}
        err = lambda e: {"ok": True, "data": {"status": "error", "response": {"error": e}}}
        if t == "helpdesk_search":
            return env({"tickets": [{"ticket_id": "PK-1"}]}) if a["query"] == "missing" else env({"tickets": []})
        if t == "helpdesk_get_ticket":
            return env({"ticket": {"order_id": "PKO-1"}}) if a["ticket_id"] == "PK-1" else err("ticket_unknown")
        if t == "orders_get":
            return env({"order": {"lines": [{"item": "fish pie", "price": "14.00", "qty": 1}]}}) if a["order_id"] == "PKO-1" else err("order_unknown")
        return err("x")
w = SW(); probe(w, [schema("orders_get", {"order_id": {"type": "string"}}, ["order_id"]),
                    schema("helpdesk_get_ticket", {"ticket_id": {"type": "string"}}, ["ticket_id"]),
                    schema("helpdesk_search", {"query": {"type": "string"}}, ["query"])],
                {"order_id": "acme", "ticket_id": "acme"}, lambda *a, **k: None, words=["pause", "missing"])
ok("search finds a real ticket, then its real order is sampled",
   ("orders_get", {"order_id": "PKO-1"}) in w.calls and ("helpdesk_get_ticket", {"ticket_id": "PK-1"}) in w.calls, w.calls)

# ---- 5. question cap and refusals
ok("service error is not an answer", _answer_text({"ok": False, "error": "unavailable", "message": "Service temporarily offline"}) is None)
ok("real answer still read", _answer_text({"ok": True, "data": {"answer": "Refunds within 7 days."}}) == "Refunds within 7 days.")
class NC:
    def __init__(self): self.asked = 0
    def call(self, t, a):
        if t == "view": return {"personas": [{"persona_id": "m", "suggested_questions": [f"Q {n}?" for n in range(1, 64)]}]}
        self.asked += 1
        if self.asked > MAX_QUESTIONS: return {"ok": False, "error": {"code": "question_limit", "message": "Question budget exhausted"}}
        return {"answer": f"Policy {self.asked}"}
with tempfile.TemporaryDirectory() as tmp:
    nc = NC()
    mold, _, qa = D.run(nc, {"order_id": "o", "client_name": "C", "request_text": "x"}, "local", str(pathlib.Path(tmp, "c.jsonl")), lambda *a, **k: None, None, [])
    bad = sum("exhausted" in str(r.get("text")) for r in mold["requirements"])
    ok("never asks past the cap", nc.asked <= QUESTION_CAP, (nc.asked, QUESTION_CAP))
    ok("no refusal became a requirement", bad == 0)

# ---- 6. restart: held ticket, interrupted change, old version reloaded
APP = "class App:\n    def __init__(self, version, world, store, **k): self.v = version\n    def handle(self, d): return {'status': 'handled', 'summary': 'v' + self.v}\n"
with tempfile.TemporaryDirectory() as root:
    snaps = {}
    for v in ("1", "2"):
        d = pathlib.Path(root, f"snap{v}", "app"); d.mkdir(parents=True); (d / "__init__.py").write_text(APP)
        snaps[v] = str(d.parent)
    pid = "lark"
    fac = Factory(root)
    fac.store.put("world", pid, {"order": {"world": {"mcp_url": "http://127.0.0.1:9/mcp"}, "product_id": pid, "run_id": "r"}})
    ctx = fac._world({"world": {"mcp_url": "http://127.0.0.1:9/mcp"}, "product_id": pid, "run_id": "r"})
    try:
        fac.deploy_app(pid, "1", snaps["1"], ctx)
        fac.deploy_app(pid, "2", snaps["2"], ctx, switch_vnow="2026-12-18T12:00:00Z")
        ok("v2 live before restart", fac.live[pid] == "2")
    except Exception as e:
        ok("deploy test apps", False, repr(e))
    # a change order (v3) in progress with a held ticket
    fac.store.put("order", "ch3", {"order_id": "ch3", "kind": "change", "product_id": pid, "state": "building",
                                   "stage": "build", "virtual_now": "2026-12-18T14:00:00Z", "received_at": time.time(), "track": "agent"})
    fac.pending_change[pid] = [{"order_id": "ch3", "since": time.time(), "virtual_now": "2026-12-18T14:00:00Z"}]
    held = fac.deliver({"product_id": pid, "request_id": "T-held", "kind": "ticket.created",
                        "virtual_now": "2026-12-18T15:00:00Z", "payload": {"ticket_id": "T-held"}})
    ok("held ticket deferred and stored", held["status"] == "deferred" and fac.store.get("unfinished", f"{pid}:T-held"))
    close(fac)
    # restart: the change order would rebuild; stub the run so it stays "building"
    started = []
    with patch.object(Factory, "_run_order", lambda self, oid: started.append(oid)):
        fac2 = Factory(root)
    ok("interrupted change order restarted", started == ["ch3"], started)
    ok("tickets still held after restart", fac2._holding_change(pid, {"virtual_now": "2026-12-18T16:00:00Z"}))
    ok("held ticket resumed (not lost)", f"{pid}:T-held" in fac2.retrying)
    ok("old version v1 reloaded", (pid, "1") in fac2.deployments)
    pre = fac2.deliver({"product_id": pid, "request_id": "T-pre", "kind": "ticket.created",
                        "virtual_now": "2026-12-18T11:00:00Z", "payload": {"ticket_id": "T-pre"}})
    ok("pre-change ticket served by v1 after restart", pre.get("served_by_version") == "1", pre)
    # change finishes: held ticket goes to the new version
    fac2.deploy_app(pid, "3", snaps["2"], fac2._world({"world": {"mcp_url": "http://127.0.0.1:9/mcp"}, "product_id": pid, "run_id": "r"}), switch_vnow="2026-12-18T14:00:00Z")
    fac2._release_change_hold(pid, "ch3")
    t = time.time()
    while not fac2.store.get("delivery", f"{pid}:T-held") and time.time() - t < 10: time.sleep(0.2)
    d = fac2.store.get("delivery", f"{pid}:T-held") or {}
    ok("held ticket served by the new version", d.get("served_by_version") == "3", d)
    close(fac2)

# ---- 7. row grading 2026-12-20 (Gemini Helium): a delivery the harness gave up on is no longer "unfinished",
# so a restart does not start its retries again
with tempfile.TemporaryDirectory() as temp:
    fac = Factory(temp); pid, key = "p", "p:T-stuck"
    fac.RETRY_DELAYS = (0.01, 0.01)
    fac.live[pid] = "1"; fac.deployments[(pid, "1")] = object()
    fac._serve = lambda desk, version, args: {"status": "deferred", "retry": True, "summary": "still failing"}
    fac._world_down = lambda p: False
    fac._version_for = lambda *a: "1"
    args = {"request_id": "T-stuck", "kind": "ticket.created", "payload": {"ticket_id": "T-stuck"}}
    fac.store.put("unfinished", key, {"pid": pid, "args": args, "at": time.time()})
    fac._retry_later(pid, key, args)
    t = time.time()
    while key in fac.retrying and time.time() - t < 10: time.sleep(0.05)
    recs = [json.loads(l) for p in pathlib.Path(temp, "deliveries").glob("*.jsonl") for l in p.read_text().splitlines()]
    ok("given-up delivery recorded as deferred", [r["status"] for r in recs] == ["deferred"], recs)
    ok("given-up delivery not left unfinished", fac.store.get("unfinished", key) is None)
    close(fac)

# ---- 8. row grading 2026-12-20 (GPT 6.2 Sol): a stop after a change switched but before it was marked live still
# owes Sim Hours the change-live report; the restart sends it with the commit from the ledger's deploy row
with tempfile.TemporaryDirectory() as root:
    snaps = {}
    for v in ("1", "2"):
        d = pathlib.Path(root, f"snap{v}", "app"); d.mkdir(parents=True); (d / "__init__.py").write_text(APP)
        snaps[v] = str(d.parent)
    pid, w = "lark", {"world": {"mcp_url": "http://127.0.0.1:9/mcp"}, "product_id": "lark", "run_id": "r"}
    fac = Factory(root)
    fac.store.put("world", pid, {"order": w})
    fac.deploy_app(pid, "1", snaps["1"], fac._world(w))
    fac.store.put("order", "ch2", {"order_id": "ch2", "kind": "change", "product_id": pid, "state": "building",
                                   "stage": "build", "received_at": time.time(), "track": "agent"})
    fac.store.put("change_savepoint", "ch2", {"live": "1"})
    fac.deploy_app(pid, "2", snaps["2"], fac._world(w), switch_vnow="2026-12-18T12:00:00Z")
    fac.ledger(pid, order_id="ch2", stage="deploy", version="2", commit="abc1234", outcome="live")
    close(fac)
    sent = []
    with patch.object(Factory, "_report_change_async", lambda self, o, rel, ctx=None: sent.append((o["order_id"], rel))), \
            patch.object(Factory, "_run_order", lambda self, oid: None):
        fac2 = Factory(root)
    ok("switched change marked live after restart", (fac2.store.get("order", "ch2") or {}).get("state") == "live")
    ok("its change-live report is sent after restart", [(o, r.get("version"), r.get("commit_sha")) for o, r in sent]
       == [("ch2", "2", "abc1234")], sent)
    close(fac2)

print("\nRESULT", sum(R.values()), "/", len(R))
sys.stdout.flush()
os._exit(0 if all(R.values()) else 1)
