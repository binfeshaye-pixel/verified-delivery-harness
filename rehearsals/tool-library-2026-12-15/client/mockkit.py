"""Shared plumbing for the three mc/ mock clients, in the style of testkit/fake_world2.py + tools/mock_client2.py.

- BaseWorld: in-memory client systems with idempotency keys, injectable 503 outages and a full call trace.
- serve_world(): the world's MCP endpoint (factory token -> practice copy, app token -> live copy).
- Door: signed calls to the harness front door (Bearer + X-SimHours-Signature HMAC).
- Driver: submit orders, wait, deliver (with latency/version log), approve/reject twice, quiesce, write results.
"""
import copy
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class WorldError(Exception):
    pass


FACTORY_ONLY = ("ask_person", "mark_build_complete", "report_change_live", "practice_reset")
CONTROL = FACTORY_ONLY + ("view",)

BASE_TOOLS = {
    "view": ("What you can see of the client: its people, a practice record to look at, and the actions.", {}, []),
    "ask_person": ("Ask one of the client's people a question (up to 500 characters).",
                   {"persona_id": "string", "question": "string"}, ["persona_id", "question"]),
    "mark_build_complete": ("Tell Sim Hours the first version is live.",
                            {"order_id": "string", "release": "object"}, ["order_id", "release"]),
    "report_change_live": ("Tell Sim Hours a change order is live.",
                           {"order_id": "string", "version": "string", "commit_sha": "string"},
                           ["order_id", "version"]),
    "practice_reset": ("Reset the practice copy.", {}, []),
}


class BaseWorld:
    CLIENT = "?"
    TOOLS = {}      # name -> (description, {prop: json type}, [required])
    PEOPLE = {}     # persona_id -> (name, role, answer)
    PRACTICE = {}   # ids shown by view
    READS = ()      # tools that change nothing (no idempotency key needed)

    def __init__(self, label):
        self.label = label
        self.lock = threading.RLock()
        self.keys = {}
        self.fail = {}                      # tool -> remaining 503 answers
        self.questions, self.builds, self.changes_live = [], [], []
        self.calls = []
        self.approvals = {}
        self.tools = {}
        for n, (d, props, req) in {**BASE_TOOLS, **self.TOOLS}.items():
            self.tools[n] = {"name": n, "description": d,
                             "inputSchema": {"type": "object",
                                             "properties": {k: {"type": t} for k, t in props.items()},
                                             "required": list(req)}}
        self.setup()

    def setup(self):
        pass

    def call(self, tool, args=None, who="?"):
        args = dict(args or {})
        with self.lock:
            rec = {"t": time.time(), "who": who, "tool": tool, "args": args}
            self.calls.append(rec)
            try:
                fn = getattr(self, "t_" + tool, None)
                if fn is None or tool not in self.tools:
                    raise WorldError(f"unknown tool {tool}")
                if self.fail.get(tool, 0) > 0:
                    self.fail[tool] -= 1
                    raise WorldError("503 Service Unavailable: temporarily unavailable, try again later")
                write = tool not in CONTROL and tool not in self.READS
                key = args.get("idempotency_key")
                if write:
                    if not key:
                        raise WorldError("400 idempotency_key is required")
                    if key in self.keys:
                        rec.update(ok=True, replayed=True)
                        return copy.deepcopy(self.keys[key])
                try:
                    out = fn(**args)
                except TypeError as e:
                    raise WorldError(f"400 bad arguments for {tool}: {e}")
                if write:
                    self.keys[key] = copy.deepcopy(out)
                rec.update(ok=True, out=copy.deepcopy(out))
                return copy.deepcopy(out)
            except WorldError as e:
                rec.update(ok=False, err=str(e))
                raise

    # ------------------------------------------------------------------ factory tools
    def t_view(self, **_):
        return {"client": self.CLIENT,
                "people": [{"persona_id": k, "name": v[0], "role": v[1]} for k, v in self.PEOPLE.items()],
                "practice": self.PRACTICE, "actions": sorted(self.tools)}

    def t_ask_person(self, persona_id, question, **_):
        self.questions.append({"t": time.time(), "persona_id": persona_id, "question": question,
                               "len": len(question or "")})
        if persona_id not in self.PEOPLE:
            raise WorldError(f"404 unknown persona {persona_id}")
        return {"persona_id": persona_id, "answer": self.PEOPLE[persona_id][2]}

    def t_mark_build_complete(self, order_id, release, **_):
        self.builds.append({"t": time.time(), "order_id": order_id, "release": release})
        return {"ok": True}

    def t_report_change_live(self, order_id, version, commit_sha=None, **_):
        self.changes_live.append({"t": time.time(), "order_id": order_id, "version": version,
                                  "commit_sha": commit_sha})
        return {"ok": True}

    def t_practice_reset(self, **_):
        return {"ok": True}

    # shared approval tool body (each world names the subject field differently)
    def _approval(self, subject, channel, amount_cents, summary):
        aid = f"AP-{len(self.approvals) + 1}"
        self.approvals[aid] = {"approval_id": aid, "subject": subject, "channel": channel,
                               "amount_cents": int(amount_cents), "summary": summary, "t": time.time()}
        return {"approval_id": aid, "status": "pending"}


