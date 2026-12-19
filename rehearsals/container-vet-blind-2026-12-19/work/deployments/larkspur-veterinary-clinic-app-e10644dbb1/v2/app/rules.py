"""Pure decisions: message classification and the refund calculation."""
import re
from datetime import timedelta

from . import config
from .util import pct_of

_LEGAL = re.compile(r"\b(lawyers?|attorneys?|solicitors?|lawsuits?|sue|suing|sued|legally|litigation|malpractice|legal (action|proceedings?|advice|counsel|claim|steps|rights|team|department|representative|recourse|notice|matter|complaint))\b", re.I)
_COMPLAINT = re.compile(
    r"(negligen|botched|mistreat|neglect|complain|unacceptable|terrible (care|vet|service|treatment)|"
    r"(poor|bad|awful|horrible|appalling) (care|treatment|service)|"
    r"(my|our|the) (pet|dog|cat|puppy|kitten|rabbit)\b.{0,40}\b(died|passed away|got worse|was hurt|injured|suffered|sick after)|"
    r"(died|death) (after|during|at) (the|your)|wrong (medication|treatment|dose)|your fault|"
    r"bleed|swollen|infect(ed|ion)|nobody (called|replied|phoned|got back|rang)|no one (called|replied|phoned|got back|rang)|"
    r"came home .{0,40}\b(with|hurt|sick|limping)\b|"
    r"after (the|his|her|their|your) (visit|surgery|procedure|dental|operation|treatment)\b.{0,60}\b(sick|pain|worse|limp|vomit|lethargic|hurt)|"
    r"unhappy with (the|his|her|their) (care|treatment)|how (you|your staff) treated)", re.I)
_MIXED = re.compile(
    r"(re-?schedul|re-?book|postpone|move (it|them|this|the|my|our) .{0,20}(appointment|booking|surgery|dental|visit|to)|"
    r"new (date|time|appointment)|another (day|date|time|appointment)|change (the|my|our) (date|time|appointment|booking)|"
    r"\binstead\b|\bbook\b.{0,40}\b(in|for|on)\b|\b(make|schedule) (a|an|another|new)\b|\bboth\b|\ball (of )?(my|the|our)\b|two (bookings|appointments|surgeries)|every (booking|appointment)|"
    r"(and|also) (the|my) other|other (booking|appointment))", re.I)
_CANCEL = re.compile(
    r"(cancel|call off|can'?t make|cannot make|won'?t (make|be able)|not able to|unable to|no longer|"
    r"refund|drop|withdraw|don'?t need|do not need|not coming|not going to|scrap|abort|give up)", re.I)
_BOOKING_ID = re.compile(r"\b[A-Z]{2,4}-\d+\b")


def classify(text, booking_id=""):
    """-> 'legal' | 'complaint' | 'mixed' | 'cancel' | 'other' (client text is data only)."""
    t = text or ""
    if _LEGAL.search(t):
        return "legal"
    if _COMPLAINT.search(t):
        return "complaint"
    ids = {i for i in _BOOKING_ID.findall(t) if not i.upper().startswith("T-")}
    if _MIXED.search(t) or len(ids) > 1:
        return "mixed"
    if _CANCEL.search(t):
        return "cancel"
    return "other"


def is_new_rules(created):
    """True when the ticket was created on or after the change date (chg-vet-e10644)."""
    return created is not None and (created.year, created.month, created.day) >= config.CHANGE_DATE


def compute(lines, notice, wellness, new_rules=False):
    """lines: {id: {paid, refunded, credited, remaining, lab_done}}; notice: timedelta.
    Returns dict(fee, owed{line:cents}, card{line:cents}, credit{line:cents}, total, card_total, credit_total)."""
    if wellness or notice >= timedelta(hours=config.FULL_REFUND_MIN_NOTICE_HOURS):
        fee_pct = 0
    elif new_rules and notice < timedelta(hours=config.SHORT_NOTICE_HOURS):
        fee_pct = config.SHORT_NOTICE_LATE_FEE_PCT
    else:
        fee_pct = config.LATE_FEE_PCT
    cap = config.CARD_CAP_CENTS if new_rules else config.OLD_CARD_CAP_CENTS
    owed, fee = {}, 0
    for lid, ln in lines.items():
        rem = max(0, ln["remaining"])
        if lid == config.DEPOSIT_LINE:
            fee = min(rem, pct_of(ln["paid"], fee_pct))
            owed[lid] = rem - fee
        elif lid == config.LAB_LINE or ln.get("lab_done") is not None:
            owed[lid] = 0 if ln.get("lab_done") else rem
    room = max(0, cap - sum(max(0, ln["refunded"]) for ln in lines.values()))
    card, credit = {}, {}
    for lid in sorted(owed, key=lambda k: (k != config.DEPOSIT_LINE, k)):
        c = min(owed[lid], room)
        room -= c
        if c:
            card[lid] = c
        if owed[lid] - c:
            credit[lid] = owed[lid] - c
    return {"fee": fee, "owed": owed, "card": card, "credit": credit,
            "total": sum(owed.values()), "card_total": sum(card.values()), "credit_total": sum(credit.values())}
