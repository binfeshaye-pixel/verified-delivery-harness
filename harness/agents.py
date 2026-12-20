"""Coding harnesses and models the harness can route stages to, with usage accounting.

Two kinds of worker:
  * model backends      plain completions (discovery, examiner, change analysis): `complete(system, user)`
  * coding harnesses    an agent that edits files in a working directory (implement, repair, change)

Every call returns a Usage record (harness, model, tokens in/out, cost in USD, seconds). Cost is the figure the
backend itself reports (Claude Code's `total_cost_usd`, a gateway's cost field) or, when it reports none, tokens
x the price table in HARNESS_PRICES_JSON; with neither, cost is None and the ledger says "unpriced".

Which backend serves which stage is decided by harness/routing.json (see `model_for()` and `harness_for()`), never inline.

Where the model comes from (first available wins):
  1. Sim Hours' metered service: SIMHOURS_MODEL_ANTHROPIC_BASE_URL / SIMHOURS_MODEL_OPENAI_BASE_URL +
     SIMHOURS_MODEL_API_KEY (sandbox), or the order's `model_gateway` (only if HARNESS_ORDER_GATEWAY=on; off by
     default)
  2. ANTHROPIC_API_KEY / OPENAI_API_KEY
  3. Claude Code's own login (`claude -p`): a logged-in CLI, or CLAUDE_CODE_OAUTH_TOKEN as in the image (what the
     graded Friday runs used)
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request

from . import osuser

HERE = os.path.dirname(os.path.abspath(__file__))

ALIASES = {  # routing names -> concrete model ids (override with HARNESS_MODEL_<ALIAS>)
    "opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5",
    "gpt": "gpt-5", "gpt-mini": "gpt-5-mini",
}


def model_id(alias):
    return os.environ.get(f"HARNESS_MODEL_{alias.upper().replace('-', '_')}") or ALIASES.get(alias, alias)


class BudgetExceeded(RuntimeError):
    pass


class ModelTimeout(RuntimeError):
    """A model call that ran past its time limit (retried once by complete_json)."""


class Spend:
    """Spend tracker and kill switches: one for the whole harness (SIMHOURS_BUDGET_USD / HARNESS_BUDGET_USD,
    off unless set) and one per Sim Hours run (HARNESS_RUN_BUDGET_USD, default $25; 0 turns it off). The run is
    the one of the order the current thread is working on (set_run); live deliveries count only against the
    whole-harness budget, so a run that spent its build budget still answers its customers."""
    lock = threading.Lock()
    total = 0.0
    unpriced_calls = 0
    tight = False       # a call was let through although running calls had set the rest of the budget aside
    by_run = {}
    _ctx = threading.local()
    # money set aside for calls still running: {thread id: (run, amount)}. A thread makes one call at a time; the
    # check that lets a call start sets its reservation aside under the same lock, and the call's cost replaces it
    # when it is booked, so two calls that start together cannot both spend the last of a budget.
    held = {}

    @classmethod
    def call_estimate(cls):
        try:
            return float(os.environ.get("HARNESS_CALL_RESERVE_USD", "1.0"))
        except ValueError:
            return 1.0

    @classmethod
    def _held_locked(cls, run=None):
        alive = {th.ident for th in threading.enumerate()}
        for k in [k for k in cls.held if k not in alive]:
            del cls.held[k]                     # a thread that died mid-call
        me = threading.get_ident()
        others = [v for k, v in cls.held.items() if k != me]
        return (sum(a for _, a in others), sum(a for r, a in others if run and r == run))

    @classmethod
    def _hold_locked(cls, amount):
        cls.held[threading.get_ident()] = (cls.current_run(), float(amount or 0))

    @classmethod
    def set_run(cls, run):
        cls._ctx.run = run

    @classmethod
    def current_run(cls):
        return getattr(cls._ctx, "run", None)

    run_caps = {}          # {run id: budget the order's model_gateway states}: the lower of it and the env limit

    @classmethod
    def set_run_cap(cls, run, gateway):
        """A model_gateway that states a budget (e.g. {"budget_usd": 0.10}) caps its run's spend."""
        if not run or not isinstance(gateway, dict) or not order_gateway_on():
            return
        for k, v in gateway.items():
            if "budget" in str(k).lower():
                try:
                    cap = float(str(v).replace("$", ""))
                except ValueError:
                    continue
                if cap >= 0:
                    with cls.lock:
                        cls.run_caps[run] = min(cap, cls.run_caps.get(run, cap))

    @classmethod
    def run_limit(cls):
        try:
            v = float(os.environ.get("HARNESS_RUN_BUDGET_USD", "25"))
        except ValueError:
            v = 0
        v = v if v > 0 else None
        cap = cls.run_caps.get(cls.current_run())
        if cap is not None:
            v = cap if v is None else min(v, cap)
        return v

    @classmethod
    def limit(cls):
        v = os.environ.get("SIMHOURS_BUDGET_USD") or os.environ.get("HARNESS_BUDGET_USD")
        try:
            return float(v) if v else None
        except ValueError:
            return None

    @classmethod
    def add(cls, usage):
        with cls.lock:
            if usage.get("cost_usd") is None:
                cls.unpriced_calls += 1
            else:
                cls.total += float(usage["cost_usd"])
                run = cls.current_run()
                if run:
                    cls.by_run[run] = cls.by_run.get(run, 0.0) + float(usage["cost_usd"])
            cls.held.pop(threading.get_ident(), None)       # the real cost replaces the reservation

    @classmethod
    def release(cls):
        """A call that failed before it could be priced: drop its reservation."""
        with cls.lock:
            cls.held.pop(threading.get_ident(), None)

    @classmethod
    def remaining(cls):
        lim = cls.limit()
        return None if lim is None else max(0.0, lim - cls.total)

    @staticmethod
    def reserve():
        """The share of SIMHOURS_BUDGET_USD kept back for live traffic: 15% when deliveries call a model (the Halden
        ticket reader, HARNESS_TICKET_LLM=on), else 2%. A coded app decides in code, so keeping 15% back from its
        builds only made a change order's parallel examiner call fail on a small budget."""
        try:
            return float(os.environ["HARNESS_LIVE_RESERVE"])
        except (KeyError, ValueError):
            return 0.15 if os.environ.get("HARNESS_TICKET_LLM", "").lower() == "on" else 0.02

    @classmethod
    def check(cls, need=None, reserve_frac=None):
        """Refuse new work that would eat the reserve kept for live traffic (or the run's budget), counting what
        calls already running have set aside; on success set this call's own estimate aside."""
        need = cls.call_estimate() if need is None else need
        reserve_frac = cls.reserve() if reserve_frac is None else reserve_frac
        with cls.lock:
            run, rlim = cls.current_run(), cls.run_limit()
            held_all, held_run = cls._held_locked(run)
            if run and rlim is not None and cls.by_run.get(run, 0.0) + held_run + need > rlim:
                raise BudgetExceeded(f"run budget: run {run} spent ${cls.by_run.get(run, 0.0):.2f} "
                                     f"(+${held_run:.2f} running) of ${rlim:.2f} (HARNESS_RUN_BUDGET_USD or the order's model_gateway budget)")
            lim = cls.limit()
            if lim is not None and cls.total + held_all + need > lim * (1 - reserve_frac):
                # what other running calls set aside is an estimate (a $1 hold per call, a session's whole cap);
                # refuse only when what was really spent leaves no room for this call. Refusing on estimates alone
                # aborted a change order's parallel examiner call on a $5 budget (council review, 2026-12-16)
                if cls.total + need > lim * (1 - reserve_frac):
                    raise BudgetExceeded(f"budget: spent ${cls.total:.2f} (+${held_all:.2f} running) of "
                                         f"${lim:.2f}; refusing ${need:.2f} more")
                cls.tight = True
            cls._hold_locked(need)

    @classmethod
    def set_share(cls, share):
        """The share of what is left that this thread's coding sessions may set aside (1.0 normally). While the
        examiner writes a change's checks alongside the build, the build takes only part, so the examiner's own
        calls are not refused because the session reserved everything above the live-traffic reserve."""
        cls._ctx.share = share

    @classmethod
    def session_cap(cls, cap, reserve_frac=None, floor=0.05):
        """The spending cap for one coding session: the configured per-session cap, lowered to what is left
        before the live-traffic reserve. A per-session cap is a ceiling, not the expected spend, so a $6 cap
        must not refuse a session when the whole run's budget is $5. Raises only when nothing usable is left."""
        share = getattr(cls._ctx, "share", 1.0)
        reserve_frac = cls.reserve() if reserve_frac is None else reserve_frac
        with cls.lock:
            run, rlim = cls.current_run(), cls.run_limit()
            held_all, held_run = cls._held_locked(run)
            if run and rlim is not None:
                left = rlim - cls.by_run.get(run, 0.0) - held_run
                if left < floor:
                    raise BudgetExceeded(f"run budget: run {run} spent ${cls.by_run.get(run, 0.0):.2f} "
                                         f"(+${held_run:.2f} running) of ${rlim:.2f}")
                left = max(floor, left * share)
                cap = min(cap, left) if cap else left
            lim = cls.limit()
            if lim is not None:
                usable = lim * (1 - reserve_frac) - cls.total - held_all
                if usable < floor <= lim * (1 - reserve_frac) - cls.total:
                    usable = floor * 4 if lim * (1 - reserve_frac) - cls.total >= floor * 4 else floor
                    cls.tight = True        # only other sessions' estimates are in the way: run small, not never
                if usable < floor:
                    raise BudgetExceeded(f"budget: spent ${cls.total:.2f} (+${held_all:.2f} running) of "
                                         f"${lim:.2f}; nothing left above the reserve")
                usable = max(floor, usable * share)
                cap = min(cap, usable) if cap else usable
            cls._hold_locked(cap or 0)      # the session may spend up to its cap: set that much aside
            return cap


