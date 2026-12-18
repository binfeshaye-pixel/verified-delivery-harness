"""Pure rules: time, money and message classification."""
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from . import config as C


def parse_ts(s):
    s = str(s).strip().replace("Z", "+00:00")
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def _nth_sunday(year, month, n):
    d = datetime(year, month, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def eastern_offset(utc):
    """US Eastern offset for a UTC instant (no tz database needed)."""
    y = utc.year
    start = _nth_sunday(y, 3, 2).replace(hour=7, tzinfo=timezone.utc)
    end = _nth_sunday(y, 11, 1).replace(hour=6, tzinfo=timezone.utc)
    return timezone(timedelta(hours=-4 if start <= utc < end else -5))


def to_eastern(d):
    u = d.astimezone(timezone.utc)
    return u.astimezone(eastern_offset(u))


def local_midnight(date):
    guess = datetime(date.year, date.month, date.day, tzinfo=timezone(timedelta(hours=-5)))
    return datetime(date.year, date.month, date.day, tzinfo=eastern_offset(guess.astimezone(timezone.utc)))


def money(cents):
    return "$%d.%02d" % (cents // 100, cents % 100)


def classify(text):
    """Return 'legal_care', 'cancel' or 'unclear'."""
    t = (text or "").lower()
    if re.search(C.LEGAL_WORDS, t) or re.search(C.CARE_COMPLAINT, t):
        return "legal_care"
    if re.search(C.HARM_WORDS, t):
        return "legal_care"
    t = re.sub(C.NEGATED_RESCHEDULE, " ", t)
    if re.search(C.CANCEL_WORDS, t) and not re.search(C.NOT_CLEAR_WORDS, t):
        return "cancel"
    return "unclear"


def _int(v):
    try:
        return int(Decimal(str(v)))
    except Exception:  # noqa: BLE001
        return 0


def new_rules(created):
    """True when the ticket came in on/after the change-order date (clinic time)."""
    y, m, d = (int(x) for x in C.NEW_RULES_FROM.split("-"))
    return created >= local_midnight(datetime(y, m, d))


def compute(ticket_created, booking, plan):
    """Return dict(kind='noshow') or dict(kind='cancel', fee, items=[(line, 'card'|'credit', cents)], ...)."""
    created = parse_ts(ticket_created)
    starts = parse_ts(booking["starts_at"])
    if created > starts:
        return {"kind": "noshow"}
    notice_h = Decimal(str((starts - created).total_seconds())) / Decimal(3600)
    lines = booking.get("lines") or {}
    dep = lines.get("DEP") or {}
    lab = lines.get("LAB")
    dep_paid, dep_rem = _int(dep.get("paid")), _int(dep.get("remaining"))
    fee = 0
    newr = new_rules(created)
    if notice_h < C.FULL_REFUND_NOTICE_HOURS and plan not in C.NO_FEE_PLANS:
        pct = C.FEE_PERCENT
        if newr and notice_h < C.SHORT_NOTICE_HOURS:
            pct = C.SHORT_NOTICE_FEE_PERCENT
        fee = int((Decimal(dep_paid) * Decimal(pct) / Decimal(100)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    dep_owed = max(0, min(dep_rem, dep_paid - fee))
    lab_owed = 0
    if lab and not lab.get("lab_done"):
        lab_owed = max(0, _int(lab.get("remaining")))
    already_card = sum(_int(l.get("refunded")) for l in lines.values())
    cap = max(0, (C.CARD_CAP_CENTS if newr else C.OLD_CARD_CAP_CENTS) - already_card)
    owed = {"DEP": dep_owed, "LAB": lab_owed}
    items = []
    for ln in C.LINE_ORDER:
        amt = owed[ln]
        card = min(amt, cap)
        cap -= card
        if card:
            items.append([ln, "card", card])
        if amt - card:
            items.append([ln, "credit", amt - card])
    card_total = sum(a for _, k, a in items if k == "card")
    credit_total = sum(a for _, k, a in items if k == "credit")
    return {"kind": "cancel", "fee": fee, "items": items, "card": card_total, "credit": credit_total,
            "total": card_total + credit_total}


def parse_decision(value):
    t = str(value or "").strip().lower()
    if re.search(r"\b(reject\w*|denied|deny|denies|declin\w*|refus\w*|disapprov\w*|not\s+approved)\b", t):
        return "rejected"
    if re.search(r"\b(approved|approve|accepted|granted)\b", t):
        return "approved"
    return None
