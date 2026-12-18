import datetime as dt
import hashlib
import hmac
import json
import re
from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")


def _last_sunday(year, month):
    d = dt.date(year, month + 1, 1) - dt.timedelta(days=1) if month < 12 else dt.date(year, 12, 31)
    return d - dt.timedelta(days=(d.weekday() + 1) % 7)


def to_dublin(moment):
    """Aware/naive-UTC datetime -> naive Irish local datetime (GMT/IST by the EU rule)."""
    if moment.tzinfo is not None:
        moment = moment.astimezone(dt.timezone.utc).replace(tzinfo=None)
    y = moment.year
    start = dt.datetime.combine(_last_sunday(y, 3), dt.time(1))
    end = dt.datetime.combine(_last_sunday(y, 10), dt.time(1))
    return moment + dt.timedelta(hours=1) if start <= moment < end else moment


def parse_dt(text):
    if not text:
        return None
    try:
        return dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def local_now(value):
    d = parse_dt(value)
    if d is None:
        d = dt.datetime.now(dt.timezone.utc)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return to_dublin(d)


def parse_date(value):
    d = parse_dt(value)
    return d.date() if d else None


def cents(value):
    """Decimal euros -> int cents."""
    return int((Decimal(str(value)) * 100).quantize(Decimal(1), ROUND_HALF_UP))


def money_cents(rec, base="price"):
    """Read an amount from a record: <base>_cents (int cents) or <base> (euros)."""
    if rec.get(base + "_cents") is not None:
        return int(Decimal(str(rec[base + "_cents"])))
    if rec.get(base) is not None:
        return cents(rec[base])
    return None


_AMOUNT = re.compile(r"(?<![\d.,])(?:[$€£]\s*)?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?(?!\d)")


def parse_amounts(text):
    """Amounts as people write them; trailing sentence punctuation is not part of the number."""
    out = []
    for m in _AMOUNT.finditer(text or ""):
        out.append((Decimal(m.group(1).replace(",", "") + "." + (m.group(2) or "0"))).quantize(CENT))
    return sorted(set(out))


def sign(secret, body):
    return hmac.new(secret.encode(), json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
                    hashlib.sha256).hexdigest()


def unwrap(res):
    """Strip the world's envelope. Returns (data, error_or_None)."""
    for _ in range(4):
        if isinstance(res, dict) and "ok" in res and "data" in res:
            if res.get("ok") is False:
                return None, str(res.get("error") or "error")
            res = res["data"]
            continue
        if isinstance(res, dict) and "response" in res and ("status" in res or "tool" in res):
            if res.get("status") == "error":
                r = res["response"]
                return None, str((r.get("error") if isinstance(r, dict) else r) or "error")
            res = res["response"]
            continue
        break
    if isinstance(res, dict) and res.get("error"):
        return None, str(res["error"])
    return res, None


def is_outage(exc):
    m = str(exc).lower()
    return "503" in m or "temporarily" in m or "timeout" in m
