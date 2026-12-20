"""Discovery for any client: ask each person what they know, follow up on gaps, and write the mold.

  round 1    questions written for each person from their role and the client's request, then each person's
             suggested questions word for word, the questions that drew rules from this client before
             (checks/questions/, HARNESS_KNOWN_QUESTIONS) and a few plain questions (PLAIN_QUESTIONS)
  round 2+   the analyst model reads every answer so far, lists what is still unknown or contradictory and
             who would know, and asks follow-ups (at most HARNESS_FOLLOWUPS, default 40, at most 10 a round, over up
             to eight rounds; stops when the analyst lists nothing more, or after two rounds in a row with no new
             question; 56 questions in all: 60 minus HARNESS_QUESTION_RESERVE, kept for a change order)
  probe      read-only tools are called on the practice copy to learn the real shape of the records
  mold       requirements, each with the answer it came from (persona + question); anything nobody said is a
             default, marked `default: true` with the reason it was chosen; decisions with their reasons
  audit      before the build, audit_sources (no model) checks every stated requirement against the answer, page
             or change order it cites; one without support becomes a default, with the reason

Every question and answer is appended to conversations/<product>/<order>.jsonl as it happens.
Without a model, the role question bank in discovery.py is used and each answer becomes a requirement.
"""
import glob
import json
import os
import re
import time

from .agents import clip, complete_json
from .discovery import GENERIC, MAX_QUESTIONS, QUESTION_BANK, _answer_text, people_from_view
from .scripted_world import guess_kind
from .shapes import parse_json_text, walk

FACTORY_TOOLS = {"ask_person", "mark_build_complete", "report_change_live", "practice_reset", "view"}

ANALYST = ("You are the analyst of a software factory. A client ordered an app; you find out what the client's "
           "people know that the request does not say - rules, exact numbers, exceptions, who approves what, "
           "what must never happen, scheduled work, how replies must look. Ask short, specific questions, one "
           "topic each, to the person whose role makes them the one who knows. Return only JSON.")


def _log(conv_path, rec):
    os.makedirs(os.path.dirname(conv_path), exist_ok=True)
    with open(conv_path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), **rec}, default=str) + "\n")


def app_tools(tool_list):
    return [t for t in tool_list or [] if t.get("name") not in FACTORY_TOOLS]


def _harvest(obj, values):
    for _, d in walk(obj):
        for k, v in d.items():
            if isinstance(v, (str, int)) and not isinstance(v, bool) and (str(k).endswith("id") or
                                                                        "email" in str(k).lower()):
                values.setdefault(str(k).lower(), []).append(v)


def probe(fw, tools, view, log, max_calls=45, per_list=25, words=()):
    """Sample records from read-only tools on the practice copy, so builder and examiner see real shapes.
    Tools that need no arguments (lists) go first; the ids they return then fill the arguments of the get tools,
    so a `view` that names no ids still yields samples."""
    # ids found in a service's own answers fill that service's arguments first (policy_list's page ids for
    # policy_read); ids from other services next; the view's ids (the scenario's own id, "larkspur-pantry") last.
    # Larkspur attempt 2 (2026-12-18) asked for ticket, order and page "larkspur-pantry" and sampled no record.
    values, by_ns, from_view = {}, {}, {}
    _harvest(parse_json_text(view), from_view)
    reads = [t for t in tools if guess_kind(t["name"]) == "read"]

    def ns(name):
        return str(name).split("_", 1)[0]

    def candidates(tool_name, a):
        al = a.lower()
        own = by_ns.get(ns(tool_name)) or {}
        for pool in (own, values, from_view):
            if pool.get(al):
                return pool[al]
        # a looser match ("page_id" <- a page list's "id") only within the service's own answers, then the view
        for pool in (own, from_view):
            near = next((v for k, v in pool.items() if k.endswith(al) or al.endswith(k)), None)
            if near:
                return near
        return None

    def needs(t):
        # the arguments a tool requires; optional filters are left out (2026-12-19 blind test: a policy list
        # with an optional "category" was never called). A schema that lists no "required" at all is read as
        # needing every property it names.
        schema = t.get("inputSchema") or {}
        props = schema.get("properties") or {}
        return list(schema["required"]) if isinstance(schema.get("required"), list) else list(props)

    def free_text(t):
        # a search tool whose only required arguments are free text (helpdesk_search {"query"}): filled with words
        # from the client's request, so its hits give real ticket and order ids. Larkspur attempt 3 (2026-12-19)
        # sampled no real order: the builder never saw that order lines are {"item", "kind", "price": "12.50",
        # "qty"} and its app asked "which item?" of customers who had named the item (34 tickets).
        req = needs(t)
        return bool(req) and all(str(a).lower() in FREE_TEXT_ARGS for a in req)

    reads.sort(key=lambda t: 0 if not needs(t) else 1 if free_text(t) else 2)
    samples, n = {}, 0

    def sample(t, args, label):
        nonlocal n
        try:
            # retried like any call: a 502 from Sim Hours here (seen at Larkspur attempt 1's start, 2026-12-18)
            # must not leave the builder and examiner without the real shapes and the policy pages
            res = fw.call(t["name"], args)
            samples[label] = {"args": args, "result": res}
            got = res if isinstance(res, (dict, list)) else parse_json_text(res)
            _harvest(got, values)
            _harvest(got, by_ns.setdefault(ns(t["name"]), {}))
        except Exception as e:  # noqa: BLE001
            samples[label] = {"args": args, "error": str(e)[:300]}
        n += 1

    used = {}
    for t in reads:
        if n >= max_calls:
            break
        req = needs(t)
        if free_text(t):
            for w in list(dict.fromkeys(str(x) for x in words if x))[:3]:
                if n >= max_calls:
                    break
                sample(t, {a: w for a in req}, f"{t['name']} {req[0]}={w}")
            continue
        args = {}
        for a in req:
            cand = candidates(t["name"], a)
            if cand:
                args[a] = cand[0]
        if req and len(args) < len(req):
            continue
        used[t["name"]] = dict(args)
        sample(t, args, t["name"])
        # a get tool with one argument filled from its own service's list (policy_read <- policy_list's pages):
        # read every listed item, not just the first. Larkspur attempt 2 read one of two policy pages and missed
        # the refund window ("contact us within 7 days") written on the other.
        if len(req) == 1:
            own = by_ns.get(ns(t["name"])) or {}
            al = req[0].lower()
            listed = own.get(al) or next((v for k, v in own.items() if k.endswith(al) or al.endswith(k)), None) or []
            for v in list(dict.fromkeys(str(x) for x in listed))[1:per_list]:
                if n >= max_calls:
                    break
                sample(t, {req[0]: v}, f"{t['name']} {req[0]}={v}")
    # second pass: a get tool that was asked with an id that turned out unknown (or a placeholder from the view)
    # is asked again once with an id a later answer gave (helpdesk_get_ticket -> order_id -> orders_get)
    for t in reads:
        if n >= max_calls:
            break
        name, req = t["name"], needs(t)
        if not req or free_text(t) or (name in samples and not _failed(samples[name])):
            continue
        args = {}
        for a in req:
            own = by_ns.get(ns(name)) or {}
            cand = values.get(a.lower()) or own.get(a.lower())
            if cand:
                args[a] = cand[0]
        if len(args) == len(req) and args != used.get(name):
            sample(t, args, f"{name} (real id)")
    log("probe", tools=list(samples))
    return samples


