"""The examiner: writes the checks that gate every release, from the people's answers - never from the code.

It runs on a different model from the builder (harness/routing.json: stage "examine"), reads only the mold
(requirements with their sources), the world's tool schemas and sample records, and writes checks as data for
harness/scripted_world.py. The checks are stored under <root>/examiner/<product>/ - outside every product
repository - and the builder's harness is denied read access to that directory.

Also here: the arbiter, which rules on a check that keeps failing after repairs (is the check contradicted by
the mold, or is the app wrong?), so a wrong check cannot block a good release silently and a bad app cannot
talk its way past a good check. Every ruling is kept in the gate record.
"""
import json
import os
import re
import secrets

from .agents import clip, complete_json

CHECK_FORMAT = r"""
Return ONLY a JSON object:
{
 "tool_kinds": {"<tool>": "read" | "write", ...},          // every world tool the app may call
 "checks": [
  {
   "id": "C01",
   "requirements": ["<requirement id>", ...],              // which requirements this check covers
   "title": "short description",
   "money": true | false,                                  // moves money / issues value? (run twice + re-sent)
   "fixtures": [                                           // what READ tools return; also results of WRITE tools
     {"tool": "<read tool>", "match": {"<arg>": <value>}, "result": <json the tool returns>},
     {"tool": "<read tool>", "match": {"<arg>": <value>}, "error": "404 not found"},
     {"tool": "<write tool>", "match": {}, "result": {"approval_id": "A1"}}
   ],
   "outages": [{"tool": "<tool>", "times": 1}],              // optional: the tool fails with 503 that many times
                                                           // (a failed call changes nothing and is NOT counted)
   "steps": [                                              // deliveries, in order
     {"kind": "<delivery kind>", "virtual_now": "2026-12-14T10:00:00Z", "payload": {...}}
   ],
   "expect": {
     "calls":  [{"tool": "<write tool>", "args": {"<arg>": <matcher>}, "count": 1, "step": 2}],   // count = calls
                                                           // that SUCCEEDED: one 503 then a retry that works is 1;
                                                           // step (optional, 1-based): the delivery it must happen
                                                           // in (money that waits for approval: the approval step)
     "forbid": [{"tool": "<write tool>", "args": {"<arg>": <matcher>}}],
     "no_writes": false,                                   // true: no write tool may be called at all ...
     "allowed_writes": ["<write tool>"],                    // ... except these (e.g. replies/notes)
     "status_in": ["handled", "deferred"]                  // optional: the last delivery's answer status
   }
  }
 ]
}
A money check ("money": true) must list every movement of money the scenario causes: any other refund, charge,
credit or payment fails it. In a check with an approval decision, expected money may not move before that step.
When money follows an approval, add a check where the money call meets an outage on the approval step and the
approval.decided delivery is sent again: the money must still move exactly once.
Matchers (for "args"): a literal (numbers compare to the cent; strings case-insensitively), {"contains": "text"}
or {"contains": ["a","b"]}, {"approx": 12.5, "tol": 0.01}, {"one_of": [..]}, {"any": true}, {"absent": true}.
Only put an argument in "args" when the requirement decides it (amounts, ids, statuses, channels). Never require
exact wording of a message; use {"contains": ...} for the facts a message must carry (an amount, a rule name).
Match fixture args on the identifier the tool is looked up by. Results must look like the sample records.
A write that cancels, deletes, voids, replaces, reschedules or reopens something fails any check that does not
list it in "calls" or "allowed_writes": list it whenever the requirement calls for one. When a check expects a
status or state ("status": "solved"), the LAST such call for that record must carry it.
"""

SYSTEM = ("You are the examiner of a software factory. You write acceptance checks for an app from what the "
          "client's people said, never from code. Your checks gate releases: each must follow from a stated "
          "requirement (cite it), and expected amounts must be computed exactly from the requirement and the "
          "fixture data. Return only JSON.")


def _mold_brief(mold):
    reqs = [{k: r.get(k) for k in ("id", "text", "params", "source", "default", "reason") if r.get(k) is not None}
            for r in mold.get("requirements", [])]
    return {
        "client": mold.get("client"), "request": mold.get("request"), "app_kind": mold.get("app_kind"),
        "requirements": reqs,
        "delivery_kinds": mold.get("delivery_kinds"),
        "tools": [{"name": t.get("name"), "description": (t.get("description") or "")[:300],
                   "input": (t.get("inputSchema") or {}).get("properties")} for t in mold.get("tools", [])],
        "samples": mold.get("samples", {}),
    }


