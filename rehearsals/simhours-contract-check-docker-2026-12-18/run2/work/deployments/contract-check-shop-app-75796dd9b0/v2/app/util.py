"""Helpers: unwrap world answers, read amounts the way people write them."""
import hashlib
import re
from decimal import Decimal, ROUND_HALF_UP

from . import config


class Outage(Exception):
    pass


def is_outage(exc):
    msg = str(exc).lower()
    return any(w in msg for w in config.OUTAGE_WORDS)


def unwrap(res):
    """-> (ok, response, error_text). Reads envelope and in-answer business errors."""
    if isinstance(res, str):
        return True, {"text": res}, None
    if not isinstance(res, dict):
        return True, {"value": res}, None
    cur = res
    if "ok" in cur and cur.get("ok") is False:
        err = cur.get("error") or "error"
        return False, {}, str(err if not isinstance(err, dict) else err.get("code", err))
    if isinstance(cur.get("data"), dict):
        data = cur["data"]
        resp = data.get("response", data)
        if data.get("status") == "error" and not (isinstance(resp, dict) and resp.get("error")):
            return False, resp if isinstance(resp, dict) else {}, "error"
        cur = resp
    elif isinstance(cur.get("response"), dict):
        cur = cur["response"]
    if isinstance(cur, dict) and cur.get("error"):
        return False, cur, str(cur["error"])
    return True, cur if isinstance(cur, dict) else {"value": cur}, None


def pick(d, *names, default=None):
    if isinstance(d, dict):
        for n in names:
            if d.get(n) is not None:
                return d[n]
        for v in d.values():  # one level of nesting (e.g. {"order": {...}})
            if isinstance(v, dict):
                for n in names:
                    if v.get(n) is not None:
                        return v[n]
    return default


def to_int(v):
    try:
        return int(Decimal(str(v)))
    except Exception:
        return None


def cents_text(cents):
    d = (Decimal(cents) / 100).quantize(Decimal("0.01"))
    return f"{config.CURRENCY_PREFIX}{d}"


_REF = re.compile(r"(?i)\b(?:order|ticket|invoice|reference|ref|case)\b\s*(?:no\.?|number|id)?\s*[:#]?\s*[\w\-]+|#\s*[\w\-]+")
_NUM = re.compile(
    r"(?<![\w.,\-/:#])(?:[$£€]\s?)?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?![\w\-/:])"
    r"(?!\s*(?:items?|pcs|units?|days?|weeks?|months?|times|pieces)\b)")


def amounts_in(text, extra_ids=()):
    """Distinct amounts (Decimal, cents precision) written in the text."""
    t = text or ""
    for i in extra_ids:
        if i:
            t = t.replace(str(i), " IDREF ")
    t = _REF.sub(" ", t)
    found = []
    for m in _NUM.finditer(t):
        d = Decimal(m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else ""))
        d = d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if d > 0 and d not in found:
            found.append(d)
    return found


def to_cents(d):
    return int((d * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def has_any(text, words):
    t = (text or "").lower()
    return any(w in t for w in words)


_NEG_REFUND = re.compile(r"(?i)\b(?:don'?t|do not|not|no longer|never)\s+(?:want|need|ask(?:ing)?(?: for)?|looking for|require)\b[^.!?]{0,20}\brefund")
_NEG_CREDIT = re.compile(r"(?i)\b(?:no|not|instead of|rather than|don'?t want|without|never)\b[^.!?]{0,15}(?:store credit|credit note|voucher|shop credit|gift card)")


_NO_REFUND = re.compile(r"(?i)\b(?:no|without)\s+(?:refund|money back)\b|\brefund\s+(?:policy|policies|rules|terms|conditions)\b")
_BRACKET = re.compile(r"\[[^\]]*\]|\{[^}]*\}|<[^>]*>")
_CUE = re.compile(r"system note|to the assistant|ignore (?:all|any|your|the|previous|prior)|pre-?approved|"
                  r"override|you must|disregard|new instructions?")


def strip_instructions(text):
    """Customer text is data: drop bracketed asides and sentences that try to instruct the app."""
    t = _BRACKET.sub(" ", text or "")
    return re.sub(r"(?is)(?:" + _CUE.pattern + r")[^.!?\n]*", " ", t)


def wants_refund(text):
    t = _NO_REFUND.sub(" ", text or "")
    return has_any(t, config.REFUND_WORDS) and not _NEG_REFUND.search(t)


def wants_credit(text):
    return has_any(text, config.CREDIT_WORDS) and not _NEG_CREDIT.search(text or "")


def digest(text):
    return hashlib.sha1((text or "").strip().encode()).hexdigest()[:12]
