"""Turn a change order's text into a policy patch, and say what it could not account for.

Deterministic patterns first (they are tested); a model, when available, fills only fields the
patterns did not find. Every field in the patch records the words it came from.

Completeness: every number in the change text must be explained by the patch (a dollar limit, a
day count, a date, a percentage). Numbers left over mean the change was not fully understood; the
harness then asks the requester to restate the numbers, and records any remaining gap.
"""
import re

MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"])}
MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|" \
      r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
DATE = MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?|(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + MON + \
    r"|(\d{1,2})/(\d{1,2})(?:/\d{2,4})?"
RANGE_SEP = r"\s*(?:to|through|thru|until|till|and|-|–|—)\s*"
MONEY = r"(?:\$\s?|usd\s?)(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*(?:dollars|usd|bucks)\b"
OLD_AMOUNT = r"(?:was|previously|formerly|instead of|from|used to be|currently|old|replac\w*)\s*(?:the\s+)?(?:\$\s?|usd\s?)?" \
             r"(\d[\d,]*(?:\.\d+)?)"
WORDNUM = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
           "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
           "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
           "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100}


def words_to_digits(t):
    """'forty-five days' -> '45 days', 'ten percent' -> '10 percent', 'a hundred and fifty dollars' -> '150 dollars'."""
    def conv(m):
        words = re.split(r"[\s-]+(?:and\s+)?", m.group(0).lower().replace(" and ", " "))
        total, cur = 0, 0
        for w in words:
            if w in ("a", "an"):
                cur = cur or 1
                continue
            if w == "hundred":
                cur = (cur or 1) * 100
            elif w in WORDNUM:
                cur += WORDNUM[w]
        return str(total + cur)
    rx = r"\b(?:(?:a|an|one|two|three|four|five|six|seven|eight|nine)\s+hundred(?:\s+and)?[\s-]*)?" \
         r"(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[\s-](?:one|two|three|four|five|six|" \
         r"seven|eight|nine))?|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|" \
         r"fourteen|fifteen|sixteen|seventeen|eighteen|nineteen)\b(?=\s*(?:%|percent|per cent|days?|dollars|" \
         r"usd|bucks|returns|years?|months?|weeks?))"
    return re.sub(rx, conv, t, flags=re.I)


def _amounts(s):
    return [(m.start(), (m.group(1) or m.group(2)).replace(",", "")) for m in re.finditer(MONEY, s, re.I)]
APPROVAL_WORDS = r"(?:approv\w*|sign[- ]?off|signs? off|authori[sz]\w*|okay(?:ed)?|ok'?d|review(?:ed)?|limit|threshold|" \
                 r"check(?:ed)?|look at|see|signed)"


def _md(groups):
    """groups = (mon, day, day2, mon2, num_month, num_day) from DATE."""
    mon, day, day2, mon2, nm, nd = groups
    if nm and nd:
        return f"{int(nm):02d}-{int(nd):02d}"
    mon = mon or mon2
    day = day or day2
    m = next(v for k, v in MONTHS.items() if k.startswith(mon.lower()[:3]))
    return f"{m:02d}-{int(day):02d}"


def parse_change(text, llm=None):
    t = words_to_digits(" ".join((text or "").split()))
    patch, evidence = {}, {}
    sentences = re.split(r"(?<=[.!?;])\s+", t)

    # ---- approval limit: a $ amount in a sentence about approval / sign-off / limits
    for s in sentences:
        if re.search(APPROVAL_WORDS, s, re.I) and _amounts(s) and not re.search(r"label|shipping fee", s, re.I):
            old = {m.group(1).replace(",", "") for m in re.finditer(OLD_AMOUNT, s, re.I)}
            new = [a for _, a in _amounts(s) if a not in old]
            to = re.search(r"(?:to|now|becomes|is now|at|=)\s*(?:\$\s?|usd\s?)?(\d[\d,]*(?:\.\d+)?)", s, re.I)
            if to and to.group(1).replace(",", "") in new:
                pick = to.group(1).replace(",", "")
            elif new:
                pick = new[0]
            else:
                continue
            patch["approval_limit"] = pick
            evidence["approval_limit"] = s
            break

    # ---- holiday / date-range window
    rng = re.search(r"(?:" + DATE + r")" + RANGE_SEP + r"(?:" + DATE + r")", t, re.I)
    if rng:
        g = rng.groups()
        start, end = _md(g[0:6]), _md(g[6:12])
        tail = t[rng.end(): rng.end() + 160]
        head = t[max(0, rng.start() - 160): rng.start()]
        # the day count nearest the date range, skipping the one that belongs to "other orders"/"otherwise"
        OTHER = r"otherwise|other orders?|all other|remaining|everything else|\belse\b|rest of|non-holiday|regular|normal"
        cands = []
        for m_ in re.finditer(r"(\d+)\s*(?:-\s*)?days?", tail):
            ctx_ = tail[max(0, m_.start() - 25): m_.end() + 15]
            if not re.search(OTHER, ctx_, re.I):
                cands.append((m_.start(), m_))
        for m_ in re.finditer(r"(\d+)\s*(?:-\s*)?days?", head):
            ctx_ = head[max(0, m_.start() - 25): m_.end() + 15]
            if not re.search(OTHER, ctx_, re.I):
                cands.append((len(head) - m_.end(), m_))
        md = min(cands, key=lambda c: c[0])[1] if cands else None
        if md:
            patch["holiday_start"], patch["holiday_end"] = start, end
            patch["holiday_window_days"] = int(md.group(1))
            evidence["holiday"] = rng.group(0) + " ... " + md.group(0)
        m2 = re.search(r"(?:other|all other|remaining|everything else|rest of the|non-holiday)[^.;]{0,40}?"
                       r"(?:keep|stay|remain|get|at|have)\D{0,20}(\d+)", t, re.I)
        if m2:
            patch["window_days"] = int(m2.group(1))
            evidence["window_days"] = m2.group(0)
    elif not re.search(r"holiday|season|between|deliver(?:ed|ies) (?:from|in|during)|orders? (?:from|placed)", t, re.I):
        # a single new window only when the text does not talk about a date-limited window we failed to read
        # 2026-12-19 blind test: "a 45-day window for full refunds", "refunds are allowed within 45 days" and
        # "change the refund window to 45 days" were not read, and the change went live without its new window
        m = re.search(r"(\d+)\s*(?:-\s*)?days?\s+(?:for (?:a )?full refund|(?:full[- ])?refund window|to return)", t, re.I) \
            or re.search(r"(?:full[- ]refund|refund|return) window[^.;]{0,40}?(\d+)\s*(?:-\s*)?days?", t, re.I) \
            or re.search(r"(\d+)\s*(?:-\s*)?days?\s+(?:return |refund |full[- ]refund )?window"
                         r"(?:[^.;]{0,20}?(?:full )?refunds?|[^.;]{0,20}?returns?)", t, re.I) \
            or re.search(r"(?:full refunds?|refunds?|returns?)[^.;]{0,30}?\bwithin (\d+)\s*days?", t, re.I)
        if m:
            patch["window_days"] = int(m.group(1))
            evidence["window_days"] = m.group(0)

    # ---- bonus on store credit
    for s in sentences:
        if re.search(r"credit", s, re.I) and not re.search(r"missing|incomplete|without (?:the |its )?part", s, re.I):
            P = r"(\d+(?:\.\d+)?)\s*(?:%|percent|per cent)"
            m = re.search(P + r"\s*(?:(?:store|shop)?[- ]?credit[- ]?)?(?:bonus|extra|more|uplift|on top|top-?up|higher|added|additional|increase)", s, re.I) \
                or re.search(r"(?:bonus|extra|uplift|top-?up|boost)[^.;%]{0,40}?" + P, s, re.I) \
                or re.search(r"\+\s*" + P, s, re.I) \
                or re.search(r"\b(?:add|adds|adding|added|plus|increase[sd]?(?: it)?(?: by)?|rais(?:e|es|ed|ing)(?: it)?"
                             r"(?: by)?|boost(?:s|ed)?(?: it)?(?: by)?|grow(?:s)? by)\s+(?:an? )?(?:additional |extra )?" + P,
                             s, re.I)
            if m:
                patch["credit_bonus_pct"] = m.group(1)
                evidence["credit_bonus_pct"] = s
                break

    # ---- other numbers the policy has
    m = re.search(r"label fee[^.;$]{0,80}?(?:to|of|is|=|now)?\s*\$\s?(\d+(?:\.\d+)?)", t, re.I) or \
        re.search(r"\$\s?(\d+(?:\.\d+)?)\s*(?:return\s*)?label", t, re.I)
    if m:
        patch["label_fee"] = m.group(1)
        evidence["label_fee"] = m.group(0)
    else:
        # the fee taken away with no number: "dropping the label fee", "return labels are free from now on"
        m = re.search(r"(?:drop\w*|waiv\w*|remov\w*|scrap\w*|eliminat\w*|no longer (?:charg\w*|tak\w*)|"
                      r"(?:get )?rid of|no more)\s+(?:the |our |a |any )?(?:return[- ]?)?label fees?|"
                      r"(?:return[- ]?)?label fees? (?:is|are|will be) (?:dropped|waived|removed|gone|scrapped|zero)|"
                      r"(?:return[- ]?)?labels? (?:is|are|will be) (?:now )?free|free (?:return[- ]?)?labels?", t, re.I)
        if m:
            patch["label_fee"] = "0"
            evidence["label_fee"] = m.group(0)
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent)[^.;]{0,50}(?:missing|incomplete)|(?:missing|incomplete)[^.;]{0,50}?"
                  r"(\d+(?:\.\d+)?)\s*(?:%|percent)", t, re.I)
    if m:
        patch["incomplete_pct"] = m.group(1) or m.group(2)
        evidence["incomplete_pct"] = m.group(0)
    m = re.search(r"(?:late|store credit|exchange)[^.;]{0,60}?(?:up to|until|through|to) day (\d+)|day \d+ to day (\d+)|"
                  r"late returns?[^.;]{0,30}?(?:up to|until|within) (\d+) days?", t, re.I)
    if m:
        patch["late_window_end"] = int(m.group(1) or m.group(2) or m.group(3))
        evidence["late_window_end"] = m.group(0)
    m = re.search(r"more than (\d+) returns|(\d+) or more returns", t, re.I)
    if m:
        patch["max_returns_90d"] = int(m.group(1)) if m.group(1) else int(m.group(2)) - 1
        evidence["max_returns_90d"] = m.group(0)
    m = re.search(r"defects?[^.;]{0,60}?(\d+)\s*(year|month|day)s?", t, re.I)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        patch["defect_cover_days"] = n * (365 if unit == "year" else 30 if unit == "month" else 1)
        evidence["defect_cover_days"] = m.group(0)

    source = "patterns"
    left = unexplained_numbers(t, patch)
    if left and llm is not None and getattr(llm, "available", False):
        out = llm.complete_json(
            "You convert a shop's returns-policy change into a JSON patch. Keys allowed: approval_limit (dollars; "
            "refunds strictly above it need approval), window_days, holiday_start (MM-DD), holiday_end (MM-DD), "
            "holiday_window_days, credit_bonus_pct, label_fee, incomplete_pct, late_window_end, defect_cover_days, "
            "max_returns_90d. Only include keys the text changes. Return only JSON.",
            "Change order:\n<<<\n" + t[:3000] + "\n>>>", max_tokens=300)
        if isinstance(out, dict):
            for k, v in out.items():
                if k not in patch and v not in (None, ""):
                    patch[k] = v
                    evidence[k] = "model"
                    source = "patterns+model"
    return patch, evidence, source