FREE_TEXT_ARGS = {"query", "q", "search", "text", "term", "terms", "keyword", "keywords"}
_STOP = {"customers", "write", "build", "handles", "these", "systems", "keeps", "their", "about", "with", "that",
         "this", "from", "what", "which", "where", "there", "would", "should", "please", "team", "talk", "right"}


def search_words(text):
    """Words from the client's request to try in a search tool: longer, content-bearing words first."""
    ws = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]{4,}", str(text or ""))]
    return [w for w in dict.fromkeys(ws) if w not in _STOP][:6]


def _failed(sample):
    """True when a probe sample is an error or a business refusal ({"error": "order_unknown"})."""
    if "error" in sample:
        return True
    for _, d in walk(sample.get("result")):
        if d.get("status") == "error" or (isinstance(d.get("error"), str) and d.get("error")):
            return True
    return False


def _norm_q(q):
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(q).lower()).split())


def _same_q(a, b, threshold=0.6):
    """Two questions are the same if most of their words are shared (Jaccard similarity)."""
    wa, wb = set(_norm_q(a).split()), set(_norm_q(b).split())
    return bool(wa | wb) and len(wa & wb) / len(wa | wb) >= threshold


# questions kept back for a change order's clarifications: the world's question limit covers the whole run
QUESTION_CAP = MAX_QUESTIONS - int(os.environ.get("HARNESS_QUESTION_RESERVE", "4"))


def _ask(fw, conv, oid, persona, q, rnd, why, qa, log):
    if len(qa) >= QUESTION_CAP or any(r.get("limit") for r in qa):
        # never past the world's limit (2026-12-19 blind test: 66 asked against a limit of 60)
        return
    limit = False
    try:
        raw = fw.call("ask_person", {"persona_id": persona, "question": q[:500]})
        ans = _answer_text(raw)
        if ans is None:
            limit = bool(re.search(r"limit|budget|exhaust|too many|quota", json.dumps(raw, default=str), re.I))
            log("ask_refused", persona=persona, result=json.dumps(raw, default=str)[:300])
    except Exception as e:  # noqa: BLE001
        ans, err = None, str(e)[:300]
        limit = bool(re.search(r"limit|budget|exhaust|too many|quota", err, re.I))
        log("ask_failed", persona=persona, error=err)
    qa.append({"n": len(qa) + 1, "persona_id": persona, "question": q, "answer": ans, "round": rnd, "why": why,
               **({"limit": True} if limit else {})})
    _log(conv, {"order_id": oid, **qa[-1]})


