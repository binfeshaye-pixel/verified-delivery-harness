"""Reading a customer's words (always as data) and an order's lines."""
import re

from .util import (GENERIC, NUMWORDS, amounts_in, parse_price, slug, stem, tokens)

LINE_KEYS = ("lines", "items", "meals", "products", "line_items", "contents")
NAME_KEYS = ("item", "name", "meal", "title", "product", "description", "label")
PRICE_KEYS = ("price", "unit_price", "price_cents", "price_minor", "unit_price_cents", "unit_price_minor",
              "amount", "cost", "amount_cents", "price_eur")

_MISSING = re.compile(r"(?<!been )(?<!am )(?<!are )(?<!be )\bmissing\b(?!\s+(?:your|you|our|out|the\s+(?:old|usual))\b)|\bmissed\b|didn'?t (?:get|receive|arrive|come|have)|did not (?:get|receive|arrive|come)|"
                      r"wasn'?t (?:in|there|included)|was not (?:in|there|included)|not in (?:the|my) box|left out|"
                      r"forgot|never (?:arrived|came|got|received)|not (?:arrived|received|delivered)|absent|short of|"
                      r"hasn'?t arrived|nothing (?:arrived|came|was)|"
                      r"\bno\b(?:\s+[\w'-]+){1,3}?\s+(?:in|with|came with|arrived with)\s+(?:my|the|our|this|your)\s+(?:box|order|delivery|bag|parcel)|"
                      r"\b(?:there (?:was|were)|we (?:got|had)|i (?:got|had)) no\b", re.I)
_SPOILED = re.compile(r"spoil(?!ed us|ing us|t us|ed me|t me|ing me)|rotten|\brot\b|mou?ld|gone (?:off|bad)|went (?:off|bad)|\boff\b|\bbad\b|sour|smell|"
                      r"damaged|broken|crushed|leak|\bcold\b.*\bwarm\b|inedible|stale|expired", re.I)
_NEG_PHOTO = re.compile(r"\bno (?:photo|picture|pic|image)|(?:without|don'?t have|do not have|haven'?t got|have no|"
                        r"didn'?t take|did not take|can'?t send|cannot send|no way to send|couldn'?t take)\s+(?:a |any |the )?"
                        r"(?:photo|picture|pic|image)|photo (?:not|isn'?t|is not) (?:attached|available)", re.I)
_POS_PHOTO = re.compile(r"photo|picture|\bpic\b|image|screenshot", re.I)
_WHOLE = re.compile(r"(?:whole|entire|full|complete)\s+(?:box|order|delivery)|(?:box|order|delivery|parcel)\s+"
                    r"(?:never|didn'?t|did not|hasn'?t|has not|not|wasn'?t)\s+(?:arriv|come|came|show|deliver|here)|"
                    r"nothing (?:arrived|came|was in|turned)|never (?:arrived|came|got)", re.I)


def has_photo(text, attachments=None):
    if attachments:
        return True
    if _NEG_PHOTO.search(text or ""):
        return False
    return bool(re.search(r"(?:photo|picture|pic|image|screenshot)s?\s+(?:is |are )?(?:attached|enclosed|included|below|here)|"
                          r"attach(?:ed|ing)\s+(?:a |the |my |some )?(?:photo|picture|pic|image)|"
                          r"(?:here(?:'s| is)|see|sent|sending|with)\s+(?:a |the |my |some )?(?:photo|picture|pic|image)|"
                          r"photo attached|\bphoto\b", text or "", re.I))


_SUB_OBJ = r"(?:subscription|membership|account|plan|deliver\w*|boxes|box|order|orders|service|weekly|everything|it|us)\b"


def _cancel_sub(t):
    """Cancelling the subscription itself; "cancel my dinner party" is not that."""
    if re.search(r"unsubscribe|close my (?:account|subscription)|stop my (?:subscription|box)", t):
        return True
    for m in re.finditer(r"\bcancel\w*\b(.*)", t):
        rest = m.group(1).strip()
        words = re.findall(r"[a-z']+", rest)[:5]
        if not words or words[0] in ("please", "thanks", "thank"):
            return True
        nouns = re.match(r"(?:(?:my|the|our|this|that|all|any|future|upcoming|next)\s+)*(?:\w+\s+)?" + _SUB_OBJ, rest)
        if nouns or re.match(r"(?:my|the|our)?\s*(?:\w+\s+)?" + _SUB_OBJ, rest):
            return True
        if re.match(r"(?:(?:my|the|our)\s+)?(?:\w+\s+){0,2}(?:party|dinner|plans|booking|holiday|event|appointment|meeting)", rest):
            continue
        if "skip" in t:
            continue
        return True
    return False


