"""Minimal MCP (streamable HTTP, JSON-RPC 2.0) client, stdlib only.

Used to talk to the Sim Hours world. Features:
  * initialize handshake + Mcp-Session-Id handling
  * JSON or SSE responses
  * retries with backoff on 429/5xx, connection errors and tool errors that say 503/unavailable
  * argument adaptation: our canonical argument names are mapped onto the tool's real
    input schema (from tools/list), so small naming differences do not break us
  * every call is appended to a JSONL trace (for the debrief / deliveries record)
"""
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal

PROTOCOL_VERSION = "2025-06-18"

# Opening a TCP connection from this laptop's Python sometimes waits ~15 s before it gets through (measured
# 2026-12-16: 5 of 20 connections to simhours.10academy.org, tcp 15.2 s, then TLS and the answer in 0.3 s each; a
# normal connect takes 0.15 s). A delivery makes about eight world calls, so those waits added 15-35 s to a ticket.
# A connect that has not finished in HARNESS_CONNECT_TRY_S (2.5 s) is abandoned and tried again on a new socket;
# the last try waits the caller's full timeout. Only the connect step changes: reads keep the caller's timeout.
_ORIG_CREATE_CONNECTION = socket.create_connection
_CONNECT_TRY_S = float(os.environ.get("HARNESS_CONNECT_TRY_S", "2.5"))


def _create_connection_fast_retry(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, **kw):
    full = None if timeout is socket._GLOBAL_DEFAULT_TIMEOUT else timeout
    tries = 3 if _CONNECT_TRY_S > 0 and (full is None or full > _CONNECT_TRY_S) else 1
    for i in range(tries):
        last = i == tries - 1
        try:
            sock = _ORIG_CREATE_CONNECTION(address, timeout if last else _CONNECT_TRY_S, source_address, **kw)
        except (TimeoutError, socket.timeout):
            if last:
                raise
            continue
        if not last:
            sock.settimeout(full)       # the read timeout is the caller's, not the short connect try
        return sock


if os.environ.get("HARNESS_CONNECT_TRY_S") != "0" and socket.create_connection is _ORIG_CREATE_CONNECTION:
    socket.create_connection = _create_connection_fast_retry

# canonical name -> alternatives the real tool may use
ALIASES = {
    "ticket_id": ["id", "ticket", "ticketId"],
    "order_id": ["order_number", "order", "orderId", "order_no", "id"],
    "line_id": ["line", "item_id", "lineId", "sku", "line_item_id"],
    "line_ids": ["lines", "items", "item_ids"],
    "email": ["customer_email", "customer", "email_address"],
    "customer": ["customer_email", "email", "customer_id"],
    "days": ["last_n_days", "n_days", "window_days", "lookback_days", "within_days"],
    "amount": ["amount_usd", "value", "total"],
    "body": ["message", "text", "content", "reply"],
    "note": ["body", "text", "message", "content"],
    "status": ["state", "new_status"],
    "summary": ["description", "message", "text", "reason"],
    "channel": ["channel_id", "room"],
    "idempotency_key": ["idempotencyKey", "idem_key", "key"],
    "persona_id": ["person_id", "persona", "person"],
    "question": ["text", "message"],
    "reason": ["memo", "note", "description"],
    "release": [],
    "version": [],
    "commit_sha": ["commit"],
}


