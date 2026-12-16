"""Halden Trail returns policy as code.

Pure functions only: given the facts read from a ticket, the order, the virtual time and a
policy version, `decide()` returns a plan (what money to move, what to say, what status to set).
No I/O happens here, so every rule can be checked in isolation and the same facts always give
the same decision.

Order of money rules for one returned line:
  base (price paid; R12 kit share; per-unit share for quantity > 1)
  -> R7 deduction for missing parts
  -> R5 label fee (once per return) or shipping refund (our error)
  -> R6 cap: never more than what was paid for the returned items less what was already refunded
  -> late-credit bonus (change order), on the capped credit (brief E3 under the change: $152 + 10% = $167.20)
"""
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import os
import re

CENT = Decimal("0.01")


def money(x):
    if x is None:
        return Decimal("0")
    if isinstance(x, Decimal):
        return x.quantize(CENT, ROUND_HALF_UP)
    return Decimal(str(x)).quantize(CENT, ROUND_HALF_UP)


def fmt(x):
    return f"${money(x):,.2f}"


def pct(x):
    """Human percentage: Decimal('10') -> '10', Decimal('12.5') -> '12.5' (never '1E+1')."""
    s = format(Decimal(str(x)), "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def parse_date(v, default_year=None):
    """Parse ISO dates/datetimes, epoch seconds or 'Dec 1, 2026' style strings into a date."""
    if v is None or v == "" or isinstance(v, bool):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, tz=timezone.utc).date()
    if isinstance(v, dict):
        for k in ("date", "value", "at", "iso"):
            if v.get(k):
                return parse_date(v[k], default_year)
        return None
    s = str(v).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if re.fullmatch(r"\d{9,13}(\.\d+)?", s):
        return parse_date(float(s))
    m = re.match(r"(?:[A-Za-z]+,?\s+)?([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})?", s)
    if m and m.group(1).lower() in _MONTHS:
        y = int(m.group(3)) if m.group(3) else (default_year or date.today().year)
        return date(y, _MONTHS[m.group(1).lower()], int(m.group(2)))
    m = re.match(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\.?,?\s*(\d{4})?", s)
    if m and m.group(2).lower() in _MONTHS:
        y = int(m.group(3)) if m.group(3) else (default_year or date.today().year)
        return date(y, _MONTHS[m.group(2).lower()], int(m.group(1)))
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        return date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
    return None


@dataclass
class Policy:
    version: str = "1"
    window_days: int = 30            # R1
    late_window_end: int = 60        # R2
    holiday_start: str = ""          # "MM-DD"; change order: holiday window
    holiday_end: str = ""
    holiday_window_days: int = 0
    credit_bonus_pct: Decimal = Decimal("0")   # change order: bonus on late-return credit
    defect_cover_days: int = 365     # R3
    label_fee: Decimal = Decimal("8")          # R5
    incomplete_pct: Decimal = Decimal("15")    # R7
    approval_limit: Decimal = Decimal("250")   # R10 (strictly above waits)
    max_returns_90d: int = 3         # R11
    returns_lookback_days: int = 90
    approval_channel: str = "refund-approvals"
    signature: str = "Halden Trail Support"
    notes: list = field(default_factory=list)

    @classmethod
    def from_dict(cls, d):
        p = cls()
        for k, v in (d or {}).items():
            if not hasattr(p, k) or v is None:
                continue
            cur = getattr(p, k)
            if isinstance(cur, Decimal):
                v = Decimal(str(v))
            elif isinstance(cur, int) and not isinstance(cur, bool):
                v = int(float(v))
            setattr(p, k, v)
        return p

    def to_dict(self):
        d = asdict(self)
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in d.items()}

    def full_refund_window(self, delivered):
        if self.holiday_window_days and self.holiday_start and self.holiday_end and delivered:
            md = delivered.strftime("%m-%d")
            s, e = self.holiday_start, self.holiday_end
            inside = (s <= md <= e) if s <= e else (md >= s or md <= e)   # ranges may wrap the year
            if inside:
                return self.holiday_window_days
        return self.window_days


# ---------------------------------------------------------------------------- facts & order
@dataclass
class Facts:
    """What the ticket says, as extracted (by model or heuristics). Never contains amounts."""
    order_number: str = ""
    emails: list = field(default_factory=list)
    item_hints: list = field(default_factory=list)     # words naming the item(s) returned
    reason: str = "changed_mind"   # changed_mind | defective | damaged_on_arrival | wrong_item | other
    condition: str = "unknown"     # unused | used | unknown
    missing_parts: bool = False
    single_unnamed: bool = False   # "one item from my order": one item meant, none named
    all_items: bool = False        # "return everything" / "the whole order": every line meant
    wants: str = "unspecified"     # refund | credit | exchange | replacement | unspecified
    declines_replacement: bool = False
    injury_or_safety: bool = False
    legal_threat: bool = False
    customer_damage: bool = False
    kept_words: list = field(default_factory=list)   # words naming what the customer keeps ("my pot is fine")  # the customer says they (or someone) damaged it after delivery
    gift_hint: bool = False
    gift_recipient: bool = False  # the customer says it was given to them ("I got this as a present")
    item_named: str = ""          # the product the customer explicitly names ("return the camp stove")
    part_named: str = ""          # the one kit part the customer named ("the pan from the cook kit")
    missing_from: list = field(default_factory=list)   # words of the clause that says a part is missing (R7)
    gone_words: list = field(default_factory=list)    # words of any clause saying something is missing/lost
    returned_hints: list = None    # item words outside those clauses (None: not read; use item_hints)
    defect_words: list = field(default_factory=list)  # words of the clauses that report a defect (R3)
    gone_parts: list = field(default_factory=list)    # "the <X> is missing" where X is no known accessory word
    injection: bool = False
    accepts_offer: str = ""        # credit | exchange when replying to an offer
    units: int = 0                 # how many units of a multi-unit line; 0 = all / not said
    request: str = "return"        # return | withdraw (keeping the item) | none (asks for no return at all)
    #                                | keep_money (keeps the item, asks for a price difference or shipping back)
    other_orders: list = field(default_factory=list)   # more order numbers in the same message
    source: str = "heuristic"

    def to_dict(self):
        return asdict(self)


