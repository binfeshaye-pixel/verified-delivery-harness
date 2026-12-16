"""A stand-in for Sim Hours' metered Anthropic endpoint: records each request (path, key match, model) and answers
'ok' in the Messages API shape, streamed or not. Local test only."""
import json, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
KEY, LOG = sys.argv[2], sys.argv[3]
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _rec(self, body):
        k = self.headers.get("x-api-key") or (self.headers.get("authorization") or "").replace("Bearer ", "")
        try: model = json.loads(body or b"{}").get("model")
        except Exception: model = None
        with open(LOG, "a") as f:
            f.write(json.dumps({"t": time.time(), "method": self.command, "path": self.path, "key_ok": k == KEY,
                                "model": model, "ua": self.headers.get("user-agent", "")[:60]}) + "\n")
    def do_GET(self):
        self._rec(b""); self.send_response(200); self.send_header("content-type", "application/json"); self.end_headers()
        self.wfile.write(b'{"data":[],"has_more":false}')
    def do_HEAD(self):
        self.send_response(200); self.end_headers()
    def do_POST(self):
        n = int(self.headers.get("content-length") or 0); body = self.rfile.read(n); self._rec(body)
        req = json.loads(body or b"{}")
        if "count_tokens" in self.path:
            out = json.dumps({"input_tokens": 10}).encode()
            self.send_response(200); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(out))); self.end_headers(); self.wfile.write(out); return
        model = req.get("model", "claude-sonnet-5-5")
        msg = {"id": "msg_stub", "type": "message", "role": "assistant", "model": model,
               "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "stop_sequence": None,
               "usage": {"input_tokens": 10, "output_tokens": 1}}
        if req.get("stream"):
            self.send_response(200); self.send_header("content-type", "text/event-stream"); self.end_headers()
            def ev(name, data): self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
            ev("message_start", {"type": "message_start", "message": {**msg, "content": [], "stop_reason": None}})
            ev("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
            ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}})
            ev("content_block_stop", {"type": "content_block_stop", "index": 0})
            ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 1}})
            ev("message_stop", {"type": "message_stop"})
        else:
            out = json.dumps(msg).encode()
            self.send_response(200); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(out))); self.end_headers(); self.wfile.write(out)
ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), H).serve_forever()
