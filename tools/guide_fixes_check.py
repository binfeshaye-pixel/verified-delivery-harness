"""Checks for two fixes taken from another trainee's Friday guide (credited in README.md).

1. At most HARNESS_WORLD_MAX_CALLS (default 4) world calls are in flight per token; the others wait for a slot
   instead of piling onto a slow world. A second token has its own slots.
2. Chat channel names go to the world without '#' ("#office-orders" -> "office-orders").

Run: python tools/guide_fixes_check.py   (exit 0 = all pass)
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from harness import mcp_client  # noqa: E402
from harness.mcp_client import MCPClient  # noqa: E402

STATE = {"now": 0, "max": 0}
LOCK = threading.Lock()


class SlowWorld(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        msg = json.loads(self.rfile.read(n) or b"{}")
        with LOCK:
            STATE["now"] += 1
            STATE["max"] = max(STATE["max"], STATE["now"])
        time.sleep(0.3)
        with LOCK:
            STATE["now"] -= 1
        body = json.dumps({"jsonrpc": "2.0", "id": msg.get("id"), "result": {}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    fails = []

    def check(name, ok, detail=""):
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        if not ok:
            fails.append(name)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), SlowWorld)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/mcp"

    # 1. twelve calls at once with one token: never more than 4 at the world, and all of them answered
    c = MCPClient(url, "tok-app", timeout=10)
    results = []

    def one(client):
        results.append(client._post({"jsonrpc": "2.0", "id": client._next_id(), "method": "ping"}))

    ts = [threading.Thread(target=one, args=(c,)) for _ in range(12)]
    t0 = time.time()
    [t.start() for t in ts]
    [t.join() for t in ts]
    check("one token: at most 4 calls in flight", STATE["max"] <= 4, f"max {STATE['max']}")
    check("one token: all 12 calls answered", len(results) == 12 and all(r is not None for r in results))
    check("one token: calls waited for a slot (>= 3 rounds of 0.3 s)", time.time() - t0 >= 0.85,
          f"{time.time() - t0:.2f} s")

    # 2. two tokens: each has its own 4 slots (the factory's calls never queue behind the app's)
    STATE["max"] = 0
    f = MCPClient(url, "tok-factory", timeout=10)
    ts = [threading.Thread(target=one, args=(c if i % 2 else f,)) for i in range(16)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    check("two tokens: up to 8 in flight, never more", 4 < STATE["max"] <= 8, f"max {STATE['max']}")

    # 3. the limit can be changed by the environment
    os.environ["HARNESS_WORLD_MAX_CALLS"] = "2"
    STATE["max"] = 0
    c2 = MCPClient(url, "tok-two", timeout=10)
    ts = [threading.Thread(target=one, args=(c2,)) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    check("HARNESS_WORLD_MAX_CALLS=2 is honoured", STATE["max"] <= 2, f"max {STATE['max']}")
    os.environ.pop("HARNESS_WORLD_MAX_CALLS", None)

    # 4. a slot that never frees up gives a retryable "503 world busy" error, not a hang
    sem = mcp_client._slots("tok-stuck")
    for _ in range(4):
        sem.acquire()
    stuck = MCPClient(url, "tok-stuck", timeout=1)
    sem_acquire = sem.acquire
    sem.acquire = lambda timeout=None: sem_acquire(timeout=0.2)   # the real wait is max(timeout, 30) s
    try:
        stuck._post({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        check("busy slots: raises", False, "no error")
    except ConnectionError as e:
        check("busy slots: ConnectionError '503 world busy' (retried by call())", "503" in str(e), str(e))
    finally:
        sem.acquire = sem_acquire
        for _ in range(4):
            sem.release()

    # 5. '#' is taken off channel names in tool arguments
    ch = MCPClient(url, "tok-ch")
    ch.tools = {
        "teamchat_post": {"inputSchema": {"type": "object", "properties": {"channel": {"type": "string"},
                                                                          "text": {"type": "string"}}}},
        "teamchat_request_approval": {"inputSchema": {"type": "object", "properties": {
            "channel": {"type": "string"}, "subject": {"type": "string"}}}},
    }
    a = ch.adapt_args("teamchat_post", {"channel": "#office-orders", "text": "#1 needs a person"})
    check("teamchat_post '#office-orders' -> 'office-orders'", a.get("channel") == "office-orders", str(a))
    check("message text keeps its '#'", a.get("text") == "#1 needs a person", str(a))
    a = ch.adapt_args("teamchat_request_approval", {"channel": "accounts", "subject": "refund"})
    check("a channel without '#' is unchanged", a.get("channel") == "accounts", str(a))
    a = ch.adapt_args("teamchat_post", {"channel_id": " #accounts ", "text": "x"})
    check("alias channel_id '#accounts' -> 'accounts'", a.get("channel") == "accounts", str(a))

    srv.shutdown()
    print(f"\n{'ALL PASS' if not fails else 'FAILED: ' + ', '.join(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