SYNONYMS = [
    {"day", "days", "window", "lookback", "period", "since", "last", "n", "range", "within"},
    {"email", "customer", "requester", "buyer", "address", "contact", "user"},
    {"amount", "value", "total", "sum", "money", "usd", "cents"},
    {"body", "message", "text", "content", "reply", "response", "comment"},
    {"note", "comment", "internal", "memo"},
    {"key", "idempotency", "idem", "dedupe", "dedup", "request"},
    {"order", "purchase"},
    {"ticket", "case", "conversation"},
    {"line", "item", "sku", "product"},
    {"reason", "memo", "description", "why", "summary"},
    {"status", "state"},
    {"channel", "room", "chat"},
    {"free", "prepaid", "complimentary"},
    {"payer", "paid", "pays", "charged", "charge", "bill", "billed"},
    {"fee", "cost", "price", "charge"},
    {"persona", "person", "people", "who", "to"},
    {"question", "ask", "query", "prompt"},
]
ENUM_SYNONYMS = [
    {"merchant", "store", "shop", "company", "seller", "business", "us", "halden", "retailer", "free", "prepaid",
     "halden_trail", "we"},
    {"customer", "buyer", "client", "user", "purchaser", "deduct", "deducted"},
    {"solved", "resolved", "closed", "done"},
    {"waiting_on_customer", "pending_customer", "awaiting_customer", "waiting", "pending"},
    {"with_person", "escalated", "escalate", "human", "handoff", "hand_off", "assigned", "needs_human",
     "with_agent", "pending_agent", "needs_attention", "person", "team", "staff"},
]


def _tokens(name):
    name = re.sub(r"([a-z])([A-Z])", r"\1_\2", str(name)).lower()
    return {t for t in re.split(r"[^a-z0-9]+", name) if t}


def _expand(tokens):
    out = set(tokens)
    for grp in SYNONYMS:
        if tokens & grp:
            out |= grp
    return out


def _fuzzy(name, candidates):
    """Best candidate property for a canonical argument name, or None."""
    want = _tokens(name)
    best, score = None, 0
    for c in candidates:
        have = _tokens(c)
        direct = len(want & have)
        syn = len(_expand(want) & have)
        sc = direct * 2 + syn
        if sc > score:
            best, score = c, sc
    return best if score >= 2 else None


_DROP = object()


def _plain(v):
    if isinstance(v, Decimal):
        return float(v)
    return v


def _coerce(v, name, pschema, cents=False):
    t = pschema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    # money in cents?
    if isinstance(v, (Decimal, float)) and not isinstance(v, bool) and (
            cents or "cents" in name.lower() or t == "integer"):
        v = int((Decimal(str(v)) * 100).quantize(Decimal("1")))
    elif isinstance(v, Decimal):
        v = str(v) if t == "string" else float(v)
    if t == "string" and isinstance(v, (int, float)) and not isinstance(v, bool):
        v = str(v)
    if t in ("integer", "number") and isinstance(v, str) and re.fullmatch(r"-?\d+(\.\d+)?", v):
        v = int(float(v)) if t == "integer" else float(v)
    if t in ("integer", "number") and isinstance(v, str):
        return _DROP           # e.g. a date offered to a numeric field
    if t == "boolean" and not isinstance(v, bool):
        if isinstance(v, str) and v.lower() in ("merchant", "store", "true", "yes"):
            v = True
        elif isinstance(v, str) and v.lower() in ("customer", "false", "no"):
            v = False
        else:
            return _DROP
    if t == "string" and pschema.get("format") in ("date", "date-time") and isinstance(v, str):
        return v if re.match(r"\d{4}-\d{2}-\d{2}", v) else _DROP
    enum = pschema.get("enum")
    if enum and v not in enum:
        low = {str(e).lower(): e for e in enum}
        if str(v).lower() in low:
            return low[str(v).lower()]
        if isinstance(v, bool):
            for e in enum:
                if str(e).lower() in (("merchant", "store", "company", "free", "prepaid", "us", "halden") if v
                                      else ("customer", "buyer", "paid", "deduct")):
                    return e
        for grp in ENUM_SYNONYMS:
            if str(v).lower() in grp or (isinstance(v, bool) and v and "merchant" in grp):
                for e in enum:                       # exact synonym first
                    if str(e).lower() in grp:
                        return e
                for e in enum:                       # then a synonym inside the value ("escalated_to_team")
                    if any(g in str(e).lower() for g in grp if len(g) > 4):
                        return e
        return _DROP
    return v


class ToolError(Exception):
    def __init__(self, tool, message, payload=None):
        super().__init__(f"{tool}: {message}")
        self.tool = tool
        self.message = message
        self.payload = payload


def _jsonable(o):
    if isinstance(o, Decimal):
        return float(o)
    raise TypeError(repr(o))


