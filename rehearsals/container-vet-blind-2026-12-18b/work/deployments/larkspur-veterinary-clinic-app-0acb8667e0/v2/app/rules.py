"""Pure refund rules: records in, integer-cent plan out."""
from datetime import timedelta

from . import config
from .util import cents, clinic_tz, field, parse_dt, pct, truthy


def parse_booking(resp):
    rec = resp.get("booking") if isinstance(resp, dict) and isinstance(resp.get("booking"), dict) else resp
    if not isinstance(rec, dict):
        rec = {}
    lines = {}
    raw = field(rec, resp, "lines", {})
    items = raw.items() if isinstance(raw, dict) else [(l.get("line_id") or l.get("id"), l) for l in raw if isinstance(l, dict)]
    for lid, l in items:
        if not isinstance(l, dict):
            continue
        lid = str(l.get("line_id") or lid)
        paid = cents(l.get("paid", 0))
        rem = l.get("remaining")
        rem = cents(rem) if rem is not None else max(0, paid - cents(l.get("refunded", 0)) - cents(l.get("credited", 0)))
        lines[lid] = {"paid": paid, "remaining": rem, "lab_done": truthy(l.get("lab_done"))}
    return {
        "id": str(field(rec, resp, "id", "") or ""),
        "client": field(rec, resp, "client") or field(rec, resp, "client_id"),
        "pet": field(rec, resp, "pet", "your pet"),
        "procedure": field(rec, resp, "procedure", "appointment"),
        "starts_at": field(rec, resp, "starts_at"),
        "status": str(field(rec, resp, "status", "")).lower(),
        "lines": lines,
    }


def compute(booking, created_at, wellness):
    """Return the plan for one booking, or None when the dates are unreadable."""
    starts = parse_dt(booking["starts_at"])
    created = parse_dt(created_at)
    if starts is None or created is None:
        return None
    if created > starts:
        return {"noshow": True, "fee": 0, "owed": 0, "card": 0, "credit": 0, "lines": []}
    notice = starts - created
    late = notice < timedelta(hours=config.FULL_REFUND_NOTICE_HOURS)
    new_rules = created.astimezone(clinic_tz()).date().isoformat() >= config.CHANGE_DATE
    if not new_rules:
        late_pct, cap = config.LEGACY_LATE_FEE_PERCENT, config.LEGACY_CARD_CAP_CENTS
    else:
        cap = config.CARD_CAP_CENTS
        short = notice < timedelta(hours=config.SHORT_NOTICE_HOURS)
        late_pct = config.LATE_FEE_PERCENT_UNDER_SHORT if short else config.LATE_FEE_PERCENT
    dep = booking["lines"].get("DEP")
    lab = booking["lines"].get("LAB")
    fee = 0
    owed = {"DEP": 0, "LAB": 0}
    if dep:
        if late:
            fee = pct(dep["paid"], config.WELLNESS_FEE_PERCENT if wellness else late_pct)
        owed["DEP"] = max(0, min(dep["paid"] - fee, dep["remaining"]))
    if lab and not lab["lab_done"]:
        owed["LAB"] = max(0, lab["remaining"])
    total = owed["DEP"] + owed["LAB"]
    card = min(total, cap)
    left = card
    lines = []
    for lid in ("DEP", "LAB"):
        c = min(owed[lid], left)
        left -= c
        if owed[lid]:
            lines.append({"line": lid, "card": c, "credit": owed[lid] - c})
    return {"noshow": False, "fee": fee, "owed": total, "card": card, "credit": total - card, "lines": lines}