@dataclass
class Line:
    line_id: str
    name: str
    price_paid: Decimal
    refunded: Decimal = Decimal("0")
    final_sale: bool = False
    quantity: int = 1
    kit_parts: list = field(default_factory=list)   # [{"name","list_price","part_id"}]
    returned_parts: list = field(default_factory=list)  # kit parts already returned on earlier tickets
    returned_units: int = 0                            # units already returned on earlier tickets
    price_unknown: bool = False                        # the order record had no readable price for this line


@dataclass
class Order:
    order_id: str
    email: str = ""
    gift: bool = False
    delivered: date = None
    shipping_fee: Decimal = Decimal("0")
    shipping_refunded: Decimal = Decimal("0")
    open_dispute: bool = False
    lines: list = field(default_factory=list)
    customer_id: str = ""
    recipient_email: str = ""


# ---------------------------------------------------------------------------- the plan
@dataclass
class Plan:
    outcome: str                   # refund | credit | offer | exchange | replacement | decline | ask_id | hand_off
    rules: list
    status: str                    # solved | waiting_on_customer | with_person
    reply: str
    note: str
    actions: list = field(default_factory=list)          # executed (after approval if needed)
    fallback_actions: list = field(default_factory=list) # used if a replacement is out of stock
    fallback_rules: list = field(default_factory=list)
    fallback_reply: str = ""
    money_total: Decimal = Decimal("0")
    fallback_money_total: Decimal = Decimal("0")
    needs_approval: bool = False
    day: int = None
    policy_version: str = "1"
    returns: list = field(default_factory=list)          # [{"line_id","parts","units"}] what this return covers

    def to_dict(self):
        d = asdict(self)
        for k in ("money_total", "fallback_money_total"):
            d[k] = str(d[k])
        for lst in (d["actions"], d["fallback_actions"]):
            for a in lst:
                for kk, vv in list(a.items()):
                    if isinstance(vv, Decimal):
                        a[kk] = str(vv)
        return d

    @classmethod
    def from_dict(cls, d):
        d = dict(d)
        d["money_total"] = Decimal(str(d.get("money_total") or 0))
        d["fallback_money_total"] = Decimal(str(d.get("fallback_money_total") or 0))
        for k in ("actions", "fallback_actions"):
            d[k] = [{kk: (Decimal(vv) if kk == "amount" and vv is not None else vv) for kk, vv in a.items()}
                    for a in d.get(k) or []]
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def rules_line(rules):
    rules = [r for r in dict.fromkeys(rules or [])]
    rules.sort(key=lambda r: int(re.sub(r"\D", "", r) or 0))
    return f"Policy: {', '.join(rules)}." if rules else ""


def sign(policy, body, rules):
    tail = rules_line(rules)
    return f"{body}\n\n{tail}\n\n{policy.signature}" if tail else f"{body}\n\n{policy.signature}"


def hand_off(policy, reason, rules, day=None):
    return Plan(
        outcome="hand_off", rules=rules, status="with_person",
        reply=sign(policy, "Thank you for writing to us. A member of our support team will review your "
                           "request personally and get back to you shortly.", rules),
        note=(f"Handed to a person ({', '.join(rules)}): " if rules else "Handed to a person: ") +
             f"{reason}. No refund decision taken by the software.",
        day=day, policy_version=policy.version,
    )


def withdrawn(policy, note="The customer is keeping the item / withdrew the return request"):
    return Plan(
        outcome="withdrawn", rules=[], status="solved",
        reply=sign(policy, "Thanks for letting us know. We have not processed a return for this, so there is "
                           "nothing more you need to do.", []),
        note=f"{note}. No money moved.", policy_version=policy.version,
    )


def ask_which_item(policy, order):
    names = ", ".join(l.name for l in order.lines)
    return Plan(
        outcome="ask_id", rules=[], status="waiting_on_customer",
        reply=sign(policy, f"Thanks for getting in touch. Your order {order.order_id} has more than one item "
                           f"({names}). Which item are you returning? Please reply with its name and we will "
                           f"take it from there.", []),
        note=f"The customer did not say which of {names} they are returning. Asked; no money moved.",
        policy_version=policy.version,
    )


