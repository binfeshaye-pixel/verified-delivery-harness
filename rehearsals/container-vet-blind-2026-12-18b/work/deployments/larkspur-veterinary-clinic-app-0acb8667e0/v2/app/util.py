import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from . import config


class Transient(Exception):
    """Temporary outage: propagate so the harness re-sends the delivery."""


def is_transient(text):
    t = str(text).lower()
    return any(k in t for k in ("503", "temporarily", "timeout", "service_unavailable"))


def unwrap(res):
    """Return (response, error) from any envelope shape the world uses."""
    if isinstance(res, str):
        try:
            res = json.loads(res)
        except ValueError:
            return {"text": res}, None
    if not isinstance(res, (dict, list)):
        return {}, "bad_answer"
    if isinstance(res, list):
        return res, None
    d = res
    inner = d["data"] if isinstance(d.get("data"), dict) else d
    resp = inner.get("response", inner) if "response" in inner else inner
    err = None
    if d.get("ok") is False:
        err = d.get("error") or "error"
    elif isinstance(d.get("error"), (str, dict)) and d.get("error"):
        err = d["error"]
    if inner.get("status") == "error":
        e = resp.get("error") if isinstance(resp, dict) else None
        err = e or inner.get("error") or err or "error"
    elif isinstance(resp, dict) and isinstance(resp.get("error"), str) and resp["error"]:
        err = resp["error"]
    if isinstance(err, dict):
        err = err.get("code") or err.get("message") or json.dumps(err)
    return resp, (str(err) if err else None)


def field(rec, resp, name, default=None):
    for src in (rec, resp):
        if isinstance(src, dict):
            v = src.get(name)
            if v not in (None, ""):
                return v
    return default


def parse_dt(s):
    if not s:
        return None
    s = str(s).strip().replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=clinic_tz())
    return d


def clinic_tz():
    return timezone(timedelta(hours=config.CLINIC_UTC_OFFSET_HOURS))


def cents(v):
    try:
        return int(Decimal(str(v)).to_integral_value(ROUND_HALF_UP))
    except Exception:
        return 0


def pct(amount, percent):
    return int((Decimal(amount) * Decimal(percent) / Decimal(100)).quantize(Decimal(1), ROUND_HALF_UP))


def money(c):
    return "$" + str((Decimal(int(c)) / Decimal(100)).quantize(Decimal("0.01")))


def truthy(v):
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "1", "y")
    return bool(v)


def needs_person(text):
    t = (text or "").lower()
    return any(re.search(k, t) for k in config.HANDOFF_KEYWORDS)


def ids_in(resp):
    """Booking ids out of a bookings_find / bookings_list answer."""
    items = resp
    if isinstance(resp, dict):
        for k in ("bookings", "booking_ids", "ids", "results", "result", "items"):
            if k in resp:
                items = resp[k]
                break
        else:
            items = resp if all(isinstance(v, dict) for v in resp.values()) and resp else []
    out = []
    if isinstance(items, dict):
        for k, v in items.items():
            out.append((str(v.get("id") or k) if isinstance(v, dict) else str(k), v if isinstance(v, dict) else None))
    elif isinstance(items, list):
        for v in items:
            if isinstance(v, dict):
                out.append((str(v.get("id") or v.get("booking_id")), v))
            else:
                out.append((str(v), None))
    return out