def _price(model, tin, tout):
    try:
        table = json.loads(os.environ.get("HARNESS_PRICES_JSON") or "{}")   # {"model": [in_per_mtok, out_per_mtok]}
    except ValueError:
        table = {}
    p = table.get(model)
    if not p:
        return None
    return round(tin / 1e6 * float(p[0]) + tout / 1e6 * float(p[1]), 6)


def _usage(harness, model, tin=0, tout=0, cost=None, seconds=0.0, **extra):
    return {"harness": harness, "model": model, "tokens_in": int(tin or 0), "tokens_out": int(tout or 0),
            "cost_usd": (round(float(cost), 6) if cost is not None else None), "seconds": round(seconds, 2),
            "cost_source": "reported" if cost is not None else "unpriced", **extra}


def _child_env(extra=None, gateway=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDECODE") and k != "CLAUDE_CODE_ENTRYPOINT"
           and k not in ("SIMHOURS_SECRET", "HARNESS_ROOT", "HARNESS_GITHUB_TOKEN", "HARNESS_GITHUB_TOKEN_FILE")}
    # the GitHub token is the harness's, for pushing a release that passed its gate: a coding session never needs it
    # in the sandbox the coding harnesses must use Sim Hours' metered service
    if os.environ.get("SIMHOURS_MODEL_API_KEY"):
        if os.environ.get("SIMHOURS_MODEL_ANTHROPIC_BASE_URL"):
            env["ANTHROPIC_BASE_URL"] = os.environ["SIMHOURS_MODEL_ANTHROPIC_BASE_URL"]
            env["ANTHROPIC_API_KEY"] = os.environ["SIMHOURS_MODEL_API_KEY"]
        if os.environ.get("SIMHOURS_MODEL_OPENAI_BASE_URL"):
            env["OPENAI_BASE_URL"] = os.environ["SIMHOURS_MODEL_OPENAI_BASE_URL"]
            env["OPENAI_API_KEY"] = os.environ["SIMHOURS_MODEL_API_KEY"]
    elif gateway:                                   # the order's model_gateway (see harness_for)
        prov, url, key = gateway
        pre = "ANTHROPIC" if prov == "anthropic" else "OPENAI"
        env[f"{pre}_BASE_URL"], env[f"{pre}_API_KEY"] = url, key
    env.update(extra or {})
    return env


