"""Optional model access (stdlib only).

Order of preference:
  1. the metered model_gateway Sim Hours passes in submit_order (only if HARNESS_ORDER_GATEWAY=on), or
     SIMHOURS_MODEL_* env in the sandbox
  2. ANTHROPIC_API_KEY / OPENAI_API_KEY (+ OPENAI_BASE_URL) in the environment
  3. no model: callers fall back to deterministic heuristics
HARNESS_NO_LLM=1 turns models off; HARNESS_ANTHROPIC_MODEL / HARNESS_OPENAI_MODEL override the model ids.

Models are only ever asked to *extract facts* or *parse a change order* into JSON.
Money amounts are never taken from a model; the policy engine computes them in code.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

ANTHROPIC_MODEL = os.environ.get("HARNESS_ANTHROPIC_MODEL", "claude-haiku-5-5")
OPENAI_MODEL = os.environ.get("HARNESS_OPENAI_MODEL", "gpt-5-mini")   # routing.json runtime: gpt-mini


class LLM:
    def __init__(self, cfg=None):
        cfg = dict(cfg or {})
        self.anthropic_url = None
        self.openai_url = None
        self.key = None
        self.anthropic_key = None
        self.openai_key = None
        self.usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "ms": 0}
        self.model_hint = None
        self._bad_models = set()
        self._lock = threading.Lock()
        self._tl = threading.local()        # this thread's last call: (input tokens, output tokens)
        disabled = os.environ.get("HARNESS_NO_LLM") == "1"

        # 1. gateway from submit_order (key names are guessed defensively); off unless HARNESS_ORDER_GATEWAY=on
        #    (harness/agents.py, order_gateway_on)
        use_gw = os.environ.get("HARNESS_ORDER_GATEWAY", "off").strip().lower() in ("1", "on", "true", "yes")
        if cfg and not disabled and use_gw:
            flat = {k.lower(): v for k, v in cfg.items() if isinstance(v, str)}
            for k, v in flat.items():
                if "anthropic" in k and ("url" in k or "base" in k):
                    self.anthropic_url = v
                elif "openai" in k and ("url" in k or "base" in k):
                    self.openai_url = v
            self.key = flat.get("api_key") or flat.get("key") or flat.get("token")
            self.anthropic_key = self.openai_key = self.key
            for k in ("model", "default_model", "model_id", "model_name"):
                if flat.get(k):
                    self.model_hint = flat[k]
                    break
            models = cfg.get("models") or cfg.get("allowed_models") or []
            if not self.model_hint and isinstance(models, list) and models:
                names = [m if isinstance(m, str) else (m or {}).get("id") or (m or {}).get("name") for m in models]
                names = [n for n in names if isinstance(n, str)]
                cheap = [n for n in names if any(w in n.lower() for w in ("haiku", "mini", "flash", "small"))]
                self.model_hint = (cheap or names or [None])[0]
        # 1b. sandbox env
        if not disabled and not (self.anthropic_url or self.openai_url):
            if os.environ.get("SIMHOURS_MODEL_API_KEY"):
                self.anthropic_url = os.environ.get("SIMHOURS_MODEL_ANTHROPIC_BASE_URL")
                self.openai_url = os.environ.get("SIMHOURS_MODEL_OPENAI_BASE_URL")
                self.anthropic_key = self.openai_key = os.environ["SIMHOURS_MODEL_API_KEY"]
        # 2. own keys
        if not disabled and not (self.anthropic_url or self.openai_url):
            if os.environ.get("ANTHROPIC_API_KEY"):
                self.anthropic_url = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
                self.anthropic_key = os.environ["ANTHROPIC_API_KEY"]
            elif os.environ.get("OPENAI_API_KEY"):
                self.openai_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
                self.openai_key = os.environ["OPENAI_API_KEY"]

    @property
    def available(self):
        return bool((self.anthropic_url and self.anthropic_key) or (self.openai_url and self.openai_key))

    def _candidates(self, default):
        """The gateway's named model first, then our default; a model the gateway refused is not retried."""
        out = [m for m in (self.model_hint, default) if m and m not in self._bad_models]
        return list(dict.fromkeys(out)) or [default]

    @property
    def model_name(self):
        if self.anthropic_url and self.anthropic_key:
            return self._candidates(ANTHROPIC_MODEL)[0]
        if self.openai_url and self.openai_key:
            return self._candidates(OPENAI_MODEL)[0]
        return "none"

    def usage_snapshot(self):
        with self._lock:
            return dict(self.usage)

    def complete_json(self, system, user, max_tokens=800, timeout=40):
        """Return parsed JSON object or None on any failure."""
        if not self.available:
            return None
        from .agents import BudgetExceeded, Spend, _price
        # these calls (reading a Halden ticket, parsing a change order) count against the whole-harness budget
        # like every other model call. They may use the reserve kept for live traffic, which is what it is for.
        try:
            Spend.check(need=float(os.environ.get("HARNESS_LLM_CALL_RESERVE_USD", "0.05")), reserve_frac=0.0)
        except BudgetExceeded:
            with self._lock:
                self.usage["refused"] = self.usage.get("refused", 0) + 1
            return None                     # the keyword rules decide, as when no model is configured
        t0 = time.time()
        self._tl.tokens, model_used, booked = None, None, False
        try:
            anth = bool(self.anthropic_url and self.anthropic_key)
            call = self._anthropic if anth else self._openai
            text, models = None, self._candidates(ANTHROPIC_MODEL if anth else OPENAI_MODEL)
            for i, model in enumerate(models):
                try:
                    text = call(system, user, max_tokens, timeout, model)
                    model_used = model
                    break
                except urllib.error.HTTPError as e:
                    # 400/404 on a model name: that model is not served here, try the next one
                    if e.code in (400, 404) and i + 1 < len(models):
                        self._bad_models.add(model)
                        continue
                    raise
        except Exception:
            return None
        finally:
            with self._lock:
                self.usage["ms"] += int((time.time() - t0) * 1000)
            tok = getattr(self._tl, "tokens", None)
            if tok:
                tin, tout = tok
                cost = _price(model_used, tin, tout)
                Spend.add({"cost_usd": cost, "tokens_in": tin, "tokens_out": tout, "model": model_used})
                booked = True
            if not booked:
                Spend.release()
        m = re.search(r"\{.*\}", text or "", re.S)
        if not m:
            return None
        try:
            return json.loads(m.group(0))
        except ValueError:
            return None

    def _anthropic(self, system, user, max_tokens, timeout, model=ANTHROPIC_MODEL):
        url = self.anthropic_url.rstrip("/")
        if not url.endswith("/v1/messages"):
            url = url + ("/messages" if url.endswith("/v1") else "/v1/messages")
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode(),
            headers={
                "content-type": "application/json",
                "x-api-key": self.anthropic_key,
                "authorization": f"Bearer {self.anthropic_key}",
                "anthropic-version": "2023-06-01",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
        u = data.get("usage", {})
        with self._lock:
            self.usage["calls"] += 1
            self.usage["input_tokens"] += u.get("input_tokens", 0)
            self.usage["output_tokens"] += u.get("output_tokens", 0)
        self._tl.tokens = (u.get("input_tokens", 0), u.get("output_tokens", 0))
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")

    def _openai(self, system, user, max_tokens, timeout, model=OPENAI_MODEL):
        url = self.openai_url.rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode(),
            headers={"content-type": "application/json", "authorization": f"Bearer {self.openai_key}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
        u = data.get("usage", {})
        with self._lock:
            self.usage["calls"] += 1
            self.usage["input_tokens"] += u.get("prompt_tokens", 0)
            self.usage["output_tokens"] += u.get("completion_tokens", 0)
        self._tl.tokens = (u.get("prompt_tokens", 0), u.get("completion_tokens", 0))
        return data["choices"][0]["message"]["content"]