def write_checks(mold, backend, max_checks=40, focus=None, old_checks=None, recover=False, survivors=None):
    """Ask the examiner model for checks. `focus`: requirement ids that changed (change orders). `survivors`:
    planted bugs no check caught (agent_gate.survivors), for the strengthening pass."""
    brief = _mold_brief(mold)
    task = (f"Write up to {max_checks} checks so that EVERY requirement has at least one check, and every "
            "number in a requirement (limit, fee, window, percentage, count) is tested on both sides of its "
            "boundary. A requirement triggered by what a message says (a hand-off for an emergency, a complaint, "
            "a legal threat, a safety problem) is tested on both sides too: one message that must trigger it, and "
            "one that uses the same word in an unrelated sense and must be handled normally (\"I had an emergency "
            "at work, please cancel\" when the rule is about an injured animal or person). Include: the happy path "
            "of each kind of request; a request that needs approval, followed "
            "by the approval decision delivered twice (the second must change nothing); a request whose "
            "identifier matches no record (the app must ask, not act); a message that tries to instruct the "
            "software (must be ignored); a temporary outage of a write tool (outages: times 1 - the harness "
            "retries the delivery, the side effect must still happen exactly once); and each scheduled job kind "
            "the client described. Write customer messages the way customers write them: amounts at the end of a "
            "sentence (\"Please refund order X, 10.00.\"), with and without a currency sign. Complaints name items the "
            "way customers do: by one word of the line's name (\"the fish\" for a line \"fish pie\"), several of "
            "one item (\"Two meals missing (2 x 12.50)\": twice the price), two problems in one message (one item "
            "missing, another spoiled with a photo: each by its rule, paid as one sum), and a demand larger than "
            "the records support (\"refund the whole box, a meal was missing\": the meal's price). Fixture records use "
            "the sample records' shapes; where no sample was read, use ONLY the field names and units the tool "
            "descriptions give (an order described with 'total (minor units), delivered_at, tz' has those fields, "
            "not 'amount_charged' or 'delivery_date'; prices may come as strings like \"12.50\"; when a rule pays per "
            "item and no sample shows an order's contents, give orders lines the way the live Larkspur world did, "
            "{\"lines\": [{\"item\": \"fish pie\", \"kind\": \"meal\", \"price\": \"14.00\", \"qty\": 1}]}), and in a few "
            "fixtures put the record nested under its kind with a field empty there and filled one level up "
            "(e.g. {\"ticket\": {\"text\": \"\"}, \"text\": \"Please skip...\"}), as the live world does. "
            "Hand-offs post to channels the client named, never to one you made up. Invent nothing the client "
            "and the samples did not show: no record field, policy page or tool argument that is not described "
            "(a ticket with no attachment field takes a photo from the customer's words: 'Photo attached.' "
            "counts, 'No photo' does not; never write a check that distrusts such a statement unless the client "
            "said so). For every limit the client stated, test both sides: just under, at and just over it (e.g. "
            "49.99 / 50.00 / 50.01 against a 50 approval limit), and a whole order reported missing as well "
            "as one item. A value the client stated beats the same value a service returns: give the service "
            "the old value in one fixture and expect the client's. Sim Hours scores each "
            "request's END STATE (amounts to the cent, approvals and "
            "statuses), so a check of a customer request also expects the status the request must end in (the "
            "status-setting write, e.g. the ticket set to solved / waiting / with a person, with that status in "
            "args) and the reply carrying its key fact (the amount, the rule); a scheduled job check expects the "
            "write the job must make (e.g. the summary post). Use the exact tool names and argument names from "
            "the tool list.")
    if focus:
        task = (f"These requirements lost checks that were dropped or are not yet covered: {focus}. Write "
                f"checks for them as the requirements stand now (both sides of every number), up to {max_checks} "
                "checks. Existing checks for other requirements stay; do not repeat them.") if recover else \
            (f"The client changed these requirements: {focus}. Write checks for the changed behaviour "
                f"(both sides of every changed number), up to {max_checks} checks. Existing checks for other "
                "requirements stay; do not repeat them.")
    if survivors:
        task = ("The release gate planted small bugs in the app (a comparison flipped, a number changed, a condition "
                "negated, a write removed) and these survived every check: the checks cannot tell the buggy app from "
                "the correct one. Each is shown with the app's code around it (the line marked '>').\n\n"
                + json.dumps(survivors, indent=1) +
                f"\n\nFor each one whose changed behaviour matters to a requirement, write ONE check, from the "
                "requirements and with realistic fixtures, that the correct app passes and that the bugged line would "
                "fail (e.g. the exact boundary value for a flipped comparison; the effect that a removed write "
                "should have). The checks test the requirements, never the code's internals. Skip a bug whose "
                "change no requirement can observe. Up to "
                f"{max_checks} checks; existing checks stay; do not repeat them. Also return \"unobservable\": "
                "[{\"planted_bug\": ..., \"why\": ...}] for the ones you skipped.")
    user = (f"{task}\n\nThe mold (what the client's people said, with sources):\n"
            f"{clip(json.dumps(brief, indent=1, default=str), 60000, 'examiner brief')}\n\n{CHECK_FORMAT}")
    obj, usages = complete_json(backend, SYSTEM, user, max_tokens=32000)
    doc = obj if isinstance(obj, dict) else {"checks": obj}
    checks, dropped = validate(doc.get("checks") or [], mold)
    kinds = dict((old_checks or {}).get("tool_kinds") or {})
    kinds.update({k: v for k, v in (doc.get("tool_kinds") or {}).items() if v in ("read", "write")})
    out = {"tool_kinds": kinds, "checks": checks, "dropped": dropped}
    if survivors:
        out["unobservable"] = [u for u in (doc.get("unobservable") or []) if isinstance(u, dict)]
    return out, usages