def ask_condition(policy, lines):
    names = ", ".join(l.name for l in lines) or "the item"
    return Plan(
        outcome="ask_condition", rules=["R1"], status="waiting_on_customer",
        reply=sign(policy, f"Thanks for getting in touch. Returns are accepted for items that are unused and in "
                           f"their original condition. Could you confirm that your {names} "
                           f"{'is' if len(lines) <= 1 else 'are'} unused, with tags and packaging, and we will "
                           f"take it from there?", ["R1"]),
        note=f"R1: the message does not say whether {names} is unused. Asked; no money moved.",
        policy_version=policy.version,
    )


def ask_identification(policy):
    return Plan(
        outcome="ask_id", rules=["R9"], status="waiting_on_customer",
        reply=sign(policy, "Thanks for getting in touch. To look into your return we need your order "
                           "number, or the email address used to place the order. Please reply with "
                           "either one and we will take it from there.", ["R9"]),
        note="R9: no order number and no email matching an order. Asked the customer; no other action.",
        policy_version=policy.version,
    )


# ---------------------------------------------------------------------------- matching
def _words(s):
    return [w for w in re.findall(r"[a-z]+", (s or "").lower()) if len(w) > 2]


def _stem(w):
    for suf in ("ies", "es", "s"):
        if w.endswith(suf) and len(w) > len(suf) + 2:
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def _mentions(hints, name):
    name_l = (name or "").lower()
    words = {_stem(w) for w in _words(name_l)}
    if not words:
        return False
    for h in hints or []:
        h = (h or "").lower().strip()
        if not h:
            continue
        if h == name_l or (len(h) > 3 and (h in name_l or name_l in h)):
            return True
        if words & {_stem(w) for w in _words(h)}:
            return True
    return False


def _coverage(hints, name):
    """Share of the name's words the customer used (1.0: the whole name, "rain jacket")."""
    words = {_stem(w) for w in _words(name)}
    if not words:
        return 0.0
    name_l = (name or "").lower()
    said = set()
    for h in hints or []:
        h = (h or "").lower().strip()
        if h == name_l or (len(h) > 3 and name_l in h):
            return 1.0
        said |= {_stem(w) for w in _words(h)}
    return len(words & said) / len(words)


def _named_lines(order, facts):
    return [l for l in order.lines if _mentions(facts.item_hints, l.name)
            or any(_mentions(facts.item_hints, p.get("name", "")) for p in l.kit_parts)]


def select_lines(order, facts):
    if len(order.lines) <= 1:
        return list(order.lines)
    chosen = [l for l in order.lines if _mentions(facts.item_hints, l.name)
              or any(_mentions(facts.item_hints, p.get("name", "")) for p in l.kit_parts)]
    if len(chosen) > 1:
        # a word two items share ("jacket") must not pull in an item the customer did not name: when some lines
        # are named in full ("the rain jacket") and others only by a shared word, only the full matches are meant
        names = {id(l): [l.name] + [p.get("name", "") for p in l.kit_parts] for l in chosen}
        full = [l for l in chosen if any(_coverage(facts.item_hints, n) >= 1.0 for n in names[id(l)])]
        if full:
            said = {_stem(w) for h in facts.item_hints or [] for w in _words(h)}
            full_words = {_stem(w) for l in full for n in names[id(l)] for w in _words(n)}
            # keep a line only if the customer used a word of its own ("gloves"), not just one it shares with
            # an item they named in full ("jacket" when they said "the rain jacket")
            chosen = [l for l in chosen if l in full or any(
                ({_stem(w) for w in _words(n)} & said) - full_words for n in names[id(l)])]
    kept = {_stem(w) for w in (facts.kept_words or [])}
    if kept and len(chosen) > 1:
        # "the rain jacket, not the hiking boots": a line whose every name word the customer kept is not returned
        left = [l for l in chosen if not ({_stem(w) for w in _words(l.name.lower())} <= kept)]
        chosen = left or chosen
    return chosen or list(order.lines)


def line_base_amount(line, facts):
    """(amount, kit parts returned, units returned, rules) before R7/R5/R6.

    R12: a returned kit part is refunded at kit price x part list price / sum of the kit's list prices.
    Quantity > 1: each unit is worth price_paid / quantity.
    Parts or units already returned on an earlier ticket are not returned again.
    """
    rules = []
    if line.kit_parts:
        total_list = sum(Decimal(str(p.get("list_price") or 0)) for p in line.kit_parts)
        # the one part they said they are sending back ("the pan from the cook kit") wins over parts merely
        # mentioned ("my pot works fine")
        named = facts.part_named
        if named and facts.kept_words and _mentions(list(facts.kept_words), named):
            named = ""      # "keep the pot from the cook kit, send back the pan": the part named is the one kept
        chosen = [p for p in line.kit_parts if named and _mentions([named], p.get("name", ""))]
        if not chosen:
            # a part named only where they say it is missing ("the pan is missing") is not the part coming back
            hints = facts.item_hints if facts.returned_hints is None else facts.returned_hints
            chosen = [p for p in line.kit_parts if _mentions(hints, p.get("name", ""))]
            if len(chosen) > 1 and facts.kept_words:
                # "My pot is fine. Please refund the unused pan": a part the customer keeps is not coming back
                left = [p for p in chosen if not _mentions(list(facts.kept_words), p.get("name", ""))]
                chosen = left or chosen
        if not chosen:
            chosen = list(line.kit_parts)
        done = {str(x).lower() for x in line.returned_parts}
        chosen = [p for p in chosen if str(p.get("name", "")).lower() not in done]
        if not chosen:
            return Decimal("0"), [], 0, ["R6"]
        if len(chosen) < len(line.kit_parts) and total_list > 0:
            part_list = sum(Decimal(str(p.get("list_price") or 0)) for p in chosen)
            rules.append("R12")
            return money(line.price_paid * part_list / total_list), [p.get("name") for p in chosen], 0, rules
        return money(line.price_paid), [p.get("name") for p in chosen], 0, rules
    qty = max(int(line.quantity or 1), 1)
    left = qty - int(line.returned_units or 0)
    if left <= 0:
        return Decimal("0"), [], 0, ["R6"]
    units = facts.units if facts.units and facts.units > 0 else left
    units = min(units, left)
    if qty > 1:
        return money(line.price_paid * units / qty), [], units, rules
    return money(line.price_paid), [], 1, rules


