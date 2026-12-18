"""The front door: an MCP server (streamable HTTP, JSON responses) implementing Factory contract v1.

Tools: describe, submit_order, order_status, deliver.
Auth (checked on every POST when SIMHOURS_SECRET is set; timestamps more than 5 minutes off are refused):
  - Standard Webhooks, as Sim Hours sends today: webhook-id, webhook-timestamp,
    webhook-signature: v1,<base64 HMAC-SHA256 of "{id}.{timestamp}.{raw body}"> keyed with the whsec_ secret.
    A repeated webhook-id gets the first answer again.
  - the Week 2 brief's scheme: `Authorization: Bearer <secret>` and
    `X-SimHours-Signature: t=<unix>,v1=<hex HMAC-SHA256("<t>.<raw body>", secret)>` (RFC 2104).

Run:  python -m harness.server            (PORT env, default 8080)
"""
import base64
import binascii
import collections
import hashlib
import hmac
import threading
import json
import os
import re
import socket
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from harness.factory import Factory  # noqa: E402

SECRET = os.environ.get("SIMHOURS_SECRET", "")
REQUIRE_SIG = os.environ.get("SIMHOURS_REQUIRE_SIGNATURE", "1") != "0"
MAX_SKEW = int(os.environ.get("SIMHOURS_MAX_SKEW_S", "300"))
SUPPORTED = ["2025-06-18", "2025-03-26", "2024-11-05"]

WORLD_SCHEMA = {"type": "object", "properties": {
    "mcp_url": {"type": "string"}, "factory_token": {"type": "string"}, "app_token": {"type": "string"},
    "expires_at": {"type": "string"}, "webhook_secret": {"type": "string"}, "inbound_url": {"type": "string"},
    "inbound_secret": {"type": "string"}}}

TOOLS = [
    {"name": "describe", "description": "Describe this harness (Factory contract v1).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "submit_order",
     "description": "Place an order (new_product or change). Answers at once and works in the background. "
                    "The same order_id twice is one order.",
     "inputSchema": {"type": "object", "properties": {
         "order_id": {"type": "string"}, "run_id": {"type": "string"},
         "kind": {"type": "string", "enum": ["new_product", "change"]}, "product_id": {"type": "string"},
         "client_name": {"type": "string"}, "request_text": {"type": "string"}, "world": WORLD_SCHEMA,
         "virtual_now": {"type": "string"}, "model_gateway": {"type": "object"}},
         "required": ["order_id", "kind", "request_text"]}},
    {"name": "order_status", "description": "State of an order.",
     "inputSchema": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}},
    {"name": "deliver",
     "description": "Pass one live request or event to the product's live version. The same request_id twice "
                    "returns the first result and changes nothing.",
     "inputSchema": {"type": "object", "properties": {
         "product_id": {"type": "string"}, "request_id": {"type": "string"}, "kind": {"type": "string"},
         "virtual_now": {"type": "string"}, "payload": {"type": "object"}},
         "required": ["product_id", "request_id", "kind", "virtual_now", "payload"]}},
]

FACTORY = None

# "Never act twice on a repeated webhook-id; return the first result." The tools are idempotent on order_id and
# request_id too; this cache answers a repeated message without calling them again. Bounded, in memory.
_SEEN = collections.OrderedDict()
_SEEN_MAX = 5000
_SEEN_LOCK = threading.Lock()


def _claim(key):
    """Reserve a message id before acting on it. Returns (None, None) when this caller owns it, or (code, body) of
    the first answer: a copy arriving while the first is still running waits for it, so concurrent copies share
    one answer (and the tool runs once)."""
    while True:
        with _SEEN_LOCK:
            cur = _SEEN.get(key)
            if cur is None:
                kept = _kept(key)
                if kept is not None:          # answered before a restart: the same first answer
                    _SEEN[key] = kept
                    return kept
                _SEEN[key] = threading.Event()
                return None, None
        if isinstance(cur, threading.Event):
            if not cur.wait(130):
                return 503, b'{"error":"first copy of this message is still running"}'
            continue                # answered (or released): look again
        return cur


def _vclock(pid):
    """The product's latest virtual time (the envelope's timestamp is wall-clock time, not the shift's clock)."""
    try:
        return (FACTORY.store.get("vclock", str(pid)) or {}).get("virtual_now")
    except Exception:
        return None


def _kept(key):
    """A first answer written to the harness store (it outlives a restart inside the 5-minute signing window)."""
    try:
        rec = FACTORY.store.get("msg_answer", key) if FACTORY is not None else None
        if rec and "code" in rec:
            return int(rec["code"]), str(rec.get("body") or "").encode()
    except Exception:
        pass
    return None