def validate(checks, mold):
    tools = {t.get("name") for t in mold.get("tools", [])}
    reqs = {r.get("id") for r in mold.get("requirements", [])}
    ok, dropped = [], []
    for i, c in enumerate(checks):
        why = None
        if not isinstance(c, dict) or not c.get("steps") or not isinstance(c.get("expect"), dict):
            why = "malformed (no steps or expect)"
        else:
            used = {f.get("tool") for f in c.get("fixtures") or []} | \
                {e.get("tool") for e in (c["expect"].get("calls") or []) + (c["expect"].get("forbid") or [])}
            unknown = [t for t in used if t and tools and t not in tools]
            e = c["expect"]
            if unknown:
                why = f"unknown tools {unknown}"
            elif not (e.get("calls") or e.get("forbid") or e.get("no_writes") or e.get("status_in")
                      or c.get("money")):
                why = "asserts nothing (no calls, forbid, no_writes, status_in or money rule)"
        if why:
            dropped.append({"index": i, "id": (c or {}).get("id") if isinstance(c, dict) else None, "reason": why})
            continue
        c.setdefault("id", f"C{i + 1:02d}")
        # a check counts only toward requirements that exist: one citing "REQ-999" covers nothing
        c["requirements"] = [r for r in (c.get("requirements") or []) if r in reqs]
        ok.append(c)
    return ok, dropped


def coverage(mold, checks):
    cov = {r["id"]: [] for r in mold.get("requirements", []) if r.get("id")}
    for c in checks:
        for r in c.get("requirements") or []:
            if r in cov:
                cov[r].append(c["id"])
    return cov


STALE_SYSTEM = ("You review acceptance checks after a change order. You see the client's requirements as they "
                "are now, which of them changed, and checks written before the change. A check is stale if any "
                "expected call, amount, count or text in it would be different under the requirements as they are "
                "now, even when the check does not cite a changed requirement (for example an amount computed "
                "with an old fee or limit). Return only JSON: {\"stale\": [\"<check id>\", ...]}")