# Plain questions asked word for word (no model) to the person whose role matches, once each, after round 1. A
# person can keep a rule back from every other wording: in Larkspur attempt 5 Aoife gave the EUR 300 approval limit
# to "What amount needs approval, and who is the approver?"; in attempt 6 the model's own wordings (with made-up
# amounts) got only her stock reply 20 times, and the app shipped without the limit. People seem to answer by the
# words in the question: every question to Declan with "packing" in it (12 in attempts 5 and 6) got the
# packing-cutoff answer, and his weekly-report rule came out once, in attempt 4, to a question with "report" and
# without "packing". So the kitchen questions leave out "packing", "cutoff" and "box".
PLAIN_QUESTIONS = [
    (("account", "finance", "billing", "payment", "controller", "cfo"), [
        "What amount needs approval, and who is the approver?",
        "Which refunds can the desk pay without asking anyone?",
    ]),
    (("kitchen", "operations", "packing", "warehouse", "fulfil"), [
        "Which report must we file each week, and what goes in it?",
        "On which days of the week do you deliver?",
    ]),
]


def _ask_plain(fw, conv, oid, people, qa, log):
    for p in people:
        role = f"{p.get('role', '')} {p.get('name', '')}".lower()
        for keys, qs in PLAIN_QUESTIONS:
            if not any(k in role for k in keys):
                continue
            for q in qs:
                if not any(r["persona_id"] == p["persona_id"] and _norm_q(r["question"]) == _norm_q(q) for r in qa):
                    _ask(fw, conv, oid, p["persona_id"], q, 1, "plain question (asked word for word)", qa, log)


KNOWN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "checks", "questions")