def _json_from(text):
    if not text:
        return None
    m = re.search(r"```(?:json)?\s*(\{.*\}|\[.*\])\s*```", text, re.S)
    cand = m.group(1) if m else None
    if cand is None:
        starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
        if not starts:
            return None
        s = min(starts)
        end = max(text.rfind("}"), text.rfind("]"))
        cand = text[s:end + 1]
    try:
        return json.loads(cand)
    except ValueError:
        return None


# ============================================================================ model backends
class HTTPModel:
    """Anthropic Messages or OpenAI Chat Completions over urllib (gateway or own keys)."""

    def __init__(self, provider, base_url, key, model):
        self.provider, self.base_url, self.key, self.model = provider, base_url.rstrip("/"), key, model
        self.name = f"{provider}-api"
        # if the service refuses the model id, these are tried in turn (HARNESS_MODEL_FALLBACKS first)
        own = [m.strip() for m in os.environ.get("HARNESS_MODEL_FALLBACKS", "").split(",") if m.strip()]
        fam = ["sonnet", "haiku", "opus"] if provider == "anthropic" else ["gpt", "gpt-mini"]
        self.fallbacks = [m for m in dict.fromkeys(own + [model_id(a) for a in fam]) if m != model]

    def complete(self, system, user, max_tokens=4000, timeout=600):
        Spend.check()
        t0 = time.time()
        if self.provider == "anthropic":
            url = self.base_url if self.base_url.endswith("/v1/messages") else \
                self.base_url + ("/messages" if self.base_url.endswith("/v1") else "/v1/messages")
            body = {"model": self.model, "max_tokens": max_tokens, "system": system,
                    "messages": [{"role": "user", "content": user}]}
            headers = {"content-type": "application/json", "x-api-key": self.key,
                       "authorization": f"Bearer {self.key}", "anthropic-version": "2023-06-01"}
        else:
            url = self.base_url if self.base_url.endswith("/chat/completions") else self.base_url + "/chat/completions"
            # newer OpenAI models take max_completion_tokens and reject max_tokens; a gateway that does not know
            # max_completion_tokens gets max_tokens on a retry (below)
            body = {"model": self.model, "max_completion_tokens": max_tokens,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            headers = {"content-type": "application/json", "authorization": f"Bearer {self.key}"}
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
        data = None
        tries = 4 + len(self.fallbacks)
        for attempt in range(tries):    # a busy or briefly down gateway must not fail a whole order
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                try:
                    err = e.read().decode("utf-8", "replace").lower()
                except Exception:  # noqa: BLE001
                    err = ""
                if e.code in (400, 403, 404, 422) and "model" in err and "max_" not in err and self.fallbacks:
                    refused, self.model = self.model, self.fallbacks.pop(0)
                    log_event = on_model_fallback
                    if log_event:
                        try:
                            log_event(refused, self.model, e.code)
                        except Exception:  # noqa: BLE001
                            pass
                    body["model"] = self.model
                    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
                    continue
                if e.code in (400, 422) and "max_completion_tokens" in body and attempt < tries - 1:
                    body["max_tokens"] = body.pop("max_completion_tokens")
                    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
                    continue
                if e.code not in (408, 409, 425, 429, 500, 502, 503, 504, 529) or attempt >= tries - 1:
                    raise
                try:
                    wait = float(e.headers.get("retry-after") or 0)
                except (TypeError, ValueError):
                    wait = 0
                wait = wait or 2.0 * 2 ** attempt
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt >= tries - 1:
                    raise
                wait = 2.0 * 2 ** attempt
            time.sleep(min(wait, 30))
        u = data.get("usage") or {}
        if self.provider == "anthropic":
            text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
            tin, tout = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + \
                u.get("cache_creation_input_tokens", 0), u.get("output_tokens", 0)
        else:
            text = data["choices"][0]["message"]["content"]
            tin, tout = u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
        cost = data.get("cost_usd") or u.get("cost_usd") or u.get("cost") or _price(self.model, tin, tout)
        usage = _usage(self.name, self.model, tin, tout, cost, time.time() - t0)
        Spend.add(usage)
        return text, usage


class ClaudeCLIModel:
    """A plain completion through a logged-in Claude Code CLI with every tool switched off."""

    def __init__(self, model):
        self.model, self.name = model, "claude-cli"

    @staticmethod
    def available():
        return bool(shutil.which("claude"))

    def complete(self, system, user, max_tokens=4000, timeout=600):
        Spend.check()
        t0 = time.time()
        cmd = [shutil.which("claude"), "-p", "--output-format", "json", "--model", self.model, "--tools", "",
               "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
               "--system-prompt", system[:6000]]
        try:
            p = subprocess.run(cmd, input=user, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                               env=_child_env(), cwd=os.environ.get("SIMHOURS_WORKDIR") or None)
        except subprocess.TimeoutExpired:
            raise ModelTimeout(f"{self.model} gave no answer within {timeout:.0f} s") from None
        data = _json_from(p.stdout) or {}
        if not isinstance(data, dict) or data.get("is_error") or "result" not in data:
            raise RuntimeError(f"claude cli failed ({p.returncode}): {(p.stderr or p.stdout)[-600:]}")
        u = data.get("usage") or {}
        tin = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
        usage = _usage(self.name, self.model, tin, u.get("output_tokens", 0), data.get("total_cost_usd"),
                       time.time() - t0)
        Spend.add(usage)
        return data["result"], usage


on_model_fallback = None   # set by the factory: called with (refused model, next model, http status)
on_clip = None     # set by the factory: called with (what, length, limit) whenever a prompt part is cut


def clip(text, limit, what):
    """Cut a prompt part to `limit` characters, and say so: a silent cut hides requirements or checks from the
    model. The factory logs every cut as `prompt_clipped` in runs/harness.log.jsonl."""
    if len(text) <= limit:
        return text
    if on_clip:
        try:
            on_clip(what, len(text), limit)
        except Exception:  # noqa: BLE001 - logging must never break a model call
            pass
    return text[:limit]


def complete_json(backend, system, user, max_tokens=8000, attempts=2, timeout=None):
    """complete() that must return JSON; asks once more on a parse failure, and once more after a call that timed
    out (a long answer can run past the limit on a slow minute; one hang must not fail a whole order). The time
    limit grows with the answer asked for: 600 s, or 1,800 s for 16,000 tokens and more (the examiner wrote 57,000
    tokens of output in 404 s on the vet clinic rehearsal). Returns (obj, [usages])."""
    timeout = timeout or (1800 if max_tokens >= 16000 else 600)
    usages, last, timed_out = [], "", False
    i = 0
    while i < attempts:
        u_text = user if i == 0 else user + "\n\nYour previous answer was not valid JSON. Return ONLY the JSON."
        try:
            text, usage = backend.complete(system, u_text, max_tokens=max_tokens, timeout=timeout)
        except ModelTimeout:
            if timed_out:
                raise
            timed_out = True
            continue
        i += 1
        usages.append(usage)
        obj = _json_from(text)
        if obj is not None:
            return obj, usages
        last = text
    raise RuntimeError(f"model returned no JSON: {last[:400]}")


# ============================================================================ coding harnesses
class ClaudeCodeHarness:
    """Claude Code in headless mode, working inside one product repository.

    How the builder is kept from the checks:
      * the checks live outside its working directory; permission rules deny Read/Edit/Write on the examiner's
        and the harness's record directories, plus Bash commands naming them; no web or MCP tools
      * on Linux (the sandbox image) Claude Code's own OS sandbox (bubblewrap) enforces those Read denials on
        every shell command too (HARNESS_CC_SANDBOX=1)
      * a tripwire that does not depend on either: every line of a checks file carries a canary token, and the
        whole session transcript (every tool output) is kept in `last_transcript` for the caller to scan. A
        session that saw a canary burns those checks (harness/factory.py)."""
    name = "claude-code"

    def __init__(self, model):
        self.model = model
        self.last_transcript = ""
        self.gateway = None

    @staticmethod
    def available(gateway=None):
        """The CLI is installed and has Anthropic credentials: Sim Hours' Anthropic endpoint, the order's Anthropic
        gateway, an API key, or (no API settings at all) a logged-in CLI. With only an OpenAI-compatible endpoint,
        Codex is used instead."""
        if not shutil.which("claude"):
            return False
        if gateway:
            return gateway[0] == "anthropic"
        env = os.environ
        if env.get("ANTHROPIC_API_KEY") or env.get("HARNESS_CLAUDE_LOGGED_IN") == "1":
            return True
        if env.get("SIMHOURS_MODEL_API_KEY"):
            return bool(env.get("SIMHOURS_MODEL_ANTHROPIC_BASE_URL"))
        return not (env.get("OPENAI_API_KEY") or env.get("SIMHOURS_MODEL_OPENAI_BASE_URL"))

    @staticmethod
    def _rule_path(d):
        p = os.path.abspath(d).replace("\\", "/")
        if re.match(r"^[A-Za-z]:/", p):           # Windows: C:/x -> /c/x (Claude Code's POSIX form)
            p = f"/{p[0].lower()}{p[2:]}"
        return p

    def run(self, prompt, cwd, deny_dirs=(), budget_usd=None, timeout=1800):
        budget_usd = Spend.session_cap(budget_usd)
        t0 = time.time()
        deny = []
        for d in deny_dirs:
            p = self._rule_path(d)
            # "//abs/path" is an absolute path in Claude Code permission rules; Read rules also cover Grep/Glob
            deny += [f"Read(/{p}/**)", f"Edit(/{p}/**)", f"Write(/{p}/**)", f"Bash(*{os.path.basename(p)}*)"]
        settings = {"permissions": {"deny": deny + ["WebFetch", "WebSearch"]}}
        if os.environ.get("HARNESS_CC_SANDBOX") == "1":
            settings["sandbox"] = {"enabled": True, "autoAllowBashIfSandboxed": True,
                                   "allowUnsandboxedCommands": False}
        cmd = [shutil.which("claude"), "-p", "--output-format", "stream-json", "--verbose", "--model", self.model,
               "--tools", "Read,Write,Edit,Glob,Grep,Bash", "--permission-mode", "bypassPermissions",
               "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
               "--settings", json.dumps(settings)]
        if budget_usd:
            cmd += ["--max-budget-usd", f"{budget_usd:.2f}"]
        extra = {}
        if self.gateway or os.environ.get("SIMHOURS_MODEL_ANTHROPIC_BASE_URL"):
            # Claude Code also calls a small "fast" model in the background; a gateway may not serve it, so it
            # uses the build's own model unless one is set explicitly
            for k in ("ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL"):
                if not os.environ.get(k):
                    extra[k] = self.model
        cmd, env = osuser.wrap(cmd, _child_env(extra, gateway=self.gateway))    # the agent's own OS user
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                           cwd=cwd, env=env)
        self.last_transcript = p.stdout or ""
        data = {}
        for line in reversed(self.last_transcript.splitlines()):
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "result":
                data = ev
                break
        u = data.get("usage") or {}
        tin = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
        cost = data.get("total_cost_usd")
        if cost is None:                      # a gateway that reports no cost: price the tokens, like Codex does
            cost = _price(self.model, tin, u.get("output_tokens", 0))
        usage = _usage(self.name, self.model, tin, u.get("output_tokens", 0), cost,
                       time.time() - t0, turns=data.get("num_turns"), ok=bool(data) and not data.get("is_error"))
        Spend.add(usage)
        if not data:
            usage["error"] = (p.stderr or p.stdout)[-800:]
        return (data.get("result") or ""), usage


