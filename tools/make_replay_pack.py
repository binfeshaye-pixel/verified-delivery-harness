"""Build a client's regression pack from a graded run's own records: one check per customer ticket, from the
records the world returned for it and the money and actions the run took.

    python tools/make_replay_pack.py <world_app.jsonl> <deliveries.jsonl> <client name> <out.json>
        [--skip LK-8,...] [--change "<the change order's text>"] [--outage LK-1,LK-21,...]
        [--extra checks/packs/extra/<client>-extra.json]

The world log (`runs/<run>/world_app.jsonl`) holds every call the app made with the world's answer, so each
ticket's text, order and payments come back word for word. What the run did becomes the expectation:
- money paid (`payments_refund`, `payments_issue_credit`): the same order and amount, once;
- an approval requested: the same amount, and no money before the decision; then, after an `approval.decided`
  step shaped like Sim Hours' (`approval_id`, `decision`, `by`, `subject`, `amount`), the same payment;
- a duplicate merged into an earlier ticket: both tickets are sent, and the second is merged with no second payment;
- no money at all (hand-offs, questions to the customer): no refund and no credit.
Each check is tagged with the version that served the ticket (`"version": "1"` before the change order,
`"2"` after), because the change order rewrites the rules. Use it only on a run whose decisions scored well
(Larkspur attempt 5: 96), and `--skip` the tickets whose handling is doubtful. The gate adds a pack only to a
build for the same client (`harness/factory.py`, `_regression_pack`).
"""
import json
import re
import sys

SAMPLE = 3     # no-money tickets kept per (prefix, outcome)
READS = ("helpdesk_get_ticket", "orders_get", "payments_get", "orders_get_subscription")
MONEY = ("payments_refund", "payments_issue_credit")
WRITES_OK = {"payments_refund": {"ok": True, "refund_id": "rf_pack", "status": "pending"},
             "payments_issue_credit": {"ok": True, "credit_id": "cr_pack"},
             "helpdesk_reply": {"ok": True, "reply_no": 1}, "helpdesk_set_status": {"ok": True},
             "teamchat_post": {"ok": True}, "helpdesk_merge": {"ok": True},
             "teamchat_request_approval": {"ok": True, "approval_id": "ap_pack", "status": "pending"}}


OUTAGE_TIMES = 6

def _resp(r):
    res = r.get("result") or {}
    data = res.get("data") if isinstance(res, dict) else None
    return (data or {}).get("response") if isinstance(data, dict) else None