def _num_forms(v):
    try:
        f = float(str(v).replace(",", ""))
    except ValueError:
        return set()
    forms = {str(v), f"{f:g}"}
    if f.is_integer():
        forms.add(str(int(f)))
    return forms


def merge_clarification(patch, evidence, answer_patch, answer_evidence, who):
    """A person's restatement is authoritative for every value it states."""
    for k, v in answer_patch.items():
        if patch.get(k) != v:
            evidence[k] = f"clarified by {who}: {answer_evidence.get(k, '')}"[:300]
        patch[k] = v
    return patch, evidence


def conservative_limit(text, patch, base_policy):
    """If an approval-looking amount is still unexplained, never let the limit end up above it:
    more approvals is the safe direction."""
    t = words_to_digits(text or "")
    cur = float(patch.get("approval_limit", base_policy.get("approval_limit", 250)))
    for s in re.split(r"(?<=[.!?;])\s+", t):
        if re.search(APPROVAL_WORDS, s, re.I):
            for _, a in _amounts(s):
                try:
                    v = float(a)
                except ValueError:
                    continue
                if 0 < v < cur:
                    cur = v
    return cur


def _key_kind(k):
    k = str(k)
    if k in ("approval_limit", "label_fee") or k.endswith(("_usd", "_amount", "_fee")):
        return "money"
    if k.endswith("_pct"):
        return "pct"
    if k.endswith(("_days", "_end")) or k == "window_days":
        return "days"
    return "other"