def _rewrap(body, msg):
    """The first answer to a re-sent webhook, under the JSON-RPC id of THIS request. Sim Hours re-sends a message
    with the same webhook-id but a new JSON-RPC id; answering with the first request's id was a protocol error
    (Larkspur attempt 2, LM-5 and LM-11, 2026-12-18)."""
    try:
        old = json.loads(body or b"null")
    except (ValueError, UnicodeDecodeError, TypeError):
        return body
    if isinstance(old, dict) and isinstance(msg, dict) and "id" in msg:
        old["id"] = msg.get("id")
    elif isinstance(old, list) and isinstance(msg, list):
        ids = [m.get("id") for m in msg if isinstance(m, dict) and "id" in m]
        for r, i in zip([r for r in old if isinstance(r, dict)], ids):
            r["id"] = i
    else:
        return body
    return json.dumps(old).encode()


def _settle(key, answer):
    """Store the first answer for a claimed id (answer None releases the claim, e.g. after a crash)."""
    if answer is not None and FACTORY is not None:
        try:
            body = answer[1].decode("utf-8", "replace") if isinstance(answer[1], bytes) else str(answer[1])
            FACTORY.store.put("msg_answer", key, {"code": answer[0], "body": body, "at": time.time()})
        except Exception:
            pass
    with _SEEN_LOCK:
        ev = _SEEN.get(key)
        if answer is None:
            _SEEN.pop(key, None)
        else:
            _SEEN[key] = answer
            _SEEN.move_to_end(key)
            while len(_SEEN) > _SEEN_MAX:
                old_key, old = next(iter(_SEEN.items()))
                if isinstance(old, threading.Event):
                    break               # never evict a claim still running
                _SEEN.popitem(last=False)
    if isinstance(ev, threading.Event):
        ev.set()


def _sw_key(secret):
    """Standard Webhooks key: the base64 part of `whsec_<base64>`; any other secret is used as its bytes."""
    if secret.startswith("whsec_"):
        try:
            return base64.b64decode(secret[len("whsec_"):], validate=True)
        except (ValueError, binascii.Error):
            pass
    return secret.encode()


def verify_standard(headers, raw, secret=None):
    """Factory contract v1 as served by Sim Hours: Standard Webhooks headers webhook-id, webhook-timestamp and
    webhook-signature: v1,<base64 HMAC-SHA256 of "{id}.{timestamp}.{raw body}">, keyed with the whsec_ secret.
    The header may carry several space-separated signatures (key rotation); one match is enough."""
    wid, ts = headers.get("webhook-id", ""), headers.get("webhook-timestamp", "")
    sigs = headers.get("webhook-signature", "")
    if not wid or not ts:
        return False, "missing webhook-id or webhook-timestamp"
    try:
        if abs(time.time() - int(ts)) > MAX_SKEW:
            return False, "stale signature"
    except ValueError:
        return False, "bad signature timestamp"
    mac = hmac.new(_sw_key(secret or SECRET), f"{wid}.{ts}.".encode() + raw, hashlib.sha256).digest()
    expected = base64.b64encode(mac).decode()
    for part in sigs.split():
        version, _, value = part.partition(",")
        if version == "v1" and hmac.compare_digest(expected, value):
            return True, "ok"
    return False, "bad signature"


def verify(headers, raw):
    if not SECRET:
        return True, "no secret configured (dev mode)"
    if headers.get("webhook-signature"):
        return verify_standard(headers, raw)
    # the Week 2 brief's scheme (Bearer + X-SimHours-Signature), kept for the local mock and older registrations
    auth = headers.get("Authorization", "")
    if not hmac.compare_digest(auth, f"Bearer {SECRET}"):
        return False, "bad bearer token"
    sig = headers.get("X-SimHours-Signature", "")
    if not sig:
        return (not REQUIRE_SIG), "missing signature"
    parts = dict((k.strip(), v.strip()) for k, v in (p.split("=", 1) for p in sig.split(",") if "=" in p))
    t, v1 = parts.get("t", ""), parts.get("v1", "")
    try:
        if abs(time.time() - int(t)) > MAX_SKEW:
            return False, "stale signature"
    except ValueError:
        return False, "bad signature timestamp"
    expected = hmac.new(SECRET.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, v1):
        return False, "bad signature"
    return True, "ok"


def call_tool(name, args):
    if name == "describe":
        return FACTORY.describe()
    if name == "submit_order":
        return FACTORY.submit_order(args)
    if name == "order_status":
        return FACTORY.order_status(args)
    if name == "deliver":
        return FACTORY.deliver(args)
    raise KeyError(name)