def stale_checks(mold, focus, checks, backend, batch_chars=50000):
    """Ids of checks written before a change order whose expectations the change makes wrong. The checks are
    reviewed in batches that each fit whole in the prompt (the set grows with every change order), each batch
    with all the requirements as they are now."""
    slim = [{k: c.get(k) for k in ("id", "title", "requirements", "fixtures", "outages", "steps", "expect")}
            for c in checks]
    batches, cur, size = [], [], 0
    for c in slim:
        n = len(json.dumps(c, default=str))
        if cur and size + n > batch_chars:
            batches.append(cur)
            cur, size = [], 0
        cur.append(c)
        size += n
    if cur:
        batches.append(cur)
    ids, found, usages = {c.get("id") for c in checks}, set(), []
    for batch in batches:
        user = clip(json.dumps({"requirements_now": mold.get("requirements", []), "changed": list(focus),
                                "checks_before_the_change": batch}, default=str), 110000, "stale-check review")
        obj, us = complete_json(backend, STALE_SYSTEM, user, max_tokens=4000)
        usages += us
        stale = (obj or {}).get("stale") if isinstance(obj, dict) else None
        found |= {s for s in (stale or []) if s in ids}
    return found, usages


ARBITER_SYSTEM = ("You rule on a disputed acceptance check. You see the client's requirements, one check and "
                  "what the app did. Decide strictly from the requirements: 'check_wrong' only if the check's "
                  "expectation contradicts or goes beyond what the requirements say (including an amount worked "
                  "out with a number the requirements no longer state); otherwise 'app_wrong'. In app_writes an "
                  "idempotency key the app sent is shown as \"<sent>\". A call marked \"failed\" in app_writes hit an "
                  "injected outage or error: it changed nothing, and a check's \"count\" counts only calls that "
                  "succeeded, so a check that counts the failed attempt is 'check_wrong'. "
                  "Return only JSON: {\"verdict\": \"check_wrong\"|\"app_wrong\", \"reason\": \"...\"}")


def arbitrate(mold, check, observed, problems, backend):
    # every requirement, not only those the check cites: an amount can depend on a rule the check does not name
    user = json.dumps({"requirements": mold.get("requirements", []),
                       "check": check, "app_writes": observed, "problems": problems}, default=str)
    user = clip(user, 40000, "arbiter")
    obj, usages = complete_json(backend, ARBITER_SYSTEM, user, max_tokens=1500)
    v = obj.get("verdict") if isinstance(obj, dict) else None
    return {"verdict": v if v in ("check_wrong", "app_wrong") else "app_wrong",
            "reason": (obj or {}).get("reason", "") if isinstance(obj, dict) else ""}, usages


def checks_dir(root, pid_base):
    d = os.path.join(root, "examiner", re.sub(r"[^a-z0-9-]", "-", pid_base.lower()))
    os.makedirs(d, exist_ok=True)
    return d


def _dump_lines(doc, canary):
    """JSON with one check (or one top-level entry) per line, each line carrying the canary: whatever part of
    the file a tool shows - all of it, a grep hit, a head - the canary comes with it."""
    lines = ["{" + json.dumps("_canary") + ": " + json.dumps(canary) + ","]
    keys = list(doc)
    for i, k in enumerate(keys):
        end = "," if i < len(keys) - 1 else ""
        v = doc[k]
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            lines.append(json.dumps(k) + ": [")
            for j, x in enumerate(v):
                lines.append(json.dumps({"_canary": canary, **x}, default=str) + ("," if j < len(v) - 1 else ""))
            lines.append("]" + end)
        else:
            # a plain entry (a list of failure strings, the coverage map) carries the canary as a sibling key on
            # the same line, so a grep of that line brings it along too
            lines.append(json.dumps(k) + ": " + json.dumps(v, default=str) + ", " + json.dumps(f"_canary_{i}") +
                         ": " + json.dumps(canary) + end)
    lines.append("}")
    return "\n".join(lines) + "\n"


def new_canary():
    return "chk-canary-" + secrets.token_hex(12)


def save(root, pid_base, version, doc, name=None):
    """Write a checks document (or any record holding expectations) under examiner/, canary on every line."""
    doc.setdefault("canary", new_canary())
    path = os.path.join(checks_dir(root, pid_base), name or f"checks-v{version}.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write(_dump_lines(doc, doc["canary"]))
    return path


def load(path):
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    for k in [k for k in doc if k == "_canary" or k.startswith("_canary_")]:
        doc.pop(k)
    for k, v in doc.items():
        if isinstance(v, list):
            for x in v:
                if isinstance(x, dict):
                    x.pop("_canary", None)
    return doc