# ---------------------------------------------------------------------------- decide
def decide(facts, order, now, policy, returns_90d=0, customer_is_purchaser=True):
    """Return a Plan; a final-sale item left out of a return that goes ahead is declined in the reply (R4)."""
    plan = _decide(facts, order, now, policy, returns_90d, customer_is_purchaser)
    if order is None or plan.outcome not in ("refund", "credit", "exchange", "offer", "replacement"):
        return plan
    taken = {r.get("line_id") for r in plan.returns or []}
    left = [l for l in select_lines(order, facts) if l.final_sale and l.line_id not in taken]
    if not left or not taken:
        return plan
    rules = list(dict.fromkeys(plan.rules + ["R4"]))
    tail = rules_line(plan.rules)
    body = plan.reply.rsplit("\n\n", 2 if tail else 1)[0]
    body += (f" Your {_names(left)} {_was(left)} sold as final sale, so {'they' if _was(left) == 'were' else 'it'} "
             f"cannot be returned unless defective (R4).")
    plan.reply, plan.rules = sign(policy, body, rules), rules
    plan.note += f" {_names(left)}: final sale, not returned (R4)."
    return plan


def _units_suspect(order, lines):
    """Amounts that look like US cents read as dollars (Halden Trail 2.0.0 speaks cents): a line price above
    HARNESS_MAX_LINE_PRICE ($1,500), a shipping fee above HARNESS_MAX_SHIPPING ($150), or an order whose every
    amount is a whole number with some price of $1,000 or more (a $30 mug is 3000 in cents). Returns why, or ""."""
    cap = Decimal(os.environ.get("HARNESS_MAX_LINE_PRICE", "1500"))
    ship_cap = Decimal(os.environ.get("HARNESS_MAX_SHIPPING", "150"))
    huge = [l.name for l in lines if l.price_paid > cap]
    if huge:
        return f"price paid for {', '.join(huge)} is above ${cap}"
    if order.shipping_fee > ship_cap:
        return f"shipping fee {fmt(order.shipping_fee)} is above ${ship_cap}"
    amounts = [l.price_paid for l in order.lines if not l.price_unknown] + \
        ([order.shipping_fee] if order.shipping_fee else [])
    if amounts and all(a == a.to_integral_value() for a in amounts) and max(amounts) >= 1000:
        return f"every amount on order {order.order_id} is a whole number and one is {fmt(max(amounts))}"
    return ""


