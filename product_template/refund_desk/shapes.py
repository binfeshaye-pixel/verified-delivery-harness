"""Tolerant readers for results whose exact shape we do not control.

The world may wrap results ({"data": {...}}, {"result": {"order": {...}}}), nest ids
({"request": {"id": ...}}), use cents or dollars, and write senders as "Name <email>".
These helpers search a result breadth-first instead of assuming one layout.
"""
import json
import re
from decimal import Decimal, InvalidOperation

EMAIL_RX = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
WRAPPERS = ("data", "result", "results", "payload", "response", "body", "item", "value", "content")


def parse_json_text(v):
    if isinstance(v, str):
        s = v.strip()
        if s[:1] in "{[":
            try:
                return json.loads(s)
            except ValueError:
                return v
    return v


def walk(obj, max_depth=6):
    """Yield (path, dict) for every dict inside obj, breadth-first."""
    queue = [((), parse_json_text(obj), 0)]
    while queue:
        path, cur, d = queue.pop(0)
        if isinstance(cur, dict):
            yield path, cur
            if d < max_depth:
                for k, v in cur.items():
                    v = parse_json_text(v)
                    if isinstance(v, (dict, list)):
                        queue.append((path + (k,), v, d + 1))
        elif isinstance(cur, list) and d < max_depth:
            for i, v in enumerate(cur):
                v = parse_json_text(v)
                if isinstance(v, (dict, list)):
                    queue.append((path + (i,), v, d + 1))


def find_obj(obj, any_keys, prefer_keys=()):
    """First dict (breadth-first) that has any of any_keys; dicts with prefer_keys win."""
    hits = [d for _, d in walk(obj) if any(k in d for k in any_keys)]
    for d in hits:
        if any(k in d for k in prefer_keys):
            return d
    return hits[0] if hits else None


def find_list(obj, item_keys, list_keys=()):
    """A list of dicts whose items have any of item_keys (e.g. orders, returns)."""
    obj = parse_json_text(obj)
    if isinstance(obj, list) and (not obj or any(isinstance(x, dict) and any(k in x for k in item_keys) for x in obj)):
        return obj
    for _, d in walk(obj):
        for k, v in d.items():
            v = parse_json_text(v)
            if isinstance(v, list) and (k in list_keys or any(
                    isinstance(x, dict) and any(kk in x for kk in item_keys) for x in v)):
                return v
    return None


def find_value(obj, keys, types=(str, int, float, bool)):
    """First value for any of keys anywhere in obj (breadth-first, keys in priority order)."""
    for _, d in walk(obj):
        for k in keys:
            if k in d and isinstance(d[k], types) and d[k] != "":
                return d[k]
    return None


def email_of(v):
    if v is None:
        return ""
    if isinstance(v, dict):
        v = find_value(v, ("email", "address", "customer_email", "from"))
    m = EMAIL_RX.search(str(v or ""))
    return m.group(0).lower() if m else ""


def to_money(v, cents=False):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, dict):
        if v.get("cents") is not None:
            return to_money(v["cents"], cents=True)
        v = v.get("amount", v.get("value"))
        if v is None:
            return None
    try:
        d = Decimal(str(v).replace("$", "").replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    if cents:
        d = d / 100
    return d.quantize(Decimal("0.01"))


def money_field(d, *keys, cents=False):
    """Money from the first present key; *_cents / *_in_cents variants are divided by 100, and so are bare keys
    when the world says its amounts are in cents (cents=True). A value written as a string with a "." or "$" is
    always read as dollars."""
    if not isinstance(d, dict):
        return None
    for k in keys:
        for ck in (k + "_cents", k + "_in_cents"):
            if d.get(ck) is not None:
                return to_money(d[ck], cents=True)
        if d.get(k) is not None:
            v = d[k]
            bare_cents = cents and not (isinstance(v, str) and ("." in v or "$" in v)) and not isinstance(v, float)
            return to_money(v, cents=bare_cents)
    return None