class CodexHarness:
    """OpenAI Codex CLI (`codex exec`), registered for when an OpenAI-compatible endpoint is available."""
    name = "codex"

    def __init__(self, model):
        self.model = model
        self.last_transcript = ""
        self.gateway = None

    @staticmethod
    def available(gateway=None):
        if not shutil.which("codex"):
            return False
        if gateway:
            return gateway[0] == "openai"
        return bool(os.environ.get("OPENAI_API_KEY") or os.environ.get("SIMHOURS_MODEL_OPENAI_BASE_URL")
                    or os.environ.get("HARNESS_CODEX_LOGGED_IN") == "1")

    def run(self, prompt, cwd, deny_dirs=(), budget_usd=None, timeout=1800):
        budget_usd = Spend.session_cap(budget_usd)
        t0 = time.time()
        cmd = [shutil.which("codex"), "exec", "--json", "-m", self.model, "--sandbox", "workspace-write",
               "--skip-git-repo-check", "-C", cwd, "-"]
        cmd, env = osuser.wrap(cmd, _child_env(gateway=self.gateway))
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                           cwd=cwd, env=env)
        self.last_transcript = p.stdout or ""
        tin = tout = 0
        last = ""
        for line in p.stdout.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            u = ev.get("usage") or (ev.get("msg") or {}).get("info", {}).get("total_token_usage") or {}
            tin = max(tin, int(u.get("input_tokens", 0) or 0))
            tout = max(tout, int(u.get("output_tokens", 0) or 0))
            item = ev.get("item") or {}
            if item.get("type") in ("agent_message", "assistant_message"):
                last = item.get("text", last)
        usage = _usage(self.name, self.model, tin, tout, _price(self.model, tin, tout), time.time() - t0,
                       ok=p.returncode == 0)
        Spend.add(usage)
        return last, usage