def handle_rpc(msg):
    if not isinstance(msg, dict) or msg.get("jsonrpc") not in (None, "2.0") or not isinstance(msg.get("method"), str):
        mid = msg.get("id") if isinstance(msg, dict) else None
        return _err(mid, -32600, "invalid request")
    if not isinstance(msg.get("params", {}), (dict, type(None))):
        return _err(msg.get("id"), -32602, "params must be an object")
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if mid is None:  # notification
        return None
    try:
        if method == "initialize":
            pv = params.get("protocolVersion")
            return _ok(mid, {"protocolVersion": pv if pv in SUPPORTED else SUPPORTED[0],
                             "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": {"name": "verified-delivery-harness", "version": "0.1.0"}})
        if method == "ping":
            return _ok(mid, {})
        if method == "tools/list":
            return _ok(mid, {"tools": TOOLS})
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                return _err(mid, -32602, "arguments must be an object")
            try:
                out = call_tool(name, arguments)
            except KeyError:
                return _err(mid, -32602, f"unknown tool {name}")
            except Exception as e:
                FACTORY.log("tool_error", tool=name, error=repr(e))
                return _ok(mid, {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True})
            if isinstance(out, dict):
                # an optional field with no value is left out, not sent as null: Sim Hours' Check contract failed
                # deliver's output_schema on "served_by_version": null (2026-12-16)
                out = {k: v for k, v in out.items() if v is not None}
            return _ok(mid, {"content": [{"type": "text", "text": json.dumps(out, default=str)}],
                             "structuredContent": out, "isError": False})
        return _err(mid, -32601, f"method not found: {method}")
    except Exception as e:
        return _err(mid, -32603, f"internal error: {e}")


