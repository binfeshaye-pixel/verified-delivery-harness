"""Pure business rules (no I/O)."""
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from . import config


def parse_ts(s):
    d = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def started_days_late(due_at, returned_at):
    secs = (parse_ts(returned_at) - parse_ts(due_at)).total_seconds()
    if secs <= 0:
        return 0
    return int(-(-secs // 86400))


def late_fee_cents(due_at, returned_at, member, deposit_cents, per_day=None):
    days = started_days_late(due_at, returned_at)
    free = config.FREE_DAYS_MEMBER if member else config.FREE_DAYS_NON_MEMBER
    billable = max(0, days - free)
    fee = Decimal(billable) * Decimal(config.PER_DAY_CENTS if per_day is None else per_day)
    return int(min(fee, Decimal(deposit_cents)))


def to_cents(v):
    """Strict integer cents, or None when the value is not a clean non-negative integer."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        d = Decimal(str(v))
    except Exception:
        return None
    if not d.is_finite() or d != d.to_integral_value() or d < 0:
        return None
    return int(d)


def damage_cents(damage):
    total = 0
    for item in damage or []:
        c = to_cents(item.get("cost_cents") if isinstance(item, dict) else None)
        if c is None:
            return None
        total += c
    return total


def missing_cents(items):
    """Returns (cents, unknown_items)."""
    total, unknown = 0, []
    for it in items or []:
        name = it.strip().lower() if isinstance(it, str) else None
        if name in config.MISSING_ITEM_CENTS:
            total += config.MISSING_ITEM_CENTS[name]
        else:
            unknown.append(str(it))
    return total, unknown


def mentions_safety(note):
    if not note or not isinstance(note, str):
        return False
    t = note.lower()
    return any(k in t for k in config.SAFETY_KEYWORDS)


def money(cents):
    d = (Decimal(int(cents)) / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return "${:,.2f}".format(d)


def settlement_text(deposit, late, deductions, refund):
    return (
        "Hi! Thanks for returning your bike. Deposit: {}. Late fee: {}. "
        "Deductions (damage/missing items): {}. Refund: {}. "
        "- {}"
    ).format(money(deposit), money(late), money(deductions), money(refund), config.SIGNATURE)


def reminder_text(due_at):
    d = parse_ts(due_at)
    return (
        "Hi! Your bike rental was due back on {} UTC and is now overdue. "
        "A late fee of {} per started day applies (Club members' first day is free). "
        "Please bring it back soon. - {}"
    ).format(d.strftime("%b %d at %H:%M"), money(config.PER_DAY_CENTS), config.SIGNATURE)
