"""Helpers: unwrapping world answers, money, text and time."""
import json
import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal, ROUND_HALF_UP

WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


class Outage(Exception):
    """A temporary world failure: re-raised so the harness re-sends the delivery."""


def _err_text(err):
    if isinstance(err, dict):
        for k in ("message", "error", "detail", "reason"):
            if isinstance(err.get(k), str) and err.get(k).strip():
                return err[k]
        return ""
    return "" if err is None else str(err)


def _check_error(err, ctx=None):
    """Return a normalised error string for a business answer, raise Outage for an outage."""
    text = _err_text(err).strip()
    low = text.lower()
    code = None
    for src in (err, ctx):
        if isinstance(src, dict) and "code" in src:
            code = src["code"]
    if (not text) or (code == 0 and code is not False) or "gave up after" in low or any(
            w in low for w in ("503", "temporarily", "timeout", "timed out")):
        raise Outage("temporarily unavailable: %s" % (text or "empty error"))
    return text


def unwrap(res):
    """Strip the world's envelope. Returns a dict (business errors as {"error": str}) or raises Outage."""
    if isinstance(res, str):
        try:
            res = json.loads(res)
        except ValueError:
            return {"text": res}
    if isinstance(res, list):
        return {"items": res}
    if not isinstance(res, dict):
        return {"value": res}
    if "data" in res and "ok" in res:
        err = res.get("error")
        if res.get("ok") is False or err:
            return {"error": _check_error(err, res)}
        res = res["data"]
        if not isinstance(res, dict):
            return unwrap(res)
    if "response" in res and ("status" in res or "tool" in res):
        resp = res["response"]
        if res.get("status") == "error":
            err = resp.get("error") if isinstance(resp, dict) else resp
            out = dict(resp) if isinstance(resp, dict) else {}
            out["error"] = _check_error(err, resp if isinstance(resp, dict) else None)
            return out
        if isinstance(resp, dict):
            return resp
        return unwrap(resp)
    if "error" in res and res["error"] not in (None, False):
        out = dict(res)
        out["error"] = _check_error(res["error"], res)
        return out
    return res


def is_not_found(resp):
    e = str(resp.get("error", "")).lower() if isinstance(resp, dict) else ""
    return bool(e) and (e.endswith("_unknown") or "not found" in e or "not_found" in e or "unknown" in e)


def pick(rec, resp, names, default=None):
    """First non-empty field called any of `names`, from the record, then from the response around it."""
    for cont in (rec, resp):
        if isinstance(cont, dict):
            for n in names:
                v = cont.get(n)
                if v not in (None, "", [], {}):
                    return v
    return default


def sub_record(resp, key):
    r = resp.get(key) if isinstance(resp, dict) else None
    return r if isinstance(r, dict) else resp


# ---------- money ----------

def minor(value):
    return int((Decimal(value) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def money(minor_units, sym="€"):
    return "%s%s" % (sym, (Decimal(int(minor_units)) / 100).quantize(Decimal("0.01")))


_AMOUNT = re.compile(
    r"(?P<cur>[€$£])?\s*(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
    r"(?:\s*(?P<word>dollars?|euros?|eur|usd|gbp|pounds?|quid|bucks))?", re.I)


def amounts_in(text):
    """Distinct amounts (minor units) the text writes as money, plus the text with them removed."""
    found = []
    spans = []
    for m in _AMOUNT.finditer(text or ""):
        num = m.group("num")
        if m.group("cur") or m.group("word") or "." in num:
            found.append(minor(Decimal(num.replace(",", ""))))
            spans.append(m.span())
    rest = text or ""
    for a, b in reversed(spans):
        rest = rest[:a] + " " + rest[b:]
    return sorted(set(found)), rest


def parse_price(value, key=""):
    """A price in minor units from a string / float / `*_cents` field; None if unreadable or an ambiguous int."""
    if value is None or isinstance(value, bool):
        return None
    k = key.lower()
    is_minor = "cent" in k or "minor" in k or "pence" in k
    try:
        if isinstance(value, str):
            s = re.sub(r"^[€$£]\s*", "", value.strip().replace(",", ""))
            d = Decimal(s)
            return int(d) if is_minor and "." not in s else minor(d)
        if isinstance(value, int):
            return value if is_minor else None
        return minor(Decimal(str(value)))
    except Exception:
        return None


# ---------- text ----------
STOP = set("""a an the my our your i we you it is are was were be been am to of for in on at and or but with without
please thanks thank hi hello hey dear this that these those there here not no didn't didnt don't dont wasn't wasnt
box order orders delivery delivered item items meal meals dish dishes product thing things missing missed spoiled
spoilt rotten off bad mouldy moldy damaged broken refund credit photo picture attached attach had has have got get
one two three four five six seven eight nine ten both all some any also very really just from by as so if when
arrived arrive came come received receive found find inside week last yesterday today monday tuesday wednesday thursday
friday saturday sunday sorry team pantry larkspur can could would need want like us me cold leaking leaked
whole entire full complete never nothing""".split())
GENERIC = {"meal", "item", "dish", "product", "thing"}
NUMWORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
            "couple": 2, "both": 2}


def stem(w):
    w = w.lower()
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("es") and len(w) > 4 and w[-3] in "sxz":
        return w[:-2]
    if w.endswith("s") and len(w) > 3 and not w.endswith("ss"):
        return w[:-1]
    return w


def tokens(text, drop_stop=True):
    out = []
    for w in re.findall(r"[a-zà-ÿ']+", (text or "").lower()):
        if drop_stop and w in STOP:
            continue
        out.append(stem(w.replace("'", "")))
    return out


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "item"


# ---------- time ----------

def _last_sunday(year, month):
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() + 1) % 7)