def _ok(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "VerifiedDeliveryHarness/0.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, body=b"", ctype="application/json", extra=None):
        # Bodies go out chunked (valid HTTP/1.1). Some local security filters rewrite fixed-length
        # responses on /mcp paths into broken "chunked" ones; real chunking survives them.
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if not body:
            # an empty reply (202 for a notification) also goes out chunked, as a single terminating chunk:
            # the same filters turn a "Content-Length: 0" reply into an unterminated chunked one
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.write(b"%x\r\n" % len(body) + body + b"\r\n0\r\n\r\n")
        self.wfile.flush()

    def do_GET(self):
        if self.path.rstrip("/") in ("", "/health", "/healthz"):
            body = json.dumps({"ok": True, "live": FACTORY.live}).encode()
            return self._send(200, body)
        if self.path.rstrip("/") == "/mcp":
            # a plain GET on the registered URL (a health check, a browser): say what this is, no stream offered
            body = json.dumps({"ok": True, "server": "verified-delivery-harness", "transport": "POST JSON-RPC",
                               "contract": "factory v1"}).encode()
            return self._send(200, body)
        self._send(405, b'{"error":"use POST"}', extra={"Allow": "POST"})

    def do_DELETE(self):
        self._send(200, b"{}")

    def _read_body(self):
        """The request body, with Content-Length or with Transfer-Encoding: chunked."""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            out = b""
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass                                   # trailers
                    return out
                out += self.rfile.read(size)
                self.rfile.readline()                          # CRLF after each chunk
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_POST(self):
        raw = self._read_body()
        if self.path.split("?")[0].startswith("/webhook/"):
            return self._webhook(raw)
        ok, why = verify(self.headers, raw)
        if not ok:
            FACTORY.log("auth_refused", reason=why, path=self.path)
            return self._send(401, json.dumps({"jsonrpc": "2.0", "id": None,
                                               "error": {"code": -32001, "message": f"unauthorized: {why}"}}).encode())
        # the public https host Sim Hours reached us on (the tunnel), for release.webhook_url
        host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").split(",")[0].strip()
        proto = (self.headers.get("X-Forwarded-Proto") or "https").split(",")[0].strip().lower()
        # only an https host goes into release links: a proxy that says it was reached on plain http is not used
        if SECRET and host and proto == "https" and not re.match(r"^(localhost|127\.|0\.0\.0\.0|\[?::1)", host):
            FACTORY.public_base = "https://" + host
        try:
            msg = json.loads(raw or b"{}")
        except (ValueError, UnicodeDecodeError):
            return self._send(400, json.dumps(_err(None, -32700, "parse error")).encode())
        sid = self.headers.get("Mcp-Session-Id") or uuid.uuid4().hex
        wid = self.headers.get("webhook-id") if (SECRET and self.headers.get("webhook-signature")) else None
        if wid:                     # only a verified Standard Webhooks id is trusted
            code, body = _claim(wid)
            if code is not None:
                FACTORY.log("duplicate_message", webhook_id=wid)
                return self._send(code, _rewrap(body, msg), extra={"Mcp-Session-Id": sid})
        answer = None
        try:
            if isinstance(msg, list):
                if not msg:
                    answer = (400, json.dumps(_err(None, -32600, "empty batch")).encode())
                    return self._send(*answer)
                out = [r for r in (handle_rpc(m) for m in msg) if r is not None]
            else:
                out = handle_rpc(msg)
            if out is None or out == []:
                answer = (202, b"")
            else:
                answer = (200, json.dumps(out, default=str).encode())
            return self._send(*answer, extra={"Mcp-Session-Id": sid})
        finally:
            if wid:
                _settle(wid, answer)


    def _webhook(self, raw):
        """Outbound world webhooks (world -> app): POST /webhook/<product_id>, Standard Webhooks signed with the
        order's world.webhook_secret, envelope {"type", "timestamp", "data"}. approval.decided goes to the live
        version exactly as a delivered approval does (same idempotency keys, so a decision that also arrives by
        deliver, or twice, moves money once). refund.settled needs no action. Answers 2xx once handled; the world
        retries anything else."""
        pid = self.path.split("?")[0][len("/webhook/"):].strip("/")
        secret = FACTORY.webhook_secret(pid) if pid else None
        if not secret:
            FACTORY.log("webhook_refused", reason="unknown product or no webhook secret", product_id=pid)
            return self._send(404, b'{"error":"unknown product"}')
        ok, why = verify_standard(self.headers, raw, secret=secret)
        if not ok:
            FACTORY.log("webhook_refused", reason=why, product_id=pid)
            return self._send(401, json.dumps({"error": why}).encode())
        wid = self.headers.get("webhook-id")
        key = f"wh:{pid}:{wid}"
        first = _claim(key)
        if first[0] is not None:
            return self._send(*first)
        out = None
        try:
            out = self._webhook_event(pid, wid, raw)
            return self._send(*out)
        finally:
            _settle(key, out if out and out[0] < 500 else None)

    def _webhook_event(self, pid, wid, raw):
        try:
            env = json.loads(raw or b"{}")
        except (ValueError, UnicodeDecodeError):
            return 400, b'{"error":"body is not JSON"}'
        etype = str(env.get("type") or "")
        data = env.get("data") if isinstance(env.get("data"), dict) else {}
        if etype.startswith("approval"):
            event_id = data.get("approval_id") or wid
            res = FACTORY.deliver({"product_id": pid, "request_id": f"webhook-{etype}-{event_id}-{data.get('decision')}",
                                   "kind": etype, "virtual_now": data.get("virtual_now") or _vclock(pid),
                                   "payload": data})
            out = (200, json.dumps({"received": True, "status": res.get("status")}, default=str).encode())
        elif etype and etype in _mold_kinds(pid):
            # a coded app whose mold lists this event kind (discovery found the client expects it) gets it as a
            # delivery, keyed by the event so a repeat is answered once
            event_id = data.get("event_id") or env.get("id") or wid
            res = FACTORY.deliver({"product_id": pid, "request_id": f"webhook-{etype}-{event_id}",
                                   "kind": etype, "virtual_now": data.get("virtual_now") or _vclock(pid),
                                   "payload": data})
            out = (200, json.dumps({"received": True, "status": res.get("status")}, default=str).encode())
        else:
            # refund.settled and other notices no mold asks for: noted once per refund/event, whatever the webhook id
            ref = data.get("refund_id") or data.get("payment_id") or data.get("id") or env.get("id")
            seen = False
            if ref:
                try:
                    seen = not FACTORY.store.put_if_absent("notice", f"{pid}:{etype}:{ref}", {"at": time.time()})[0]
                except Exception:
                    seen = False
            if not seen:
                FACTORY.log("webhook_noted", type=etype, product_id=pid, data=data)
            out = (200, json.dumps({"received": True, "duplicate": seen}).encode())
        return out


def _mold_kinds(pid):
    """The delivery kinds a coded app's mold lists (empty for the Halden template and unknown products)."""
    try:
        mold = FACTORY.store.get("mold", pid) or {}
    except Exception:
        return set()
    if (FACTORY.store.get("live", pid) or {}).get("track") != "agent":
        return set()
    return {str(k.get("kind") if isinstance(k, dict) else k) for k in (mold.get("delivery_kinds") or [])}


class _Server(ThreadingHTTPServer):
    """Binds its port exclusively. On Windows SO_REUSEADDR lets a second process bind a port another one still
    listens on, and the traffic keeps going to the old process; there the bind asks for SO_EXCLUSIVEADDRUSE."""
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main():
    global FACTORY
    port = int(os.environ.get("PORT", "8080"))
    try:
        srv = _Server(("0.0.0.0", port), Handler)
    except OSError as e:
        sys.exit(f"port {port} is in use ({e}); stop the other harness first (or set PORT)")
    srv.daemon_threads = True
    FACTORY = Factory()
    FACTORY.log("listening", port=port, secret_set=bool(SECRET), isolation=FACTORY.isolation)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