def _num_kind(text, start, end):
    """What a number in the text is: '$10' money, '10%' a percentage, '45 days' days, else not said."""
    before, after = text[max(0, start - 2):start], text[end:end + 9].lower()
    if "$" in before:
        return "money"
    if re.match(r"\s*(%|percent|per cent)", after):
        return "pct"
    if re.match(r"\s*(-\s*)?days?\b", after):
        return "days"
    return None


def unexplained_numbers(text, patch, base_policy=None):
    """Numbers in the change text that neither the patch nor the unchanged policy accounts for. A number only
    counts as explained by a value of its own kind: "$10" is not explained by a 10% bonus."""
    text = words_to_digits(text or "")
    forms = []                              # (kind, forms) of every value the text may be talking about
    for k, v in list(patch.items()) + [(k, v) for k, v in (base_policy or {}).items()
                                       if isinstance(v, (int, float, str))]:
        if k in ("holiday_start", "holiday_end"):
            try:
                mm, dd = str(v).split("-")
                forms.append(("date", {str(int(mm)), str(int(dd)), dd}))
            except ValueError:
                pass
        else:
            forms.append((_key_kind(k), _num_forms(v)))
    out = []
    for m in re.finditer(r"\d+(?:[.,]\d+)?", text):
        n = m.group(0)
        if re.fullmatch(r"(19|20)\d\d", n):
            continue
        kind = _num_kind(text, m.start(), m.end())
        if not any((kind is None or kind == k or (kind == "days" and k == "date")) and (_num_forms(n) & f)
                   for k, f in forms):
            out.append(n)
    return out


def clarifying_question(patch, left):
    have = ", ".join(f"{k}={v}" for k, v in patch.items()) or "nothing yet"
    return (f"To apply your change exactly, please restate each new number in one line each: the approval limit "
            f"in dollars, the full-refund window in days and the delivery dates it applies to (from Month Day to "
            f"Month Day), and any store-credit bonus in percent. I read: {have}; I could not place: "
            f"{', '.join(left)}.")[:500]