_ENDED = re.compile(r"run_ended|run has ended|run is over|run is closed|token_expired|token has expired", re.I)


# At most this many world calls in flight per token at once (the app's token and the factory's token each get their
# own slots). Without a limit, a slow stretch let every waiting ticket call at once; calls timed out at 30 s and were
# sent again, which kept the service busy (Larkspur run 01a28de5: 503 "server is busy" and 30 s timeouts). Advice
# from another trainee's guide, credited in README.md: at most 4 calls at once, and wait rather than resend.
_SLOTS_GUARD = threading.Lock()
_SLOTS = {}


def _slots(token):
    with _SLOTS_GUARD:
        sem = _SLOTS.get(token)
        if sem is None:
            n = max(1, int(os.environ.get("HARNESS_WORLD_MAX_CALLS", "4") or 4))
            sem = _SLOTS[token] = threading.BoundedSemaphore(n)
        return sem


def run_ended_text(text):
    """Does this error say the run itself is over (not a passing outage)? Sim Hours answers e.g.
    {"error": {"code": "run_ended", "message": "the run has ended"}} once a run closes."""
    return bool(_ENDED.search(str(text or "")))


class MCPClient:
    def __init__(self, url, token=None, trace_path=None, timeout=30, max_retry_seconds=75):
        self.ended = False      # set when the world says the run is over: no call with this token is sent after it
        self.url = url
        self.token = token
        self.timeout = timeout
        self.max_retry_seconds = max_retry_seconds
        self.session_id = None
        self._id = 0
        self._lock = threading.Lock()
        self._init_lock = threading.Lock()
        self._tools_lock = threading.Lock()
        self._initialized = False
        self.tools = {}
        self.trace_path = trace_path
        if trace_path:
            os.makedirs(os.path.dirname(trace_path), exist_ok=True)

    # ------------------------------------------------------------------ transport
    def _next_id(self):
        with self._lock:
            self._id += 1
            return self._id

    def _post(self, msg):
        if self.ended:
            # Sim Hours (all-clear notice 2026-12-19): stop all calls with a run's token as soon as the run ends
            raise ToolError(msg.get("method", "transport"), "run_ended: the run is over; no call sent")
        data = json.dumps(msg, default=_jsonable).encode()
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
        sem = _slots(self.token)
        if not sem.acquire(timeout=max(self.timeout, 30)):
            # every slot stayed busy: the world is slow; the caller's retry loop treats this like a dropped connection
            raise ConnectionError("503 world busy: no free call slot")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                ctype = resp.headers.get("Content-Type", "")
                raw = resp.read().decode("utf-8", "replace")
        finally:
            sem.release()
        if "id" not in msg:  # notification
            return None
        if "text/event-stream" in ctype:
            for block in raw.split("\n\n"):
                payload = "\n".join(
                    line[5:].lstrip() for line in block.splitlines() if line.startswith("data:")
                )
                if not payload:
                    continue
                try:
                    obj = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("id") == msg["id"]:
                    return obj
            raise ToolError("transport", f"no response for id {msg['id']} in SSE stream")
        return json.loads(raw) if raw.strip() else None

    def reachable(self, timeout=20):
        """Does the world answer this client's token at all? A JSON-RPC ping with a short timeout: any answer below
        500 (even "method not found") means it is up; a hang, a refused connection or a 5xx means it is down.
        Sim Hours 2026-12-18 from 17:57 UTC: app-token calls hung for an hour while the factory token answered.
        A run that has ended counts as up (its calls fail at once with run_ended), so nobody waits for it."""
        if self.ended:
            return True
        msg = {"jsonrpc": "2.0", "id": self._next_id(), "method": "ping"}
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": PROTOCOL_VERSION}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(self.url, data=json.dumps(msg).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp.read(2048)
                return resp.status < 500
        except urllib.error.HTTPError as e:
            return e.code < 500 and e.code not in (408, 429)
        except Exception:  # noqa: BLE001 - timeouts, refused connections: down
            return False

    def _rpc(self, method, params=None):
        msg = {"jsonrpc": "2.0", "id": self._next_id(), "method": method}
        if params is not None:
            msg["params"] = params
        resp = self._post(msg)
        if resp is None:
            raise ToolError(method, "empty response")
        if "error" in resp:
            raise ToolError(method, json.dumps(resp["error"]), resp["error"])
        return resp.get("result")

    def initialize(self):
        with self._init_lock:
            if self._initialized:
                return
            # retried like a tool call: a network or local socket error here (seen 2026-12-16: PermissionError 13
            # from urlopen on Windows, mid-run, while the calls before it worked) must not fail the whole order
            deadline, delay = time.time() + min(self.max_retry_seconds, 45), 0.5
            while True:
                try:
                    self._rpc(
                        "initialize",
                        {
                            "protocolVersion": PROTOCOL_VERSION,
                            "capabilities": {},
                            "clientInfo": {"name": "verified-delivery-harness", "version": "0.1"},
                        },
                    )
                    break
                except urllib.error.HTTPError as e:
                    if not (e.code in (408, 425, 429) or e.code >= 500) or time.time() + delay >= deadline:
                        raise
                except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
                    if time.time() + delay >= deadline:
                        raise
                time.sleep(delay)
                delay = min(delay * 2, 8)
            try:
                self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            except Exception:
                pass
            # the tool list is read before the client counts as ready: a burst of deliveries at shift start must
            # not see "initialized" with no tools yet and defer a money call (BlenCouncil R20)
            try:
                self.list_tools()
            except Exception:
                pass
            self._initialized = True

    def list_tools(self):
        tools, cursor = [], None
        while True:
            res = self._rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools.extend(res.get("tools", []))
            cursor = res.get("nextCursor")
            if not cursor:
                break
        self.tools = {t["name"]: t for t in tools}
        return tools

    def _reload_tools(self):
        """tools/list again when an earlier read failed (at most once every 5 s)."""
        # one reload at a time: a thread that arrives while another is reading the list waits for it and then
        # sees the tools, instead of finding the 5 s guard set and an empty list (BlenCouncil R20)
        with self._tools_lock:
            if self.tools:
                return
            now = time.time()
            if now - getattr(self, "_tools_tried", 0) < 5:
                return
            self._tools_tried = now
            try:
                self.list_tools()
            except Exception:
                pass

    # ------------------------------------------------------------------ money units
    _MONEY_ARG = re.compile(r"amount|price|credit|refund|total|fee(?!d)", re.I)

    @staticmethod
    def _money_tool(name):
        return str(name).startswith(("payments", "teamchat_request_approval"))

    def money_in_cents(self):
        """One rule for reads and writes: the world's bare money fields are US cents (Halden Trail 2.0.0: "amounts
        in US cents") when a payments / approval tool mentions cents, or types one of its money arguments as an
        integer. HARNESS_MONEY_CENTS=1/0 overrides."""
        env = os.environ.get("HARNESS_MONEY_CENTS")
        if env in ("0", "1"):
            return env == "1"
        if not self.tools:
            self._reload_tools()
        for name, t in (self.tools or {}).items():
            if not self._money_tool(name):
                continue
            text = json.dumps(t.get("inputSchema") or {}) + " " + str(t.get("description") or "")
            if re.search(r"\bcents?\b", text, re.I):
                return True
            props = ((t.get("inputSchema") or {}).get("properties") or {})
            for pname, ps in props.items():
                typ = (ps or {}).get("type")
                if self._MONEY_ARG.search(pname) and (typ == "integer" or (isinstance(typ, list) and "integer" in typ)):
                    return True
        return False

    # ------------------------------------------------------------------ args
    def adapt_args(self, tool, args):
        """Map our canonical argument names/values onto the tool's real input schema."""
        world_cents = self._money_tool(tool) and self.money_in_cents()
        schema = (self.tools.get(tool) or {}).get("inputSchema") or {}
        props = schema.get("properties")
        if not props:
            return {k: _plain(v) for k, v in args.items() if v is not None}
        out, used = {}, set()
        for k, v in args.items():
            if v is None:
                continue
            target = k if k in props and k not in used else None
            if target is None:
                for alt in ALIASES.get(k, []):
                    if alt in props and alt not in used and alt not in args:
                        target = alt
                        break
            if target is None:
                target = _fuzzy(k, [p for p in props if p not in used and p not in args])
            if target is None:
                continue
            ps = props.get(target) or {}
            if target in ("channel", "channel_id", "room") and isinstance(v, str):
                # chat channels are named without '#' (contract guide); the molds quote people's "#office-orders"
                v = v.strip().lstrip("#").strip() or v
            # a money argument the world takes in cents: its own description says so, or the tool's does and the
            # argument is money-like (amount, price, credit, refund, total, fee)
            cents = bool(re.search(r"\bcents?\b", str(ps.get("description") or ""), re.I)) or (
                world_cents and bool(self._MONEY_ARG.search(target)))
            val = _coerce(v, target, ps, cents=cents)
            if val is _DROP:
                continue
            out[target] = val
            used.add(target)
        # required fields we could not fill: log (the call will say what is wrong)
        missing = [r for r in schema.get("required", []) if r not in out]
        if missing:
            self._trace(tool, {"_missing_required": missing, "_given": list(args)}, None, "schema mismatch", 0, time.time())
        return out

    # ------------------------------------------------------------------ tools
    def call(self, tool, args=None, retry=True, raw=False):
        if not self._initialized:
            self.initialize()
        if not self.tools:
            self._reload_tools()
        if not self.tools and self._money_tool(tool):
            # without the tool list neither the money units (unless pinned) nor the argument types are known, so an
            # amount could go out as 172.0 where the world counts cents: no money read or written blind.
            # "503" makes the desk defer and the harness retry the delivery later.
            raise RuntimeError(f"503 tool list unavailable, money units unknown; {tool} not called, try again")
        args = self.adapt_args(tool, dict(args or {}))
        deadline = time.time() + (self.max_retry_seconds if retry else 0)
        attempt, delay = 0, 2.0             # waits of 2, 4, 8, 8 ... s (Sim Hours asks for growing waits, not a tight loop)
        while True:
            attempt += 1
            t0 = time.time()
            err = None
            try:
                res = self._rpc("tools/call", {"name": tool, "arguments": args})
                parsed = self._parse_result(res)
                outage = (not res.get("isError")) and self._inband_outage(parsed)
                if res.get("isError") or outage:
                    text = parsed if isinstance(parsed, str) else json.dumps(parsed)
                    if outage:
                        # Halden 2.0.0 (live run 1): {"ok": true, "data": {"status": "unavailable", "response":
                        # {"error": "service_unavailable", "status": 503}}}. The call did NOT happen: retry it with
                        # the same idempotency key, and if it stays down raise so the desk defers the delivery
                        text = "503 service unavailable (in the answer): " + text[:400]
                    if self._transient(text) and retry and time.time() + delay < deadline:
                        err = text
                        raise _Retry()
                    self._trace(tool, args, None, text, attempt, t0)
                    if run_ended_text(text):
                        self.ended = True
                    raise ToolError(tool, text, parsed)
                self._trace(tool, args, parsed, None, attempt, t0)
                return res if raw else parsed
            except _Retry:
                pass
            except ToolError as e:
                # a JSON-RPC error from the server itself (not the tool's answer). Seen live 2026-12-19 during the
                # Sim Hours slow stretch: {"code": 0, "message": ""} on helpdesk_get_ticket, which the desk read as
                # "ticket not found" and rejected 26 tickets. Only bad-method / bad-params codes are real answers;
                # anything else (empty, code 0, internal -32603, server -32000..-32099) is retried like an outage.
                if not self._rpc_transient(e):
                    self._trace(tool, args, None, str(e), attempt, t0)
                    raise
                err = f"server error: {e}"
            except urllib.error.HTTPError as e:
                body = ""
                try:
                    body = e.read().decode("utf-8", "replace")[:500]
                except Exception:
                    pass
                err = f"HTTP {e.code} {body}"
                if e.code == 404 and self.session_id:
                    # session expired: re-initialize once
                    self.session_id, self._initialized = None, False
                    self.initialize()
                elif not (e.code in (408, 409, 425, 429) or e.code >= 500):
                    self._trace(tool, args, None, err, attempt, t0)
                    if run_ended_text(err):
                        self.ended = True
                    raise ToolError(tool, err)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                err = f"{type(e).__name__}: {e}"
            if run_ended_text(err):
                self.ended = True
            if self.ended:
                self._trace(tool, args, None, err, attempt, t0)
                raise ToolError(tool, f"run_ended: {err}")
            if not retry or time.time() + delay >= deadline:
                self._trace(tool, args, None, err, attempt, t0)
                # "503 temporarily unavailable" so every desk reads it as an outage and the harness re-sends later
                raise ToolError(tool, f"503 temporarily unavailable, gave up after {attempt} attempts: {err}")
            self._trace(tool, args, None, f"retrying: {err}", attempt, t0)
            time.sleep(delay)
            delay = min(delay * 2, 8)

    @staticmethod
    def _inband_outage(parsed):
        """An answer that reports an outage inside a successful call: the world's envelope status "unavailable",
        or a response {"error": "service_unavailable"} / {"status": 503}. Business refusals are not outages."""
        if not isinstance(parsed, dict):
            return False
        d = parsed.get("data") if isinstance(parsed.get("data"), dict) else parsed
        st = str(d.get("status") or "").strip().lower()
        resp = d.get("response") if isinstance(d.get("response"), dict) else {}
        err = str(resp.get("error") or "").strip().lower()
        code = resp.get("status") if isinstance(resp.get("status"), int) and not isinstance(resp.get("status"), bool) \
            else None
        hit = st in ("unavailable", "service_unavailable", "timeout") or \
            err in ("service_unavailable", "unavailable", "timeout", "overloaded", "rate_limited") or \
            code in (429, 502, 503, 504)
        if not hit:
            return False
        t = json.dumps(parsed).lower()
        return not any(w in t for w in ("stock", "inventory", "backorder", "sold out", "discontinued"))

    @staticmethod
    def _rpc_transient(e):
        """A JSON-RPC level error worth retrying: everything except method-not-found (-32601) and invalid params
        (-32602) / invalid request (-32600) / parse error (-32700), which a retry cannot change."""
        info = e.payload if isinstance(e.payload, dict) else None
        if info is None:
            return True  # "empty response" and the like
        code = info.get("code")
        return code not in (-32700, -32600, -32601, -32602)

    @staticmethod
    def _transient(text):
        """Retry only on outage-like tool errors; a business answer ('out of stock', 'unavailable for
        replacement') is returned to the caller at once."""
        t = (text or "").lower()
        if any(w in t for w in ("stock", "inventory", "backorder", "sold out", "replacement unavailable",
                                "not available for replacement", "discontinued")):
            return False
        return any(s in t for s in ("503", "502", "504", "service unavailable", "temporarily unavailable",
                                    "temporarily", "try again", "timeout", "timed out", "429", "rate limit",
                                    "overloaded"))

    @staticmethod
    def _parse_result(res):
        if res is None:
            return None
        if res.get("structuredContent") is not None:
            sc = res["structuredContent"]
            # some servers wrap plain values as {"result": x}
            return sc
        texts = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
        joined = "\n".join(texts).strip()
        if not joined:
            return {}
        try:
            return json.loads(joined)
        except ValueError:
            return joined

    def _trace(self, tool, args, result, error, attempt, t0):
        if not self.trace_path:
            return
        rec = {
            "ts": time.time(),
            "tool": tool,
            "args": args,
            "attempt": attempt,
            "ms": int((time.time() - t0) * 1000),
            "result": result,
            "error": error,
        }
        line = json.dumps(rec, default=str) + "\n"
        try:
            # one writer at a time across every client in the process: concurrent appends on Windows interleave
            # and break lines of the trace the README tells you to read (review R10)
            with _TRACE_LOCK, open(self.trace_path, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass


_TRACE_LOCK = threading.Lock()


class _Retry(Exception):
    pass