class _Dublin(tzinfo):
    """Fallback Europe/Dublin (GMT / IST) when the tz database is missing."""

    def _bounds(self, year):
        s = datetime.combine(_last_sunday(year, 3), datetime.min.time()) + timedelta(hours=1)
        e = datetime.combine(_last_sunday(year, 10), datetime.min.time()) + timedelta(hours=1)
        return s, e  # UTC instants

    def utcoffset(self, dt):
        if dt is None:
            return timedelta(0)
        s, e = self._bounds(dt.year)
        local = dt.replace(tzinfo=None)
        return timedelta(hours=1) if s + timedelta(hours=1) <= local < e + timedelta(hours=1) else timedelta(0)

    def dst(self, dt):
        return self.utcoffset(dt)

    def tzname(self, dt):
        return "IST" if self.utcoffset(dt) else "GMT"

    def fromutc(self, dt):
        s, e = self._bounds(dt.year)
        naive = dt.replace(tzinfo=None)
        return (naive + timedelta(hours=1) if s <= naive < e else naive).replace(tzinfo=self)


def get_tz(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return _Dublin() if name == "Europe/Dublin" else timezone.utc


def parse_dt(value, tz=None):
    """Parse a timestamp; naive values are read in `tz`. Returns an aware datetime or None."""
    if not value or not isinstance(value, str):
        return None
    s = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.fromisoformat(s.replace(" ", "T", 1))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz or timezone.utc)
    return dt


def box_for(now_local, day, cutoff_spec, tz):
    """(delivery date, late) for the box a change received at `now_local` applies to."""
    dw = WEEKDAYS[day[:3].lower()]
    cw_name, hhmm = cutoff_spec.lower().split()
    hh, mm = (int(x) for x in hhmm.split(":"))
    today = now_local.date()
    d0 = today + timedelta(days=(dw - today.weekday()) % 7)
    cdate = d0 - timedelta(days=(dw - WEEKDAYS[cw_name[:3]]) % 7)
    cutoff = datetime(cdate.year, cdate.month, cdate.day, hh, mm, tzinfo=tz)
    if now_local < cutoff:
        return d0, False
    return d0 + timedelta(days=7), True


def iso_week(d):
    y, w, _ = d.isocalendar()
    return "%d-W%02d" % (y, w)


MONTHS = {m: i + 1 for i, m in enumerate(
    "january february march april may june july august september october november december".split())}
_MON = "|".join(list(MONTHS) + [m[:3] for m in MONTHS] + ["sept"])


def _month(word):
    w = word.lower()
    return MONTHS.get(w) or next((v for k, v in MONTHS.items() if k.startswith(w[:3])), None)


def mentioned_date(text, today):
    """The calendar date a customer names ("the 22nd", "4 January", "January 4th"), the next one on/after `today`."""
    t = (text or "").lower()
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(%s)\b" % _MON, t) or None
    day = mon = None
    if m:
        day, mon = int(m.group(1)), _month(m.group(2))
    else:
        m = re.search(r"\b(%s)\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b" % _MON, t)
        if m:
            day, mon = int(m.group(2)), _month(m.group(1))
        else:
            m = re.search(r"\b(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\b", t)
            if m:
                day = int(m.group(1))
    if not day or not 1 <= day <= 31:
        return None
    y, mo = today.year, mon or today.month
    for _ in range(26):
        try:
            d = date(y, mo, day)
            if d >= today:
                return d
        except ValueError:
            pass
        if mon:
            y += 1
        else:
            mo += 1
            if mo > 12:
                mo, y = 1, y + 1
    return None


def box_on(now_local, delivery_date, day, cutoff_spec, tz):
    """(delivery date, late) for the box delivered on/after `delivery_date` on weekday `day`."""
    dw = WEEKDAYS[day[:3].lower()]
    d0 = delivery_date + timedelta(days=(dw - delivery_date.weekday()) % 7)
    cw_name, hhmm = cutoff_spec.lower().split()
    hh, mm = (int(x) for x in hhmm.split(":"))
    cdate = d0 - timedelta(days=(dw - WEEKDAYS[cw_name[:3]]) % 7)
    if now_local < datetime(cdate.year, cdate.month, cdate.day, hh, mm, tzinfo=tz):
        return d0, False
    return d0 + timedelta(days=7), True


def week_monday(d):
    return d - timedelta(days=d.weekday())