def serve_world(port, live, practice, factory_tok, app_tok, name):
    rejected = []

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_POST(self):
            msg = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            tok = self.headers.get("Authorization", "").replace("Bearer ", "")
            if tok not in (factory_tok, app_tok):
                rejected.append({"t": time.time(), "token": tok[:12], "msg": str(msg)[:200]})
                return self._send(401, {"error": "bad token"})
            if "id" not in msg:
                return self._send(202, None)
            m = msg["method"]
            if m == "initialize":
                res = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                       "serverInfo": {"name": name, "version": "0"}}
            elif m == "tools/list":
                res = {"tools": list(live.tools.values())}
            elif m == "tools/call":
                tname, args = msg["params"]["name"], msg["params"].get("arguments", {}) or {}
                who = "factory" if tok == factory_tok else "app"
                if tname in FACTORY_ONLY and tok != factory_tok:
                    live.calls.append({"t": time.time(), "who": who, "tool": tname, "args": args, "ok": False,
                                       "err": "factory token required"})
                    res = {"content": [{"type": "text", "text": "factory token required"}], "isError": True}
                else:
                    w = live if (tok == app_tok or tname in CONTROL) else practice
                    try:
                        out = w.call(tname, args, who)
                        res = {"content": [{"type": "text", "text": json.dumps(out, default=str)}],
                               "structuredContent": out if isinstance(out, dict) else {"result": out}}
                    except WorldError as e:
                        res = {"content": [{"type": "text", "text": str(e)}], "isError": True}
                    except Exception as e:  # noqa: BLE001
                        res = {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
            else:
                return self._send(200, {"jsonrpc": "2.0", "id": msg["id"],
                                        "error": {"code": -32601, "message": m}})
            self._send(200, {"jsonrpc": "2.0", "id": msg["id"], "result": res})

        def _send(self, code, obj):
            body = b"" if obj is None else json.dumps(obj, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "s-" + name)
            if not body:
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            # chunked by hand, as testkit's fake world does (a plain Content-Length body is mangled on this host)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"%x\r\n" % len(body) + body + b"\r\n0\r\n\r\n")

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, rejected


class Door:
    def __init__(self, url, secret):
        self.url, self.secret, self.i = url, secret, 0
        self.lock = threading.Lock()

    def call(self, tool, args, timeout=130):
        with self.lock:
            self.i += 1
            i = self.i
        body = json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                           "params": {"name": tool, "arguments": args}}).encode()
        t = str(int(time.time()))
        sig = hmac.new(self.secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
        req = urllib.request.Request(self.url, data=body, headers={
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.secret}", "X-SimHours-Signature": f"t={t},v1={sig}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        txt = raw.decode()
        if txt.lstrip().startswith("event:") or txt.lstrip().startswith("data:"):
            txt = "\n".join(ln[5:] for ln in txt.splitlines() if ln.startswith("data:"))
        res = json.loads(txt)
        if "error" in res:
            raise RuntimeError(res["error"])
        if res["result"].get("isError"):
            raise RuntimeError(res["result"]["content"][0]["text"])
        return res["result"].get("structuredContent")


class Driver:
    def __init__(self, name, door_url, secret, live, practice, ftok, atok, world_port, outdir):
        self.name, self.live, self.practice = name, live, practice
        self.srv, self.rejected = serve_world(world_port, live, practice, ftok, atok, "fake-" + name)
        self.world_url = f"http://127.0.0.1:{world_port}/mcp"
        self.ftok, self.atok = ftok, atok
        self.door = Door(door_url, secret)
        self.outdir = outdir
        os.makedirs(outdir, exist_ok=True)
        self.t0 = time.time()
        self.log = []          # every delivery attempt
        self.status_log = []   # order_status transitions
        self.events = []       # driver milestones
        self.lock = threading.Lock()
        self.pid = None
        self.decided = set()

    def ev(self, what, **kw):
        rec = {"t": round(time.time() - self.t0, 1), "what": what, **kw}
        self.events.append(rec)
        print(f"[{self.name} {rec['t']:7.1f}s] {what} {json.dumps(kw, default=str)[:300]}", flush=True)

    def world(self):
        return {"mcp_url": self.world_url, "factory_token": self.ftok, "app_token": self.atok,
                "expires_at": "2026-12-31T00:00:00Z"}

    def submit(self, order):
        r = self.door.call("submit_order", order)
        self.ev("submit_order", order_id=order["order_id"], kind=order["kind"], answer=r)
        if order["kind"] == "new_product":
            self.pid = r["product_id"]
        return r

    def wait_order(self, order_id, cond, timeout):
        last, t_start = None, time.time()
        while not cond():
            try:
                st = self.door.call("order_status", {"order_id": order_id}, timeout=30)
            except Exception as e:  # noqa: BLE001
                st = {"state": "error", "stage": "", "note": str(e)}
            key = (st.get("state"), st.get("stage"), (st.get("note") or "")[:80])
            if key != last:
                self.status_log.append({"t": round(time.time() - self.t0, 1), "order_id": order_id, **st})
                self.ev("order_status", order_id=order_id, state=st.get("state"), stage=st.get("stage"),
                        note=(st.get("note") or "")[:200])
                last = key
            if st.get("state") == "failed":
                return False
            if time.time() - t_start > timeout:
                self.ev("TIMEOUT waiting", order_id=order_id)
                return False
            time.sleep(4)
        return True

    def deliver(self, kind, payload, now, rid=None, tag=None):
        rid = rid or "rq-" + uuid.uuid4().hex[:10]
        rec = {"rid": rid, "kind": kind, "payload": payload, "now": now, "tag": tag,
               "sent": round(time.time() - self.t0, 2)}
        t = time.time()
        try:
            res = self.door.call("deliver", {"product_id": self.pid, "request_id": rid, "kind": kind,
                                             "virtual_now": now, "payload": payload}, timeout=130)
            rec.update(res=res, status=(res or {}).get("status"),
                       version=(res or {}).get("served_by_version"))
        except Exception as e:  # noqa: BLE001
            rec.update(error=str(e))
        rec["latency"] = round(time.time() - t, 2)
        with self.lock:
            self.log.append(rec)
        return rec

    def decide(self, aid, decision, now, tag=None):
        """One approval decision, delivered twice with the same event_id (as Sim Hours may)."""
        self.decided.add(aid)
        ev = {"approval_id": aid, "decision": decision, "event_id": f"ev-{aid}"}
        a = self.deliver("approval.decided", ev, now, tag=tag)
        b = self.deliver("approval.decided", ev, now, tag=(tag or "") + "#dup")
        return a, b

    def decide_pending(self, policy, now, hold=()):
        """policy(subject) -> 'approved' / 'rejected'; subjects in hold are left undecided."""
        out = []
        for aid, ap in list(self.live.approvals.items()):
            if aid in self.decided or ap["subject"] in hold:
                continue
            d = policy(ap["subject"])
            self.ev("decide", approval_id=aid, subject=ap["subject"], amount=ap["amount_cents"], decision=d)
            out.append(self.decide(aid, d, now, tag=f"approval:{ap['subject']}"))
        return out

    def quiesce(self, quiet=30, max_wait=420, until=None):
        """Wait until the live world has had no calls for `quiet` s (and `until()` holds), or max_wait."""
        t_start = time.time()
        while time.time() - t_start < max_wait:
            last = self.live.calls[-1]["t"] if self.live.calls else 0
            if time.time() - last >= quiet and (until is None or until()):
                return True
            time.sleep(3)
        self.ev("quiesce timeout", waited=max_wait)
        return False

    def dump(self, extra):
        path = os.path.join(self.outdir, f"{self.name}.json")
        data = {"client": self.name, "product_id": self.pid, "events": self.events, "status_log": self.status_log,
                "deliveries": self.log, "questions": self.live.questions, "builds": self.live.builds,
                "changes_live": self.live.changes_live, "approvals": self.live.approvals,
                "rejected_tokens": self.rejected, "live_calls": self.live.calls,
                "practice_calls": self.practice.calls, **extra}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, default=str)
        return path


def hours(a, b):
    from datetime import datetime
    f = "%Y-%m-%dT%H:%M:%SZ"
    return (datetime.strptime(b, f) - datetime.strptime(a, f)).total_seconds() / 3600