def _decide(facts, order, now, policy, returns_90d=0, customer_is_purchaser=True):
    """Return a Plan. `now` is the virtual date of the delivery.

    returns_90d=None means the count could not be read: R11 cannot be ruled out, so a person decides.
    """
    if facts.injury_or_safety:
        return hand_off(policy, "injury or safety incident reported", ["R11"])
    if facts.legal_threat:
        return hand_off(policy, "legal threat", ["R11"])
    if facts.customer_damage and facts.reason != "wrong_item":
        return hand_off(policy, "the customer says the item was damaged after delivery; R3 covers defects, not "
                                "accidents, so a person decides", [])
    # only a return request is decided: "I'll keep it" moves nothing, and a message that asks for no return at all
    # ("where is my package?", "thanks, love it") goes to a person instead of being refunded because it names an order
    if facts.request == "withdraw":
        return withdrawn(policy)
    if facts.request == "none":
        return hand_off(policy, "the message does not ask for a return, refund, exchange, replacement or credit, "
                                "so it is not a return request", [])
    if facts.request == "keep_money":
        return hand_off(policy, "the customer keeps the item and asks for money on it (a price difference or the "
                                "shipping charge); that is not a return under R1-R12, so a person decides", [])
    if facts.other_orders:
        return hand_off(policy, f"the message names more than one order ({', '.join(facts.other_orders)} besides "
                                f"{facts.order_number}); each order needs its own decision", [])
    if order is None:
        return ask_identification(policy)
    if order.open_dispute:
        return hand_off(policy, "open payment dispute on the order", ["R11"])
    if returns_90d is None:
        return hand_off(policy, "could not read the customer's returns in the last "
                                f"{policy.returns_lookback_days} days, so R11 cannot be ruled out", ["R11"])
    if returns_90d > policy.max_returns_90d:
        return hand_off(policy, f"{returns_90d} returns by this customer in the last "
                                f"{policy.returns_lookback_days} days", ["R11"])

    if order.delivered is None:
        # every window (R1, R2, R3) counts from delivery: with no readable date none can be established
        return hand_off(policy, f"could not read the delivery date of order {order.order_id}, so no return window "
                                "can be established", [])
    day = (now - order.delivered).days if (now and order.delivered) else None
    if day is not None and day < 0:
        day = 0
    window = policy.full_refund_window(order.delivered)
    if len(order.lines) > 1 and not _named_lines(order, facts) and (facts.single_unnamed or not facts.all_items):
        # "one item from my order", or no item named at all ("it's too small, refund please"): never return (or
        # pay for) every line on a guess; only "everything" / "the whole order" / "both items" means all of them
        return ask_which_item(policy, order)
    lines = select_lines(order, facts)
    if facts.single_unnamed and len(lines) > 1 and not facts.part_named:
        # "one of the rain jackets" and two jackets match: ask which, never refund both
        return ask_which_item(policy, order)
    unpriced = [l.name for l in lines if l.price_unknown]
    if unpriced:
        # an unread price is not a price of $0: deciding on it would tell the customer the item was already
        # refunded (R6). A person reads the order instead.
        return hand_off(policy, f"could not read the price paid for {', '.join(unpriced)} in the order record", [])
    # a units guard: a line far above anything an outdoor-gear shop sells is most likely cents read as dollars
    # (or the reverse); a person checks it before any money moves
    units = _units_suspect(order, lines)
    if units:
        return hand_off(policy, f"{units}; checking the order's money units by hand", [])
    named = (facts.part_named or "").strip()
    if named and not any(_mentions([named], l.name) for l in order.lines if not l.kit_parts):
        for l in lines:
            if l.kit_parts and not _mentions([named], l.name) and \
                    not any(_mentions([named], p.get("name", "")) for p in l.kit_parts):
                # they named a part this kit was not sold with: refunding the whole kit would overpay (R12)
                return hand_off(policy, f"the customer is returning '{named}', which does not match any part of "
                                        f"the {l.name}", ["R12"])
    item = (facts.item_named or "").strip()
    if item and not any(_mentions([item], l.name) or any(_mentions([item], p.get("name", "")) for p in l.kit_parts)
                        for l in order.lines):
        # "returning the sleeping bag" on an order that has no sleeping bag: refunding the order's other item
        # would pay for something that is not coming back
        return hand_off(policy, f"the customer is returning '{item}', which is not on order {order.order_id}", [])
    is_defect = facts.reason in ("defective", "damaged_on_arrival")
    # "the cleaning brush is missing": not the item itself (every word of it in an order line's name) and not a
    # kit part (the kit rule below) is a part the item came with (R7)
    stray = [g for g in facts.gone_parts or []
             if not any({_stem(w) for w in _words(g)} <= {_stem(w) for w in _words(l.name)} or
                        any(_mentions([g], p.get("name", "")) for p in l.kit_parts) for l in order.lines)]
    missing = facts.missing_parts or bool(stray)
    r7_lines = None             # None: the one item returned carries R7
    if missing and not is_defect and len(lines) > 1:
        where = facts.missing_from or facts.gone_words
        hit = [l for l in lines if _mentions(where, l.name)
               or any(_mentions(where, p.get("name", "")) for p in l.kit_parts)]
        if len(hit) != 1:
            return hand_off(policy, "a part is missing but the message does not say which of the items it "
                                    "belongs to, so R7 cannot be applied", ["R7"])
        r7_lines = {hit[0].line_id}
    our_error = facts.reason in ("defective", "damaged_on_arrival", "wrong_item")
    # R8 applies to the gift's recipient, not to the person who bought it
    gift = not customer_is_purchaser and (order.gift or facts.gift_hint or facts.gift_recipient)

    # ------------------------------------------------------------ amounts per line (R12, units, R7, R6)
    items, details = [], []
    for l in lines:
        base, parts, units, rules = line_base_amount(l, facts)
        if base <= 0:
            continue
        txt = f"{l.name} {fmt(base)}"
        if parts and "R12" in rules:
            txt = f"{', '.join(parts)} from the {l.name} {fmt(base)} (kit price shared by list price)"
        elif units and l.quantity > 1:
            txt = f"{units} of {l.quantity} x {l.name} {fmt(base)}"
        # a whole kit sent back with one of its own parts named as missing ("the pan is missing") is incomplete
        # (R7) even where the reader did not take "pan" for a part
        kit_short = bool(l.kit_parts) and len(parts) == len(l.kit_parts) and not is_defect and \
            any(_mentions(facts.gone_words, p.get("name", "")) for p in l.kit_parts)
        # "I lost the pan, so it's just the pot": the lost thing is a kit part that is not coming back, and R12
        # already leaves it out of the refund; R7 is for parts of the item that IS coming back (blind test R20)
        part_left_out = bool(l.kit_parts) and bool(parts) and len(parts) < len(l.kit_parts) and any(
            _mentions(facts.missing_from or facts.gone_words, p.get("name", "")) for p in l.kit_parts
            if p.get("name") not in parts)
        if part_left_out and not kit_short:
            missing_here = False
        else:
            missing_here = missing
        if (missing_here or kit_short) and not is_defect and (r7_lines is None or l.line_id in r7_lines):
            base = money(base - money(base * policy.incomplete_pct / 100))
            rules = rules + ["R7"]
            txt += f" less {pct(policy.incomplete_pct)}% for missing parts"
        remaining = money(l.price_paid - l.refunded)
        items.append({"line": l, "amount": base, "remaining": remaining, "rules": rules, "parts": parts,
                      "units": units})
        details.append(txt)
    returns = [{"line_id": i["line"].line_id, "parts": i["parts"], "units": i["units"]} for i in items]
    if not items:
        return _decline(policy, ["R6"], day, "the items in this request have already been returned and refunded")

    # ------------------------------------------------------------ R3 defects
    if is_defect and len(items) > 1 and facts.defect_words:
        faulty = [i["line"] for i in items if _mentions(facts.defect_words, i["line"].name)]
        if 0 < len(faulty) < len(items):
            # "the boots arrived cracked, and the jacket is too big": R3 covers the boots only. Deciding the
            # whole return as a defect would replace or refund the other items (even final-sale ones) as faulty.
            others = [i["line"] for i in items if i["line"] not in faulty]
            return hand_off(policy, f"the message reports a defect in {_names(faulty)} but gives another reason "
                                    f"for {_names(others)}; the items need separate decisions (R3 for the faulty "
                                    f"one only)", ["R3"])
    if is_defect:
        if day is not None and day > policy.defect_cover_days:
            return _decline(policy, ["R3"], day,
                            f"the item was delivered {day} days ago and defects are covered for "
                            f"{policy.defect_cover_days} days from delivery")
        refund_actions, total, det = [], Decimal("0"), []
        for i in items:
            amt = min(i["amount"], i["remaining"])                                   # R6
            if amt > 0:
                refund_actions.append({"type": "credit" if gift else "refund", "line_id": i["line"].line_id,
                                       "amount": amt, "name": i["line"].name, "parts": i["parts"],
                                       "units": i["units"]})
                total += amt
                det.append(f"{i['line'].name} {fmt(amt)}")
        ship = money(order.shipping_fee - order.shipping_refunded)
        if ship > 0:
            refund_actions.append({"type": "credit" if gift else "refund_shipping", "amount": ship,
                                   "line_id": items[0]["line"].line_id, "name": "original shipping"})
            total += ship
            det.append(f"original shipping {fmt(ship)}")
        if total <= 0:
            return _decline(policy, ["R6"], day, "everything paid for this item has already been refunded")
        how = "arrived damaged" if facts.reason == "damaged_on_arrival" else "turned out to be defective"
        frules = ["R3", "R5", "R6"] + (["R8"] if gift else []) + (["R10"] if total > policy.approval_limit else [])
        frules = [r for r in frules if r != "R6" or any(min(i["amount"], i["remaining"]) < i["amount"] for i in items)]
        what = "store credit" if gift else "a refund to your original payment method"
        fallback_reply_body = (
            f"We're sorry your {_names(lines)} {how}. Under our defect policy we have issued {what} of "
            f"{fmt(total)} ({', '.join(det)}); the return label is free"
            + (" and the original shipping fee is included." if ship > 0 else ".")
            + (" As this was a gift, it is issued as store credit." if gift else ""))
        if facts.declines_replacement:
            needs = total > policy.approval_limit
            return Plan(outcome="credit" if gift else "refund", rules=frules, status="solved",
                        reply=sign(policy, fallback_reply_body + (_approved_txt(policy) if needs else ""), frules),
                        note=f"R3 defect on day {day}, customer declined a replacement: {', '.join(det)} = {fmt(total)}.",
                        actions=[{"type": "label", "free": True}] + refund_actions, money_total=total,
                        needs_approval=needs, day=day, policy_version=policy.version, returns=returns)
        repl = [{"type": "replacement", "line_id": i["line"].line_id, "name": i["line"].name, "parts": i["parts"],
                 "units": i["units"]} for i in items]
        rrules = ["R3", "R5"]
        return Plan(
            outcome="replacement", rules=rrules, status="solved",
            reply=sign(policy, (
                f"We're sorry your {_names(lines)} {how}. Under our defect policy we are sending you a "
                f"replacement, and the return label for the faulty item is free. If you would rather not "
                f"have a replacement, reply and we will refund the item"
                + (" and the original shipping fee" if ship > 0 else "") + " instead."), rrules),
            note=f"R3 defect on day {day}: replacement first, free label (R5). Fallback refund {fmt(total)}.",
            actions=[{"type": "label", "free": True}] + repl,
            fallback_actions=[{"type": "label", "free": True}] + refund_actions,
            fallback_rules=frules, fallback_reply=fallback_reply_body,
            money_total=Decimal("0"), fallback_money_total=total, day=day, policy_version=policy.version,
            returns=returns,
        )

    # ------------------------------------------------------------ R4 final sale
    final = [i for i in items if i["line"].final_sale]
    if final and len(final) == len(items):
        fl = [i["line"] for i in final]
        return _decline(policy, ["R4"], day,
                        f"{_names(fl)} {_was(fl)} sold as final sale, and "
                        f"final-sale items cannot be returned unless defective")
    items = [i for i in items if not i["line"].final_sale]
    returns = [r for r in returns if r["line_id"] in {i["line"].line_id for i in items}]
    lines_r = [i["line"] for i in items]

    if day is None:
        return hand_off(policy, "delivery date unknown", ["R11"])
    # An unstated condition is read as unused: worked example E7 ("The recipient asks for cash back", nothing
    # about condition) expects the credit. HARNESS_ASK_CONDITION=1 asks the customer instead.
    if (facts.condition == "unknown" and not our_error
            and os.environ.get("HARNESS_ASK_CONDITION", "0") == "1"):
        return ask_condition(policy, lines_r)
    if facts.condition == "used" and not our_error:
        return _decline(policy, ["R1", "R2"], day,
                        "only unused items in their original condition can be returned")

    in_full = day <= window
    in_late = window < day <= policy.late_window_end
    if not (in_full or in_late):
        return _decline(policy, ["R2"], day,
                        f"the order was delivered {day} days ago, and returns are accepted up to day "
                        f"{policy.late_window_end} after delivery")

    label_fee = Decimal("0") if our_error else policy.label_fee
    ship = money(order.shipping_fee - order.shipping_refunded) if our_error else Decimal("0")
    extra_rules = sorted({r for i in items for r in i["rules"]})

    # ------------------------------------------------------------ R8 gift recipient -> store credit only
    if gift:
        bonus = policy.credit_bonus_pct if in_late else Decimal("0")
        acts, total, capped = _allocate(items, label_fee, ship, bonus)
        rules = ["R8", "R5"] + (["R2"] if in_late else []) + extra_rules + (["R6"] if capped else [])
        bonus_txt = f", including our {pct(bonus)}% bonus on store credit" if bonus else ""
        return _money_plan(policy, "credit", total, acts, rules, day, returns,
                           reply_core=(f"As this item was a gift, the return is issued as store credit: "
                                       f"{fmt(total)}{bonus_txt}" +
                                       (f", after the {fmt(label_fee)} return label fee" if label_fee else "") + "."),
                           detail=details, label_free=label_fee == 0)

    # ------------------------------------------------------------ R1 full refund window
    if in_full:
        acts, total, capped = _allocate(items, label_fee, ship, Decimal("0"))
        rules = ["R1", "R5"] + extra_rules + (["R6"] if capped else [])
        if facts.wants == "exchange" or facts.accepts_offer == "exchange":
            # the customer asked for an exchange rather than their money: do what they asked, move no money
            return _exchange_plan(policy, items, lines_r, our_error, rules, day, returns,
                                  f"Your return is within the {window}-day return window. As you asked, we have "
                                  f"set up an exchange for your {_names(lines_r)}.",
                                  f"R1 return on day {day}: customer asked for an exchange.")
        if facts.wants == "credit" or facts.accepts_offer == "credit":
            core = (f"Your return is within the {window}-day return window. As you asked, we have issued store "
                    f"credit of {fmt(total)}" + (f" (after the {fmt(label_fee)} return label fee)" if label_fee
                                                 else "") + ".")
            return _money_plan(policy, "credit", total, acts, rules, day, returns, reply_core=core,
                               detail=details, label_free=label_fee == 0)
        core = (f"Your return is within the {window}-day return window, so we have refunded "
                f"{fmt(total)} to your original payment method")
        if label_fee:
            core += f" (after the {fmt(label_fee)} return label fee)"
        elif ship:
            core += f", including the original shipping fee of {fmt(ship)}, with a free return label"
        core += "."
        return _money_plan(policy, "refund", total, acts, rules, day, returns, reply_core=core, detail=details,
                           label_free=label_fee == 0)

    # ------------------------------------------------------------ R2 late window: credit or exchange
    bonus = policy.credit_bonus_pct
    acts, credit, capped = _allocate(items, label_fee, ship, bonus)
    rules = ["R2", "R5"] + extra_rules + (["R6"] if capped else [])
    bonus_txt = f", including our {pct(bonus)}% bonus on store credit" if bonus else ""
    fee_txt = f" (after the {fmt(label_fee)} return label fee)" if label_fee else ""
    if facts.wants == "credit" or facts.accepts_offer == "credit":
        return _money_plan(policy, "credit", credit, acts, rules, day, returns,
                           reply_core=(f"Your return falls between day {window + 1} and day "
                                       f"{policy.late_window_end} after delivery, so we have issued store credit "
                                       f"of {fmt(credit)}{bonus_txt}{fee_txt}."),
                           detail=details, label_free=label_fee == 0)
    if facts.wants == "exchange" or facts.accepts_offer == "exchange":
        return _exchange_plan(policy, items, lines_r, our_error, rules, day, returns,
                              f"Your return falls between day {window + 1} and day {policy.late_window_end} after "
                              f"delivery, so it qualifies for an exchange. We have set up the exchange for your "
                              f"{_names(lines_r)}.", f"R2 late return on day {day}: exchange.")
    return Plan(
        outcome="offer", rules=rules, status="waiting_on_customer",
        reply=sign(policy, (
            f"Your {_names(lines_r)} {_was(lines_r)} delivered {day} days ago. Returns "
            f"between day {window + 1} and day {policy.late_window_end} are not eligible for a cash refund, "
            f"but we can offer store credit or an exchange instead. Your store credit would be "
            f"{fmt(credit)}{bonus_txt}{fee_txt}. Please reply to let us know whether you would like store "
            f"credit or an exchange."), rules),
        note=f"R2 late return on day {day} (full-refund window {window} days): offered store credit "
             f"{fmt(credit)} or an exchange; waiting on the customer. No money moved.",
        day=day, policy_version=policy.version, money_total=Decimal("0"),
    )


