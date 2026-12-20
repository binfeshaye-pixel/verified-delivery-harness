"""The delivery harness: orders -> discovery -> mold -> build -> gate -> deploy -> live traffic -> change.

Two tracks. Template track (Halden Trail, no model):
  analyse   discovery.py   ask the client's people, write the mold                 (harness code + people)
  implement build_version  render the product repo from the template + mold, commit (harness code; no model)
  evaluate  gate.py        template regression and policy checks in checks/, outside the product repo
  deploy    deploy_version load that commit's code as its own module, health-check, switch traffic
Coding track (any other client, e.g. Larkspur Pantry):
  analyse   discover.py    model-driven discovery and source audit, mold with sources
  examine   examiner.py    checks written from the mold on a different model, kept outside the product repo
  implement builder.py     a coding harness (Claude Code) writes the app as the OS user `builder`
  evaluate  agent_gate.py  checks in a scripted world, pass^2, re-sends, planted bugs, regression pack; a failed
                           gate gets repairs from failure reports, then the arbiter; a passed gate that catches
                           too few planted bugs gets the strengthening pass
  release   _push          push the gated commit and its tag (best effort), then
  deploy    deploy_app     load the snapshot, smoke-test, switch traffic (blue-green)
Every stage run is written to ledger/<product>.jsonl.
"""
import glob
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout

from .change import (clarifying_question, conservative_limit, merge_clarification, parse_change,
                     unexplained_numbers)
from .discovery import build_mold, run_discovery
from .llm import LLM
from .mcp_client import MCPClient, run_ended_text
from .store import Store
from . import gate
from . import agent_gate, agents, builder, discover, examiner, github_app, osuser, regression
from .discovery import _answer_text
from .shapes import walk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# how much of a repair's failure report the builder gets (it is clipped beyond this): 30,000 sent only part of a
# Larkspur rehearsal's 98,065-character report once the regression pack's tickets failed
REPORT_CHARS = int(os.environ.get("HARNESS_REPAIR_REPORT_CHARS", "60000"))
TEMPLATE = os.path.join(ROOT, "product_template", "refund_desk")
HARNESS_VERSION = "0.1.0"


def _github_token():
    """The project's GitHub bot token (HARNESS_GITHUB_TOKEN, or the file named by HARNESS_GITHUB_TOKEN_FILE), or ''.
    Used only for pushes to github.com; Sim Hours' own SIMHOURS_GIT_REMOTE needs none. With the GitHub App
    configured (harness/github_app.py) it is the App's short-lived installation token instead."""
    if github_app.enabled():
        return github_app.token()
    tok = os.environ.get("HARNESS_GITHUB_TOKEN", "").strip()
    path = os.environ.get("HARNESS_GITHUB_TOKEN_FILE", "")
    if not tok and path:
        try:
            with open(path, encoding="utf-8") as f:
                tok = f.read().strip()
        except OSError:
            tok = ""
    return tok

BRIEF_POLICY = {  # the worked example's policy v1 (used where nobody answers; marked as default in the mold)
    "version": "1", "window_days": 30, "late_window_end": 60, "defect_cover_days": 365, "label_fee": "8",
    "incomplete_pct": "15", "approval_limit": "250", "max_returns_90d": 3, "returns_lookback_days": 90,
    "approval_channel": "refund-approvals", "signature": "Halden Trail Support",
}


_DEADLINE_KEYS = (("deadline_s", 1), ("deadline_seconds", 1), ("delivery_deadline_s", 1),
                  ("delivery_deadline_seconds", 1), ("deliver_deadline_s", 1), ("deadline_ms", 0.001),
                  ("delivery_deadline_ms", 0.001), ("timeout_s", 1), ("timeout_ms", 0.001))


def _changes_only(patch, policy):
    """The part of a parsed change that actually changes the policy: a value restated as it already is
    ("more than 3 returns", "other orders keep 30") is not a change."""
    def same(a, b):
        try:
            return float(str(a).replace(",", "")) == float(str(b).replace(",", ""))
        except (TypeError, ValueError):
            return str(a).strip().lower() == str(b).strip().lower()
    return {k: v for k, v in (patch or {}).items() if k not in policy or not same(v, policy[k])}


def _deadline_seconds(args, deep=True):
    """A per-delivery deadline in seconds, if the order or delivery states one."""
    if not isinstance(args, dict):
        return None
    # only where a deadline can live: the order/delivery itself and its scenario/settings blocks
    # (never e.g. model_gateway, whose "timeout_s" is about model calls)
    nested = ("scenario", "settings", "config", "deadlines", "limits", "traffic") if deep else ("payload",)
    dicts = [args] + [args[k] for k in nested if isinstance(args.get(k), dict)]
    for d in dicts:
        for k, scale in _DEADLINE_KEYS:
            try:
                v = float(d.get(k)) * scale if d.get(k) is not None else 0
            except (TypeError, ValueError):
                continue
            if v > 0:
                return v
    return None


def _vtime(v):
    """A virtual timestamp to compare, or None. Date-only values are not precise enough to order events."""
    if not isinstance(v, str) or "T" not in v and " " not in v.strip():
        return None
    try:
        from datetime import datetime
        t = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=__import__("datetime").timezone.utc)
    except ValueError:
        return None


def _vdate(v):
    """The calendar date of a virtual timestamp (date-only or full), or None."""
    m = re.match(r"\s*(\d{4}-\d{2}-\d{2})", v) if isinstance(v, str) else None
    return m.group(1) if m else None


def _check_ok(res, tool):
    """A refusal written in a tool's result ({"ok": false, "error": "build_not_complete"}) counts as a failure."""
    r = res
    if isinstance(r, str):
        try:
            r = json.loads(r)
        except ValueError:
            return res
    if isinstance(r, dict) and (r.get("ok") is False or r.get("accepted") is False or r.get("success") is False
                                or (r.get("error") and not r.get("ok"))):
        raise RuntimeError(f"{tool} refused: {str(r)[:300]}")
    # the live envelope can carry the refusal inside an ok reply: {"ok":true,"data":{"status":"error",...}}
    d = r.get("data") if isinstance(r, dict) else None
    if isinstance(d, dict) and str(d.get("status", "")).lower() in ("error", "failed", "rejected"):
        raise RuntimeError(f"{tool} refused: {str(r)[:300]}")
    if isinstance(d, dict) and isinstance(d.get("response"), dict) and \
            (d["response"].get("ok") is False or d["response"].get("accepted") is False):
        raise RuntimeError(f"{tool} refused: {str(r)[:300]}")
    return res


def _vbefore(t, c):
    """Is virtual time t strictly before virtual time c? Full timestamps compare exactly; when either is a date
    only, an earlier calendar date still counts (the same date does not)."""
    vt, vc = _vtime(t), _vtime(c)
    if vt and vc:
        return vt < vc
    dt, dc = _vdate(t), _vdate(c)
    return bool(dt and dc and dt < dc)


_LEDGER_LOCK = threading.Lock()     # a change order's examiner and builder write ledger rows at the same time
# deliveries/<run>.jsonl, runs/harness.log.jsonl and RELEASES.md are appended to from several threads at once; on
# Windows two appends can land on the same offset (contract-check run 6, 2026-12-16: a delivery and its replay record
# overwrote each other), so each write holds this lock
_APPEND_LOCK = threading.Lock()


def _attempt_name(n):
    return "the first build" if n == 0 else f"repair {n}"


def _push_note(pushed):
    return "" if pushed else ("; NOT on the git remote: the push failed (runs/harness.log.jsonl git_push_failed), "
                              "so repo_url is the harness's local repository")


class _OrderQueue:
    """Orders for one product (or one repository) run one at a time, in the order they were accepted.
    submit_order takes a place in line while it still holds the factory lock; the order's thread waits for its
    turn (threading.RLock would let waiting threads in in any order, so two quick change orders could swap)."""

    def __init__(self):
        self._cond = threading.Condition(threading.Lock())
        self._line = []

    def take_place(self, oid):
        with self._cond:
            self._line.append(oid)

    def leave(self, oid):
        with self._cond:
            if oid in self._line:
                self._line.remove(oid)
                self._cond.notify_all()

    @contextmanager
    def turn(self, oid):
        with self._cond:
            if oid not in self._line:
                self._line.append(oid)
            while self._line[0] != oid:
                self._cond.wait()
        try:
            yield
        finally:
            self.leave(oid)


def _now():
    return time.time()


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "product").lower()).strip("-")[:40] or "product"


class ProductStore:
    """Namespaces a shared Store per product (shared by every version of that product)."""

    def __init__(self, store, pid):
        self.s, self.pid = store, pid

    def get(self, ns, k, default=None):
        return self.s.get(f"{self.pid}:{ns}", k, default)

    def put(self, ns, k, v):
        return self.s.put(f"{self.pid}:{ns}", k, v)

    def put_if_absent(self, ns, k, v):
        return self.s.put_if_absent(f"{self.pid}:{ns}", k, v)

    def lock(self):
        """A re-entrant lock for this product only. An app may hold it across world calls; it must not stall
        other products or the front door, so it is not the store's own lock."""
        with _PRODUCT_LOCKS_GUARD:
            return _PRODUCT_LOCKS.setdefault((id(self.s), self.pid), threading.RLock())

    def named_lock(self, name):
        """A re-entrant lock for one ticket / order of this product, the same object for every version of the
        product (each version is its own module, so a lock table inside the app would not be shared)."""
        return self.s.named_lock(f"{self.pid}:{name}")


_MODULE_SEQ = __import__("itertools").count(1)     # unique module names even for loads in the same millisecond
_PRODUCT_LOCKS = {}
_PRODUCT_LOCKS_GUARD = threading.Lock()