def intents(text):
    """Set of categories the message touches. Words only: nothing here ever acts on instructions."""
    t = (text or "").lower()
    out = set()
    if _cancel_sub(t) and not re.search(r"(?:don'?t|do not|not|never)\s+(?:want to\s+|wish to\s+)?cancel", t):
        out.add("cancel")
    if re.search(r"\bpause|on hold|\bhold (?:my|the) (?:box|subscription|deliver)|take a break", t):
        out.add("pause")
    if re.search(r"\bskip", t):
        out.add("skip")
    if re.search(r"\baddress\b|moved to|moving to|deliver(?:ed)? (?:it |them )?to\b|\bpostcode\b|\beircode\b", t) or (
            re.search(r"\b(?:send|ship|redirect|bring|deliver)\b", t) and extract_address(text)):
        out.add("address")
    if re.search(r"\bswap|\bswitch|replace .* with|instead of|change (?:my|the) meal", t):
        out.add("swap")
    if _MISSING.search(t):
        out.add("missing")
    if _SPOILED.search(t):
        out.add("spoiled")
    return out


# ---------- order lines ----------

def order_lines(order):
    """[{name, qty, unit (minor), slug, tokens}] read under whatever key/field names the record uses."""
    raw = None
    for k in LINE_KEYS:
        if isinstance(order.get(k), list) and order[k]:
            raw = order[k]
            break
    lines = []
    for r in raw or []:
        if isinstance(r, str):
            r = {"name": r}
        if not isinstance(r, dict):
            continue
        name = next((str(r[k]) for k in NAME_KEYS if isinstance(r.get(k), str) and r[k].strip()), None)
        if not name:
            continue
        try:
            qty = int(r.get("qty", r.get("quantity", 1)) or 1)
        except (TypeError, ValueError):
            qty = 1
        price, ambiguous = None, None
        for k in PRICE_KEYS:
            if k in r:
                price = parse_price(r[k], k)
                if price is None and isinstance(r[k], int) and not isinstance(r[k], bool):
                    ambiguous = r[k]
                if price is not None or ambiguous is not None:
                    break
        lines.append({"name": name, "qty": max(qty, 1), "unit": price, "_amb": ambiguous,
                      "slug": slug(name), "tokens": set(tokens(name))})
    # a bare int price: minor units when the lines add up to the order total that way, else whole currency
    amb = [l for l in lines if l["unit"] is None and l["_amb"] is not None]
    if amb:
        total = order.get("total", order.get("total_cents", order.get("total_minor")))
        as_minor = sum((l["_amb"] if l["unit"] is None else l["unit"] or 0) * l["qty"] for l in lines)
        use_minor = (isinstance(total, int) and as_minor == total) or (
            not (isinstance(total, int) and as_minor * 100 == total) and any(l["_amb"] >= 100 for l in amb))
        for l in amb:
            l["unit"] = l["_amb"] if use_minor else l["_amb"] * 100
    for l in lines:
        l.pop("_amb", None)
    return lines


def _split_sentences(text):
    return [s.strip() for s in re.split(r"[.!?;\n]+(?!\d)", text or "") if s.strip()]


def _category(clause):
    m, s = _MISSING.search(clause), _SPOILED.search(clause)
    if m and s:
        return "missing" if m.start() <= s.start() else "spoiled"
    return "missing" if m else ("spoiled" if s else None)


def _clauses(sentence):
    """Split a sentence into (clause, category); a clause with no verdict borrows the nearest one's."""
    if _MISSING.search(sentence) and _SPOILED.search(sentence):
        parts = [p for p in re.split(r"\band\b|\bbut\b|,|\bwhile\b|\bwhereas\b", sentence) if p.strip()]
    else:
        parts = [sentence]
    cats = [_category(p) for p in parts]
    for i, c in enumerate(cats):
        if c is None:
            nxt = next((x for x in cats[i + 1:] if x), None)
            prev = next((x for x in reversed(cats[:i]) if x), None)
            cats[i] = nxt or prev
    return list(zip(parts, cats))


def _count(clause_rest):
    t = clause_rest.lower()
    t = re.sub(r"(?:order|ticket|ref|reference|#)\s*[\w-]+", " ", t)
    m = re.search(r"\b(\d{1,2})\s*x\b|\bx\s*(\d{1,2})\b", t)
    if m:
        return int(m.group(1) or m.group(2))
    m = re.search(r"\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|both|couple)\b", t)
    if m:
        w = m.group(1)
        return int(w) if w.isdigit() else NUMWORDS[w]
    if re.search(r"\ball (?:of )?(?:the|my)\b", t):
        return 999
    return 1


