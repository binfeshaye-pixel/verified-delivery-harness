"""Helpers: unwrapping world answers, money, time."""
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from . import config

TRANSIENT_MARKS = ("503", "temporarily", "timeout", "service_unavailable", "unavailable")


class Transient(Exception):
    """A temporary outage: let it propagate so the harness re-sends the delivery."""


def is_transient(text):
    t = str(text or "").lower()
    return any(m in t for m in TRANSIENT_MARKS)


def _err_text(e):
    if isinstance(e, dict):
        return " ".join(str(e.get(k)) for k in ("error", "code", "message") if e.get(k))
    return str(e)


def unwrap(res):
    """Return (ok, response_dict, error_text) for any shape of world answer."""
    if isinstance(res, str):
        try:
            res = json.loads(res)
        except ValueError:
            return True, {"value": res}, None
    if isinstance(res, list):
        return True, {"value": res}, None
    if not isinstance(res, dict):
        return True, {}, None
    err = None
    if res.get("ok") is False:
        err = _err_text(res.get("error")) or "error"
    elif res.get("error"):
        err = _err_text(res["error"])
    data = res.get("data") if isinstance(res.get("data"), dict) else res
    resp = data.get("response") if isinstance(data.get("response"), (dict, list)) else None
    if resp is None:
        resp = {k: v for k, v in data.items() if k not in ("status", "tool", "replayed")} if data is not res else dict(res)
    if isinstance(resp, list):
        resp = {"value": resp}
    if data.get("status") == "error" and not err:
        err = _err_text(resp.get("error")) or "error"
        if resp.get("message"):
            err += " " + str(resp["message"])
    elif resp.get("error") and not err:
        err = _err_text(resp["error"])
        if resp.get("message"):
            err += " " + str(resp["message"])
    return err is None, resp, err


def pick(rec, resp, name):
    v = rec.get(name) if isinstance(rec, dict) else None
    if v in (None, "", [], {}):
        v = resp.get(name) if isinstance(resp, dict) else None
    return v


def to_cents(v):
    try:
        return int(Decimal(str(v)).to_integral_value(rounding=ROUND_HALF_UP))
    except Exception:
        return 0


def pct_of(cents, pct):
    return int((Decimal(cents) * Decimal(pct) / Decimal(100)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def dollars(cents):
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return "%s$%d.%02d" % (sign, cents // 100, cents % 100)


def eastern():
    return timezone(timedelta(hours=config.EASTERN_OFFSET_HOURS))


def parse_ts(s):
    if not s:
        return None
    try:
        t = str(s).strip().replace("Z", "+00:00").replace("z", "+00:00")
        d = datetime.fromisoformat(t)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=eastern())
    return d


def truthy(v):
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "1", "y")
    return bool(v)


def clock_text(d):
    d = d.astimezone(eastern())
    h = d.hour % 12 or 12
    return "%d:%02d %s" % (h, d.minute, "AM" if d.hour < 12 else "PM")
