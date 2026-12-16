import base64, hashlib, hmac, json, sys, time, urllib.request, urllib.error, threading
url, sec = sys.argv[1], sys.argv[2]
key = base64.b64decode(sec[6:])
def call(tool, args, wid=None):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}).encode()
    wid = wid or f"msg_{time.time_ns()}"
    ts = str(int(time.time()))
    sig = "v1," + base64.b64encode(hmac.new(key, f"{wid}.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "webhook-id": wid,
                                 "webhook-timestamp": ts, "webhook-signature": sig})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())["result"].get("structuredContent")
world = {"mcp_url": sys.argv[3], "factory_token": "x", "app_token": "y"}
t = time.time()
r = call("submit_order", {"order_id": "cc-1", "run_id": "cc", "kind": "new_product", "client_name": "Contract Check",
                          "request_text": "check", "world": world, "virtual_now": "2026-12-15T08:00:00Z"})
print("submit", r, round(time.time()-t, 2)); pid = r["product_id"]
time.sleep(1.5)
print("status", call("order_status", {"order_id": "cc-1"}))
t = time.time()
print("deliver", call("deliver", {"product_id": pid, "request_id": "rq-1", "kind": "ticket.created",
                                  "virtual_now": "2026-12-15T09:00:00Z", "payload": {"ticket_id": "T1"}}), round(time.time()-t, 2))
print("deliver again", call("deliver", {"product_id": pid, "request_id": "rq-1", "kind": "ticket.created",
                                        "virtual_now": "2026-12-15T09:00:00Z", "payload": {"ticket_id": "T1"}}))
r = call("submit_order", {"order_id": "cc-2", "run_id": "cc", "kind": "change", "product_id": pid, "client_name": "Contract Check",
                          "request_text": "change", "world": world, "virtual_now": "2026-12-15T10:00:00Z"})
print("change", r); time.sleep(1.5); print("change status", call("order_status", {"order_id": "cc-2"}))
# concurrent copies of one webhook-id
res = []
def go(): res.append(json.dumps(call("order_status", {"order_id": "cc-1"}, wid="msg_same")))
ths = [threading.Thread(target=go) for _ in range(4)]
[x.start() for x in ths]; [x.join() for x in ths]
print("concurrent same id ->", len(set(res)), "distinct answer(s) of", len(res))