# ============================================================================ routing
def load_routing():
    with open(os.path.join(HERE, "routing.json"), encoding="utf-8") as f:
        return json.load(f)


def order_gateway_on():
    """Whether the harness uses a `model_gateway` an order offers. Off by default: Sim Hours makes it optional (and sent
    none in the Week 2 runs), and one coded build costs more than a small metered budget, so model calls go through the
    harness's own Claude Code login instead. HARNESS_ORDER_GATEWAY=on turns it back on (then its stated budget also caps the run)."""
    return os.environ.get("HARNESS_ORDER_GATEWAY", "off").strip().lower() in ("1", "on", "true", "yes")


def _order_gateway(g):
    """(provider, base_url, key) from the model_gateway an order offers, or None (also when order_gateway_on() is off)."""
    if isinstance(g, dict) and order_gateway_on():
        flat = {str(k).lower(): v for k, v in g.items() if isinstance(v, str)}
        gk = flat.get("api_key") or flat.get("key") or flat.get("token")
        for k, v in flat.items():
            if "anthropic" in k and ("url" in k or "base" in k) and gk:
                return "anthropic", v, gk
        for k, v in flat.items():
            if "openai" in k and ("url" in k or "base" in k) and gk:
                return "openai", v, gk
        if gk and (flat.get("base_url") or flat.get("url")):
            return "anthropic", flat.get("base_url") or flat.get("url"), gk
    return None