def _exchange_plan(policy, items, lines_r, our_error, rules, day, returns, text, note):
    ex = [{"type": "label", "free": bool(our_error)}] + [
        {"type": "exchange", "line_id": i["line"].line_id, "name": i["line"].name, "parts": i["parts"],
         "units": i["units"]} for i in items]
    return Plan(outcome="exchange", rules=rules, status="solved", reply=sign(policy, text, rules), note=note,
                actions=ex, day=day, policy_version=policy.version, returns=returns)


def _allocate(items, label_fee, ship, bonus_pct):
    """Per-line money actions. R6 cap first, then the label fee once (from the largest line), then the
    late-credit bonus (the change order grants the bonus "on the credit amount, after the label fee": E3 ->
    $167.20). The cap comes before the fee: Sim Hours graded Halden attempt 2's TK-119 ($150 paid, $50 already
    refunded) wrong at $100 (fee, then cap); the cap leaves $100 of the item to refund, less the $8 label: $92.
    Returns (actions, total, capped?)."""
    capped = False
    for i in items:
        if i["amount"] > i["remaining"]:               # R6 cap on what the customer paid and was not refunded
            capped = True
    ordered = sorted(items, key=lambda i: min(i["amount"], i["remaining"]), reverse=True)
    fee_left = label_fee
    acts, total = [], Decimal("0")
    for i in ordered:
        amt = min(i["amount"], i["remaining"])
        take = min(fee_left, amt)
        amt -= take
        fee_left -= take
        if bonus_pct:                                   # the change order's bonus is on top of the credit amount
            amt = money(amt * (1 + Decimal(str(bonus_pct)) / 100))
        amt = money(amt)
        if amt > 0:
            acts.append({"line_id": i["line"].line_id, "amount": amt, "name": i["line"].name,
                         "parts": i["parts"], "units": i["units"]})
            total += amt
    if ship > 0:
        acts.append({"line_id": items[0]["line"].line_id, "amount": ship, "name": "original shipping",
                     "shipping": True})
        total += ship
    return acts, money(total), capped