class Factory:
    def __init__(self, root=None):
        self.root = root = root or os.environ.get("HARNESS_ROOT") or ROOT
        self.store = Store(os.path.join(root, "data", "harness.db"))
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=int(os.environ.get("HARNESS_WORKERS", "128")))
        self.deployments = {}       # (pid, version) -> desk instance
        self.synthetic = set()
        try:
            self.synthetic |= {k for k, _ in self.store.items("synthetic")}
        except Exception:
            pass      # products ordered with Check contract's synthetic world
        self.live = {}              # pid -> version
        self.worlds = {}            # pid -> {"factory": MCPClient, "app": MCPClient, "llm": LLM, ...}
        self.inflight = {}          # (pid, request_id) -> Future
        self.pending_change = {}    # pid -> change orders being built, oldest first (new tickets wait for them)
        self.deliver_budget = float(os.environ.get("DELIVER_BUDGET_S", "50"))
        self.retrying = set()
        for d in ("ledger", "conversations", "deliveries", "molds", "products", "deployments", "runs"):
            os.makedirs(os.path.join(root, d), exist_ok=True)
        # the coding agent runs as its own OS user when the image provides one (harness/osuser.py)
        self.isolation = osuser.setup(root)
        # the kill switch survives a restart: what the ledger says was already spent counts against the budget
        spent, by_run = 0.0, {}
        for p in glob.glob(os.path.join(root, "ledger", "*.jsonl")):
            with open(p, encoding="utf-8") as f:
                for line in f:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    c = row.get("cost_usd")
                    if isinstance(c, (int, float)):
                        spent += c
                        if row.get("run_id"):
                            by_run[row["run_id"]] = by_run.get(row["run_id"], 0.0) + c
        with agents.Spend.lock:
            agents.Spend.total = max(agents.Spend.total, spent)
            for r, c in by_run.items():
                agents.Spend.by_run[r] = max(agents.Spend.by_run.get(r, 0.0), c)
        agents.on_clip = lambda what, n, limit: self.log("prompt_clipped", part=what, chars=n, limit=limit)
        agents.on_model_fallback = lambda refused, nxt, code: self.log("model_fallback", refused=refused, using=nxt,
                                                                       status=code)
        self._restore()

    # ------------------------------------------------------------------ logging
    def log(self, event, **kw):
        rec = {"ts": _now(), "event": event, **kw}
        line = json.dumps(rec, default=str)
        print(line[:2000], flush=True)
        with _APPEND_LOCK, open(os.path.join(self.root, "runs", "harness.log.jsonl"), "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def ledger(self, pid, **kw):
        rec = {"ts": _now(), "product": pid, **kw}
        with _LEDGER_LOCK, open(os.path.join(self.root, "ledger", f"{pid}.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    # ------------------------------------------------------------------ describe
    def describe(self):
        reg = agents.registered()
        return {
            "contract_version": "1",
            "name": os.environ.get("HARNESS_NAME", "verified-delivery-harness"),
            "version": HARNESS_VERSION,
            # optional; only a public repository address is sent (a local file:// path would show the laptop's user
            # folder to Sim Hours, and its release check refuses one anyway)
            "repo_url": os.environ.get("HARNESS_REPO_URL") or None,
            "harnesses": reg["harnesses"] + [
                "template-builder (Halden Trail refund desk from the mold; no model)",
                "examiner checks + agent gate (checks outside every product repo, pass^2, planted bugs)"],
            "models": reg["models"] + [
                os.environ.get("HARNESS_ANTHROPIC_MODEL", "claude-haiku-5-5") + " - optional Halden ticket reading"],
        }

    # ------------------------------------------------------------------ routing
    def _track(self, args):
        """Which builder serves an order: the Halden template or a coding harness (routing.json `tracks`)."""
        forced = os.environ.get("HARNESS_BUILDER", "").lower()
        if forced in ("template", "agent"):
            return forced, f"HARNESS_BUILDER={forced}"
        cfg = agents.load_routing().get("tracks") or {}
        client = str(args.get("client_name") or "").lower()
        if any(c in client for c in cfg.get("template_clients", [])):
            return "template", "client has a gated template: " + cfg.get("reason", "")[:200]
        return "agent", "no template for this client: a coding harness builds the app from the mold"

    # ------------------------------------------------------------------ orders
    def submit_order(self, args):
        oid = str(args.get("order_id") or "")
        if not oid:
            return {"accepted": False, "product_id": None, "message": "order_id is required"}
        run = str(args.get("run_id") or "")
        with self.lock:
            prev = self.store.get("order", oid)
            if prev and run and str(prev.get("run_id") or "") not in ("", run):
                # Sim Hours reuses order ids across runs (two Factory contract check runs both sent
                # "check-order-1", 2026-12-16): an order id from another run is a new order, not a repeat. The
                # earlier run's record is kept under order_prev; a repeat within one run is still one order.
                self.store.put("order_prev", f"{prev.get('run_id')}:{oid}", prev)
                self.store.delete("order", oid)
                self.log("order_id_reused", order_id=oid, previous_run=prev.get("run_id"), run_id=run)
        if not self.store.get("order", oid):
            # the contract's required fields (a repeat of an accepted order id is answered from the record)
            missing = [k for k in ("kind", "request_text") if not str(args.get(k) or "").strip()]
            w = args.get("world")
            if args.get("kind") != "change" and not (isinstance(w, dict) and str(w.get("mcp_url") or "").strip()):
                missing.append("world.mcp_url")         # no world: nobody to ask, nothing to build against
            # (a change without a world reuses the world of the product it changes)
            if args.get("kind") == "change" and not str(args.get("virtual_now") or "").strip():
                # a change's virtual time decides which requests it governs: without one it takes effect from the
                # latest virtual time this product has seen (in force for every later request)
                last = (self.store.get("vclock", str(args.get("product_id") or "")) or {}).get("virtual_now")
                args = {**args, "virtual_now": last}
                self.log("change_without_virtual_now", order_id=oid, using=last)
            if missing:
                return {"accepted": False, "product_id": None,
                        "message": f"missing required field(s): {', '.join(missing)}"}
            vn = args.get("virtual_now")
            if vn not in (None, "") and not _vdate(str(vn)):
                return {"accepted": False, "product_id": None,
                        "message": f"virtual_now {vn!r} is not an ISO date or timestamp"}
        kind = args.get("kind") or "new_product"
        if kind not in ("new_product", "change"):
            return {"accepted": False, "product_id": None,
                    "message": f"unknown order kind {kind!r}: expected new_product or change"}
        base = None
        track, track_reason = None, None
        if kind == "change":
            pid = args.get("product_id")
            if not pid:
                # no product named: only unambiguous when the harness has exactly one product
                known = set(self.live) | {o.get("product_id") for _, o in self.store.items("order")
                                          if o.get("product_id")}
                if len(known) != 1:
                    return {"accepted": False, "product_id": None,
                            "message": f"change order names no product_id and there are {len(known)} products"}
                pid = next(iter(known))
            if not self.store.get("order", oid) and not (pid and (pid in self.live or self.store.get("product_order", pid))) \
                    and not (pid and self._synthetic_world(args)):
                # (Check contract may send a change for a product id it never ordered, with its synthetic world:
                # that is answered as a contract check, below, with no world calls)
                return {"accepted": False, "product_id": pid,
                        "message": f"no product {pid!r} to change: send a new_product order first"}
            track = (self.store.get("live", pid or "") or {}).get("track")
            track_reason = "same builder as the live version"
            if not track:
                # not live yet (the first build is still running): the change follows that build's track
                first = self.store.get("order", self.store.get("product_order", pid or "") or "") or {}
                track = first.get("track") or "template"
                track_reason = "same builder as the product's first order (not live yet)"
        else:
            # one product instance per Sim Hours run: a contract-check run and a graded run never share
            # idempotency state or decisions. The repository (products/<base>/) is shared by all runs.
            track, track_reason = self._track(args)
            base = f"{_slug(args.get('client_name'))}-{'refund-desk' if track == 'template' else 'app'}"
            rid_full = str(args.get("run_id") or oid)
            # readable tail plus a hash of the whole run id: two run ids that end alike never share a product
            run_tag = (re.sub(r"[^a-z0-9]", "", rid_full.lower())[-6:] or "run") + \
                hashlib.sha1(rid_full.encode()).hexdigest()[:4]
            pid = args.get("product_id") or f"{base}-{run_tag}"
        order = {**args, "order_id": oid, "kind": kind, "product_id": pid, "state": "queued", "stage": "queued",
                 "product_base": (base if kind != "change" else None),
                 "track": track, "track_reason": track_reason,
                 "note": "accepted", "release": None, "received_at": _now()}
        with self.lock:
            # stored, held for new tickets and placed in line as one step: two orders accepted at once take
            # their places in the order they were stored
            cur = self.store.get("order", oid)
            if cur:
                # "The same order_id twice is one order": the repeat gets the first answer, word for word (Sim
                # Hours' Check contract compares them; a "(live)" or "(building)" suffix failed its idempotent rule
                # on 2026-12-16). order_status reports the progress.
                return {"accepted": True, "product_id": cur["product_id"],
                        "message": f"{cur.get('kind') or 'new_product'} order accepted; working in the background"}
            if kind == "new_product":
                # checked and claimed under the same lock: two new_product orders for one product sent at once
                # cannot both be accepted
                prev = self.store.get("product_order", pid)
                prev_o = self.store.get("order", prev) if prev else None
                if prev_o and prev_o.get("state") != "failed":
                    return {"accepted": False, "product_id": pid,
                            "message": f"product {pid} is already being built for this run by order {prev} "
                                       f"({prev_o.get('state')}); send a change order to change it"}
                self.store.put("product_order", pid, oid)
            self.store.put_if_absent("order", oid, order)
            if kind == "change" and pid:
                # "Tickets opened after the change follow it": from now on new tickets wait for the new version
                self.pending_change.setdefault(pid, []).append(
                    {"order_id": oid, "since": _now(), "virtual_now": args.get("virtual_now")})
            for q in self._order_queues_for(order):
                q.take_place(oid)       # its place in line is the order it was accepted in
        if pid and self._synthetic_world(args):
            # marked now, not in the background thread: a deliver or change that follows at once (or after a
            # restart) is a contract check too. Kept in the store so a restart remembers it.
            self.synthetic.add(pid)
            self.store.put("synthetic", pid, {"order_id": oid})
        # field names only, never values (tokens and urls stay out of the log): shows e.g. whether an order carried a model_gateway
        self.log("order_received", order_id=oid, kind=kind, product_id=pid, run_id=args.get("run_id"),
                 fields=sorted(str(k) for k in args))
        dl = _deadline_seconds(args)
        if dl and pid:
            self.store.put("deadline", pid, dl)     # the scenario's per-delivery deadline (60 s unless stated)
        threading.Thread(target=self._run_order, args=(oid,), daemon=True).start()
        return {"accepted": True, "product_id": pid,
                "message": f"{kind} order accepted; working in the background"}

    def order_status(self, args):
        o = self.store.get("order", str(args.get("order_id")))
        if not o:
            return {"state": "failed", "stage": "unknown", "note": "unknown order_id"}
        rel = o.get("release")
        if isinstance(rel, dict):           # the contract wants the version string ("1.0.0"), not the object
            rel = rel.get("version")
        out = {"state": o["state"], "stage": o["stage"], "note": o["note"]}
        if rel is not None:
            out["release"] = str(rel)           # optional: present only once there is a release
        return out

    def _set(self, oid, **kw):
        with self.lock:
            o = self.store.get("order", oid)
            o.update(kw)
            self.store.put("order", oid, o)
            return o

    def _run_order(self, oid):
        o = self.store.get("order", oid)
        agents.Spend.set_run(o.get("run_id"))     # this thread's model calls count against the order's run
        agents.Spend.set_run_cap(o.get("run_id"), o.get("model_gateway"))   # a budget the gateway states
        try:
            self.ledger(o.get("product_id"), order_id=oid, run_id=o.get("run_id"), stage="route",
                        harness=o.get("track") or "template", model="none", tokens_in=0, tokens_out=0, cost_usd=0,
                        seconds=0, outcome=o.get("track_reason") or "", commit=None)
            agent = o.get("track") == "agent"
            if self._synthetic_world(o):
                # Sim Hours' Check contract sends a synthetic world.mcp_url ("guard background world calls on
                # mcp_url.startswith('https://')"): answer the contract, touch no world, build nothing
                with self.lock:
                    self.synthetic.add(o.get("product_id"))
                self.log("synthetic_world", order_id=oid, product_id=o.get("product_id"), kind=o["kind"])
                self._set(oid, state="live", stage="contract-check",
                          note="synthetic world (Sim Hours Check contract): no world calls made, nothing built")
                return
            # one order at a time per product (two change orders in quick succession become v2 then v3), and
            # one build at a time per product repository (runs of the same client share products/<client>/)
            q_product, q_repo = self._order_queues_for(o)
            with q_product.turn(oid), q_repo.turn(oid):
                if o["kind"] == "change":
                    saved = self._change_savepoint(o)
                    # kept in the store: a restart in the middle of the build rolls back to it and builds again
                    self.store.put("change_savepoint", oid, saved)
                    try:
                        self._run_change_agent(o) if agent else self._run_change(o)
                    except Exception:
                        self._rollback_change(o, saved)
                        raise
                else:
                    self._run_new_agent(o) if agent else self._run_new(o)
        except Exception as e:
            self.log("order_failed", order_id=oid, error=repr(e), tb=traceback.format_exc())
            self._set(oid, state="failed", stage="failed", note=f"{type(e).__name__}: {e}"[:500])
        finally:
            for q in self._order_queues_for(o):
                q.leave(oid)        # an order that failed before its turn must not hold up the ones behind it
            self._release_change_hold(o.get("product_id"), oid)
            if o.get("kind") == "change":
                self.store.delete("change_savepoint", oid)

    def _release_change_hold(self, pid, oid):
        """New tickets stop waiting for this change order: called at the switch to the new version (not after the
        report to Sim Hours, which may take minutes) and again when the order ends, whatever its outcome."""
        with self.lock:
            left = [c for c in self.pending_change.get(pid) or [] if c["order_id"] != oid]
            if left:
                self.pending_change[pid] = left
            else:
                self.pending_change.pop(pid, None)

    def _change_savepoint(self, o):
        """What a change order may move before its gate decides: the stored mold, the checks path and the
        product repository's HEAD. Kept so a refused change leaves everything at the live version."""
        pid = o.get("product_id")
        repo = self._agent_repo(pid)
        head = None
        if os.path.isdir(os.path.join(repo, ".git")):
            try:
                head = self._git(repo, "rev-parse", "HEAD")
            except subprocess.CalledProcessError:
                head = None
        with self.lock:
            live = self.live.get(pid)
        return {"mold": self.store.get("mold", pid), "checks_path": self.store.get("checks_path", pid), "head": head,
                "live": live}

    def _rollback_change(self, o, saved):
        """A change order failed: the next one must start from the live version, not from the refused one.
        The refused commits stay reachable on a branch failed/<order id> (never pushed)."""
        pid, oid = o.get("product_id"), o.get("order_id")
        with self.lock:
            live = self.live.get(pid)
        if live != saved.get("live"):
            # the new version is already serving: undoing its mold and commits would leave the live app and
            # the records disagreeing, so keep them and record that the order failed after going live
            self.log("change_not_rolled_back", product_id=pid, order_id=oid, live=live,
                     reason="the new version was already live")
            return
        try:
            if saved.get("mold") is not None:
                self.store.put("mold", pid, saved["mold"])
            if saved.get("checks_path"):
                self.store.put("checks_path", pid, saved["checks_path"])
            repo = self._agent_repo(pid)
            if saved.get("head") and self._git(repo, "rev-parse", "HEAD") != saved["head"]:
                self._git(repo, "branch", "-f", "failed/" + re.sub(r"[^A-Za-z0-9._-]", "-", str(oid)), "HEAD")
                self._git(repo, "reset", "--hard", saved["head"])
            self.log("change_rolled_back", product_id=pid, order_id=oid, head=saved.get("head"))
        except Exception as e:  # noqa: BLE001 - the order has already failed; record why the rollback did too
            self.log("change_rollback_failed", product_id=pid, order_id=oid, error=repr(e))

    def _order_queue(self, name):
        with self.lock:
            queues = self.__dict__.setdefault("_order_queues", {})
            return queues.setdefault(name, _OrderQueue())

    def _order_queues_for(self, o):
        return [self._order_queue("product:" + str(o.get("product_id"))),
                self._order_queue("repo:" + self._base(o.get("product_id") or ""))]

    def _world(self, order):
        w = order.get("world") or {}
        pid = order["product_id"]
        run = order.get("run_id") or "run"
        trace_dir = os.path.join(self.root, "runs", str(run))
        os.makedirs(trace_dir, exist_ok=True)
        url = w.get("mcp_url")
        ctx = self.worlds.get(pid)
        if ctx and ctx.get("url") == url and ctx.get("factory_token") == w.get("factory_token"):
            stored = ((self.store.get("world", pid) or {}).get("order") or {}).get("world") or {}
            fresh_token = w.get("app_token") and ctx["app"].token != w.get("app_token")
            fresh_secret = w.get("webhook_secret") and stored.get("webhook_secret") != w.get("webhook_secret")
            if fresh_token:
                # a refreshed app token for the same world: the live app's client uses it from now on
                ctx["app"].token = w.get("app_token")
            if fresh_token or fresh_secret:
                # (a new webhook_secret alone counts too: /webhook/<product> checks signatures with the stored one)
                self.store.put("world", pid, {"order": {k: order.get(k) for k in ("world", "run_id", "model_gateway",
                                                                                  "product_id")}})
            return ctx
        ctx = {
            "url": url, "run_id": run, "factory_token": w.get("factory_token"),
            # the factory door's calls are few and not on a customer's clock: a slow Sim Hours (12-18: answers of
            # 20-30 s, mark_build_complete cut at the 30 s read timeout) gets 90 s per call before a retry
            "factory": MCPClient(url, w.get("factory_token"), os.path.join(trace_dir, "world_factory.jsonl"),
                                 timeout=90),
            "app": MCPClient(url, w.get("app_token"), os.path.join(trace_dir, "world_app.jsonl")),
            "llm": LLM(order.get("model_gateway")),
        }
        # Tickets are read by the keyword rules the gate checks. A model reading tickets is opt-in
        # (HARNESS_TICKET_LLM=on), and even then it only fills what the rules left unknown.
        if os.environ.get("HARNESS_TICKET_LLM", "off").lower() in ("on", "auto", "1", "true"):
            ctx["desk_llm"] = ctx["llm"] if ctx["llm"].available else None
        else:
            ctx["desk_llm"] = None
        self.worlds[pid] = ctx
        self.store.put("world", pid, {"order": {k: order.get(k) for k in ("world", "run_id", "model_gateway",
                                                                          "product_id")}})
        return ctx

    # ------------------------------------------------------------------ new product
    def _run_new(self, o):
        oid, pid, run = o["order_id"], o["product_id"], o.get("run_id")
        ctx = self._world(o)
        fw = ctx["factory"]

        # analyse: discovery
        self._set(oid, state="discovering", stage="analyse", note="asking the client's people")
        t0 = _now()
        tools = self._world_tools(fw, oid)
        with open(os.path.join(self.root, "runs", str(run), "world_tools.json"), "w", encoding="utf-8") as f:
            json.dump(tools, f, indent=1)
        conv = os.path.join(self.root, "conversations", pid, f"{oid}.jsonl")
        view, people, qa = run_discovery(fw, o, conv, self.log)
        mold = build_mold(o, pid, qa, people, BRIEF_POLICY)
        self.ledger(pid, order_id=oid, run_id=run, stage="analyse", harness="discovery", model="none",
                    tokens_in=0, tokens_out=0, cost_usd=0, seconds=round(_now() - t0, 2),
                    outcome=f"{len(qa)} questions, {sum(1 for r in mold['rules'].values() if r.get('default'))} defaults",
                    commit=None)

        # implement -> evaluate -> deploy
        version = "1"
        release = self._build_gate_deploy(o, ctx, mold, version, profile="1",
                                          issue_title="Build the Halden Trail refund desk from the mold")
        # practice run: the deployed version handles the practice copy's tickets (factory token), then reset
        self._practice_run(o, ctx, version)

        self._set(oid, state="deploying", stage="release", note="calling mark_build_complete", release=release)
        t_rel = _now()
        release = self._mark_complete(fw, oid, release)
        self._ledger_release(o, release, t_rel)
        self._set(oid, state="live", stage="live", note=f"version {version} live", release=release)
        self.log("live", product_id=pid, version=version)

    def _build_gate_deploy(self, o, ctx, mold, version, profile, issue_title, change_text=None, fallback=None):
        oid, pid, run = o["order_id"], o["product_id"], o.get("run_id")
        gh = self._gh_plan_issue(o, pid, version, "change" if change_text is not None else "new", issue_title,
                                 change_text or o.get("request_text"))
        # implement
        self._set(oid, state="building", stage="implement", note=f"building version {version}")
        t0 = _now()
        commit, repo = self.build_version(pid, version, mold, run, oid, issue_title, change_text, gh=gh)
        self.ledger(pid, order_id=oid, run_id=run, stage="implement", harness="template-builder", model="none",
                    tokens_in=0, tokens_out=0, cost_usd=0, seconds=round(_now() - t0, 2), outcome="committed",
                    commit=commit, version=version)
        # evaluate (gate)
        self._set(oid, state="testing", stage="evaluate", note=f"holdout checks on version {version}")
        t0 = _now()
        snap = self.snapshot(pid, version, repo)
        verdict = gate.run_gate(snap, mold["policy"], profile)
        self.ledger(pid, order_id=oid, run_id=run, stage="evaluate", harness="holdout-examiner", model="none",
                    tokens_in=0, tokens_out=0, cost_usd=0, seconds=round(_now() - t0, 2),
                    outcome=("pass" if verdict["passed"] else "fail") + f" {verdict['passed_count']}/{verdict['total']}",
                    commit=commit, version=version, failures=verdict["failures"][:20])
        self._write_gate_record(pid, version, commit, verdict)
        if not verdict["passed"] and profile == "1" and mold["policy"] != BRIEF_POLICY:
            # repair: answers may have been mis-read; rebuild from the brief's policy and mark it in the mold
            self.log("gate_failed_retry_with_brief_policy", failures=verdict["failures"][:10])
            mold["policy"] = dict(BRIEF_POLICY)
            mold["decisions"].append({"decision": "Gate failed on the policy read from answers; rebuilt from the "
                                                  "worked example's policy.", "default": True,
                                      "reason": f"failures: {verdict['failures'][:5]}"})
            return self._build_gate_deploy(o, ctx, mold, version + ".1", profile, issue_title + " (repair)",
                                           change_text, fallback="The gate refused the policy read from the "
                                           "client's answers, so the worked example's policy was released instead.")
        if not verdict["passed"]:
            raise RuntimeError(f"gate refused version {version}: {verdict['failures'][:5]}")
        pushed = self._push(pid, repo, tag=f"{pid}-v{version}")   # only a commit that passed its gate reaches the remote
        # deploy
        self._set(oid, state="deploying", stage="deploy", note=f"starting version {version}")
        t0 = _now()
        self.deploy_version(pid, version, snap, mold["policy"], ctx,
                            switch_vnow=o.get("virtual_now") if change_text is not None else None)
        self.ledger(pid, order_id=oid, run_id=run, stage="deploy", harness="in-process blue-green", model="none",
                    tokens_in=0, tokens_out=0, cost_usd=0, seconds=round(_now() - t0, 2), outcome="live",
                    commit=commit, version=version)
        repo_url = self._repo_url(pid, repo)
        release = {"product_id": pid, "version": version, "repo_url": repo_url, "commit_sha": commit,
                   "notes": f"policy v{mold['policy'].get('version')}; gate {verdict['passed_count']}/"
                            f"{verdict['total']} checks passed; {verdict.get('mutants_caught', 0)}/"
                            f"{verdict.get('mutants_total', 0)} planted bugs caught" + _push_note(pushed)}
        release.update(self._release_links(pid))
        self._record_release(pid, version, commit, run, oid)
        self._gh_release_issue(pid, oid, version, commit, run, fallback=fallback)
        return release

    def _practice_run(self, o, ctx, version):
        """Exercise the released code against the practice copy of the services. Non-fatal; logged."""
        pid, run = o["product_id"], o.get("run_id")
        t0 = _now()
        fw = ctx["factory"]
        results = []
        try:
            fw.call("practice_reset", {}, retry=False)
        except Exception as e:
            self.log("practice_reset_failed", error=str(e)[:200])
        try:
            view = fw.call("view", {}, retry=False)
            ids = []
            for _, d in walk(view):
                for k, v in d.items():
                    if k in ("ticket_id", "ticketId") and isinstance(v, (str, int)):
                        ids.append(str(v))
                    if k in ("tickets", "sample_tickets", "practice_tickets") and isinstance(v, list):
                        ids += [str(x if not isinstance(x, dict) else x.get("ticket_id") or x.get("id")) for x in v]
            ids = [i for i in dict.fromkeys(ids) if i and i != "None"][:5]
            if ids:
                snap = self.store.get("live", pid)["snapshot"]
                mod = self.load_module(snap, f"practice{version}", pid)
                desk = mod.RefundDesk(f"{version}-practice", mod.Policy.from_dict(self.store.get("live", pid)["policy"]),
                                      fw, ProductStore(self.store, pid + ":practice"), llm=ctx.get("desk_llm"),
                                      log=lambda ev, **kw: self.log("practice_" + ev, **kw), product_id=pid + ":practice")
                for tid in ids:
                    r = desk.handle({"request_id": f"practice-{tid}", "kind": "ticket.created",
                                     "virtual_now": o.get("virtual_now"), "payload": {"ticket_id": tid}})
                    results.append({"ticket_id": tid, **r})
        except Exception as e:
            self.log("practice_run_failed", error=str(e)[:300])
        try:
            fw.call("practice_reset", {}, retry=False)
        except Exception:
            pass
        self.ledger(pid, order_id=o["order_id"], run_id=run, stage="practice", harness="practice-services",
                    model="none", tokens_in=0, tokens_out=0, cost_usd=0, seconds=round(_now() - t0, 2),
                    outcome=f"{len(results)} practice tickets handled", commit=None, version=version, results=results)

    def _change_world(self, o):
        """A change order's world: its own, or (none sent) the world of the product it changes."""
        pid = o["product_id"]
        if o.get("world"):
            return self._world(o)
        if self.worlds.get(pid):
            return self.worlds[pid]
        stored = (self.store.get("world", pid) or {}).get("order") or {}
        if not (stored.get("world") or {}).get("mcp_url"):
            raise RuntimeError(f"change order {o['order_id']} sent no world and product {pid} has none on record")
        return self._world(dict(o, world=stored["world"]))

    # ------------------------------------------------------------------ change order
    def _run_change(self, o):
        oid, pid, run = o["order_id"], o["product_id"], o.get("run_id")
        if pid not in self.live:
            raise RuntimeError(f"no live product {pid} to change")
        ctx = self._change_world(o)
        self._set(oid, state="discovering", stage="analyse", note="reading the change order")
        t0 = _now()
        text = o.get("request_text", "")
        mold = self.store.get("mold", pid) or json.load(open(os.path.join(self.root, "products", self._base(pid),
                                                                         "mold.json"), encoding="utf-8"))
        u0 = ctx["llm"].usage_snapshot()
        patch, evidence, source = parse_change(text, ctx["llm"])
        patch = _changes_only(patch, mold["policy"])
        left = unexplained_numbers(text, patch, mold["policy"])
        clarification = None
        if left:
            # not fully understood: ask the person who owns the policy to restate the numbers
            persona = self._policy_owner(mold)
            q = clarifying_question(patch, left)
            try:
                res = ctx["factory"].call("ask_person", {"persona_id": persona, "question": q[:500]})
                ans = _answer_text(res)
            except Exception as e:
                ans = None
                self.log("clarify_failed", error=str(e))
            clarification = {"persona_id": persona, "question": q, "answer": ans}
            if ans:
                p2, e2, _ = parse_change(ans, ctx["llm"])
                patch, evidence = merge_clarification(patch, evidence, p2, e2, persona)
                patch = _changes_only(patch, mold["policy"])
                left = unexplained_numbers(text + " " + ans, patch, mold["policy"])
        if not patch:
            # nothing in the text changes a policy value: ask the owner what should change before building anything
            persona = self._policy_owner(mold)
            q = ("We received this change request: \"" + text[:300] + "\". Which rule should change, and to what "
                 "exact number or date?")
            try:
                ans = _answer_text(ctx["factory"].call("ask_person", {"persona_id": persona, "question": q[:500]}))
            except Exception as e:  # noqa: BLE001
                ans = None
                self.log("clarify_failed", error=str(e))
            clarification = {"persona_id": persona, "question": q, "answer": ans}
            if ans:
                p2, e2, _ = parse_change(ans, ctx["llm"])
                patch, evidence = merge_clarification(patch, evidence, p2, e2, persona)
                patch = _changes_only(patch, mold["policy"])
            if not patch:
                raise RuntimeError("the change order states no rule or number the desk can apply, and the policy "
                                   f"owner's answer did not either; nothing was released (asked {persona})")
        if left:
            # still not fully understood: an unexplained approval-looking amount may only LOWER the limit
            safe = conservative_limit(text, patch, mold["policy"])
            if safe < float(patch.get("approval_limit", mold["policy"].get("approval_limit", 250))):
                patch["approval_limit"] = f"{safe:g}"
                evidence["approval_limit"] = "conservative: lowest approval-related amount in the change text"
        cur_version = self.live[pid]
        new_version = str(int(float(cur_version.split(".")[0])) + 1)
        policy = {**mold["policy"], **patch, "version": new_version}
        mold["policy"] = policy
        mold.setdefault("changes", []).append({"order_id": oid, "text": o.get("request_text"), "patch": patch,
                                               "evidence": evidence, "source": source, "at": _now(),
                                               "clarification": clarification, "unexplained": left})
        if left:
            self.log("change_gap", order_id=oid, unexplained=left, patch=patch)
        conv = os.path.join(self.root, "conversations", pid, f"{oid}.jsonl")
        os.makedirs(os.path.dirname(conv), exist_ok=True)
        with open(conv, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": _now(), "order_id": oid, "change_request": o.get("request_text"),
                                "patch": patch, "evidence": evidence, "clarification": clarification,
                                "unexplained": left}, default=str) + "\n")
        self.ledger(pid, order_id=oid, run_id=run, stage="analyse", harness="change-parser",
                    model=ctx["llm"].model_name if "model" in source else "none",
                    tokens_in=ctx["llm"].usage_snapshot()["input_tokens"] - u0["input_tokens"],
                    tokens_out=ctx["llm"].usage_snapshot()["output_tokens"] - u0["output_tokens"],
                    cost_usd=None if "model" in source else 0, seconds=round(_now() - t0, 2),
                    outcome=json.dumps(patch) + (f" UNEXPLAINED {left}" if left else ""), commit=None)
        profile = gate.profile_for(policy)
        release = self._build_gate_deploy(o, ctx, mold, new_version, profile,
                                          issue_title=f"Change order {oid}: {o.get('request_text', '')[:80]}",
                                          change_text=o.get("request_text"))
        self._release_change_hold(o.get("product_id"), oid)
        note = f"version {release['version']} live"
        if left:
            note += f"; could not account for {left} in the change text (recorded in the mold)"
        self._set(oid, state="live", stage="live", note=note, release=release)
        self.log("change_live", product_id=pid, version=release["version"], patch=patch)
        self._report_change_async(o, release, ctx)

    def _policy_owner(self, mold):
        people = mold.get("people") or []
        for p in people:
            role = f"{p.get('role', '')} {p.get('name', '')}".lower()
            if any(w in role for w in ("operations", "head", "owner", "director", "manager")):
                return p["persona_id"]
        return people[0]["persona_id"] if people else "rosa"

    # ------------------------------------------------------------------ coding-harness track (any client)
    def _ledger_usages(self, pid, oid, run, stage, usages, t0, outcome, **kw):
        """One ledger line per stage run, with the real tokens and cost of every model/harness call in it."""
        cost = [u.get("cost_usd") for u in usages]
        self.ledger(pid, order_id=oid, run_id=run, stage=stage,
                    harness=",".join(sorted({u.get("harness", "?") for u in usages})) or "none",
                    model=",".join(sorted({u.get("model", "?") for u in usages})) or "none",
                    tokens_in=sum(u.get("tokens_in", 0) for u in usages),
                    tokens_out=sum(u.get("tokens_out", 0) for u in usages),
                    cost_usd=(round(sum(c for c in cost if c is not None), 6) if usages else 0),
                    unpriced_calls=sum(1 for c in cost if c is None), calls=len(usages),
                    seconds=round(_now() - t0, 2), outcome=outcome, **kw)

    def _deny_dirs(self):
        """What the coding harness may never read: the examiner's checks and every harness record."""
        dirs = [os.path.join(self.root, d) for d in ("examiner", "data", "runs", "ledger", "deployments", "deliveries",
                                                    "conversations")]
        # the Halden holdout checks, the mock worlds, the mock clients (with their expected results) and the
        # rehearsal records ship with the harness
        key = github_app.config()["key"]
        return dirs + [os.path.join(ROOT, d) for d in ("checks", "testkit", "tools", "rehearsals")] + \
            ([os.path.dirname(os.path.abspath(key))] if key else [])

    def _agent_repo(self, pid):
        return os.path.join(self.root, "products", self._base(pid))

    def _write_checks(self, o, mold, version, focus=None, old_doc=None, status=True):
        oid, pid, run = o["order_id"], o["product_id"], o.get("run_id")
        if status:      # off when the examiner runs alongside the builder: the order shows the build
            self._set(oid, state="testing", stage="examine", note=f"examiner writing checks for version {version}")
        t0 = _now()
        backend = agents.model_for("examine", o.get("model_gateway"))
        if backend is None:
            raise RuntimeError("no model for the examiner (routing stage 'examine'): cannot gate a coded app")
        # a change order's checks are sized to the change (about six per changed requirement: both sides of each
        # changed number plus the approval/exactly-once cases), not the first build's 40. Contract-check rehearsal
        # 2026-12-16: one changed requirement got 17 new checks and the change's examiner took 350 s while held
        # tickets waited for the switch
        max_checks = min(40, 6 * len(focus) + 2) if focus and old_doc else 40
        stale_job = None
        keep, ruled = [], set()
        if focus and old_doc:
            # a check the arbiter ruled wrong in an earlier release stays out: kept, it would fail the change's
            # gate again and send repairs after a rule the requirements do not state
            ruled = set(old_doc.get("ruled_wrong") or []) | self._ruled_wrong(pid)
            # keep every old check whose requirements did not change; add the new ones
            # a regression pack's checks belong to one version: the new version gets its own below
            keep = [c for c in old_doc.get("checks", []) if not set(c.get("requirements") or []) & set(focus)
                    and c.get("id") not in ruled and not regression.is_pack(c)]
            # a kept check can still depend on a changed number without citing it (a deposit-cap check that
            # expects the old daily fee): the examiner reviews the kept checks and drops the stale ones, whose
            # requirements are then re-covered by the top-up below. The review needs only the kept checks, so it
            # runs beside the writing of the new ones instead of after it
            if keep:
                run_id = o.get("run_id")

                def review():
                    agents.Spend.set_run(run_id)
                    return examiner.stale_checks(mold, focus, keep, backend)
                pool = ThreadPoolExecutor(max_workers=1)
                stale_job = pool.submit(review)
                pool.shutdown(wait=False)
        doc, usages = examiner.write_checks(mold, backend, max_checks=max_checks, focus=focus, old_checks=old_doc)
        lost = []
        if focus and old_doc:
            if ruled:
                doc["ruled_wrong"] = sorted(ruled)
            if keep:
                stale, us_s = stale_job.result()
                usages += us_s
                if stale:
                    keep = [c for c in keep if c.get("id") not in stale]
                    doc["stale_dropped"] = sorted(stale)
            for c in doc["checks"]:
                c["id"] = f"v{version}-{c['id']}"
            doc["checks"] = keep + doc["checks"]
            # a dropped check also covered requirements that did not change ("battery returned" in a check that
            # cites the changed fee): every unchanged requirement a dropped check cited and no other check covers
            # gets fresh checks below, so no requirement is left without a check over successive change orders
            kept_ids = {c.get("id") for c in keep}
            now_ids = {r.get("id") for r in mold.get("requirements", [])}
            lost = sorted({r for c in old_doc.get("checks", []) if c.get("id") not in kept_ids
                           for r in (c.get("requirements") or []) if r in now_ids and r not in focus})
        cov = examiner.coverage(mold, doc["checks"])
        missing = [r for r, cs in cov.items() if not cs]
        # top up only what has no check left: a requirement a dropped check cited that other kept checks still
        # cover keeps those. Pine Valley rehearsal 2026-12-16: 4 stale checks cited 15 requirements, and a
        # re-cover of all 15 (32 checks, one more examiner call after the others) held the change-over for minutes
        if lost:
            doc["recovered_for"] = sorted(set(lost) & set(missing))
        redo = sorted(set(missing))
        if redo:
            more, us2 = examiner.write_checks(mold, backend, max_checks=2 * len(redo) + 2, focus=redo,
                                              old_checks=doc, recover=True)
            usages += us2
            for c in more["checks"]:
                c["id"] = f"v{version}-gap-{c['id']}"
            doc["checks"] += more["checks"]
            doc["dropped"] = doc.get("dropped", []) + more.get("dropped", [])
            cov = examiner.coverage(mold, doc["checks"])
            missing = [r for r, cs in cov.items() if not cs]
        doc["coverage"], doc["uncovered"] = cov, missing
        # the client's regression pack (harness/regression.py): checks from a graded run of the same client, for
        # what this run's mold may have got wrong. They cite no requirement, so coverage above is the examiner's
        pc, pinfo = regression.pack_checks(o.get("client_name"), version, o.get("request_text"))
        if pinfo:
            doc["checks"] = [c for c in doc["checks"] if not regression.is_pack(c)] + pc
            doc["regression_pack"] = pinfo
        path = examiner.save(self.root, self._checks_key(pid), version, doc)
        self.store.put("checks_path", pid, path)    # the path only: the checks never go into the shared DB
        self._ledger_usages(pid, oid, run, "examine", usages, t0,
                            f"{len(doc['checks'])} checks ({sum(1 for c in doc['checks'] if c.get('money'))} money), "
                            f"{len(doc.get('dropped', []))} malformed dropped, uncovered {missing}"
                            + (f"; regression pack {pinfo['file']}: {pinfo['used']} checks" if pinfo else ""),
                            version=version, checks_file=os.path.relpath(path, self.root))
        return doc

    def _save_mold(self, pid, version, mold):
        """The mold as it was when the build started, in the harness's own records (molds/<product>/mold-v<n>.json),
        so what was stated and what was a default is on file before anything is released."""
        d = os.path.join(self.root, "molds", pid)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"mold-v{version}.json"), "w", encoding="utf-8") as f:
            json.dump({**mold, "saved": {"at": _now(), "before": "build", "version": version}}, f, indent=1,
                      default=str)

    def _strengthen(self, o, pid, version, mold, checks_doc, snap, verdict, commit, kind):
        """A gate that passes while most planted bugs survive says little (Larkspur attempt 5: 40/40 with 4/12 caught).
        Below HARNESS_MUTANT_MIN (default 0.75) the examiner, shown the surviving bugs and the code around them,
        writes extra checks from the requirements, for up to HARNESS_STRENGTHEN_ROUNDS rounds (default 2; a bug it
        judged unobservable is not shown again). A new check is kept only if the released app passes it. One that
        fails is not used, since the app was already gated and the check may be wrong, but it is saved whole to
        examiner/<product>/failing-new-checks-v<n>.json and named in the order's issue, which then stays open: on
        Larkspur attempt 5 such a check found a real bug (a skip for a named week skipped the next box). The planted
        bugs are run again after each round. Still below the bar: the release goes ahead, marked `weak_checks`, and
        the issue stays open. Change orders are strengthened too unless HARNESS_STRENGTHEN_CHANGES=0 (it delays
        the switch by the examiner calls)."""
        bar = float(os.environ.get("HARNESS_MUTANT_MIN", "0.75"))
        score = agent_gate.mutant_score(verdict)
        if score is None or score >= bar:
            return verdict
        skip = ("HARNESS_STRENGTHEN=0" if os.environ.get("HARNESS_STRENGTHEN", "1") == "0" else
                "a change order with HARNESS_STRENGTHEN_CHANGES=0"
                if kind == "change" and os.environ.get("HARNESS_STRENGTHEN_CHANGES", "1") == "0" else None)
        if skip:
            # not strengthened, still below the bar: say so on the release (review 2026-12-19: attempt 6's v2
            # went out at 6/12 with strengthening off for change orders and no weak_checks mark)
            verdict["weak_checks"] = {"bar": bar, "not_strengthened": skip}
            return verdict
        oid, run = o["order_id"], o.get("run_id")
        t0 = _now()
        backend = agents.model_for("strengthen", o.get("model_gateway"))
        before = (verdict["mutants_caught"], verdict["mutants_total"])
        added, failing, unobservable, usages, errs, rounds = [], [], [], [], [], 0
        n_mut = int(os.environ.get("HARNESS_MUTANTS", "12"))
        for rnd in range(max(1, int(os.environ.get("HARNESS_STRENGTHEN_ROUNDS", "2")))):
            if (agent_gate.mutant_score(verdict) or 0) >= bar:
                break
            judged = {u.get("planted_bug") for u in unobservable}
            surv = [x for x in agent_gate.survivors(verdict, snap) if x["planted_bug"] not in judged]
            if not surv:
                break
            rounds += 1
            self._set(oid, state="testing", stage="strengthen",
                      note=f"round {rnd + 1}: checks caught {verdict['mutants_caught']}/{verdict['mutants_total']} "
                           f"planted bugs; examiner writing checks for the rest")
            kept = []
            try:
                more, us = examiner.write_checks(mold, backend, max_checks=len(surv) + 2, old_checks=checks_doc,
                                                 survivors=surv)
                usages += us
                unobservable += more.get("unobservable") or []
                kinds = {**(checks_doc.get("tool_kinds") or {}), **(more.get("tool_kinds") or {})}
                mod = agent_gate.load_app(snap, f"strengthen_{_slug(pid).replace('-', '_')}_"
                                                f"{version.replace('.', '_')}_{rnd}")
                for c in more["checks"]:
                    c["id"] = f"v{version}-mut{rnd + 1 if rnd else ''}-{c['id']}"
                    r = agent_gate.run_check(mod, c, kinds)
                    if r.get("passed"):
                        kept.append(c)
                    else:
                        failing.append({"id": c["id"], "title": c.get("title"),
                                        "problems": (r.get("problems") or [r.get("invalid")])[:3], "check": c,
                                        "observed": r.get("observed")})
            except Exception as e:  # noqa: BLE001 - strengthening never blocks a release that passed its gate
                errs.append(f"round {rnd + 1}: {type(e).__name__}: {e}"[:300])
                break
            if not kept:
                continue
            added += kept
            checks_doc["checks"] = checks_doc["checks"] + kept
            checks_doc["tool_kinds"] = kinds
            path = examiner.save(self.root, self._checks_key(pid), version, checks_doc)
            self.store.put("checks_path", pid, path)
            v = agent_gate.run_gate(snap, checks_doc, n_mutants=n_mut)
            if v["passed"]:
                keep = {k: verdict[k] for k in ("attempt", "arbiter", "set_aside", "released_with_omissions",
                                                "omission_symptoms") if k in verdict}
                verdict = {**v, **keep}
        if failing:
            # the whole failing check, so whoever reads the issue can see what the app got wrong (or the check did)
            # saved like a checks file, the checks' own canary on every line, so a builder that read it is caught
            examiner.save(self.root, self._checks_key(pid), version,
                          {"product": pid, "version": version, "commit": commit, "checks": failing,
                           "canary": checks_doc.get("canary") or examiner.new_canary()},
                          name=f"failing-new-checks-v{version}.json")
        err = "; ".join(errs) or None
        verdict["strengthened"] = {"before": list(before), "after": [verdict["mutants_caught"],
                                   verdict["mutants_total"]], "rounds": rounds, "added": [c["id"] for c in added],
                                   "failing_new_checks": [{k: x[k] for k in ("id", "title", "problems")}
                                                          for x in failing],
                                   "unobservable": unobservable, "error": err}
        if (agent_gate.mutant_score(verdict) or 0) < bar:
            verdict["weak_checks"] = {"bar": bar}
        self._agent_gate_record(pid, version, "strengthen", commit, verdict, checks_doc)
        self._ledger_usages(pid, oid, run, "strengthen", usages, t0,
                            f"planted bugs {before[0]}/{before[1]} -> {verdict['mutants_caught']}/"
                            f"{verdict['mutants_total']} in {rounds} round(s); {len(added)} checks added, "
                            f"{len(failing)} new checks failed on the released app (saved, not used), "
                            f"{len(unobservable)} bugs judged unobservable"
                            + (f"; error {err}" if err else "") + ("; below the bar, released as weak_checks"
                                                                   if verdict.get("weak_checks") else ""),
                            commit=commit, version=version)
        return verdict

    def _strengthen_repair(self, o, pid, version, mold, checks_doc, snap, verdict, commit, kind, repo, gh, budget):
        """A check the strengthening pass wrote that the released app fails may have found a real bug (Larkspur
        attempt 5: two such checks showed that a skip for a named week skipped the next box). The arbiter rules on
        each one from the requirements alone. For those it rules `app_wrong`, the builder gets a symptom-only
        repair report, as in the gate's own repairs, for up to HARNESS_STRENGTHEN_REPAIRS sessions (default 2).
        The repaired app is released only if it passes every check, old and new. Otherwise the gated commit is
        released, the repairs stay on a set-aside branch, and the issue stays open naming the failing checks.
        Change orders skip this unless HARNESS_STRENGTHEN_REPAIR_CHANGES=1, because their held deliveries are
        waiting. Returns (verdict, commit)."""
        s = verdict.get("strengthened") or {}
        path = os.path.join(self.root, "examiner", self._checks_key(pid), f"failing-new-checks-v{version}.json")
        if not s.get("failing_new_checks") or not os.path.exists(path) \
                or os.environ.get("HARNESS_STRENGTHEN_REPAIR", "1") == "0" \
                or (kind == "change" and os.environ.get("HARNESS_STRENGTHEN_REPAIR_CHANGES", "0") != "1"):
            return verdict, commit
        with open(path, encoding="utf-8") as f:
            # each line carries the checks' canary (examiner.save); it is dropped here, never passed on
            failing = [{k: v for k, v in x.items() if k != "_canary"} for x in json.load(f).get("checks") or []]
        oid, run = o["order_id"], o.get("run_id")
        arb = agents.model_for("arbiter", o.get("model_gateway"))
        if arb is None:
            return verdict, commit
        t0 = _now()
        usages, rulings, app_wrong = [], [], []
        for x in failing:
            try:
                ruling, us = examiner.arbitrate(mold, x["check"], x.get("observed") or [], x.get("problems") or [], arb)
            except Exception as e:  # noqa: BLE001 - a failed ruling leaves the release as it is
                ruling, us = {"verdict": "unknown", "reason": f"{type(e).__name__}: {e}"[:200]}, []
            usages += us
            rulings.append({"check": x["id"], **ruling})
            if ruling.get("verdict") == "app_wrong":
                app_wrong.append(x["check"])
        self._ledger_usages(pid, oid, run, "arbiter", usages, t0,
                            "checks written after the gate: " + json.dumps(rulings, default=str)[:700],
                            version=version)
        s["rulings"] = rulings
        if not app_wrong:
            return verdict, commit
        doc2 = {**checks_doc, "checks": checks_doc["checks"] + app_wrong}
        n_mut = int(os.environ.get("HARNESS_MUTANTS", "12"))
        cur_snap, cur_verdict, base_commit = snap, None, commit
        for attempt in range(1, int(os.environ.get("HARNESS_STRENGTHEN_REPAIRS", "2")) + 1):
            coder = agents.harness_for("repair", o.get("model_gateway"))
            if coder is None:
                break
            if cur_verdict is None:
                cur_verdict = agent_gate.run_gate(cur_snap, doc2, n_mutants=0)
            report = agent_gate.failure_report(doc2, cur_verdict, mold)
            title = f"Checks written after the gate fail on version {version} ({len(report)} problems)"
            body = ("More acceptance checks were written after the gate passed, and the app fails some of them. "
                    "They are kept from the builder. For each failure: the requirement concerned, the deliveries "
                    "sent, the records the world held, what the app did, and the symptom. Fix the behaviour "
                    "without breaking anything else.\n\n```json\n"
                    + agents.clip(json.dumps(report, indent=1, default=str), REPORT_CHARS, "strengthen repair report")
                    + "\n```\n")
            self._set(oid, state="building", stage="repair",
                      note=f"{coder.name} repairing version {version} for checks written after the gate "
                           f"(attempt {attempt})")
            t0 = _now()
            n, us, notes = builder.build(
                coder, repo, mold, "repair", title, body, oid, run, self._deny_dirs(), budget_usd=budget,
                canaries=self._canaries(pid),
                transcript_path=os.path.join(self.root, "runs", str(run), "builder",
                                             f"v{version}-strengthen-repair{attempt}.jsonl"))
            sid = builder.stage_id(pid, version, f"strengthen-repair{attempt}")
            c2 = builder.commit(repo, version, f"strengthen repair {attempt}: {title}", n, oid, run, sid, gh=gh,
                                app_on=github_app.enabled())
            self._ledger_usages(pid, oid, run, "repair", us, t0,
                                f"issue #{n}; after the gate, for checks {[c['id'] for c in app_wrong]}; smoke "
                                f"{'ok' if notes['smoke'] else 'FAILED'}; own tests {notes['own_tests']}",
                                commit=c2, version=version, stage_id=sid, builder_summary=notes["summary"][-600:],
                                saw_checks=notes["saw_checks"],
                                isolation="os-user" if getattr(self, "isolation", {}).get("on") else "off")
            if notes["saw_checks"]:
                # the checks reached the session: nothing it wrote can be trusted against them
                self.log("checks_burned", product_id=pid, version=version, canaries=notes["saw_checks"])
                self.ledger(pid, order_id=oid, run_id=run, stage="tripwire", harness="canary-scan", model="none",
                            tokens_in=0, tokens_out=0, cost_usd=0, seconds=0, version=version, commit=c2,
                            outcome=f"strengthen repair session saw checks {notes['saw_checks']}; its commit is "
                                    "rewound and the release keeps the gated commit")
                break
            snap2 = os.path.join(self.root, "deployments", pid, f".v{version}-strengthen{attempt}")
            shutil.rmtree(snap2, ignore_errors=True)
            shutil.copytree(os.path.join(repo, "app"), os.path.join(snap2, "app"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            t0 = _now()
            v2 = agent_gate.run_gate(snap2, doc2, n_mutants=n_mut)
            self._agent_gate_record(pid, version, f"strengthen-repair{attempt}", c2, v2, doc2)
            self.ledger(pid, order_id=oid, run_id=run, stage="evaluate", harness="agent-gate", model="none",
                        tokens_in=0, tokens_out=0, cost_usd=0, seconds=round(_now() - t0, 2),
                        outcome=("pass" if v2["passed"] else "fail") + f" {v2['passed_count']}/{v2['total']} "
                                f"after the strengthen repair {attempt}, mutants {v2['mutants_caught']}/"
                                f"{v2['mutants_total']}",
                        commit=c2, version=version, failed_checks=agent_gate.public_summary(v2)["failed_checks"])
            if v2["passed"]:
                shutil.rmtree(snap, ignore_errors=True)
                shutil.copytree(snap2, snap)
                shutil.rmtree(snap2, ignore_errors=True)
                checks_doc["checks"] = doc2["checks"]
                p2 = examiner.save(self.root, self._checks_key(pid), version, checks_doc)
                self.store.put("checks_path", pid, p2)
                keep = {k: verdict[k] for k in ("attempt", "arbiter", "set_aside", "released_with_omissions",
                                                "omission_symptoms") if k in verdict}
                fixed = {c["id"] for c in app_wrong}
                s = {**s, "repaired": {"attempt": attempt, "commit": c2, "checks": sorted(fixed)},
                     "failing_new_checks": [x for x in s["failing_new_checks"] if x["id"] not in fixed]}
                verdict = {**v2, **keep, "strengthened": s}
                verdict.pop("weak_checks", None)
                if (agent_gate.mutant_score(verdict) or 0) < float(os.environ.get("HARNESS_MUTANT_MIN", "0.75")):
                    verdict["weak_checks"] = {"bar": float(os.environ.get("HARNESS_MUTANT_MIN", "0.75"))}
                self.log("strengthen_repaired", product_id=pid, version=version, commit=c2, checks=sorted(fixed))
                return verdict, c2
            cur_snap, cur_verdict = snap2, v2
        # no repair passed everything: release the gated commit; the repairs stay on a branch
        if builder.rewind(repo, base_commit, f"set-aside/v{version}-strengthen") != base_commit:
            raise RuntimeError("could not return the product repository to the gated commit")
        for a in range(1, int(os.environ.get("HARNESS_STRENGTHEN_REPAIRS", "2")) + 1):
            shutil.rmtree(os.path.join(self.root, "deployments", pid, f".v{version}-strengthen{a}"), ignore_errors=True)
        s["repaired"] = None
        verdict["strengthened"] = s
        return verdict, commit

    def _ruled_wrong(self, pid):
        """Ids of checks the arbiter ruled `check_wrong` in any released version of this product."""
        out = set()
        for p in glob.glob(os.path.join(self.root, "runs", "gate", f"{pid}-v*.json")):
            try:
                with open(p, encoding="utf-8") as f:
                    rec = json.load(f)
            except (OSError, ValueError):
                continue
            out |= {r.get("check") for r in rec.get("arbiter") or [] if r.get("verdict") == "check_wrong"}
        return {c for c in out if c}

    def _canaries(self, pid):
        """Canaries of every checks/gate file kept for this product (first line of each file)."""
        out = []
        for p in sorted({p for key in (self._checks_key(pid), self._base(pid))
                         for p in glob.glob(os.path.join(examiner.checks_dir(self.root, key), "*.json"))}):
            try:
                with open(p, encoding="utf-8") as f:
                    m = re.search(r"chk-canary-[0-9a-f]+", f.readline())
                if m:
                    out.append(m.group(0))
            except OSError:
                pass
        return sorted(set(out))

    def _agent_build_gate_deploy(self, o, ctx, mold, checks_doc, version, kind, title, body, focus=None, old_doc=None):
        """coding harness -> commit -> snapshot -> gate (repair up to HARNESS_REPAIRS) -> deploy."""
        oid, pid, run = o["order_id"], o["product_id"], o.get("run_id")
        if not getattr(self, "isolation", {}).get("on") and os.environ.get("HARNESS_ALLOW_NO_ISOLATION") != "1":
            # 10 of the first 29 coded sessions ran as the harness's own OS user, where only the deny rules and the
            # canary scan stood between the builder and the checks (CLAIMS.md). A coded build now needs the
            # separate builder user; HARNESS_ALLOW_NO_ISOLATION=1 is for local tests, and its sessions are recorded
            # with `isolation: off` in the ledger as before.
            raise RuntimeError("coded build refused: OS-user isolation is off ("
                               f"{getattr(self, 'isolation', {}).get('reason') or 'not set up'}); set "
                               "HARNESS_BUILDER_USER, or HARNESS_ALLOW_NO_ISOLATION=1 for a local test")
        repo = self._agent_repo(pid)
        gh = self._gh_plan_issue(o, pid, version, kind, title, body)    # the GitHub issue (App on), before any code
        budget = float(os.environ.get("HARNESS_BUILD_BUDGET_USD", "6"))
        stage = "implement" if kind == "new" else "change"
        # 3 left Larkspur attempt 4 at 35/40 (2026-12-19); 5 were all needed in the pack rehearsal of 2026-12-20
        # (54 -> 68 -> 83 -> 89 -> 89 -> 90/90), so 7 leave room before a refusal (no app at all)
        repairs = int(os.environ.get("HARNESS_REPAIRS", "7"))
        dropped, rulings = [], []
        tried = []      # each failed attempt: its commit, failing check ids, whether it failed outright, app copy
        keep_dir = os.path.join(self.root, "deployments", pid, f".v{version}-attempts")
        shutil.rmtree(keep_dir, ignore_errors=True)
        for attempt in range(repairs + 1):
            coder = agents.harness_for(stage if attempt == 0 else "repair", o.get("model_gateway"))
            if coder is None:
                raise RuntimeError(f"no coding harness available for stage {stage!r} (see harness/routing.json)")
            self._set(oid, state="building", stage=stage if attempt == 0 else "repair",
                      note=f"{coder.name} ({coder.model}) building version {version}"
                           + (f", repair {attempt}" if attempt else ""))
            t0 = _now()
            # the examiner may still be writing this version's checks in another thread: leave it room
            agents.Spend.set_share(float(os.environ.get("HARNESS_BUILD_SHARE", "0.5"))
                                   if not isinstance(checks_doc, dict) else 1.0)
            n, usages, notes = builder.build(
                coder, repo, mold, kind if attempt == 0 else "repair", title, body, oid, run, self._deny_dirs(),
                budget_usd=budget, canaries=self._canaries(pid),
                transcript_path=os.path.join(self.root, "runs", str(run), "builder",
                                             f"v{version}-{stage if attempt == 0 else 'repair'}{attempt}.jsonl"))
            agents.Spend.set_share(1.0)
            sid = builder.stage_id(pid, version, stage if attempt == 0 else f"repair{attempt}")
            commit = builder.commit(repo, version, title if attempt == 0 else f"repair {attempt}: {title}", n, oid,
                                    run, sid, gh=gh, app_on=github_app.enabled())
            self._ledger_usages(pid, oid, run, stage if attempt == 0 else "repair", usages, t0,
                                f"issue #{n}; smoke {'ok' if notes['smoke'] else 'FAILED'}; own tests "
                                f"{notes['own_tests']}", commit=commit, version=version, stage_id=sid,
                                builder_summary=notes["summary"][-600:], saw_checks=notes["saw_checks"],
                                isolation="os-user" if getattr(self, "isolation", {}).get("on") else "off")
            if not isinstance(checks_doc, dict):
                # checks written alongside this build: wait for them, then scan this session's transcript for
                # their canary too (it was not known when the session started)
                self._set(oid, state="building", stage=stage, note=f"build done; waiting for the examiner's checks "
                                                                   f"for version {version}")
                checks_doc = checks_doc.result()
                tp = os.path.join(self.root, "runs", str(run), "builder", f"v{version}-{stage}{attempt}.jsonl")
                try:
                    with open(tp, encoding="utf-8", errors="replace") as f:
                        if checks_doc["canary"] in f.read():
                            notes["saw_checks"] = sorted(set(notes["saw_checks"]) | {checks_doc["canary"]})
                except OSError:
                    pass
            if notes["saw_checks"]:
                # tripwire: the session's transcript contains a checks file's canary. Those checks are burned:
                # the examiner writes fresh ones (new canary) and the gate uses only those.
                self.log("checks_burned", product_id=pid, version=version, canaries=notes["saw_checks"])
                self.ledger(pid, order_id=oid, run_id=run, stage="tripwire", harness="canary-scan", model="none",
                            tokens_in=0, tokens_out=0, cost_usd=0, seconds=0, version=version, commit=commit,
                            outcome=f"builder session saw checks {notes['saw_checks']}; rewriting checks")
                # every check is rewritten, including those a change order would otherwise keep
                checks_doc = self._write_checks(o, mold, version)
                checks_doc["checks_burned"] = notes["saw_checks"]
            # evaluate
            self._set(oid, state="testing", stage="evaluate", note=f"gate on version {version} ({commit[:8]})")
            t0 = _now()
            snap = os.path.join(self.root, "deployments", pid, f"v{version}")
            if os.path.isdir(snap):
                shutil.rmtree(snap)
            shutil.copytree(os.path.join(repo, "app"), os.path.join(snap, "app"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            verdict = agent_gate.run_gate(snap, checks_doc, n_mutants=int(os.environ.get("HARNESS_MUTANTS", "12")),
                                          dropped_by_arbiter=dropped)
            verdict.update({"attempt": attempt, "arbiter": rulings, "uncovered": checks_doc.get("uncovered"),
                            "dropped_malformed": checks_doc.get("dropped"),
                            "checks_burned": checks_doc.get("checks_burned")})
            self._agent_gate_record(pid, version, attempt, commit, verdict, checks_doc)
            self.ledger(pid, order_id=oid, run_id=run, stage="evaluate", harness="agent-gate", model="none",
                        tokens_in=0, tokens_out=0, cost_usd=0, seconds=round(_now() - t0, 2),
                        outcome=("pass" if verdict["passed"] else "fail") +
                        f" {verdict['passed_count']}/{verdict['total']}, mutants "
                        f"{verdict['mutants_caught']}/{verdict['mutants_total']}",
                        commit=commit, version=version,
                        failed_checks=agent_gate.public_summary(verdict)["failed_checks"])
            if verdict["passed"]:
                break
            kept = os.path.join(keep_dir, f"a{attempt}")
            shutil.copytree(snap, kept)
            tried.append({"attempt": attempt, "commit": commit, "dir": kept,
                          "failing": {r["id"] for r in verdict["results"] if not r["passed"]},
                          "fatal": any(f.startswith(("smoke", "import", "no planted")) for f in verdict["failures"])})
            # a repair that left exactly the same checks failing made no progress: ask the arbiter now rather than
            # after every repair is spent (on the vet clinic rehearsal three repairs in a row changed nothing and
            # the arbiter then ruled all three checks wrong)
            stuck = (attempt < repairs and len(tried) >= 2 and not tried[-1]["fatal"]
                     and tried[-1]["failing"] == tried[-2]["failing"]
                     and not tried[-1]["failing"] <= {x["check"] for x in rulings})
            # only regression-pack checks failing: a few repairs, not all of them. The pack's rules may not be in
            # this run's mold, and each repair holds the release (a change order's tickets wait for it). 4 for a
            # first build: the rehearsal on attempt 6's mold went 61 -> 73 -> 81 of 88 in two repairs, still rising
            ids = {c["id"]: c for c in checks_doc["checks"]}
            only_pack = bool(tried[-1]["failing"]) and not tried[-1]["fatal"] and \
                all(regression.is_pack(ids.get(i)) for i in tried[-1]["failing"])
            pack_done = only_pack and attempt >= int(os.environ.get(
                "HARNESS_PACK_REPAIRS" if kind == "new" else "HARNESS_PACK_REPAIRS_CHANGE", "4" if kind == "new" else "2"))
            if attempt == repairs or stuck or pack_done:
                # the arbiter rules on each failing check (wrong check vs wrong app); last chance, or early if stuck
                if stuck:
                    self.log("arbiter_early", product_id=pid, version=version, attempt=attempt,
                             failing=sorted(tried[-1]["failing"]))
                arb = agents.model_for("arbiter", o.get("model_gateway"))
                t0 = _now()
                usages = []
                by_id = {c["id"]: c for c in checks_doc["checks"]}
                ruled = {x["check"] for x in rulings}
                for r in verdict["results"]:
                    # a regression-pack check comes from a graded run, not from this mold: the arbiter, which judges
                    # checks against the mold, does not rule on it
                    if not r["passed"] and arb is not None and r["id"] not in ruled and \
                            not regression.is_pack(by_id.get(r["id"])):
                        ruling, us = examiner.arbitrate(mold, by_id[r["id"]], r["observed"], r["problems"], arb)
                        usages += us
                        rulings.append({"check": r["id"], **ruling})
                        if ruling["verdict"] == "check_wrong":
                            dropped.append(r["id"])
                self._ledger_usages(pid, oid, run, "arbiter", usages, t0, json.dumps(rulings)[:800], version=version)
                # the ledger keeps 800 characters; every ruling in full is kept here (refused builds included)
                d = os.path.join(self.root, "runs", "gate", "attempts")
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, f"{pid}-v{version}-rulings.json"), "w", encoding="utf-8") as f:
                    json.dump({"product": pid, "version": version, "count": len(rulings), "rulings": rulings},
                              f, indent=1, default=str)
                # re-gate without the dropped checks, starting from the EARLIEST attempt whose only failures were
                # dropped checks: repairs made to satisfy a check later ruled wrong are not released if an
                # earlier commit already did everything else (they stay on a set-aside branch)
                last_verdict, released = verdict, None
                for cand in tried:
                    if cand["fatal"] or not cand["failing"] or not cand["failing"] <= set(dropped):
                        continue
                    t0 = _now()     # the re-gate's own time (the arbiter's is in its ledger row)
                    v = agent_gate.run_gate(cand["dir"], checks_doc,
                                            n_mutants=int(os.environ.get("HARNESS_MUTANTS", "12")),
                                            dropped_by_arbiter=dropped)
                    v.update({"attempt": cand["attempt"], "arbiter": rulings})
                    self._agent_gate_record(pid, version, f"{cand['attempt']}-arbiter", cand["commit"], v, checks_doc)
                    self.ledger(pid, order_id=oid, run_id=run, stage="evaluate", harness="agent-gate", model="none",
                                tokens_in=0, tokens_out=0, cost_usd=0, seconds=round(_now() - t0, 2),
                                outcome=("pass" if v["passed"] else "fail") +
                                f" {v['passed_count']}/{v['total']} for attempt {cand['attempt']} after the arbiter "
                                f"dropped {len(dropped)} checks, mutants {v['mutants_caught']}/{v['mutants_total']}",
                                commit=cand["commit"], version=version,
                                failed_checks=agent_gate.public_summary(v)["failed_checks"])
                    if v["passed"]:
                        released = cand
                        verdict = v
                        break
                if released is not None:
                    if released["attempt"] != attempt:
                        # release the earlier commit: its app becomes the snapshot, the repo's tip goes back to it
                        set_aside = commit
                        commit = builder.rewind(repo, released["commit"], f"set-aside/v{version}")
                        shutil.rmtree(snap, ignore_errors=True)
                        shutil.copytree(released["dir"], snap)
                        verdict["set_aside"] = {"branch": f"set-aside/v{version}", "commit": set_aside,
                                                "released_attempt": released["attempt"]}
                        self.log("released_earlier_attempt", product_id=pid, version=version,
                                 attempt=released["attempt"], commit=commit, set_aside=set_aside)
                        self.ledger(pid, order_id=oid, run_id=run, stage="evaluate", harness="agent-gate",
                                    model="none", tokens_in=0, tokens_out=0, cost_usd=0, seconds=0,
                                    commit=commit, version=version,
                                    outcome=f"released {_attempt_name(released['attempt'])} ({commit[:8]}); later repairs "
                                            f"kept on set-aside/v{version} ({set_aside[:8]})")
                    break
                verdict = last_verdict
                if attempt < repairs and not pack_done:
                    # early arbiter, and the app is still wrong on something: keep repairing, without the checks it
                    # dropped (the next gates leave them out; the repair report below names only the rest)
                    verdict = {**verdict, "results": [r for r in verdict["results"] if r["id"] not in dropped]}
                    tried[-1]["failing"] -= set(dropped)
                    report = agent_gate.failure_report(checks_doc, verdict, mold)
                    title = f"Release gate failed for version {version} ({len(report)} problems)"
                    body = ("The release gate's acceptance checks are kept from the builder. For each failure: the "
                            "requirement concerned, the deliveries sent, the records the world held, what the app "
                            "did, and the symptom.\n\n```json\n" + agents.clip(json.dumps(report, indent=1, default=str),
                            REPORT_CHARS, "repair failure report") + "\n```\n")
                    continue
                # last resort: every remaining failure is a non-money action the app never attempted (no money check, no
                # forbidden call). Release with those checks recorded as known omissions rather than leave the
                # client with no app (or the old rules); anything else is refused.
                # A regression-pack check still failing after every repair does not stop the release on its own:
                # without the pack this version would have shipped. Its failures are recorded with the release
                # (released_with_pack_failures) and the other checks must still pass or be known omissions.
                pack_fail = [r["id"] for r in verdict["results"]
                             if not r["passed"] and regression.is_pack(by_id.get(r["id"]))]
                rest = {**verdict, "results": [r for r in verdict["results"] if r["id"] not in pack_fail],
                        "failures": [f for f in verdict.get("failures", [])
                                     if not any(f.startswith(f"{i}: ") for i in pack_fail)]}
                rest_failing = [r for r in rest["results"] if not r["passed"]] or \
                    [f for f in rest["failures"] if f.startswith(("smoke", "import", "concurrency"))]
                omitted = agent_gate.omissions_only(rest) if rest_failing else []
                if omitted and os.environ.get("HARNESS_RELEASE_OMISSIONS", "1") == "0":
                    omitted = []
                if (omitted or (pack_fail and not rest_failing)):
                    t0 = _now()
                    v2 = agent_gate.run_gate(snap, checks_doc, n_mutants=int(os.environ.get("HARNESS_MUTANTS", "12")),
                                             dropped_by_arbiter=list(dropped) + omitted + pack_fail)
                    v2.update({"attempt": attempt, "arbiter": rulings, "released_with_omissions": omitted,
                               "released_with_pack_failures": pack_fail,
                               "omission_symptoms": agent_gate.public_summary(verdict)["failed_checks"]})
                    self._agent_gate_record(pid, version, f"{attempt}-omissions", commit, v2, checks_doc)
                    self.ledger(pid, order_id=oid, run_id=run, stage="evaluate", harness="agent-gate", model="none",
                                tokens_in=0, tokens_out=0, cost_usd=0, seconds=round(_now() - t0, 2),
                                outcome=("pass" if v2["passed"] else "fail") +
                                f" {v2['passed_count']}/{v2['total']} with {len(omitted)} known omissions "
                                f"{omitted} and {len(pack_fail)} regression-pack failures {pack_fail}, mutants "
                                f"{v2['mutants_caught']}/{v2['mutants_total']}",
                                commit=commit, version=version, released_with_omissions=omitted,
                                released_with_pack_failures=pack_fail, failed_checks=agent_gate.public_summary(verdict)["failed_checks"])
                    if v2["passed"]:
                        verdict = v2
                        break
                shutil.rmtree(keep_dir, ignore_errors=True)
                raise RuntimeError(f"gate refused version {version} after {repairs} repairs: failing checks "
                                   f"{list(agent_gate.public_summary(verdict)['failed_checks'])[:10]}")
            report = agent_gate.failure_report(checks_doc, verdict, mold)
            title_r = f"Release gate failed for version {version} ({len(report)} problems)"
            body = ("The release gate's acceptance checks are kept from the builder. For each failure: the "
                    "requirement concerned, the deliveries sent, the records the world held, what the app did, and "
                    "the symptom.\n\n```json\n" + agents.clip(json.dumps(report, indent=1, default=str), REPORT_CHARS, "repair failure report") + "\n```\n")
            title = title_r
        shutil.rmtree(keep_dir, ignore_errors=True)
        # neither step may stop a version that passed its gate: any error releases the gated commit as before
        gated = (verdict, commit, json.loads(json.dumps(checks_doc, default=str)))
        try:
            verdict = self._strengthen(o, pid, version, mold, checks_doc, snap, verdict, commit, kind)
            verdict, commit = self._strengthen_repair(o, pid, version, mold, checks_doc, snap, verdict, commit, kind,
                                                      repo, gh, budget)
        except Exception as e:  # noqa: BLE001
            self.log("strengthen_failed", product_id=pid, version=version, error=f"{type(e).__name__}: {e}"[:300])
            verdict, commit = gated[0], gated[1]
            checks_doc.clear()
            checks_doc.update(gated[2])
            try:
                if builder.rewind(repo, commit, f"set-aside/v{version}-strengthen-error") != commit:
                    raise RuntimeError("rewind did not reach the gated commit")
                shutil.rmtree(snap, ignore_errors=True)
                shutil.copytree(os.path.join(repo, "app"), os.path.join(snap, "app"),
                                ignore=shutil.ignore_patterns("__pycache__"))
            except Exception as e2:  # noqa: BLE001
                self.log("strengthen_rewind_failed", product_id=pid, version=version, error=str(e2)[:300])
        try:
            head = self._git(repo, "rev-parse", "HEAD")
        except (subprocess.CalledProcessError, OSError):
            head = None
        if head and head != commit:
            # the strengthen rewind failed: HEAD is not the commit that passed the gate, so nothing is pushed
            self.log("push_skipped", product_id=pid, version=version, head=head, gated=commit)
            pushed = False
        else:
            pushed = self._push(pid, repo, tag=f"{pid}-v{version}")   # only a commit that passed its gate is pushed
        # deploy
        self._set(oid, state="deploying", stage="deploy", note=f"starting version {version}")
        t0 = _now()
        self.deploy_app(pid, version, snap, ctx, switch_vnow=o.get("virtual_now") if kind == "change" else None)
        if kind == "change":
            # the hold ends the moment the pointer moves, not after the release record and the GitHub issue (which
            # may wait on GitHub): until 2026-12-20 new tickets got "deferred" for those few seconds
            self._release_change_hold(pid, oid)
        self.ledger(pid, order_id=oid, run_id=run, stage="deploy", harness="in-process blue-green", model="none",
                    tokens_in=0, tokens_out=0, cost_usd=0, seconds=round(_now() - t0, 2), outcome="live",
                    commit=commit, version=version)
        release = {"product_id": pid, "version": version, "repo_url": self._repo_url(pid, repo), "commit_sha": commit,
                   "notes": f"built by {coder.name} ({coder.model}); gate {verdict['passed_count']}/"
                            f"{verdict['total']} examiner checks passed (money checks twice, re-sends repeat "
                            f"nothing); {verdict['mutants_caught']}/{verdict['mutants_total']} planted bugs caught"
                            + (f"; arbiter dropped {dropped}" if dropped else "")
                            + (f"; released {_attempt_name(verdict['set_aside']['released_attempt'])}, the "
                               f"earliest attempt that passed once those checks were dropped (later repairs kept on "
                               f"{verdict['set_aside']['branch']})" if verdict.get("set_aside") else "")
                            + (f"; not tested by the gate (every check citing them was set aside): "
                               f"{verdict['requirements_unjudged']}" if verdict.get("requirements_unjudged") else "")
                            + (f"; released with known omissions {verdict['released_with_omissions']} (actions the "
                               f"app never attempts; none moves money)" if verdict.get("released_with_omissions")
                               else "")
                            + (f"; regression-pack checks still failing after the repairs: "
                               f"{verdict['released_with_pack_failures']}" if verdict.get("released_with_pack_failures")
                               else "")
                            + (f"; built with unconfirmed details: {unc}" if (unc := (
                                (mold.get("changes") or [{}])[-1].get("unconfirmed") if kind == "change" else None))
                               else "") + _push_note(pushed)}
        release.update(self._release_links(pid))
        self._record_release(pid, version, commit, run, oid)
        # a fallback: what is live is not everything this order asked for, so its issue stays open
        fallback = " ".join(x for x in (
            f"An earlier attempt was released after the arbiter set aside checks {dropped}." if
            verdict.get("set_aside") else "",
            f"Released with known omissions {verdict['released_with_omissions']}." if
            verdict.get("released_with_omissions") else "",
            f"Released with regression-pack checks failing: {verdict['released_with_pack_failures']}." if
            verdict.get("released_with_pack_failures") else "",
            f"Requirements not tested by the gate: {verdict['requirements_unjudged']}." if
            verdict.get("requirements_unjudged") else "",
            f"The checks catch only {verdict['mutants_caught']}/{verdict['mutants_total']} planted bugs, below the "
            f"release bar of {verdict['weak_checks']['bar']:.0%}." if verdict.get("weak_checks") else "",
            "Checks written after the gate fail on this release (not yet judged whether the app or the check is "
            "wrong): " + "; ".join(str(x.get("title")) for x in verdict["strengthened"]["failing_new_checks"]) + "."
            if (verdict.get("strengthened") or {}).get("failing_new_checks") else "") if x)
        self._gh_release_issue(pid, oid, version, commit, run, fallback=fallback or None)
        return release

    def _world_tools(self, fw, oid):
        """The world's service list, read before discovery: everything after it (questions, probe of real records,
        the examiner's checks, the build) is planned from this list, so an empty one means building blind. One 502
        from Sim Hours at this moment (Larkspur attempt 1, 2026-12-18) left the list empty for the whole order:
        the list is asked again after a pause, for about ten minutes, before the order goes on without it."""
        last = None
        for round_ in range(12):
            if round_:
                self.log("world_tools_retry", order_id=oid, round=round_, error=str(last)[:300])
                time.sleep(min(10 * round_, 60))
            try:
                fw.initialize()
                tools = fw.list_tools()
                if tools:
                    return tools
                last = "empty tool list"
            except Exception as e:
                last = e
        self.log("world_tools_failed", order_id=oid, error=str(last)[:300])
        return []

    def _run_new_agent(self, o):
        oid, pid, run = o["order_id"], o["product_id"], o.get("run_id")
        ctx = self._world(o)
        fw = ctx["factory"]
        self._set(oid, state="discovering", stage="analyse", note="asking the client's people")
        t0 = _now()
        tools = self._world_tools(fw, oid)
        with open(os.path.join(self.root, "runs", str(run), "world_tools.json"), "w", encoding="utf-8") as f:
            json.dump(tools, f, indent=1)
        conv = os.path.join(self.root, "conversations", pid, f"{oid}.jsonl")
        backend = agents.model_for("analyse", o.get("model_gateway"))
        mold, usages, qa = discover.run(fw, o, pid, conv, self.log, backend, tools)
        self.store.put("mold", pid, mold)
        self._save_mold(pid, "1", mold)
        self._ledger_usages(pid, oid, run, "analyse", usages, t0,
                            f"{len(qa)} questions, {len(mold['requirements'])} requirements "
                            f"({sum(1 for r in mold['requirements'] if r.get('default'))} defaults, "
                            f"{len((mold.get('source_audit') or {}).get('made_default') or [])} of them by the source "
                            f"audit before the build)")
        version = "1"
        checks = self._write_checks(o, mold, version)
        body = (f"Build the first version of the {mold.get('app_kind')} described in SPEC.md.\n\n"
                f"Client request:\n\n> {o.get('request_text', '')}\n")
        release = self._agent_build_gate_deploy(o, ctx, mold, checks, version, "new",
                                                f"Build the {mold.get('client')} {mold.get('app_kind')}", body)
        self._set(oid, state="deploying", stage="release", note="calling mark_build_complete", release=release)
        t_rel = _now()
        release = self._mark_complete(fw, oid, release)
        self._ledger_release(o, release, t_rel)
        self._set(oid, state="live", stage="live", note=f"version {version} live", release=release)
        self.log("live", product_id=pid, version=version, track="agent")

    def _run_change_agent(self, o):
        oid, pid, run = o["order_id"], o["product_id"], o.get("run_id")
        if pid not in self.live:
            raise RuntimeError(f"no live product {pid} to change")
        ctx = self._change_world(o)
        self._set(oid, state="discovering", stage="analyse", note="reading the change order")
        t0 = _now()
        text = o.get("request_text", "")
        mold = self.store.get("mold", pid)
        owner = self._policy_owner(mold)
        conv = os.path.join(self.root, "conversations", pid, f"{oid}.jsonl")

        def ask(persona, q):
            try:
                return _answer_text(ctx["factory"].call("ask_person", {"persona_id": persona or owner, "question": q[:500]}))
            except Exception as e:
                self.log("clarify_failed", error=str(e))
                return None
        backend = agents.model_for("analyse", o.get("model_gateway"))
        # the world's own clock ("today" in the change), not the real date: the order's virtual time, else the
        # product's latest one
        vnow = o.get("virtual_now") or (self.store.get("vclock", pid) or {}).get("virtual_now")
        reqs, changed, clar, usages, unresolved = discover.analyse_change(mold, text, backend, ask, conv, oid,
                                                                          virtual_now=vnow)
        unconfirmed = []
        if changed and unresolved:
            # asked once and still not sure (or a number nobody stated). The client ordered this change, so the live
            # version is known to be wrong under the new rules; the new one is at most unsure on the named details.
            # It is built and gated, and what stayed unconfirmed is recorded (ledger, mold, release notes) instead
            # of refusing the whole change (refusing cost every later decision in the 2026-12-16 rehearsal).
            unconfirmed = list(unresolved)     # all of them: none may drop silently
            self.log("change_unconfirmed", product_id=pid, order_id=oid, details=unconfirmed)
        if not changed:
            # nothing to build: refuse rather than ship a version that changes nothing (as the template track does)
            self._ledger_usages(pid, oid, run, "analyse", usages, t0, f"no requirement changed; "
                                f"{len(clar)} clarifications; refused")
            raise RuntimeError("the change order changes no requirement, even after asking the client's people; "
                               "nothing was released")
        mold["requirements"] = reqs
        mold.setdefault("changes", []).append({
            "order_id": oid, "text": text, "changed": changed, "clarifications": clar, "unconfirmed": unconfirmed,
            # this change's own source check (the top-level source_audit covers version 1's requirements only):
            # numbers nobody gave are under "unconfirmed", wording nobody said is listed here
            "source_audit": {"unconfirmed_parts": {r["id"]: r["unconfirmed_parts"] for r in reqs
                                                   if r.get("id") in changed and r.get("unconfirmed_parts")}},
            "at": _now()})
        cur = self.live[pid]
        version = str(int(float(cur.split(".")[0])) + 1)
        self.store.put("mold", pid, mold)
        self._save_mold(pid, version, mold)
        self._ledger_usages(pid, oid, run, "analyse", usages, t0, f"changed requirements {changed}; "
                            f"{len(clar)} clarifications"
                            + (f"; applied with unconfirmed: {unconfirmed}" if unconfirmed else ""),
                            version=version)
        old_path = self.store.get("checks_path", pid)
        old_doc = examiner.load(old_path) if old_path and os.path.exists(old_path) else None
        # the examiner writes the change's checks while the coding harness builds it (the build never needs
        # them; the gate does): the change-over is the longer of the two, not their sum
        pool = ThreadPoolExecutor(max_workers=1)
        run_id = o.get("run_id")

        def examine():
            agents.Spend.set_run(run_id)
            return self._write_checks(o, mold, version, focus=changed, old_doc=old_doc, status=False)
        checks = pool.submit(examine)
        pool.shutdown(wait=False)
        changed_txt = "\n".join(f"- **{r['id']}** {r['text']}" for r in reqs if r["id"] in changed)
        body = (f"## Change requested\n\n> {text}\n\n## Requirements changed\n\n{changed_txt}\n\n"
                "A new ticket or request whose virtual time is before the change is served by the previous "
                "version. Every other delivery from the switch on comes to this version, including a later "
                "follow-up about something opened before the change: if the old rule should still apply to it, "
                "store the rule with the record when it is opened.\n\nApply every part of the change exactly as "
                "written. A clarifying question that got no answer is not a \"no\": keep the change's own words. "
                "A value the change states (a limit, a cutoff, a time) beats the same value read from a service, "
                "which may still show the old one. Rules the change does not mention stay as they are.\n\n"
                f"The world runs on its own clock: this change arrived at virtual time {vnow or 'unknown'}. "
                "\"Today\" and \"from now on\" mean that time, never the real date (the machine's clock "
                "is not the world's). Deliveries timed before the change already go to the previous version. "
                "If a rule depends on when something came in (a ticket's created time), compare it with the "
                "change's virtual date above, and never with the real date.\n")
        try:
            release = self._agent_build_gate_deploy(o, ctx, mold, checks, version, "change",
                                                    f"Change order {oid}: {text[:80]}", body, focus=changed,
                                                    old_doc=old_doc)
        except Exception:
            try:
                checks.result()     # let the examiner finish first, so the rollback is not undone behind it
            except Exception:  # noqa: BLE001 - the build's failure is the one reported
                pass
            raise
        # live first (order_status says so at once, held tickets go to the new version now), then the report,
        # which may wait out a slow Sim Hours
        self._release_change_hold(pid, oid)
        self._set(oid, state="live", stage="live", note=f"version {release['version']} live", release=release)
        self.log("change_live", product_id=pid, version=release["version"], changed=changed, track="agent")
        self._report_change_async(o, release, ctx)

    def _report_change_async(self, o, release, ctx=None):
        """report_change_live in the background: a slow Sim Hours (up to ten minutes of retries) must not hold the
        product's next change order in line, and the pending report is stored so a restart sends it again."""
        oid = o["order_id"]
        self.store.put("report_pending", oid, {"release": release})

        def run():
            try:
                c = ctx or self._change_world(o)
                extra = self._report_change_live(c, o, release)
                if extra:
                    cur = self.store.get("order", oid) or {}
                    self._set(oid, note=(cur.get("note") or "") + extra)
            except Exception as e:  # noqa: BLE001 - the version stays live; the failure is recorded
                self.log("report_change_live_failed", order_id=oid, product_id=o.get("product_id"), error=repr(e))
            finally:
                self.store.delete("report_pending", oid)
        threading.Thread(target=run, daemon=True).start()

    def _report_change_live(self, ctx, o, release):
        """Tell the world the change is live. By now the new version is serving, so a refusal must not fail the
        order (that would roll back a version that is live): keep trying (quickly for ten minutes, then once a minute
        up to HARNESS_REPORT_WAIT_S), then record it and carry on."""
        args = {"order_id": o["order_id"], "version": release["version"], "commit_sha": release["commit_sha"]}
        if release.get("endpoints"):
            args["endpoints"] = release["endpoints"]
        err = None
        # a slow Sim Hours (Larkspur attempt 2, 2026-12-18: three timeouts within ten seconds, the change never
        # reported and the change axis scored 0) is waited out, like mark_build_complete
        limit = float(os.environ.get("HARNESS_REPORT_WAIT_S", "7200"))
        t_start = _now()
        waits = iter((0, 5, 10, 20, 30, 45))
        while True:
            # about ten minutes of quick tries, then once a minute until HARNESS_REPORT_WAIT_S (default 2 h): Sim Hours
            # stopped answering for over an hour on 2026-12-18, and a change never reported scores 0
            wait = next(waits, 60)
            if wait and _now() + wait - t_start > limit:
                break
            time.sleep(wait)
            try:
                _check_ok(ctx["factory"].call("report_change_live", args), "report_change_live")
                # a success is a stage too (run 01a28de5's success left no ledger row; only failures were written)
                self.ledger(o.get("product_id"), order_id=o["order_id"], run_id=o.get("run_id"), stage="report",
                            harness="factory", model="none", tokens_in=0, tokens_out=0, cost_usd=0,
                            seconds=round(_now() - t_start, 1), version=release["version"],
                            commit=release["commit_sha"], outcome="report_change_live ok")
                return ""
            except Exception as e:  # noqa: BLE001 - any refusal is recorded below
                err = e
                if "unknown" in str(e).lower() and "order" in str(e).lower():
                    break           # the world does not know this order: asking again changes nothing
                if run_ended_text(e):
                    break           # the run is over: no more calls with its token
        self.log("report_change_live_failed", order_id=o["order_id"], product_id=o.get("product_id"),
                 version=release["version"], error=repr(err), seconds=round(_now() - t_start))
        self.ledger(o.get("product_id"), order_id=o["order_id"], run_id=o.get("run_id"), stage="report",
                    harness="factory", model="none", tokens_in=0, tokens_out=0, cost_usd=0,
                    seconds=round(_now() - t_start, 1),        # the time spent trying (0 in rows before 2026-12-19)
                    version=release["version"], commit=release["commit_sha"],
                    outcome=f"report_change_live refused after retrying ({type(err).__name__}: {str(err)[:200]}); "
                            "the version stays live")
        return f"; report_change_live refused ({type(err).__name__}), version kept live"

    def _agent_gate_record(self, pid, version, attempt, commit, verdict, checks_doc):
        """Full verdict (with the checks' expectations) under examiner/, canary on every line; a summary without
        expected values in runs/gate/."""
        examiner.save(self.root, self._checks_key(pid), version,
                      {"product": pid, "version": version, "commit": commit, **verdict, "canary": checks_doc["canary"]},
                      name=f"gate-v{version}-a{attempt}.json")
        summary = agent_gate.public_summary(verdict)
        self._write_gate_record(pid, version, commit, summary)
        # every attempt, refused ones too, is kept (runs/gate/<product>-v<n>.json holds only the last)
        d = os.path.join(self.root, "runs", "gate", "attempts")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{pid}-v{version}-a{attempt}.json"), "w", encoding="utf-8") as f:
            json.dump({"product": pid, "version": version, "attempt": str(attempt), "commit": commit, **summary},
                      f, indent=1, default=str)

    def deploy_app(self, pid, version, snap, ctx, switch_vnow=None, make_live=True):
        """Load a coded app's snapshot as its own module, health-check it, switch traffic to it (make_live=False:
        load it only, for tickets a restart finds pinned to an older version)."""
        mod = agent_gate.load_app(snap, f"{_slug(pid).replace('-', '_')}_v{version.replace('.', '_')}")
        ok, why = agent_gate.smoke(mod)
        if not ok:
            raise RuntimeError(f"version {version} unhealthy: {why}")
        app = mod.App(version, _GatedWorld(ctx["app"]), ProductStore(self.store, pid),
                      log=lambda ev, **kw: self.log(ev, product_id=pid, version=version, **kw), llm=None)
        self.store.put("release_snap", f"{pid}|{version}", {"snapshot": snap, "policy": None, "track": "agent"})
        with self.lock:
            self.deployments[(pid, version)] = _AgentDesk(app)
            if not make_live:
                return
            old = self.live.get(pid)
            if switch_vnow is not None and old:
                # recorded before the pointer moves, so no ticket from before the change reaches the new version
                self._record_switch(pid, switch_vnow, old, version)
            self.live[pid] = version
        self.store.put("live", pid, {"version": version, "snapshot": snap, "policy": None, "previous": old,
                                     "track": "agent", "switched_at": _now()})
        self.log("switched", product_id=pid, version=version, previous=old, track="agent")

    # ------------------------------------------------------------------ build (product repo)
    def _git(self, repo, *args):
        env = {**os.environ, "GIT_AUTHOR_NAME": "delivery-harness[bot]",
               "GIT_AUTHOR_EMAIL": "delivery-harness@users.noreply.local",
               "GIT_COMMITTER_NAME": "delivery-harness[bot]",
               "GIT_COMMITTER_EMAIL": "delivery-harness@users.noreply.local",
               "GIT_TERMINAL_PROMPT": "0"}           # a remote that wants a password fails instead of hanging
        token = _github_token()
        if token and args and args[0] in ("push", "ls-remote", "fetch"):
            # the project's GitHub bot token, as a header scoped to github.com and passed in the environment
            # (never in the command line, the remote URL or the repository's config)
            import base64
            env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                        "GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic "
                        + base64.b64encode(f"x-access-token:{token}".encode()).decode()})
        net = bool(args) and args[0] in ("push", "ls-remote", "fetch")
        if net:
            # GitHub down or slow must not hold a release: a network git command gets a short time limit
            env.update({"GIT_HTTP_LOW_SPEED_LIMIT": "1000", "GIT_HTTP_LOW_SPEED_TIME": "10"})
        for attempt in range(3):
            p = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True,
                               timeout=float(os.environ.get("HARNESS_GIT_TIMEOUT_S", "30")) if net else None)
            # Windows reports a process that could not start (0xC0000142 when the session is short of desktop heap
            # or logging off) as a huge exit code: that is not git's answer, so try again after a pause
            if p.returncode >= 0xC0000000 and attempt < 2:
                time.sleep(2 + 3 * attempt)
                continue
            break
        if p.returncode:
            raise subprocess.CalledProcessError(p.returncode, ["git", *args], p.stdout, p.stderr)
        return p.stdout.strip()

    def _ensure_local_repo(self, remote, url):
        """A remote that is a local folder (a path, or file://) holds one bare repository per product: create the
        product's if it is missing, so the first push lands. Not when the folder is itself a repository (then the
        push falls back to it, as before)."""
        def path_of(u):
            if u.startswith("file://"):
                return u[len("file://"):]
            return None if "://" in u or re.match(r"^[\w.-]+@[\w.-]+:", u) else u
        base, target = path_of(remote.rstrip("/")), path_of(url)
        if not base or not target or not target.endswith(".git") or os.path.exists(target):
            return
        if os.path.exists(os.path.join(base, "HEAD")) or os.path.exists(os.path.join(base, ".git")):
            return
        try:
            os.makedirs(target, exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", target], capture_output=True, text=True, check=True)
            self.log("local_remote_created", url=target)
        except (OSError, subprocess.CalledProcessError) as e:
            self.log("local_remote_create_failed", url=target, error=str(e)[-200:])

    def _ensure_github_repo(self, url):
        """GitHub does not make a repository on push, and Friday's product name is only known at its order: with
        the bot token set, a missing https://github.com/<owner>/<name>.git is created under the token's account
        (private unless HARNESS_GITHUB_VISIBILITY=public). Any failure is left to the push to report."""
        m = re.match(r"^https://github\.com/([^/]+)/([^/]+?)\.git$", url)
        if m and github_app.enabled() and m.group(1).lower() == github_app.org().lower():
            # the harness's own GitHub App makes the repository in its organisation (public unless
            # HARNESS_GITHUB_VISIBILITY=private)
            t0 = _now()
            r = github_app.ensure_repo(m.group(2), private=os.environ.get("HARNESS_GITHUB_VISIBILITY") == "private")
            self.log("github_repo_ready" if r else "github_unavailable", url=url, seconds=round(_now() - t0, 2),
                     **({} if r else {"error": github_app.last_error()}))
            return
        token = _github_token()
        if not token or not m:
            return
        import urllib.request, urllib.error
        owner, name = m.groups()
        hdr = {"Authorization": f"token {token}", "Accept": "application/vnd.github+json",
               "User-Agent": "delivery-harness"}
        try:
            urllib.request.urlopen(urllib.request.Request(f"https://api.github.com/repos/{owner}/{name}",
                                                          headers=hdr), timeout=20).close()
            return                                  # already there
        except urllib.error.HTTPError as e:
            if e.code != 404:
                return
        except Exception:
            return
        body = json.dumps({"name": name, "auto_init": False,
                           "private": os.environ.get("HARNESS_GITHUB_VISIBILITY", "private") != "public",
                           "description": "Made by the verified delivery harness"}).encode()
        try:
            urllib.request.urlopen(urllib.request.Request("https://api.github.com/user/repos", data=body,
                                                          headers={**hdr, "Content-Type": "application/json"},
                                                          method="POST"), timeout=20).close()
            self.log("github_repo_created", url=url)
        except Exception as e:
            self.log("github_repo_create_failed", url=url, error=str(e)[-200:])

    def _checks_key(self, pid):
        """Folder under examiner/ for a product instance's checks and gate records: the full instance id, so a later
        run of the same client never overwrites an earlier run's checks (Final 3 review, 2026-12-20: every Larkspur
        run wrote to examiner/larkspur-pantry-app/, and the ledger's `checks_file` of the run of record pointed at
        an earlier run's checks, 01a28de5's)."""
        return pid

    def _base(self, pid):
        """Repository name for a product instance: the instance id without its run tag."""
        for _, o in self.store.items("order"):
            if o.get("product_id") == pid and o.get("product_base"):
                return o["product_base"]
        return re.sub(r"-[a-z0-9]{1,10}$", "", pid) if pid.count("-") >= 3 else pid

    def build_version(self, pid, version, mold, run, oid, issue_title, change_text=None, gh=None):
        self.store.put("mold", pid, mold)
        repo = os.path.join(self.root, "products", self._base(pid))
        os.makedirs(repo, exist_ok=True)
        if not os.path.isdir(os.path.join(repo, ".git")):
            self._git(repo, "init", "-q", "-b", "main")
        # issue
        issues = os.path.join(repo, "issues")
        os.makedirs(issues, exist_ok=True)
        n = len([f for f in os.listdir(issues) if f.endswith(".md")]) + 1
        with open(os.path.join(issues, f"{n:03d}.md"), "w", encoding="utf-8") as f:
            f.write(f"# #{n} {issue_title}\n\norder: {oid}\nrun: {run}\nversion: {version}\n\n")
            if change_text:
                f.write(f"## Change requested\n\n{change_text}\n\n")
            f.write("## Policy for this version\n\n```json\n" + json.dumps(mold["policy"], indent=2) + "\n```\n")
        # code from the template + the mold
        dst = os.path.join(repo, "refund_desk")
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.copytree(TEMPLATE, dst, ignore=shutil.ignore_patterns("__pycache__"))
        with open(os.path.join(repo, "mold.json"), "w", encoding="utf-8") as f:
            json.dump(mold, f, indent=2, default=str)
        with open(os.path.join(repo, "policy.json"), "w", encoding="utf-8") as f:
            json.dump(mold["policy"], f, indent=2, default=str)
        with open(os.path.join(repo, "VERSION"), "w") as f:
            f.write(version + "\n")
        readme = os.path.join(repo, "README.md")
        if not os.path.exists(readme):
            with open(readme, "w", encoding="utf-8") as f:
                f.write(f"# {pid}\n\nBuilt by the delivery harness from `mold.json`. The app code is in "
                        f"`refund_desk/`; the policy each version runs is `policy.json`. Issues are in `issues/`.\n")
        self._git(repo, "add", "-A")
        msg = builder.commit_message(version, issue_title, n, oid, run, gh=gh, app_on=github_app.enabled())
        try:
            self._git(repo, "commit", "-q", "-m", msg)
        except subprocess.CalledProcessError:
            self._git(repo, "commit", "-q", "--allow-empty", "-m", msg)
        sha = self._git(repo, "rev-parse", "HEAD")
        return sha, repo

    def _push(self, pid, repo, tag=None):
        """Push the release commit. The remote is a base URL (one repository per product under it) unless it ends
        in .git; if pushing under the base fails, the remote itself is tried as the repository. Each is tried on
        `main`, then (a remote that already has unrelated commits rejects that) on a branch named after the
        product, then on one named after this instance (product id with its run tag). Where it landed is kept for _repo_url. A failure does not stop the release (traffic matters
        more) but is logged as git_push_failed and disclosed in CLAIMS.md."""
        remote = os.environ.get("PRODUCT_GIT_REMOTE_BASE") or os.environ.get("SIMHOURS_GIT_REMOTE")
        if not remote:
            return True
        base = self._base(pid)
        urls = [remote] if remote.endswith(".git") else [remote.rstrip("/") + f"/{base}.git", remote]
        errors = []
        head = self._git(repo, "rev-parse", "HEAD")
        self.__dict__.setdefault("pushed_to", {}).pop(pid, None)
        # the whole push, retries included, fits in HARNESS_PUSH_DEADLINE_S: the release goes ahead without it
        deadline = _now() + float(os.environ.get("HARNESS_PUSH_DEADLINE_S", "60"))
        for round_ in range(3):                   # the whole sequence again after a pause: a remote that was down
            if round_:
                if _now() + 5 * round_ > deadline:
                    break
                time.sleep(5 * round_)
            self._ensure_github_repo(urls[0])     # again each round: creating it can fail on a network blip too
            self._ensure_local_repo(remote, urls[0])
            for url in urls:
                # main, then the product's branch, then this instance's own branch: a repository name is reused by
                # every run of the same client (contract check 12-18: main and the product branch already held an
                # earlier run's commits, so the push failed); the instance id is new each run
                for branch in ("main", base) + ((pid,) if pid != base else ()):
                    for _ in range(2):                # one retry for a transient network error
                        if _now() > deadline:
                            errors.append(f"{url} {branch}: push deadline passed")
                            break
                        try:
                            self._git(repo, "push", "-q", url, f"HEAD:refs/heads/{branch}")
                            # trust the remote, not the exit code: the branch there must now be this commit
                            there = self._git(repo, "ls-remote", url, f"refs/heads/{branch}").split()
                            if not there or there[0] != head:
                                raise RuntimeError(f"pushed, but the remote's {branch} is "
                                                   f"{there[0][:12] if there else 'missing'}, not {head[:12]}")
                            if (url, branch) != (urls[0], "main"):
                                self.log("git_push_fallback", product_id=pid, url=url, branch=branch)
                            self.pushed_to[pid] = (url, branch)
                            if tag:
                                self._push_tag(pid, repo, url, tag)
                            return True
                        except subprocess.CalledProcessError as e:
                            err = ((e.stderr or "") + (e.stdout or ""))[-300:] or str(e)
                        except Exception as e:
                            err = str(e)[-300:]
                        errors.append(f"{url} {branch}: {err}")
                        if "rejected" in err or "non-fast-forward" in err or "fetch first" in err:
                            break                     # retrying the same branch cannot help
        self.log("git_push_failed", product_id=pid, errors=errors[-6:])
        return False

    def _push_tag(self, pid, repo, url, tag):
        """The release tag (`<product id>-v<version>`, on the released commit) beside the commit. Not fatal."""
        try:
            self._git(repo, "tag", "-f", tag, "HEAD")
            self._git(repo, "push", "-q", url, f"refs/tags/{tag}")
            self.log("git_tag_pushed", product_id=pid, tag=tag)
        except Exception as e:      # noqa: BLE001 - the commit is pushed; a missing tag is logged
            self.log("git_tag_push_failed", product_id=pid, tag=tag,
                     error=(getattr(e, "stderr", "") or str(e))[-200:])

    # ------------------------------------------------------------------ GitHub issues (the App)
    def _gh_plan_issue(self, o, pid, version, kind, title, body):
        """With the GitHub App on: the order's (or change's) issue, opened when it is planned, before any code is
        written. One per (product, order); a retry finds the same one. None when the App is off or GitHub cannot
        be reached in time (the build goes on; its commits then name the issue file)."""
        if not github_app.enabled():
            return None
        key = f"{pid}:{o['order_id']}"
        it = self.store.get("gh_issue", key)
        if it:
            return it
        t0 = _now()
        name = self._base(pid)
        if github_app.ensure_repo(name, private=os.environ.get("HARNESS_GITHUB_VISIBILITY") == "private"):
            text = (f"Planned by the delivery harness.\n\n- product: `{pid}`\n- version: {version}\n"
                    f"- kind: {'change order' if kind == 'change' else 'new build'}\n- order: `{o['order_id']}`\n"
                    f"- run: `{o.get('run_id')}`\n\n{str(body or '')[:3000]}\n\nThe harness closes this issue "
                    f"with a comment naming the commit when the release is live; a fallback release leaves it open.")
            it = github_app.open_issue(name, key, f"{'Change' if kind == 'change' else 'Build'} v{version}: "
                                       f"{title}", text)
        if it:
            self.store.put("gh_issue", key, it)
            self.log("github_issue_opened", product_id=pid, order_id=o["order_id"], issue=it,
                     seconds=round(_now() - t0, 2))
        else:
            self.log("github_issue_not_opened", product_id=pid, order_id=o["order_id"],
                     error=github_app.last_error(), seconds=round(_now() - t0, 2))
        return it

    def _gh_release_issue(self, pid, oid, version, commit, run, fallback=None):
        """Release live: comment naming the commit and close the issue; a fallback release only comments and
        leaves it open. Never raises; a failure is logged."""
        it = self.store.get("gh_issue", f"{pid}:{oid}")
        if not it or not github_app.enabled():
            return
        t0 = _now()
        if fallback:
            text = (f"Only a fallback was released: version {version}, commit {commit} (run `{run}`). {fallback} "
                    f"This issue stays open.")
        else:
            text = f"Released and live: version {version}, commit {commit} (run `{run}`)."
        done = github_app.close_issue(self._base(pid), it["number"], text, close=not fallback)
        self.log("github_issue_closed" if done and not fallback else
                 "github_issue_left_open" if done else "github_issue_update_failed",
                 product_id=pid, order_id=oid, issue=it.get("number"), commit=commit,
                 seconds=round(_now() - t0, 2), **({} if done else {"error": github_app.last_error()}))

    def _synthetic_world(self, o):
        """True when the order's world door is not a real https MCP URL (Check contract's synthetic world).
        A change order without a world uses the product's stored one. HARNESS_ALLOW_HTTP_WORLD=1 also admits
        http:// (the local mock rehearsals)."""
        w = o.get("world")
        if not isinstance(w, dict) or not w.get("mcp_url"):
            w = ((self.store.get("world", o.get("product_id") or "") or {}).get("order") or {}).get("world") or {}
        url = str((w or {}).get("mcp_url") or "")
        if not url and o.get("kind") == "change" and o.get("product_id") in self.synthetic:
            return True             # a change to a contract-check product that came without a world
        # the live contract: a real world door is https. Plain http only for local rehearsals that opt in.
        ok = ("https://", "http://") if os.environ.get("HARNESS_ALLOW_HTTP_WORLD") == "1" else ("https://",)
        return bool(url) and not url.startswith(ok)

    def _ledger_release(self, o, release, t0):
        """The `release` stage (mark_build_complete, retries included) in the ledger with its time; rows before
        2026-12-19 have none, the world log holds the call's own time."""
        self.ledger(o.get("product_id"), order_id=o["order_id"], run_id=o.get("run_id"), stage="release",
                    harness="factory", model="none", tokens_in=0, tokens_out=0, cost_usd=0,
                    seconds=round(_now() - t0, 1), version=(release or {}).get("version"),
                    commit=(release or {}).get("commit_sha"), outcome="mark_build_complete ok")

    def _mark_complete(self, fw, oid, release):
        """mark_build_complete with the full release; if the world refuses that shape (an extra or mistyped field),
        again with smaller ones: links kept first (approvals are POSTed to webhook_url), then the bare minimum."""
        rel = dict(release or {})
        if not str(rel.get("repo_url") or "").startswith(("https://", "http://")):
            # a local repository (file://...) is refused by Sim Hours ("check release.repo_url", contract-check run
            # 2026-12-16): left out from the start instead of costing a refused call
            rel.pop("repo_url", None)
        tries = [rel,
                 {k: rel[k] for k in ("product_id", "version", "commit_sha", "webhook_url", "endpoints") if k in rel},
                 {k: rel[k] for k in ("product_id", "version", "commit_sha") if k in rel}]
        last = None
        outage = ("503", "502", "504", "timeout", "timed out", "connection", "gave up after", "permission denied",
                  "temporarily", "unavailable", "urlopen", "oserror", "winerror")
        # The app is already live here: an outage must not fail the order (Sim Hours would wait for a build that
        # never reports; contract-check run 4, 2026-12-16, PermissionError 13 opening the connection). The whole
        # sequence is tried again after a pause, for about ten minutes, before the order fails (Sim Hours'
        # /api/mcp answered 502 and timed out for a while on 2026-12-18; the first round alone took ~80 s).
        t_start, round_ = _now(), -1
        limit = float(os.environ.get("HARNESS_REPORT_WAIT_S", "7200"))
        while True:
            # quick rounds first, then once a minute through a long outage (up to HARNESS_REPORT_WAIT_S, 2 h)
            round_ += 1
            if round_:
                if _now() - t_start > limit:
                    break
                self.log("mark_complete_retry", order_id=oid, round=round_, error=str(last)[:300])
                time.sleep(min(10 * round_, 60))
            for i, r in enumerate(tries):
                if i and r == tries[i - 1]:
                    continue
                try:
                    _check_ok(fw.call("mark_build_complete", {"order_id": oid, "release": r}), "mark_build_complete")
                    if i:
                        self.log("release_reduced", order_id=oid, keys=sorted(r), first_error=str(last)[:300])
                    return r
                except Exception as e:
                    last = e
                    if any(s in str(e).lower() for s in outage):
                        break      # an outage, not the release's shape: the same release again after a pause
            else:
                raise last         # every shape was refused for its content: retrying cannot help
        raise last

    def _release_links(self, pid):
        """webhook_url and endpoints.health for mark_build_complete: where the world POSTs approval.decided and
        refund.settled. The public base is HARNESS_PUBLIC_URL, or else the https host Sim Hours itself reached the
        front door on (the tunnel's name, seen on a verified call). Without either, no links: approvals then come
        only through deliver, as in the brief."""
        base = (os.environ.get("HARNESS_PUBLIC_URL") or getattr(self, "public_base", None) or "").rstrip("/")
        if not base.startswith("https://"):
            return {}
        return {"webhook_url": f"{base}/webhook/{pid}", "endpoints": {"health": f"{base}/health"}}

    def webhook_secret(self, pid):
        w = ((self.store.get("world", pid) or {}).get("order") or {}).get("world") or {}
        return w.get("webhook_secret") if isinstance(w, dict) else None

    def _repo_url(self, pid, repo):
        """The address of the repository the release commit was pushed to (same rule as build_version's push)."""
        base = os.environ.get("PRODUCT_REPO_BASE", "").rstrip("/")
        if base:
            return f"{base}/{self._base(pid)}"
        pushed = self.__dict__.get("pushed_to", {}).get(pid)
        if pushed:                              # where the commit actually landed (checked with ls-remote)
            url, branch = pushed
            url = url[:-4] if url.endswith(".git") else url
            return url if branch == "main" else f"{url}#{branch}"
        # not pushed (no remote, or the push failed): the only place the commit is, the local repository
        return "file://" + repo.replace("\\", "/")

    def snapshot(self, pid, version, repo):
        """Copy the committed product code to deployments/<pid>/<version>/ (what is deployed is what was committed)."""
        dst = os.path.join(self.root, "deployments", pid, f"v{version}")
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        os.makedirs(dst)
        shutil.copytree(os.path.join(repo, "refund_desk"), os.path.join(dst, "refund_desk"))
        shutil.copy(os.path.join(repo, "policy.json"), dst)
        return dst

    # ------------------------------------------------------------------ deploy / traffic
    @staticmethod
    def load_module(snap_dir, version, pid):
        name = f"deployed_{_slug(pid).replace('-', '_')}_v{version.replace('.', '_')}_{next(_MODULE_SEQ)}"
        pkg_dir = os.path.join(snap_dir, "refund_desk")
        spec = importlib.util.spec_from_file_location(name, os.path.join(pkg_dir, "__init__.py"),
                                                      submodule_search_locations=[pkg_dir])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod

    def deploy_version(self, pid, version, snap, policy, ctx, switch_vnow=None, make_live=True):
        mod = self.load_module(snap, version, pid)
        desk = mod.RefundDesk(version, mod.Policy.from_dict(policy), ctx["app"],
                              ProductStore(self.store, pid), llm=ctx.get("desk_llm"),
                              log=lambda ev, **kw: self.log(ev, product_id=pid, version=version, **kw),
                              product_id=pid)
        # health: the new version must decide a known case correctly before it gets traffic
        ok, why = gate.health_check(mod, policy)
        if not ok:
            raise RuntimeError(f"version {version} unhealthy: {why}")
        self.store.put("release_snap", f"{pid}|{version}", {"snapshot": snap, "policy": policy, "track": "template"})
        with self.lock:
            self.deployments[(pid, version)] = desk
            if not make_live:
                return
            old = self.live.get(pid)
            if switch_vnow is not None and old:
                # recorded before the pointer moves, so no ticket from before the change reaches the new version
                self._record_switch(pid, switch_vnow, old, version)
            self.live[pid] = version            # the switch: atomic pointer swap; old stays loaded
        self.store.put("live", pid, {"version": version, "snapshot": snap, "policy": policy, "previous": old,
                                     "switched_at": _now(), "track": "template"})
        self.log("switched", product_id=pid, version=version, previous=old)

    def deliver(self, args):
        pid = args.get("product_id")
        rid = str(args.get("request_id") or "")
        if not pid and len(self.live) == 1:
            pid = next(iter(self.live))          # only when the caller named no product at all
        if not rid:
            return {"request_id": rid, "status": "rejected", "served_by_version": None, "summary": "no request_id"}
        key = f"{pid}:{rid}"
        vn = args.get("virtual_now")
        if pid and vn not in (None, "") and _vdate(str(vn)):
            try:      # the product's latest virtual time (a change order without virtual_now starts there)
                cur = (self.store.get("vclock", str(pid)) or {}).get("virtual_now")
                if not cur or not _vbefore(vn, cur):
                    self.store.put("vclock", str(pid), {"virtual_now": vn})
            except Exception:
                pass
        # the contract: the same request_id twice returns the first result and changes nothing. The first
        # answer is kept apart from the final outcome a background retry may reach later ("delivery").
        first = self.store.get("answer", key) or self.store.get("delivery", key)
        if first:
            self._record_delivery(pid, args, first, 0, replay=True)
            return first
        known = pid in self.live or any(o.get("product_id") == pid for _, o in self.store.items("order"))
        if not known:
            # kept like any first answer: the same request id later gets the same answer (contract)
            new, out = self.store.put_if_absent("answer", key, {"request_id": rid, "status": "rejected",
                                                                "served_by_version": None,
                                                                "summary": f"unknown product {pid!r}"})
            if new:
                self._record_delivery(pid, args, out, 0)
            return out
        if pid in self.synthetic and pid not in self.live:
            new, out = self.store.put_if_absent("answer", key, {
                "request_id": rid, "status": "handled", "served_by_version": None,
                "summary": "synthetic world (Sim Hours Check contract): delivery acknowledged, no world calls"})
            if new:
                self._record_delivery(pid, args, out, 0)
            return out
        if pid not in self.live:
            # not live yet: wait briefly (the order may be finishing its release)
            for _ in range(20):
                time.sleep(0.5)
                if pid in self.live:
                    break
            if pid not in self.live and self._building(pid):
                # the first version is still being built (an approval sent before launch, 2026-12-19 blind test):
                # never a final "rejected" that a re-send would repeat. Kept and served once it is live.
                out = {"request_id": rid, "status": "deferred", "served_by_version": None,
                       "summary": "the product is being released; this request will be handled once it is live"}
                self.store.put("unfinished", key, {"pid": pid, "args": args, "at": _now()})
                self._retry_later(pid, key, args)
                _, out = self.store.put_if_absent("answer", key, out)
                self._record_delivery(pid, args, out, 0)
                return out
            if pid not in self.live:
                new, out = self.store.put_if_absent("answer", key, {"request_id": rid, "status": "rejected",
                                                                    "served_by_version": None,
                                                                    "summary": f"product {pid} is not live"})
                if new:
                    self._record_delivery(pid, args, out, 0)
                return out
        t_in = _now()
        budget = self._budget(args)
        kind = str(args.get("kind") or "").lower()
        coded = (self.store.get("live", pid) or {}).get("track") == "agent"
        # approvals go to the live version, which pays the plan the asking version stored. Scheduled jobs on the
        # template track run on the live version
        # (it switches in seconds); on a coded app a job timed after a change still being built waits for it too,
        # so a nightly run after the change is not done under the old rules
        if not kind.startswith("approval") and (coded or not kind.startswith("schedule")):
            # a change order is being built: new tickets follow the new policy, so wait for the switch
            # (a ticket opened before the change order, by its virtual time, is served at once by the live version)
            waited = 0.0
            # only a change already in force at the request's virtual time holds it: a ticket opened before every
            # change still being built is served by today's routing, and one opened between two queued changes
            # waits for the first only
            while self._holding_change(pid, args) and not self._pinned(pid, args) and not coded \
                    and waited < min(30.0, budget * 0.6):
                time.sleep(0.2)
                waited += 0.2
            if self._holding_change(pid, args) and not self._pinned(pid, args):
                # a coding harness takes minutes to apply a change (and a template change that outlasts the wait
                # above): hold the new request (answer "deferred") and serve it from the background once the new
                # version is live, never under the old rules
                out = {"request_id": rid, "status": "deferred", "served_by_version": None,
                       "summary": "a change order is being applied; this request will be handled under it"}
                # stored before the answer: a restart while the change builds still serves it (_restore)
                self.store.put("unfinished", key, {"pid": pid, "args": args, "at": _now()})
                self._retry_later(pid, key, args)
                _, out = self.store.put_if_absent("answer", key, out)
                self._record_delivery(pid, args, out, _now() - t_in)
                return out
        with self.lock:
            # look again under the lock: a call with the same request id may have finished since the check above
            # (it stores its answer before it leaves `inflight`), and that answer is the one to give
            cached = self.store.get("answer", key) or self.store.get("delivery", key)
            fut = None if cached else self.inflight.get(key)
            joined = fut is not None
            if not cached and fut is None:
                version = self._version_for(pid, args, kind)
                desk = self.deployments[(pid, version)]
                fut = self.pool.submit(self._serve, desk, version, args)
                fut.version = version
                self.inflight[key] = fut
        if cached:
            self._record_delivery(pid, args, cached, 0, replay=True)
            return cached
        timed_out = False
        try:
            res = fut.result(timeout=max(3.0, budget - (_now() - t_in)))
        except FutTimeout:
            # answer within the deadline; the work finishes in the background. A re-send of this request id
            # joins the same running work (it stays in `inflight`) instead of starting it again.
            timed_out = True
            res = {"status": "deferred", "summary": "still working; will finish in the background"}
            fut.add_done_callback(lambda f, p=pid, k=key, a=args, v=fut.version: self._late_finish(p, k, a, v, f))
        except Exception as e:
            res = {"status": "deferred", "retry": True, "summary": f"error: {e}"[:300]}
        out = {"request_id": rid, "status": res.get("status", "handled"), "served_by_version": fut.version,
               "summary": res.get("summary", "")[:500]}
        if res.get("retry") or timed_out:
            # not final yet: answer "deferred" now and finish in the background (the outcome is recorded as
            # "delivery" when it comes); a re-send of this request id gets this first answer again. Kept in the
            # store too, so a restart picks the work up again instead of losing it (_restore)
            self.store.put("unfinished", key, {"pid": pid, "args": args, "at": _now()})
            if res.get("retry"):
                self._retry_later(pid, key, args)
            _, first = self.store.put_if_absent("answer", key, out)
        else:
            _, first = self.store.put_if_absent("delivery", key, out)
            _, first = self.store.put_if_absent("answer", key, first)
        if not timed_out:
            with self.lock:
                self.inflight.pop(key, None)
        # a second call that joined the first one's running work is a repeat, not a second delivery
        self._record_delivery(pid, args, first, _now() - t_in, replay=joined)
        return first

    def _world_down(self, pid):
        """Is the run's world not answering the app's token? (cached for 20 s: many tickets ask at once)"""
        ctx = self.worlds.get(pid) or {}
        client = ctx.get("app")
        if client is None or not hasattr(client, "reachable"):
            return False
        cache = self.__dict__.setdefault("_down_cache", {})
        hit = cache.get(pid)
        if hit and _now() - hit[0] < 20:
            return hit[1]
        down = not client.reachable()
        cache[pid] = (_now(), down)
        if down:
            self.log("world_unreachable", product_id=pid)
        return down

    def _building(self, pid):
        """Is an order for this product still running (not live, not failed)?"""
        return any(o.get("product_id") == pid and o.get("state") not in ("live", "failed")
                   for _, o in self.store.items("order"))

    def _holding_change(self, pid, args):
        """Is a change order that is in force at this request's virtual time still being built?"""
        return any(not _vbefore(args.get("virtual_now"), c.get("virtual_now"))
                   for c in list(self.pending_change.get(pid) or []))

    def _version_for(self, pid, args, kind):
        """The live version, except that a NEW ticket whose virtual time is strictly before the change order's
        virtual time was opened under the old rules and is served by the old version (kept loaded)."""
        version = self.live[pid]
        # approvals and scheduled work run on the live version (an approval pays the plan the asking version stored).
        # Any other event (a new ticket, a rental returned, ...) is routed by its virtual time.
        if "approval" in kind or kind.startswith("schedule"):
            return version
        # a ticket already decided by a version stays with it: a re-send or a follow-up after the switch gets the
        # same rules even though live Sim Hours sends it with a later virtual time
        pinned = self._pinned(pid, args)
        if pinned:
            return pinned
        # walk back through the switches, newest first: an event from before change order 1 that arrives
        # after v3 is live goes to v1, one from between the two change orders to v2
        for sw in reversed(self.store.get("switches", pid) or []):
            if sw.get("to_version") != version:
                break
            if _vbefore(args.get("virtual_now"), sw.get("virtual_now")) and (pid, sw.get("from_version")) in self.deployments:
                version = sw["from_version"]
            else:
                break
        return version

    SUBJECT_KEYS = ("ticket_id", "case_id", "booking_id", "reservation_id", "rental_id", "loan_id", "claim_id",
                    "subject_id")

    def _subject(self, args):
        """What a delivery is about (its ticket, booking, ...), from the payload's first id field that names one
        thing a customer asked about. Orders and customers are not subjects: a new ticket on an old order is new."""
        p = args.get("payload") if isinstance(args.get("payload"), dict) else {}
        for k in self.SUBJECT_KEYS:
            if p.get(k) not in (None, ""):
                return f"{k}:{p[k]}"
        return None

    def _pinned(self, pid, args):
        """The version that first decided this delivery's subject, if it is still loaded."""
        kind = str(args.get("kind") or "").lower()
        if "approval" in kind or kind.startswith("schedule"):
            return None
        subj = self._subject(args)
        if not subj:
            return None
        v = self.store.get("subject_version", f"{pid}|{subj}")
        return v if v and (pid, v) in self.deployments else None

    def _record_switch(self, pid, virtual_now, from_version, to_version):
        with self.lock:
            hist = list(self.store.get("switches", pid) or [])
            hist.append({"virtual_now": virtual_now, "from_version": from_version, "to_version": to_version})
            self.store.put("switches", pid, hist)

    def _budget(self, args):
        """Seconds we may take to answer one delivery, everything included: 80% of the delivery's deadline
        when it states one, else DELIVER_BUDGET_S."""
        dl = _deadline_seconds(args, deep=False) or self.store.get("deadline", str(args.get("product_id") or ""))
        return min(self.deliver_budget, 0.8 * float(dl)) if dl else self.deliver_budget

    def _serve(self, desk, version, args):
        return desk.handle({"request_id": args.get("request_id"), "kind": args.get("kind"),
                            "virtual_now": args.get("virtual_now"), "payload": args.get("payload") or {},
                            "_final_attempt": bool(args.get("_final_attempt"))})

    RETRY_DELAYS = (10, 20, 40, 80, 160)

    def _retry_later(self, pid, key, args, started=None):
        """Finish a delivery that hit a service outage. The last attempt hands the ticket to a person. `started`
        is when the delivery was first held (a restart passes the stored time, so the hold limit is not reset)."""
        with self.lock:
            if key in self.retrying:
                return
            self.retrying.add(key)

        try:
            started = float(started) if started else _now()
        except (TypeError, ValueError):
            started = _now()

        def run():
            try:
                delays = list(self.RETRY_DELAYS)
                i = 0
                outage = False
                tried = None
                while i < len(delays):
                    k = str(args.get("kind") or "").lower()
                    coded = (self.store.get("live", pid) or {}).get("track") == "agent"
                    held = ("approval" not in k and (coded or not k.startswith("schedule")) and
                            self._holding_change(pid, args) and not self._pinned(pid, args)) or pid not in self.live
                    # waiting for a change: look again every 2 s, so it is served as soon as the new version takes
                    # over (Larkspur attempt 2: held tickets slept 10-160 s after v2 was already live)
                    time.sleep(2 if held else (float(os.environ.get("HARNESS_OUTAGE_POLL_S", "30")) if outage else delays[i]))
                    if self.store.get("delivery", key):
                        return                     # a re-send already finished it
                    if pid not in self.live:
                        # the first version is not live yet: wait for it (up to HARNESS_LIVE_WAIT_S, default 2 h)
                        if self._building(pid) and \
                                _now() - started < float(os.environ.get("HARNESS_LIVE_WAIT_S", "7200")):
                            continue
                        self.log("delivery_gave_up", key=key, reason="product never went live")
                        return
                    if "approval" not in k and (coded or not k.startswith("schedule")) and \
                            self._holding_change(pid, args) and not self._pinned(pid, args):
                        # still building the change: wait, do not use up an attempt. After HARNESS_CHANGE_HOLD_S
                        # (default 15 min; the rehearsed change-overs took 3 to 6) it is served by the live version
                        # rather than left undecided when the run closes
                        if _now() - started < float(os.environ.get("HARNESS_CHANGE_HOLD_S", "900")):
                            continue
                        self.log("change_hold_expired", key=key, product_id=pid)
                    i += 1
                    # same routing as the first attempt: a ticket opened before the change stays on the old
                    # version even if the switch happened while it waited
                    version = self._version_for(pid, args, str(args.get("kind") or "").lower())
                    desk = self.deployments.get((pid, version))
                    if desk is None:
                        version = self.live.get(pid)
                        desk = self.deployments.get((pid, version))
                    if desk is None:
                        continue
                    a = dict(args, _final_attempt=(i == len(delays)))
                    tried = version                # the version that made the last attempt (for a give-up record)
                    try:
                        res = self._serve(desk, version, a)
                    except Exception as e:
                        res = {"status": "deferred", "retry": True, "summary": str(e)[:300]}
                    self.log("delivery_retry", key=key, attempt=i, version=version, result=res)
                    outage = False
                    if res.get("retry") and self._world_down(pid) and \
                            _now() - started < float(os.environ.get("HARNESS_OUTAGE_WAIT_S", "14400")):
                        # the world itself is not answering (not this ticket's problem): the attempt does not count,
                        # and no ticket is handed to a person because of an outage. Tried again every 30 s until it
                        # answers (up to HARNESS_OUTAGE_WAIT_S, default 4 h), so the ticket is done once it is back
                        outage = True
                        i -= 1
                        self.log("world_outage_wait", key=key, product_id=pid)
                        continue
                    if not res.get("retry"):
                        out = {"request_id": str(args.get("request_id")), "status": res.get("status", "handled"),
                               "served_by_version": version, "summary": res.get("summary", "")[:500]}
                        self.store.put_if_absent("delivery", key, out)
                        self.store.delete("unfinished", key)
                        self._record_delivery(pid, args, out, 0)
                        return
                # every attempt failed (only a coded app gets here: the Halden desk hands the ticket to a person
                # on its final attempt). Keep the failure visible instead of dropping the request silently.
                self.log("delivery_gave_up", key=key, attempts=len(delays))
                # given up is finished for the harness: a restart must not start the retries again (row grading by
                # Gemini Helium 2026-12-20: the key stayed under "unfinished" and _restore queued it once more)
                self.store.delete("unfinished", key)
                self._record_delivery(pid, args, {"request_id": str(args.get("request_id")), "status": "deferred",
                                                  "served_by_version": tried or self.live.get(pid),
                                                  "summary": "gave up after retries; see harness log"}, 0)
            finally:
                with self.lock:
                    self.retrying.discard(key)

        threading.Thread(target=run, daemon=True).start()

    def _late_finish(self, pid, key, args, version, fut):
        """Work that outlived the delivery deadline has finished: keep its real answer, or retry it."""
        try:
            res = fut.result()
        except Exception as e:
            res = {"status": "deferred", "retry": True, "summary": str(e)[:300]}
        with self.lock:
            self.inflight.pop(key, None)
        self.log("late_finish", key=key, version=version, result=res)
        if res.get("retry"):
            self._retry_later(pid, key, args)
            return
        out = {"request_id": str(args.get("request_id")), "status": res.get("status", "handled"),
               "served_by_version": version, "summary": res.get("summary", "")[:500]}
        self.store.put_if_absent("delivery", key, out)
        self.store.delete("unfinished", key)
        self._record_delivery(pid, args, out, 0)

    def _record_delivery(self, pid, args, out, secs, replay=False):
        run = (self.worlds.get(pid) or {}).get("run_id", "run")
        rec = {"ts": _now(), "run_id": run, "product_id": pid, "request_id": out["request_id"],
               "kind": args.get("kind"), "virtual_now": args.get("virtual_now"), "status": out["status"],
               "served_by_version": out["served_by_version"], "summary": out["summary"], "seconds": round(secs, 3)}
        pl = args.get("payload")
        if isinstance(pl, dict) and not replay:
            # what the delivery asked for, so a decision can be checked afterwards (Larkspur attempt 5 filed the
            # packing report for the week its payload named, and the payload was not on file); anything that looks
            # like a credential is left out
            safe = {k: v for k, v in pl.items() if not re.search(r"token|secret|key|password|auth", str(k), re.I)}
            txt = json.dumps(safe, default=str)
            rec["payload"] = safe if len(txt) <= 800 else {"clipped": txt[:800]}
        if replay:
            rec["replay"] = True        # the same request id again: answered with the first result
        elif out.get("served_by_version") is not None:
            subj = self._subject(args)
            kind = str(args.get("kind") or "").lower()
            if subj and "approval" not in kind and not kind.startswith("schedule"):
                self.store.put_if_absent("subject_version", f"{pid}|{subj}", str(out["served_by_version"]))
        with _APPEND_LOCK, open(os.path.join(self.root, "deliveries", f"{run}.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    # ------------------------------------------------------------------ records
    def _write_gate_record(self, pid, version, commit, verdict):
        d = os.path.join(self.root, "runs", "gate")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{pid}-v{version}.json"), "w", encoding="utf-8") as f:
            json.dump({"product": pid, "version": version, "commit": commit, **verdict}, f, indent=1, default=str)

    def _record_release(self, pid, version, commit, run, oid):
        path = os.path.join(self.root, "RELEASES.md")
        with _APPEND_LOCK:
            self._append_release(path, pid, version, commit, run, oid)

    def _append_release(self, path, pid, version, commit, run, oid):
        new = not os.path.exists(path)
        with open(path, "a", encoding="utf-8") as f:
            if new:
                f.write("# Releases\n\nWritten by the harness at each release.\n\n"
                        "| product | version | commit | time (UTC) | Sim Hours run | order |\n|---|---|---|---|---|---|\n")
            f.write(f"| {pid} | {version} | {commit} | {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} "
                    f"| {run} | {oid} |\n")

    def _restore(self):
        """After a restart, bring back the live version of each product (idempotency state is in SQLite), then
        finish the deliveries that were still being worked on when the process stopped."""
        self._restore_live()
        self._restore_changes()
        for key, rec in list(self.store.items("unfinished")):
            try:
                if self.store.get("delivery", key) or not isinstance(rec, dict) or \
                        (rec.get("pid") not in self.live and not self._building(rec.get("pid"))):
                    self.store.delete("unfinished", key)
                    continue
                self.log("resumed_delivery", key=key)
                # the time it was first held: HARNESS_CHANGE_HOLD_S counts from then, not from the restart
                self._retry_later(rec["pid"], key, rec.get("args") or {}, started=rec.get("at"))
            except Exception as e:  # noqa: BLE001 - one bad record must not stop the others
                self.log("resume_failed", key=key, error=str(e)[:300])

    def _restore_changes(self):
        """Change orders a restart interrupted: tickets keep waiting for them (pending_change lives in memory),
        the build starts again from its savepoint, and a report to Sim Hours still owed is sent again."""
        orders = sorted((o for _, o in self.store.items("order")
                         if o.get("kind") == "change" and o.get("state") not in ("live", "failed")),
                        key=lambda o: o.get("received_at") or 0)
        for o in orders:
            oid, pid = o["order_id"], o.get("product_id")
            try:
                if pid in self.synthetic:
                    continue
                saved = self.store.get("change_savepoint", oid)
                if saved and self.live.get(pid) != saved.get("live"):
                    # it had already switched when the process stopped
                    self._set(oid, state="live", stage="live", note=f"version {self.live.get(pid)} live")
                    self.store.delete("change_savepoint", oid)
                    self.log("change_restored_live", order_id=oid, product_id=pid, version=self.live.get(pid))
                    # its report to Sim Hours was never started (it is stored only after the order is marked live):
                    # owe it now, with the commit from the ledger's deploy row (row grading by GPT 6.2 Sol,
                    # 2026-12-20: a stop in that window lost the change-live report)
                    rel = None if self.store.get("report_pending", oid) else self._deployed_release(pid, self.live.get(pid))
                    if rel:
                        self.store.put("report_pending", oid, {"release": rel})
                    elif not self.store.get("report_pending", oid):
                        self.log("change_report_unsendable", order_id=oid, product_id=pid,
                                 reason="no ledger deploy row for the live version")
                    continue
                if saved:
                    self._rollback_change(o, saved)
                self._set(oid, state="queued", stage="queued", note="accepted (restarted after a harness restart)")
                with self.lock:
                    self.pending_change.setdefault(pid, []).append(
                        {"order_id": oid, "since": _now(), "virtual_now": o.get("virtual_now")})
                    for q in self._order_queues_for(o):
                        q.take_place(oid)
                self.log("change_resumed", order_id=oid, product_id=pid)
                threading.Thread(target=self._run_order, args=(oid,), daemon=True).start()
            except Exception as e:  # noqa: BLE001 - one bad order must not stop the others
                self.log("change_resume_failed", order_id=oid, error=repr(e))
        for oid, rec in list(self.store.items("report_pending")):
            o = self.store.get("order", oid)
            if o and isinstance(rec, dict) and rec.get("release"):
                self.log("report_resumed", order_id=oid)
                self._report_change_async(o, rec["release"])
            else:
                self.store.delete("report_pending", oid)

    def _deployed_release(self, pid, version):
        """A deployed version's release (version and commit) from the ledger's last deploy row for it."""
        row = None
        try:
            with open(os.path.join(self.root, "ledger", f"{pid}.jsonl"), encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if r.get("stage") == "deploy" and str(r.get("version")) == str(version) and r.get("commit"):
                        row = r
        except OSError:
            return None
        return {"product_id": pid, "version": str(version), "commit_sha": row["commit"]} if row else None

    def _restore_live(self):
        for pid, live in self.store.items("live"):
            try:
                w = (self.store.get("world", pid) or {}).get("order")
                if not w:
                    continue
                ctx = self._world({**w, "product_id": pid})
                # older versions first (loaded, not live): a ticket from before a change, or one already decided
                # by an older version, is still served by it after a restart (2026-12-19 blind test: a pre-change
                # ticket went to v2 because v1 was not loaded)
                olds = {str(sw.get("from_version")) for sw in self.store.get("switches", pid) or []}
                olds |= {str(v) for k, v in self.store.items("subject_version") if str(k).startswith(f"{pid}|")}
                olds.discard(str(live["version"]))
                for v in sorted(olds, key=lambda x: float(x) if x.replace(".", "", 1).isdigit() else 0):
                    rs = self.store.get("release_snap", f"{pid}|{v}")
                    if not rs:
                        self.log("restore_old_missing", product_id=pid, version=v)
                        continue
                    try:
                        if rs.get("track") == "agent":
                            self.deploy_app(pid, v, rs["snapshot"], ctx, make_live=False)
                        else:
                            self.deploy_version(pid, v, rs["snapshot"], rs["policy"], ctx, make_live=False)
                        self.log("restored_old", product_id=pid, version=v)
                    except Exception as e:  # noqa: BLE001
                        self.log("restore_old_failed", product_id=pid, version=v, error=str(e)[:300])
                if live.get("track") == "agent":
                    self.deploy_app(pid, live["version"], live["snapshot"], ctx)
                else:
                    self.deploy_version(pid, live["version"], live["snapshot"], live["policy"], ctx)
                self.log("restored", product_id=pid, version=live["version"])
            except Exception as e:
                self.log("restore_failed", product_id=pid, error=str(e))


class _GatedWorld:
    """The world as a coded app's gate showed it: a write that fails reaches the app at once. The client's own
    retry rule ("retry a refund once, then hand off") is then the only retry; the adapter does not retry writes
    underneath it, where the app's attempt count cannot see them. Reads are still retried by the adapter."""

    def __init__(self, client):
        self._client = client

    def call(self, tool, args=None, **kw):
        from .scripted_world import guess_kind
        if guess_kind(str(tool)) == "write":
            kw["retry"] = False
        return self._client.call(tool, args, **kw)

    def __getattr__(self, name):
        return getattr(self._client, name)


class _AgentDesk:
    """Adapter between the traffic path and a coded app: drops harness-only fields, normalises the answer.
    A temporary outage raised by the app propagates, so deliver() answers "deferred" and retries it."""

    def __init__(self, app):
        self.app = app

    def handle(self, d):
        res = self.app.handle({k: v for k, v in d.items() if not k.startswith("_")})
        if not isinstance(res, dict):
            res = {"status": "handled", "summary": str(res)}
        st = res.get("status") if res.get("status") in ("handled", "deferred", "rejected") else "handled"
        return {"status": st, "summary": str(res.get("summary", ""))[:500]}