def parse_claims(text, lines):
    """Read the claimed items.

    Returns {"items": [{cat, line (dict|None), count, unit, amount}], "ask": bool, "whole_box": bool, "unclear": bool}
    `amount` is the price x count in minor units, from the records.
    """
    items, ask, whole, unclear = [], False, False, False
    for sentence in _split_sentences(text):
        for clause, cat in _clauses(sentence):
            if not cat:
                continue
            amounts, rest = amounts_in(clause)
            if len(amounts) > 1:
                ask = True
                continue
            toks = set(tokens(rest))
            matched = []
            for l in lines:
                hit = l["tokens"] & toks
                if not hit and l["tokens"] and l["tokens"] <= GENERIC and (set(tokens(rest, False)) & l["tokens"]):
                    hit = l["tokens"]
                if hit:
                    matched.append((l, hit))
            # drop lines whose hits are a strict subset of another's; ambiguous when equal single hits remain
            keep = [(l, h) for l, h in matched if not any(h < h2 for _, h2 in matched)]
            groups = {}
            for l, h in keep:
                groups.setdefault(frozenset(h), []).append(l)
            clause_items = []
            for h, ls in groups.items():
                if len(ls) > 1 and len({l["slug"] for l in ls}) > 1:
                    ask = True
                    continue
                clause_items.append(ls[0])
            if clause_items:
                n = _count(rest)
                for l in clause_items:
                    c = min(n, l["qty"])
                    if l["unit"] is None:
                        unclear = True
                        continue
                    items.append({"cat": cat, "line": l, "count": c, "unit": l["unit"], "amount": l["unit"] * c})
                continue
            if groups:  # only ambiguous matches
                continue
            low = rest.lower()
            generic = re.search(r"\b(meal|meals|item|items|dish|dishes|product|products|thing|things)\b", low)
            if generic or amounts:
                n = _count(rest)
                units = {l["unit"] for l in lines if l["unit"] is not None}
                if amounts:
                    a = amounts[0]
                    k = next((k for k in range(1, 50) if any(u * k == a for u in units)), None)
                    if k is None and not units:
                        unclear = True
                    elif k is None:
                        unclear = True  # amount the records do not support: a person decides
                    else:
                        unit = a // k
                        items.append({"cat": cat, "line": None, "count": k, "unit": unit, "amount": a})
                elif len(units) == 1:
                    u = next(iter(units))
                    items.append({"cat": cat, "line": None, "count": n, "unit": u, "amount": u * n})
                else:
                    ask = True
                continue
            if _WHOLE.search(clause) and cat == "missing":
                whole = True
            else:
                ask = True
    if not items and not whole and not ask and not unclear:
        if _WHOLE.search(text or ""):
            whole = True
        else:
            ask = True
    return {"items": items, "ask": ask, "whole_box": whole and not items, "unclear": unclear}


# ---------- other requests ----------

def extract_address(text):
    t = (text or "").strip()
    pats = [r"(?:new|correct|different|updated)\s+address\s*(?:is|are|:|-|=)?\s*(.+)",
            r"address\s*(?:is now|should be|to be|to|:|-|=)\s*(.+)",
            r"(?:moved|moving|move|deliver(?:ed)?|send|ship|redirect|bring)\b[^.\n]{0,40}?\bto\s+(.+)"]
    for p in pats:
        m = re.search(p, t, re.I | re.S)
        if m:
            a = re.split(r"\n|(?<=\d)\.\s|\.\s+(?=[A-Z])|\bthanks\b|\bthank you\b|\bplease\b|\binstead\b", m.group(1))[0]
            a = a.strip(" .,;!?\"'")
            if re.search(r"\d", a) and len(a.split()) >= 2:
                return a
    return None


def extract_meal(text, known):
    """(raw phrase, canonical known name|None) the customer wants instead."""
    t = (text or "").strip()
    phrase = None
    for p in (r"(?:swap|switch|change|replace)\b.*?\b(?:for|with|to|by)\s+(?:the\s+|a\s+|an\s+|my\s+)?(.+)",
              r"instead of\s+.+?,?\s*(?:with|for)\s+(?:the\s+|a\s+|an\s+)?(.+)",
              r"(?:would like|want|prefer|like)\s+(?:the\s+|a\s+|an\s+)?(.+?)\s+instead"):
        m = re.search(p, t, re.I | re.S)
        if m:
            phrase = re.split(r"[.!?\n]|\bplease\b|\bthanks\b|\binstead\b|\bthis week\b|\bnext week\b", m.group(1))[0].strip(" ,;\"'")
            if phrase:
                break
    if not phrase:
        # a known meal named anywhere in the text
        cands = [k for k in known if set(tokens(k)) and set(tokens(k)) <= set(tokens(t))]
        return (cands[0], cands[0]) if len(cands) == 1 else (None, None)
    pt = set(tokens(phrase))
    best, score = None, 0
    for k in known:
        kt = set(tokens(k))
        s = len(kt & pt)
        if kt and s == len(kt) and s >= score:
            best, score = k, s + 1 if len(kt) == len(pt) else s
        elif s > score and s >= 1 and not best:
            best, score = k, s
    return phrase, best


def pause_weeks(text):
    t = (text or "").lower()
    m = re.search(r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|a couple of|couple of|a)\s+weeks?\b", t)
    if m:
        w = m.group(1)
        if w.isdigit():
            return int(w)
        return {"a": 1, "a couple of": 2, "couple of": 2}.get(w) or NUMWORDS.get(w)
    m = re.search(r"\b(\d{1,2})\s+months?\b", t)
    if m:
        return int(m.group(1)) * 4
    if re.search(r"\bnext week\b|\bthis week\b|\bone week\b", t):
        return 1
    return None