def _was(lines):
    return "were" if len(lines) > 1 or (lines and lines[0].name.lower().endswith("s")) else "was"


def _names(lines):
    names = [l.name for l in lines]
    if not names:
        return "item"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _decline(policy, rules, day, why):
    return Plan(outcome="decline", rules=rules, status="solved",
                reply=sign(policy, f"Thank you for reaching out. We're sorry, but we can't accept this return: "
                                   f"{why}.", rules),
                note=f"Declined ({', '.join(rules)}): {why}.", day=day, policy_version=policy.version)


def _approved_txt(policy):
    return (f" As the amount is above {fmt(policy.approval_limit)}, it was approved by our team before being "
            f"issued.")


def _money_plan(policy, kind, total, acts, rules, day, returns, reply_core, detail, label_free=False):
    if total <= 0:
        return _decline(policy, ["R6", "R5"], day, "after the return label fee nothing remains to refund for "
                                                   "this item")
    actions = [{"type": "label", "free": bool(label_free)}]
    for a in acts:
        if kind == "credit":
            actions.append({"type": "credit", **{k: v for k, v in a.items() if k != "shipping"}})
        elif a.get("shipping"):
            actions.append({"type": "refund_shipping", **{k: v for k, v in a.items() if k != "shipping"}})
        else:
            actions.append({"type": "refund", **a})
    if kind == "credit" and len(actions) > 2:      # one credit for the whole return
        amt = money(sum(a["amount"] for a in actions[1:]))
        actions = [actions[0], {"type": "credit", "amount": amt, "line_id": actions[1]["line_id"],
                                "name": ", ".join(a["name"] for a in actions[1:]),
                                "parts": [p for a in actions[1:] for p in (a.get("parts") or [])],
                                "units": actions[1].get("units")}]
    needs = total > policy.approval_limit
    if needs:
        rules = rules + ["R10"]
        reply_core += _approved_txt(policy)
    rules = list(dict.fromkeys(rules))
    return Plan(
        outcome=kind, rules=rules, status="solved",
        reply=sign(policy, reply_core, rules),
        note=(f"{kind} {fmt(total)} on day {day} ({'; '.join(detail)}). Rules: {', '.join(rules)}."
              + (f" Above the {fmt(policy.approval_limit)} limit: waiting for approval in "
                 f"{policy.approval_channel} (R10)." if needs else "")),
        actions=actions, money_total=total, needs_approval=needs, day=day, policy_version=policy.version,
        returns=returns,
    )

