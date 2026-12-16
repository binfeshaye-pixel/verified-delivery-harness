"""Pure business rules: no I/O."""
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP, ROUND_CEILING

from . import config as C


def parse_ts(s):
    if s is None:
        return None
    dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_cents(x):
    return int(Decimal(str(x)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def dollars(cents):
    return "$" + str((Decimal(int(cents)) / 100).quantize(Decimal("0.01")))


def mentions_injury(note):
    if not note:
        return False
    low = str(note).lower()
    return any(k in low for k in C.INJURY_KEYWORDS)


def norm_part(name):
    return " ".join(str(name).lower().replace("_", " ").replace("-", " ").split())


def late_days(due_at, returned_at):
    secs = (parse_ts(returned_at) - parse_ts(due_at)).total_seconds()
    if secs <= 0:
        return 0
    return int((Decimal(str(secs)) / C.DAY_SECONDS).to_integral_value(rounding=ROUND_CEILING))


def price_missing(parts):
    """Return (priced list, unknown list)."""
    priced, unknown = [], []
    for p in parts or []:
        key = norm_part(p)
        if key in C.MISSING_PRICES_CENTS:
            priced.append({"part": key, "cents": C.MISSING_PRICES_CENTS[key]})
        else:
            unknown.append(str(p))
    return priced, unknown


def compute(loan, member, inspection, headroom_cents):
    """Return a plan dict with integer cents. Missing parts must already be known."""
    days = late_days(loan["due_at"], loan["returned_at"])
    fine = Decimal(min(days * C.PER_DAY_CENTS, C.LATE_FINE_CAP_CENTS))
    concession = (member or {}).get("plan") == "concession"
    if concession:
        fine = fine * Decimal(C.CONCESSION_LATE_FACTOR)
    fine = to_cents(fine)
    damage = []
    for d in inspection.get("damage") or []:
        c = Decimal(str(d.get("cost_cents", 0)))
        if concession:
            c *= Decimal(C.CONCESSION_DAMAGE_FACTOR)
        damage.append({"part": str(d.get("part")), "cents": max(to_cents(c), 0)})
    missing, _ = price_missing(inspection.get("missing_parts"))
    if concession:
        for m in missing:
            m["cents"] = to_cents(Decimal(m["cents"]) * Decimal(C.CONCESSION_MISSING_FACTOR))

    cap = max(0, min(int(loan["replacement_value_cents"]), int(headroom_cents)))
    excess = fine + sum(d["cents"] for d in damage) + sum(m["cents"] for m in missing) - cap
    if excess > 0:
        cut = min(fine, excess); fine -= cut; excess -= cut
        for group in (damage, missing):  # REQ-11: fine, then damage, then missing parts
            for item in group:
                cut = min(item["cents"], excess); item["cents"] -= cut; excess -= cut
    total = fine + sum(d["cents"] for d in damage) + sum(m["cents"] for m in missing)
    return {"late_days": days, "late_fine": fine, "damage": damage, "missing": missing,
            "total": total, "concession": concession}


def charge_email(loan, plan):
    lines = [f"Hello,", "", f"Thank you for returning the {loan['tool_name']}. Here is your charge for loan {loan['loan_id']}:", ""]
    lines.append(f"Late days: {plan['late_days']}")
    lines.append(f"Late fine: {dollars(plan['late_fine'])}")
    dmg = sum(d["cents"] for d in plan["damage"])
    lines.append(f"Damage: {dollars(dmg)}")
    for d in plan["damage"]:
        lines.append(f"  - damaged {d['part']}: {dollars(d['cents'])}")
    for m in plan["missing"]:
        lines.append(f"  - missing {m['part']}: {dollars(m['cents'])}")
    lines += [f"Total: {dollars(plan['total'])}", "", "Regards,", C.SIGNATURE]
    return "\n".join(lines)


def thanks_email(loan):
    return "\n".join(["Hello,", "", f"Thank you for returning the {loan['tool_name']}. There is nothing to pay.",
                      "", "Regards,", C.SIGNATURE])


def overdue_email(loan):
    return "\n".join([
        "Hello,", "",
        f"Your loan of the {loan['tool_name']} was due on {loan['due_at']} and is now overdue. "
        f"A late fine of {dollars(C.PER_DAY_CENTS)} per day applies. Please return it as soon as you can.",
        "", "Regards,", C.SIGNATURE])