def _gateway(order_gateway=None):
    """(provider, base_url, key) of the metered service, if any."""
    key = os.environ.get("SIMHOURS_MODEL_API_KEY")
    if key and os.environ.get("SIMHOURS_MODEL_ANTHROPIC_BASE_URL"):
        return "anthropic", os.environ["SIMHOURS_MODEL_ANTHROPIC_BASE_URL"], key
    if key and os.environ.get("SIMHOURS_MODEL_OPENAI_BASE_URL"):
        return "openai", os.environ["SIMHOURS_MODEL_OPENAI_BASE_URL"], key
    og = _order_gateway(order_gateway)
    if og:
        return og
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic", os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com"), \
            os.environ["ANTHROPIC_API_KEY"]
    if os.environ.get("OPENAI_API_KEY"):
        return "openai", os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"), os.environ["OPENAI_API_KEY"]
    return None


def model_for(stage, order_gateway=None):
    """The model backend routing.json names for a stage, on the first available provider; None if none."""
    if os.environ.get("HARNESS_NO_LLM") == "1":
        return None
    r = load_routing()["stages"][stage]
    alias = r["model"]
    gw = _gateway(order_gateway)
    if gw:
        prov, url, key = gw
        if prov == "openai" and not alias.startswith("gpt"):
            alias = r.get("openai_model", "gpt")
        return HTTPModel(prov, url, key, model_id(alias))
    if ClaudeCLIModel.available():
        return ClaudeCLIModel(model_id(alias))
    return None


def harness_for(stage, order_gateway=None):
    """The coding harness routing.json names for a stage (first available in its list); None if none.
    Without SIMHOURS_MODEL_* settings, the order's model_gateway (if it offers one) is what the coding
    session is pointed at, so its spend is metered like the other stages'."""
    if os.environ.get("HARNESS_NO_LLM") == "1":
        return None
    gw = None if os.environ.get("SIMHOURS_MODEL_API_KEY") else _order_gateway(order_gateway)
    r = load_routing()["stages"][stage]
    for h in r["harnesses"]:
        cls = {"claude-code": ClaudeCodeHarness, "codex": CodexHarness}.get(h["harness"])
        if cls and cls.available(gw):
            coder = cls(model_id(h["model"]))
            coder.gateway = gw
            return coder
    return None


def registered():
    """What describe() and the README report: every harness and model the routing can use."""
    r = load_routing()
    out = {"harnesses": [], "models": []}
    for stage, cfg in r["stages"].items():
        for h in cfg.get("harnesses", []):
            out["harnesses"].append(f"{h['harness']} ({model_id(h['model'])}) - {stage}")
        if cfg.get("model"):
            out["models"].append(f"{model_id(cfg['model'])} - {stage}")
    return out