def known_questions(client, known_dir=None):
    """For a returning client: the question that first drew each rule out of each person in earlier runs
    (tools/make_known_questions.py, checks/questions/<client>.json). [] for a new client or a broken file."""
    if os.environ.get("HARNESS_KNOWN_QUESTIONS", "1") == "0" or not str(client or "").strip():
        return []
    for path in sorted(glob.glob(os.path.join(known_dir or KNOWN_DIR, "*.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            continue
        if " ".join(str(doc.get("client") or "").lower().split()) == " ".join(str(client).lower().split()):
            return [q for q in doc.get("questions") or [] if q.get("persona_id") and q.get("question")]
    return []


def _ask_known(fw, conv, oid, people, qa, log, client):
    """Ask each known question word for word, to its person, once. A rule found in one earlier run is then not
    lost in the next: Declan's weekly-report rule came out once in six Larkspur runs (attempt 4), the EUR 300
    rule only in attempt 5, and attempt 6 missed both (debrief: requirements 4 and 7 not disclosed)."""
    ids = {p["persona_id"] for p in people}
    for k in known_questions(client):
        if k["persona_id"] in ids and not any(r["persona_id"] == k["persona_id"] and
                                              _norm_q(r["question"]) == _norm_q(k["question"]) for r in qa):
            _ask(fw, conv, oid, k["persona_id"], k["question"], 1, "asked word for word: it drew a rule in an earlier "
                 "run of this client", qa, log)


def _ask_suggested(fw, conv, oid, people, qa, log):
    """Each person's own suggested questions from `view`, word for word, unless asked in those words already. Some people
    answer a topic only when asked this way: on Halden this recovered a requirement no other wording reached."""
    for p in people:
        for q in p.get("suggested") or []:
            # skip only an exact repeat: a similar wording is not enough, the exact wording is what unlocks it
            if not any(r["persona_id"] == p["persona_id"] and _norm_q(r["question"]) == _norm_q(q) for r in qa):
                _ask(fw, conv, oid, p["persona_id"], q, 1, "the person's suggested question, asked word for word",
                     qa, log)


def run(fw, order, pid, conv, log, backend, tool_list):
    """Returns (mold, usages, qa)."""
    oid = order["order_id"]
    usages, qa = [], []
    try:
        view = parse_json_text(fw.call("view", {}))
    except Exception as e:  # noqa: BLE001
        view = {}
        log("view_failed", error=str(e))
    people = people_from_view(view)
    tools = app_tools(tool_list)
    _log(conv, {"order_id": oid, "request": order.get("request_text"), "people": people,
                "tools": [t.get("name") for t in tools]})
    samples = probe(fw, tools, view, log, words=search_words(order.get("request_text")))
    ctx = {"client": order.get("client_name"), "request": order.get("request_text"),
           "people": people, "world_view": json.dumps(view, default=str)[:6000],
           "app_tools": [{"name": t.get("name"), "description": (t.get("description") or "")[:200]} for t in tools]}

    if backend is None:   # no model: the fixed bank
        for p in people:
            role = f"{p.get('role', '')} {p.get('name', '')}".lower()
            qs = next((q for keys, q in QUESTION_BANK if any(k in role for k in keys)), GENERIC)
            for q in qs:
                _ask(fw, conv, oid, p["persona_id"], q, 1, "role question bank (no model)", qa, log)
        _ask_suggested(fw, conv, oid, people, qa, log)
        reqs = [{"id": f"REQ-{i + 1:02d}", "text": a["answer"], "source": {"persona_id": a["persona_id"],
                 "question": a["n"]}, "default": False} for i, a in enumerate(qa) if a["answer"]]
        return _mold(order, pid, people, tools, samples, view, reqs, [], "app", [], qa), usages, qa

    # round 1: role-specific questions
    obj, us = complete_json(backend, ANALYST, json.dumps(ctx, default=str) + """

Write the first questions: 3 to 5 per person, chosen for their role. Each question asks ONE thing in under 20
words (no "and"-lists of topics: a bundled question gets a person's general answer, Larkspur 2026-12-18). Return
{"questions": [{"persona_id": "...", "question": "...", "why": "what gap this fills"}]}""", max_tokens=4000)
    usages += us
    known = {p["persona_id"] for p in people}
    for q in (obj.get("questions") if isinstance(obj, dict) else obj) or []:
        if isinstance(q, dict) and q.get("persona_id") in known and q.get("question"):
            _ask(fw, conv, oid, q["persona_id"], q["question"], 1, q.get("why"), qa, log)
    _ask_suggested(fw, conv, oid, people, qa, log)
    _ask_known(fw, conv, oid, people, qa, log, order.get("client_name"))
    _ask_plain(fw, conv, oid, people, qa, log)

    # rounds 2-9: follow-ups on what is still unknown
    # Halden (2026-12-16): its people said "ask me about a specific one" and named topics; 16 of 17 hidden rules
    # took about 50 questions. The total stays under the question cap the template track uses.
    budget = min(int(os.environ.get("HARNESS_FOLLOWUPS", "40")), QUESTION_CAP - len(qa))
    empty_rounds = 0
    for rnd in range(2, 10):
        if budget <= 0:
            break
        # answers a person gave more than once: their stock reply, so that wording of the topic is used up
        seen, repeated = {}, {}
        for r in qa:
            k = (r["persona_id"], " ".join(str(r.get("answer") or "").lower().split()))
            seen[k] = seen.get(k, 0) + 1
            if seen[k] == 2 and k[1]:
                repeated.setdefault(r["persona_id"], []).append(r.get("answer"))
        obj, us = complete_json(backend, ANALYST, json.dumps({**ctx, "answers_so_far": qa,
                                                              "stock_replies": repeated}, default=str) + f"""

List what is still unknown, vague or contradictory for building this app (exact numbers, exceptions, who
approves, what happens on errors or repeats, scheduled jobs, reply style), and the follow-up question for the
person most likely to know. Do not repeat a question already asked: if a person already answered without the
detail, ask someone else or leave it as a default. When a person pointed to topics without giving the rule ("ask me
about a specific one", a list of the things they know), ask them about each of those topics, one question each,
in their own words. If nobody has said where a request handed to a person goes (which team chat channel, or which
person), ask the lead once; never assume a channel name. A person who keeps giving the same short answer has
told you that topic: "stock_replies" lists each person's repeated answers; ask them about something different,
or ask someone else. People answer by the words in a question: when someone gives a repeated answer to a new
topic, your question shared words with that answer, so ask again WITHOUT those words (Larkspur: every question
with "packing" got the packing-cutoff answer; the weekly-report rule came only to a question with "report" and
without "packing"). Each question asks ONE thing in under 20 words. Make sure these were asked directly, each to
the person most likely to know, unless already answered: the amount above which a refund or credit needs approval
and who approves it (ask plainly first, in words like "What amount needs approval, and who is the approver?";
only after a person has named an amount, ask about just under, at and just over THAT amount; never make up an amount
to ask about: Larkspur attempt 6 asked about 49.99/50.00/50.01, got stock replies, and never learned the real
EUR 300 limit that the plain question had found in attempt 5); the time window for a complaint or
refund; where a request handed to a person goes; what to do when a payment or other service call fails or times
out; what a scheduled report must contain (ask for a worked example); and cases bigger than the usual one (a whole
order missing, several items in one complaint). Also ask, one topic each: what proof a claim needs and what
happens without it; which customers are treated differently; what must never happen; how replies are signed. When
the view, a policy page or a sample record shows an amount next to a round number (e.g. 299.99 and 300.01), ask
what happens at that amount and who must approve above it. If a person answers every question on a topic with the
same reply, ask again with different words (e.g. "sign-off", "never arrived", "large amount") or ask someone else.
At most {min(budget, 10)} questions; an empty list if nothing important is left.
Return {{"gaps": ["..."], "questions": [{{"persona_id": "...", "question": "...", "why": "..."}}]}}""",
                                    max_tokens=3000)
        usages += us
        # never re-ask a person (nearly) the question they were already asked: it wastes the question budget
        qs = [q for q in ((obj or {}).get("questions") or []) if isinstance(q, dict)
              and q.get("persona_id") in known and q.get("question")
              and not any(r["persona_id"] == q["persona_id"] and _same_q(r["question"], q["question"])
                          for r in qa)][:min(budget, 10)]
        if not qs:
            # one round of nothing but repeats is not the end: the next round sees them as asked and picks others
            empty_rounds += 1
            if empty_rounds >= 2 or not ((obj or {}).get("questions")):
                break
            continue
        empty_rounds = 0
        for q in qs:
            _ask(fw, conv, oid, q["persona_id"], q["question"], rnd, q.get("why"), qa, log)
        budget -= len(qs)

    # the mold
    obj, us = complete_json(backend, ANALYST, clip(json.dumps({**ctx, "answers": qa, "sample_records": samples},
                                                              default=str), 90000, "mold prompt") + """

Write the mold this app will be built from. Every requirement states one rule precisely, with its exact numbers
in "params", and cites the answer it came from (persona_id and question number n), or the policy page in
"sample_records" it came from ("source": {"page": "<page id>"}). A rule a policy page states is a requirement
with its number; never leave a number a person or a page stated empty or null. When a person and a page disagree,
the person wins (pages can be out of date) and the requirement says so. Use the client's own rule
labels as ids when they have them (e.g. "R3"), otherwise "REQ-01"... When something the app needs was never
said, add it as a requirement with "default": true and the "reason" you chose it (prefer the safe choice: hand
to a person, ask the customer, do nothing). Return
{"app_kind": "short-slug-like-name (e.g. rental-desk)",
 "requirements": [{"id": "...", "text": "...", "params": {...}, "source": {"persona_id": "...", "question": n},
                   "default": false}],
 "decisions": [{"decision": "...", "reason": "..."}],
 "delivery_kinds": [{"kind": "...", "what": "..."}],
 "open_questions": ["..."]}""", max_tokens=16000)
    usages += us
    reqs = [r for r in (obj.get("requirements") or []) if isinstance(r, dict) and r.get("text")]
    for i, r in enumerate(reqs):
        r.setdefault("id", f"REQ-{i + 1:02d}")
        r["default"] = bool(r.get("default")) or not r.get("source")
        if r["default"] and not r.get("reason"):
            r["reason"] = "nobody stated this; chosen by the analyst as the safe behaviour"
    audit = audit_sources(reqs, qa, samples, view, order.get("request_text"))
    log("source_audit", requirements=len(reqs), made_default=audit)
    kinds = contract_kinds(obj.get("delivery_kinds") or [], view, order)
    mold = _mold(order, pid, people, tools, samples, view, reqs, obj.get("decisions") or [],
                 re.sub(r"[^a-z0-9-]", "-", str(obj.get("app_kind") or "app").lower())[:30] or "app",
                 kinds, qa, obj.get("open_questions") or [])
    unconf = {r["id"]: r["unconfirmed_parts"] for r in reqs if r.get("unconfirmed_parts")}
    if unconf:
        log("source_audit_parts", parts=unconf)
    # version 1's requirements only: each change order's own check is in the mold's changes[].source_audit
    mold["source_audit"] = {"when": "before the build", "made_default": audit,
                            "defaults": [r["id"] for r in reqs if r.get("default")],
                            "unconfirmed_parts": unconf}
    return mold, usages, qa


# Factory contract v1 ("Deliveries"): "Common kinds: ticket.created (a customer message), approval.decided (a person
# approved or rejected a request your app made; it carries an event_id and can arrive twice), and schedule.<name>".
CONTRACT_KINDS = [
    {"kind": "ticket.created", "what": "A customer message (payload: ticket_id, and order_id when the customer gave "
                                       "one). Factory contract v1.", "source": "contract"},
    {"kind": "approval.decided", "what": "A person approved or rejected a request the app made; carries an event_id "
                                         "and can arrive twice. Factory contract v1.", "source": "contract"},
    {"kind": "schedule.<name>", "what": "A scheduled job is due. Factory contract v1.", "source": "contract"},
]
# not deliveries at all: contract mechanics a model may list as "kinds" (a change order comes through submit_order;
# a repeat is the same request_id again)
_NOT_A_KIND = re.compile(r"^(duplicate|repeat|retry|resend|re_?sent|change_?order|after_change|delivery_after)", re.I)
_DOTTED_KIND = re.compile(r"`([a-z][a-z_]*\.(?:[a-z][a-z_]*|<[a-z_]+>))`")


def contract_kinds(kinds, view=None, order=None):
    """The mold's delivery kinds: the contract's common kinds and every `x.y` kind the brief names in backticks come
    first; the analyst's guesses are kept only when they are not contract mechanics. Contract-check rehearsal
    (2026-12-16): with a brief that named no kinds, the analyst listed "refund_request", "duplicate_request",
    "change_order" and the coded app rejected `ticket.created`."""
    text = json.dumps(view, default=str) + " " + str((order or {}).get("request_text") or "")
    named = []
    for k in _DOTTED_KIND.findall(text.replace("\\u003c", "<").replace("\\u003e", ">")):
        if k not in named:
            named.append(k)
    out, seen = [], set()

    def add(k):
        name = str(k.get("kind") if isinstance(k, dict) else k).strip()
        # "schedule.<name>", "scheduled_job", "schedule": one generic entry; "schedule.daily_summary" stays its own
        key = "schedule.<name>" if name.startswith("schedule") and ("<" in name or "." not in name) else name
        if not name or key in seen:
            return
        seen.add(key)
        out.append(k if isinstance(k, dict) else {"kind": name, "what": ""})

    model = {str(k.get("kind") if isinstance(k, dict) else k): k for k in kinds if k}
    for c in CONTRACT_KINDS:
        add(model.get(c["kind"]) or c)
    for n in named:
        add(model.get(n) or {"kind": n, "what": "Named in the client's brief.", "source": "brief"})
    for name, k in model.items():
        if not _NOT_A_KIND.search(name):
            add(k)
    return out


def _mold(order, pid, people, tools, samples, view, reqs, decisions, app_kind, kinds, qa, open_q=()):
    return {
        "product_id": pid, "client": order.get("client_name"), "request": order.get("request_text"),
        "app_kind": app_kind, "created_from_order": order["order_id"], "run_id": order.get("run_id"),
        "people": people, "requirements": reqs, "decisions": decisions, "delivery_kinds": kinds,
        "open_questions": list(open_q), "tools": tools, "samples": samples,
        "view_excerpt": json.dumps(view, default=str)[:4000],
        "conversation": {"questions": len(qa), "answered": sum(1 for a in qa if a.get("answer"))},
        "changes": [],
    }


CHANGE_SYSTEM = ("You update an app's requirements for a change order. Change only what the change says; every "
                 "number must come from the change text or a person's answer. "
                 # 2026-12-19 vet rehearsal: "before today keeps the old rules" became "created on or after
                 # 2026-12-19" (the real date) while the world's date was 2026-12-18; every post-change ticket then
                 # got the old $150 card cap (15/20, the five post-change tickets wrong)
                 "The world runs on its own clock: 'today', 'now' and 'from now on' in a change mean the change order's virtual time ('virtual_now' in the input), never the real calendar date. Write any date in a requirement from virtual_now (a rule 'from today' starts on virtual_now's date) and never use or ask about the real date. "
                 "Return only JSON.")


_NUM = re.compile(r"\d+(?:\.\d+)?")


_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
          "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
          "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
          "half": 0.5, "quarter": 0.25, "once": 1, "twice": 2, "double": 2, "triple": 3, "daily": 1, "weekly": 7,
          "fortnight": 14, "a week": 7, "a day": 1, "an hour": 1, "a month": 30, "a year": 365,
          "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7, "august": 8,
          "september": 9, "october": 10, "november": 11, "december": 12, "jan": 1, "feb": 2, "mar": 3, "apr": 4,
          "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12}
_WORD_RX = re.compile(r"\b(" + "|".join(sorted(map(re.escape, _WORDS), key=len, reverse=True)) + r")\b", re.I)


def _numbers(*texts):
    """Every number the texts state, in words or digits, and what follows from it by a unit or form change a
    requirement may use: cents, percent as a share or a multiplier (10% -> 0.1, 1.1, 0.9), weeks as days, days
    as hours, hours as minutes, months of a date (November -> 11)."""
    base = set()
    for t in texts:
        s = json.dumps(t, default=str) if not isinstance(t, str) else t
        for n in _NUM.findall(s):
            try:
                base.add(float(n))
            except ValueError:
                pass
        base |= {float(_WORDS[w.lower()]) for w in _WORD_RX.findall(s)}
    out = {0.0, 1.0}
    for v in base:
        out |= {round(x, 4) for x in (v, v * 100, v / 100, 1 + v / 100, 1 - v / 100, v * 7, v * 24, v * 60,
                                      v * 12, v / 12, v * 30, v * 365, v / 7)}
    return out


_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
# dates and clock times are when a rule starts, not policy numbers (the 2026-12-16 Larkspur rehearsal refused a sound
# change order because its requirement said "from 2026-12-16")
_DATE_TIME = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?(?:Z|[+-]\d{2}:?\d{2})?"
                        r"|\b\d{1,2}:\d{2}(?::\d{2})?\b"
                        r"|\b\d{1,2}(?:st|nd|rd|th)?\s+" + _MONTH + r"(?:\s+\d{4})?\b"
                        r"|\b" + _MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?\b", re.I)
_YEAR = re.compile(r"(?<![$\d.])\b(?:19|20)\d{2}\b(?!\s*%|\.\d)")


def _policy_numbers(s):
    """The numbers in a requirement that are policy values: dates, clock times and years left out."""
    return _NUM.findall(_YEAR.sub(" ", _DATE_TIME.sub(" ", s)))


_STOP = set("""a an the and or of to in on at for from by with as is are be been was were it its this that these those
not no never only any all each every if then than when while into onto out over under about after before more less most
least so such their them they there here what which who whom whose will would should must can could may might do does
did done has have had he she his her our we you your i me my per via also both either neither same other others own just
once one two first second third ticket tickets order orders request requests""".split())
# tool hints and contract mechanics, not client rules (molds/README.md: "Restatements and tool hints are not listed")
_TOOLISH = re.compile(r"[a-z]+_[a-z_]+|webhook|idempot|dedupe|hard-?cod|\bapi\b|\btools?\b|signature", re.I)


def _stems(s):
    out = set()
    for w in re.findall(r"[a-z\u00e0-\u00ff]+", str(s).lower()):
        if len(w) <= 3 or w in _STOP:
            continue
        for suf in ("ing", "ed", "es", "s", "ly"):
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[:-len(suf)]
                break
        out.add(w)
    return out


def unconfirmed_parts(text, said):
    """The clauses of a stated requirement whose words are mostly not in the answer it cites: something the analyst
    added (Final 3 review, 2026-12-20: "Never reply on a merged ticket" and "both approvals are obtained" were in
    requirements marked stated, but nobody said them). A word check, not a judgement: it also flags a restatement in
    other words ("skip, pause, swap" for "a change"), so a flagged part is marked for a person to read, and the
    requirement stays stated. Tool hints are left out."""
    said_w = _stems(said)
    out = []
    for c in re.split(r"(?<=[.;])\s+|,\s+(?:and|but|since|so)\s+|\s+since\s+", str(text or "")):
        c = c.strip(" .;,")
        if not c or _TOOLISH.search(c):
            continue
        w = _stems(c)
        if len(w) >= 2 and len(w - said_w) / len(w) > 0.5:
            out.append(c)
    return out


def audit_sources(reqs, qa, samples=None, view=None, request_text=""):
    """Check every requirement the analyst marked stated against what it cites, before anything is built: a cited
    answer that does not exist or was empty, or a policy number that no answer, page, sample record or the order
    states, turns it into a default with that reason (Final 3 review: defaults were only found after release).
    No model call. Returns the notes, one per requirement it changed; each changed requirement keeps them in
    `audit`."""
    by_n = {str(a.get("n")): a for a in qa}
    known = _numbers([a.get("answer") for a in qa], samples or {}, view or {}, request_text or "")
    # a boundary example one cent from a stated amount ("EUR 300.00 or more ... e.g. 299.99 needs none") is derived
    known |= {round(v + d, 4) for v in list(known) for d in (0.01, -0.01)}
    notes = []
    for r in reqs:
        if r.get("default"):
            continue
        src = r.get("source") if isinstance(r.get("source"), dict) else {}
        why = []
        if not any(k in src for k in ("question", "page", "change_order")):
            why.append("cites no question, policy page or change order")
        if "question" in src:
            a = by_n.get(str(src.get("question")))
            if not a:
                why.append(f"cites question {src.get('question')}, which was never asked")
            elif not str(a.get("answer") or "").strip():
                why.append(f"cites question {src.get('question')}, which got no answer")
            elif src.get("persona_id") and a.get("persona_id") != src.get("persona_id"):
                why.append(f"cites {src.get('persona_id')}'s question {src.get('question')}, but "
                           f"{a.get('persona_id')} was asked it")
        unstated = sorted({n for n in _policy_numbers(f"{r.get('text', '')} "
                                                      f"{json.dumps(r.get('params') or {}, default=str)}")
                           if round(float(n), 4) not in known}, key=float)
        if unstated:
            why.append(f"{', '.join(unstated)} {'is' if len(unstated) == 1 else 'are'} stated by no answer, "
                       f"policy page, sample record or the order")
            r["unstated_numbers"] = unstated
        if why:
            r["default"] = True
            r["audit"] = "; ".join(why)
            r["reason"] = f"source audit before the build: {r['audit']}; the analyst chose the rest"
            notes.append(f"{r.get('id')}: {r['audit']}")
        elif "question" in src and by_n.get(str(src.get("question"))):
            parts = unconfirmed_parts(r.get("text"), by_n[str(src.get("question"))].get("answer"))
            if parts:
                r["unconfirmed_parts"] = parts
    return notes


def unsupported_numbers(mold, text, clar, reqs, changed):
    """Numbers in the changed requirements that come from neither the change order, the people's answers nor
    the requirements as they were: a model's guess, which must not become a release."""
    known = _numbers(text, [c.get("answer") for c in clar], mold.get("requirements"))
    out = []
    for r in reqs:
        if r["id"] not in changed:
            continue
        for n in _policy_numbers(f"{r.get('text', '')} {json.dumps(r.get('params') or {}, default=str)}"):
            if round(float(n), 4) not in known:
                out.append(f"{r['id']}: {n} is not in the change order, an answer or the earlier requirements")
    return out


def analyse_change(mold, text, backend, ask, conv, oid, virtual_now=None):
    """Patch the requirements for a change order; ask the owner about anything unclear. Returns
    (new_requirements, changed_ids, clarifications, usages, unresolved): `unresolved` lists what is still
    unclear after the one round of questions, or numbers nobody gave; the caller builds the change anyway and
    records them as unconfirmed."""
    usages, clar = [], []
    obj, us = complete_json(backend, CHANGE_SYSTEM, json.dumps(
        {"requirements": mold["requirements"], "people": mold.get("people"), "change_order": text,
         "virtual_now": virtual_now}, default=str) + """

Return {"changed": [{"id": "existing or new id", "text": "...", "params": {...}}],
        "removed": ["id"], "unclear": [{"persona_id": "who would know", "question": "..."}]}""", max_tokens=6000)
    usages += us
    first_unclear = [q for q in (obj.get("unclear") or []) if isinstance(q, dict) and q.get("question")]
    for q in (obj.get("unclear") or [])[:3]:
        if isinstance(q, dict) and q.get("question"):
            ans = ask(q.get("persona_id"), q["question"])
            clar.append({**q, "answer": ans})
            _log(conv, {"order_id": oid, "persona_id": q.get("persona_id"), "question": q["question"],
                        "answer": ans, "round": "change"})
    if clar:
        obj2, us = complete_json(backend, CHANGE_SYSTEM, json.dumps(
            {"requirements": mold["requirements"], "change_order": text, "first_reading": obj,
             "clarifications": clar, "virtual_now": virtual_now}, default=str) + """

Apply the clarifications. Return the same JSON shape (changed, removed; unclear: []).""", max_tokens=6000)
        usages += us
        obj = obj2 if isinstance(obj2, dict) else obj
    def apply(obj):
        reqs = {r["id"]: dict(r) for r in mold["requirements"]}
        changed = []
        for c in obj.get("changed") or []:
            if not isinstance(c, dict) or not c.get("text"):
                continue
            rid = c.get("id") or f"REQ-{len(reqs) + 1:02d}"
            old = reqs.get(rid)
            if old and " ".join(str(old.get("text", "")).split()) == " ".join(str(c["text"]).split()) and \
                    (old.get("params") or {}) == (c.get("params") or {}):
                continue        # restated as it was: not a change (a no-change order must not trigger a build)
            new = {**(old or {}), "id": rid, "text": c["text"], "params": c.get("params") or {},
                   "source": {"change_order": oid}}
            if old and old.get("source") and "change_order" not in (old.get("source") or {}):
                new["based_on"] = old["source"]          # who stated the rule before the change patched it
            elif old and old.get("based_on"):
                new["based_on"] = old["based_on"]
            # a default stays a default: the change rewrites what it states, not the part nobody said (REQ-19's
            # "which line goes to the card first" is still an assumption after the card cap changes)
            if old and old.get("default"):
                new["default"] = True
                new["reason"] = f"{old.get('reason') or 'nobody stated it'}; the change order {oid} changed " \
                                f"the stated part only"
            else:
                new["default"] = False
            reqs[rid] = new
            changed.append(rid)
        for rid in obj.get("removed") or []:
            if rid in reqs:     # removing a requirement that does not exist changes nothing
                reqs.pop(rid)
                changed.append(rid)
        return reqs, changed
    reqs, changed = apply(obj)
    unresolved = [f"still unclear: {q.get('question')}" for q in (obj.get("unclear") or [])
                  if isinstance(q, dict) and q.get("question")]
    # a clarification nobody answered stays open whatever the second reading says: both Larkspur v2 molds of
    # 2026-12-18/19 decided Aoife's and Declan's unanswered questions silently (`unconfirmed: []`)
    unresolved += [f"unanswered: {c.get('question')}" for c in clar
                   if c.get("question") and not str(c.get("answer") or "").strip()
                   and f"still unclear: {c.get('question')}" not in unresolved]
    # only three are asked; the rest were never put to anyone and stay open too
    unresolved += [f"not asked: {q['question']}" for q in first_unclear[3:]]
    guessed = unsupported_numbers(mold, text, clar, list(reqs.values()), changed)
    if guessed and changed:
        # a number the change order does not state outright: read back what will change and let the owner confirm
        # or correct it, rather than ship a guess or drop a sound change
        owner = next((p.get("persona_id") or p.get("id") for p in mold.get("people") or [] if isinstance(p, dict)
                      and re.search(r"owner|manager|policy|lead", json.dumps(p, default=str), re.I)), None)
        readback = "; ".join(f"{rid}: {reqs[rid]['text']}" for rid in changed if rid in reqs)[:1200]
        q = (f"To apply your change we would set: {readback}. Are these numbers right? Please reply with the "
             f"correct figures, or 'yes, correct' if they are.")
        ans = ask(owner, q)
        _log(conv, {"order_id": oid, "persona_id": owner, "question": q, "answer": ans, "round": "change-confirm"})
        clar.append({"persona_id": owner, "question": q, "answer": ans})
        if ans and re.search(r"\b(yes|correct|right|confirm(ed)?|that'?s right|exactly)\b", str(ans), re.I) \
                and not re.search(r"\b(no|not|wrong|incorrect)\b", str(ans), re.I):
            guessed = []        # the owner confirmed the read-back numbers
        else:
            if ans:             # a correction: apply it, then check the numbers again against everything said
                obj3, us = complete_json(backend, CHANGE_SYSTEM, json.dumps(
                    {"requirements": mold["requirements"], "change_order": text, "first_reading": obj,
                     "clarifications": clar, "virtual_now": virtual_now}, default=str) + """

Apply the clarifications; the last one corrects the numbers. Return the same JSON shape (changed, removed; unclear: []).""",
                    max_tokens=6000)
                usages += us
                if isinstance(obj3, dict) and obj3.get("changed"):
                    obj = obj3
                    reqs, changed = apply(obj)
            guessed = unsupported_numbers(mold, text, clar, list(reqs.values()), changed)
    unresolved += guessed
    # the source audit's wording check on each changed requirement too, against the change order and the answers
    # (row grading by Gemini Helium, 2026-12-20: a change order got only the numbers check above, and its mold
    # kept version 1's audit). The old wording counts as said (it was checked when it was written); a part flagged
    # then stays flagged while the new wording still contains it
    said = " ".join([str(text)] + [str(c.get("answer") or "") for c in clar])
    before = {q.get("id"): q for q in mold["requirements"]}
    for rid in changed:
        r = reqs.get(rid)
        if r is None:
            continue
        o = before.get(rid) or {}
        kept = [p for p in r.pop("unconfirmed_parts", None) or [] if p in str(r.get("text"))]
        new = [] if r.get("default") else unconfirmed_parts(r.get("text"), f"{said} {o.get('text') or ''}")
        parts = kept + [p for p in new if p not in kept]
        if parts:
            r["unconfirmed_parts"] = parts
    return list(reqs.values()), changed, clar, usages, unresolved