def main(world_path, deliveries_path, client, out_path, *opts):
    skip, change_text, outage_for, extra_path = set(), None, set(), None
    for i, o in enumerate(opts):
        if o == "--skip" and i + 1 < len(opts):
            skip |= {x.strip() for x in opts[i + 1].split(",") if x.strip()}
        if o == "--extra" and i + 1 < len(opts):
            # hand-written checks (each with "source" and "why"), e.g. a guess for a ticket graded wrong every time
            extra_path = opts[i + 1]
        if o == "--outage" and i + 1 < len(opts):
            outage_for |= {x.strip() for x in opts[i + 1].split(",") if x.strip()}
        if o == "--change" and i + 1 < len(opts):
            # the change order's text in that run: version-2 checks are used only for the same change
            change_text = opts[i + 1]
    rows = [json.loads(line) for line in open(world_path, encoding="utf-8")]
    first, served, outcome = {}, {}, {}
    for line in open(deliveries_path, encoding="utf-8"):
        d = json.loads(line)
        if d.get("kind") == "ticket.created" and not d.get("replay"):
            first.setdefault(d["request_id"], d)
            # the version that decided it: a delivery deferred during the change-over has none
            if d.get("served_by_version") and d["request_id"] not in served:
                served[d["request_id"]] = str(d["served_by_version"])
                outcome[d["request_id"]] = d.get("summary") or ""
    reads = {}
    for r in rows:
        if r["tool"] in READS and _resp(r) is not None:
            reads.setdefault((r["tool"], json.dumps(r.get("args"), sort_keys=True)), _resp(r))
    tickets = {}
    for (tool, a), resp in reads.items():
        if tool == "helpdesk_get_ticket":
            # two shapes: {"ticket": {"id", "text", ...}} and {"ticket_id", "text", "ticket": {no id, text ""}}
            t = dict(resp.get("ticket") or {})
            t["id"] = t.get("id") or resp.get("ticket_id") or json.loads(a).get("ticket_id")
            t["text"] = t.get("text") or resp.get("text") or ""
            tickets[t["id"]] = t
    checks, groups = [], {}
    for tid in sorted((t for t in first if re.match(r"^[A-Z]+-\d+$", t)), key=lambda x: (x.split("-")[0],
                                                                                           int(x.split("-")[1]))):
        if tid in skip or tid not in tickets:
            continue
        t = tickets[tid]
        oid = t.get("order_id")
        mine = [r for r in rows if r["tool"] not in READS and (
            (r.get("args") or {}).get("order_id") == oid and oid
            or (r.get("args") or {}).get("ticket_id") == tid or (r.get("args") or {}).get("subject") == tid)]
        merge = next((r for r in mine if r["tool"] == "helpdesk_merge"), None)
        fx = [{"tool": "helpdesk_get_ticket", "match": {"ticket_id": tid},
               "result": reads[("helpdesk_get_ticket", json.dumps({"ticket_id": tid}, sort_keys=True))]}]
        for tool in ("orders_get", "payments_get"):
            k = (tool, json.dumps({"order_id": oid}, sort_keys=True))
            if oid and k in reads:
                fx.append({"tool": tool, "match": {"order_id": oid}, "result": reads[k]})
        fx += [{"tool": "helpdesk_search", "match": {}, "result": {"ticket_ids": [tid]}},
               {"tool": "orders_search", "match": {}, "result": {"order_ids": [oid] if oid else []}},
               {"tool": "kitchen_get_cutoffs", "match": {},
                "result": {"cutoffs": {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"},
                           "tz": "Europe/Dublin"}}]
        fx += [{"tool": w, "match": {}, "result": res} for w, res in WRITES_OK.items()]
        d0 = first[tid]
        steps = [{"kind": "ticket.created", "virtual_now": d0.get("virtual_now"),
                  "payload": {"ticket_id": tid, **({"order_id": oid} if oid else {})}}]
        money = [r for r in mine if r["tool"] in MONEY and _resp(r) and (_resp(r) or {}).get("ok", True)]
        # the amount the run paid, once per call (a retried call with the same key counts once)
        paid = {}
        for r in money:
            a = r["args"]
            paid[(r["tool"], a.get("idempotency_key"))] = (r["tool"], a.get("order_id"), a.get("amount"))
        approvals = [r for r in mine if r["tool"] == "teamchat_request_approval" and _resp(r)]
        calls, forbid = [], []
        if merge:
            into = merge["args"].get("into_ticket_id")
            if into not in tickets or into not in first:
                continue
            ti = tickets[into]
            fx[0:0] = [{"tool": "helpdesk_get_ticket", "match": {"ticket_id": into},
                        "result": reads[("helpdesk_get_ticket", json.dumps({"ticket_id": into}, sort_keys=True))]}]
            steps.insert(0, {"kind": "ticket.created", "virtual_now": first[into].get("virtual_now"),
                             "payload": {"ticket_id": into, **({"order_id": ti.get("order_id")}
                                                                if ti.get("order_id") else {})}})
            calls.append({"tool": "helpdesk_merge", "args": {"ticket_id": tid, "into_ticket_id": into}, "count": 1,
                          "step": 2})
            title = f"{tid} (duplicate of {into}) is merged into it and pays nothing more"
            # the first ticket's own payments, in step 1 only: the same payment again in step 2 is flagged
            # (a call expected in one step that also happens in another), and any other money by strict_money
            into_paid = {}
            for r in rows:
                a = r.get("args") or {}
                if r["tool"] in MONEY and a.get("order_id") == ti.get("order_id") and _resp(r):
                    into_paid[(r["tool"], a.get("idempotency_key"))] = (r["tool"], a.get("order_id"), a.get("amount"))
            for tool, o, amt in into_paid.values():
                calls.append({"tool": tool, "args": {"order_id": o, "amount": amt}, "count": 1, "step": 1})
            for tool in ("orders_get", "payments_get"):
                k = (tool, json.dumps({"order_id": ti.get("order_id")}, sort_keys=True))
                if ti.get("order_id") != oid and k in reads:
                    fx.append({"tool": tool, "match": {"order_id": ti.get("order_id")}, "result": reads[k]})
        elif approvals:
            ap = approvals[0]["args"]
            fx = [f for f in fx if f["tool"] != "teamchat_request_approval"]
            # one approval id per channel asked, so an app that asks two people can tell their answers apart;
            # money may move only after the decisions (the gate flags money before the first approval.decided)
            for a in approvals:
                ch = str(a["args"].get("channel") or "").lstrip("#")
                fx.append({"tool": "teamchat_request_approval", "match": {"channel": {"contains": ch}} if ch else {},
                           "result": {"ok": True, "approval_id": (_resp(a) or {}).get("approval_id") or "ap_pack",
                                      "status": "pending"}})
            calls.append({"tool": "teamchat_request_approval", "args": {"amount": ap.get("amount")},
                          "count": {"min": 1, "max": len(approvals)}, "step": 1})
            for a in approvals:
                steps.append({"kind": "approval.decided", "virtual_now": d0.get("virtual_now"),
                              "payload": {"approval_id": (_resp(a) or {}).get("approval_id") or "ap_pack",
                                          "decision": "approved",
                                          "by": "tomas" if "office" in str(a["args"].get("channel")) else "aoife",
                                          "subject": tid, "amount": a["args"].get("amount")}})
            for tool, o, amt in paid.values():
                calls.append({"tool": tool, "args": {"order_id": o, "amount": amt}, "count": 1})
            used = {tool for tool, _, _ in paid.values()}
            forbid = [{"tool": m, "args": {}} for m in MONEY if m not in used]
            title = (f"{tid}: approval of {ap.get('amount')} requested first, no money before it; after approval "
                     + (", ".join(f"{tool.split('_')[-1]} {amt}" for tool, o, amt in paid.values()) or "no money"))
        elif paid:
            for tool, o, amt in paid.values():
                calls.append({"tool": tool, "args": {"order_id": o, "amount": amt}, "count": 1, "step": 1})
            used = {tool for tool, _, _ in paid.values()}
            forbid = [{"tool": m, "args": {}} for m in MONEY if m not in used] + \
                [{"tool": "teamchat_request_approval", "args": {}}]
            title = f"{tid}: " + ", ".join(f"{tool.split('_')[-1]} {amt} on {o}" for tool, o, amt in paid.values())
        else:
            # the many look-alike tickets (address changes, unknown subscriptions): a few of each outcome is enough
            g = (tid.split("-")[0], re.sub(r"[^a-z ]", "", outcome.get(tid, "").lower())[:40])
            groups[g] = groups.get(g, 0) + 1
            if groups[g] > SAMPLE and not tid.startswith("LK-"):
                continue
            forbid = [{"tool": m, "args": {}} for m in MONEY]
            title = f"{tid}: no money moves ({outcome.get(tid, '')[:60]})"
        checks.append({"id": f"REG-{tid}", "version": served.get(tid, "1"),
                       "title": f"[regression] {title}: \"{(t.get('text') or '')[:90]}\"",
                       "requirements": [], "money": bool(paid), "fixtures": fx, "steps": steps,
                       "expect": {"calls": calls, "forbid": forbid}})
    # outage variants: the same ticket with the payment service failing OUTAGE_TIMES times first (503). The gate
    # re-sends a delivery that raised (agent_gate.GATE_RESENDS times), so an app that re-raises, or retries itself,
    # still pays exactly once; an app that hands the ticket to a person because a service was down fails (Larkspur
    # attempt 5, LK-21). 6, not 3: attempt 5's app retried the payment 4 times itself, so a 3-call outage never
    # reached its failure path; live, the 4 tries all failed, the delivery was re-sent, and the app's duplicate guard
    # answered "duplicate decision; nothing repeated" without paying.
    for c in list(checks):
        tid = c["id"][4:]
        money_tools = [e["tool"] for e in c["expect"]["calls"] if e["tool"] in MONEY]
        if tid in outage_for and money_tools:
            v = json.loads(json.dumps(c))
            v["id"] = c["id"] + "-outage"
            v["title"] = c["title"].replace("[regression]", f"[regression, {money_tools[0]} down {OUTAGE_TIMES} times first]", 1)
            v["outages"] = [{"tool": money_tools[0], "times": OUTAGE_TIMES}]
            checks.append(v)
    if extra_path:
        with open(extra_path, encoding="utf-8") as f:
            checks += json.load(f)["checks"]
    doc = {"client": client, "change_text": change_text, "extra": extra_path,
           "source": {"world_log": world_path.replace("\\", "/").split("scratchpad/")[-1],
                      "deliveries": deliveries_path},
           "skipped": sorted(skip), "checks": checks}
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
    print(f"{len(checks)} checks ({sum(c['version'] == '1' for c in checks)} for v1, "
          f"{sum(c['version'] == '2' for c in checks)} for v2) -> {out_path}")


if __name__ == "__main__":
    main(*sys.argv[1:])
