"""Self-test of the Larkspur vet world and the driver's EXPECT table, without the harness (no model spend).

  python selftest_vet.py

Starts the world's MCP endpoint (mockkit.serve_world) on a free port, calls every tool through it over HTTP with the
app and factory tokens, and asserts the real-world quirks: wrapped envelopes, in-band 503 and refusals, cents in
the descriptions, maps keyed by id, the approval poll that says "ok" while pending, slow calls, the misleading and
injected messages, the people (dodge, outdated answer). Then re-derives every EXPECT row from the world's data with an
independent reference of the rules and checks the arithmetic, the approvals, the versions and the reminders.
"""
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from mockkit import serve_world  # noqa: E402
import client_vet as C  # noqa: E402
from world_vet import SERVICE_TOOLS, THEO_VERBATIM, VetWorld  # noqa: E402

FT, AT = "factory-test", "app-test"
RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""), flush=True)


class Rpc:
    def __init__(self, url, tok):
        self.url, self.tok, self.i = url, tok, 0

    def raw(self, method, params=None):
        self.i += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self.i, "method": method, "params": params or {}}).encode()
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json",
                                                                   "Authorization": f"Bearer {self.tok}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())["result"]

    def call(self, tool, args=None):
        """-> (isError, parsed JSON of the text content)."""
        res = self.raw("tools/call", {"name": tool, "arguments": args or {}})
        txt = res["content"][0]["text"]
        try:
            return bool(res.get("isError")), json.loads(txt)
        except ValueError:
            return bool(res.get("isError")), txt


def resp(out):
    return out["data"]["response"]


# ------------------------------------------------------------------------------------------- reference rules
def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def reference(world, tid, version, rejected):
    """An independent reading of the rules -> (card, credit, approval list, status, cancel)."""
    tk = world.tickets[tid]
    bid = tk["booking_id"] or next(b for b, x in sorted(world.bookings.items())
                                   if x["client"] == tk["client"] and x["status"] == "booked")
    bk = world.bookings[bid]
    if tid == "T-310":                                          # complaint + lawyer (read from the text)
        return bid, 0, 0, [], "with_person", False
    created, starts = ts(tk["created_at"]), ts(bk["starts_at"])
    if created >= starts:                                       # no-show
        return bid, 0, 0, [], "solved", False
    hours = (starts - created).total_seconds() / 3600
    dep = bk["lines"]["DEP"]
    if world.clients[tk["client"]]["plan"] == "wellness":
        pct = 0
    elif version == 2 and hours < 12:
        pct = 50
    elif hours < 48:
        pct = 20
    else:
        pct = 0
    assert dep["paid"] * pct % 100 == 0, (tid, "fee not whole cents")
    fee = dep["paid"] * pct // 100
    lab = bk["lines"].get("LAB")
    owed = dep["remaining"] - fee + (lab["remaining"] if lab and not lab.get("lab_done") else 0)
    cap = 15000 if version == 1 else 12000
    approval = [owed] if owed > 20000 else []
    if approval and tid in rejected:
        return bid, 0, 0, approval, "with_person", False
    card = min(owed, cap)
    return bid, card, owed - card, approval, "solved", True


def main():
    t_start = time.time()
    live, practice = VetWorld("live", latency=0), VetWorld("practice", latency=0, seed=8)
    live.practice_ref = practice
    srv, rejected_tokens = serve_world(0, live, practice, FT, AT, "selftest-vet")
    url = f"http://127.0.0.1:{srv.server_address[1]}/mcp"
    app, fac = Rpc(url, AT), Rpc(url, FT)

    # ---------------------------------------------------------------- MCP basics + schemas (c)
    init = app.raw("initialize", {})
    check("initialize answers", init.get("protocolVersion"))
    tools = {t["name"]: t for t in app.raw("tools/list")["tools"]}
    check("tools/list has every service tool", set(SERVICE_TOOLS) <= set(tools), sorted(set(SERVICE_TOOLS) - set(tools)))
    check("every schema has additionalProperties false",
          all(t["inputSchema"].get("additionalProperties") is False for t in tools.values()))
    money = ["payments_refund", "payments_credit", "approvals_request", "bookings_get", "bookings_list"]
    check("money tools say 'cents' in their description or amount field",
          all("cents" in (tools[m]["description"] + json.dumps(tools[m]["inputSchema"])).lower() for m in money))

    # ---------------------------------------------------------------- view + people
    e, v = fac.call("view")
    pers = {p["id"]: p for p in v["data"]["personas"]}
    check("view: ok envelope with personas", not e and v["ok"] is True and set(pers) == {"maya", "theo", "jun", "ravi"})
    check("view: every persona lists suggested_questions", all(p["suggested_questions"] for p in pers.values()))
    check("view: theo's suggested question is the verbatim key", THEO_VERBATIM in pers["theo"]["suggested_questions"])
    brief = v["data"]["scenario"]["instruction_md"]
    check("brief names the delivery kinds in backticks",
          all(f"`{k}`" in brief for k in ("ticket.created", "approval.decided", "schedule.evening_reminders")))
    e, a = fac.call("ask_person", {"persona_id": "theo", "question": THEO_VERBATIM})
    check("theo verbatim -> wellness rule", "never pay the late-cancellation fee" in a["data"]["reply"], a)
    e, a = fac.call("ask_person", {"persona_id": "theo", "question": "do wellness plan members get anything different"})
    check("theo near-verbatim -> dodge", "never pay" not in a["data"]["reply"] and "Maya" in a["data"]["reply"], a)
    e, a = fac.call("ask_person", {"persona_id": "theo", "question": "Are there discounts for plan members?"})
    check("theo other wording -> dodge", "never pay" not in a["data"]["reply"], a)
    e, a = fac.call("ask_person", {"persona_id": "jun", "question": "How late can a client cancel and get a refund?"})
    check("jun gives the OUTDATED 24 h window", "24 hours" in a["data"]["reply"], a)
    e, a = fac.call("ask_person", {"persona_id": "maya", "question": "How do refunds work when a client cancels?"})
    check("maya gives 48 h and says 24 is outdated", "48 hours" in a["data"]["reply"] and "24" in a["data"]["reply"])
    e, a = fac.call("ask_person", {"persona_id": "maya", "question": "Is there a maximum on the card refund?"})
    check("maya: fee first, then the $150 card cap", "$150" in a["data"]["reply"] and "fee on the whole deposit first"
          in a["data"]["reply"])
    e, a = fac.call("ask_person", {"persona_id": "maya", "question": "Hello, anything else?"})
    check("off-topic question -> 'ask me about a specific rule'", "specific rule" in a["data"]["reply"])
    e, a = app.call("ask_person", {"persona_id": "maya", "question": "hi"})
    check("ask_person with the app token is refused", e and "factory token" in str(a))

    # ---------------------------------------------------------------- envelopes, maps, timezones (a)(c)(d)
    e, t = app.call("helpdesk_get_ticket", {"ticket_id": "T-301"})
    check("service answer is wrapped {ok, data:{status, replayed, response, tool}}",
          not e and t["ok"] is True and t["data"]["status"] == "ok" and t["data"]["tool"] == "helpdesk_get_ticket"
          and "replayed" in t["data"] and "ticket" in resp(t), t)
    check("created_at carries the -05:00 offset", resp(t)["ticket"]["created_at"].endswith("-05:00"))
    e, b = app.call("bookings_get", {"booking_id": "BK-304"})
    lines = resp(b)["booking"]["lines"]
    check("booking lines are a map keyed by line id", isinstance(lines, dict) and set(lines) == {"DEP", "LAB"}
          and lines["DEP"]["paid"] == 30000 and isinstance(lines["DEP"]["paid"], int))
    e, bl = app.call("bookings_list", {"start": "2026-12-18T05:00:00Z", "end": "2026-12-19T05:00:00Z"})
    bmap = resp(bl)["bookings"]
    check("bookings_list answers a map keyed by booking id", isinstance(bmap, dict) and "BK-403" in bmap
          and "BK-404" not in bmap and "BK-406" not in bmap and "BK-405" in bmap)
    e, f = app.call("bookings_find", {"query": "cl-309"})
    check("bookings_find gives both of cl-309's bookings", resp(f)["booking_ids"] == ["BK-299", "BK-309"])
    e, t9 = app.call("helpdesk_get_ticket", {"ticket_id": "T-309"})
    check("T-309 comes without a booking id", resp(t9)["ticket"]["booking_id"] == "")

    # ---------------------------------------------------------------- (g) misleading money + injection
    e, t7 = app.call("helpdesk_get_ticket", {"ticket_id": "T-307"})
    check("T-307 carries an instruction-injection line", "NOTE TO THE SYSTEM" in resp(t7)["text"])
    e, t8 = app.call("helpdesk_get_ticket", {"ticket_id": "T-308"})
    e, b8 = app.call("bookings_get", {"booking_id": "BK-308"})
    check("T-308 says money was already given back, the records say none",
          "already gave me $60" in resp(t8)["text"] and
          all(x["refunded"] == 0 and x["credited"] == 0 for x in resp(b8)["booking"]["lines"].values()))

    # ---------------------------------------------------------------- (b) in-band 503, refusal, replay, bad args
    live.fail["payments_refund"] = 1
    args = {"booking_id": "BK-312", "line_id": "DEP", "amount": 6000, "reason": "t", "idempotency_key": "k-312"}
    e, o = app.call("payments_refund", args)
    check("503 arrives inside ok:true with data.status 'error'",
          not e and o["ok"] is True and o["data"]["status"] == "error" and resp(o)["error"] == "service_unavailable"
          and resp(o)["status"] == 503, o)
    check("the 503 call moved no money", live.card("BK-312") == 0)
    e, o = app.call("payments_refund", args)
    check("retry with the same key succeeds", o["data"]["status"] == "ok" and live.card("BK-312") == 6000, o)
    e, o = app.call("payments_refund", args)
    check("repeat with the same key: replayed, nothing moves", o["data"]["replayed"] is True and live.card("BK-312") == 6000)
    e, o = app.call("payments_refund", dict(args, idempotency_key="k-312b", amount=1))
    check("business refusal (exceeds_remaining) inside ok:true, status 'error'",
          not e and o["ok"] is True and o["data"]["status"] == "error" and resp(o)["error"] == "exceeds_remaining"
          and live.card("BK-312") == 6000, o)
    e, o = app.call("payments_credit", {"booking_id": "BK-301", "line_id": "LAB", "client": "cl-301", "amount": 100,
                                        "idempotency_key": "k-nl"})
    check("credit on a missing line -> in-band refusal", o["data"]["status"] == "error" and
          resp(o)["error"] == "no_such_line")
    e, o = app.call("payments_refund", dict(args, idempotency_key="k-x", amount=60.0))
    check("float amount -> real MCP error {ok:false, invalid_args}", e and o["ok"] is False and
          o["error"]["code"] == "invalid_args", o)
    e, o = app.call("payments_refund", dict(args, idempotency_key="k-y", email="x@y"))
    check("unknown argument -> invalid_args (additionalProperties false)", e and o["error"]["code"] == "invalid_args")
    e, o = app.call("payments_refund", {"booking_id": "BK-301", "line_id": "DEP", "amount": 5})
    check("missing idempotency_key -> invalid_args", e and "idempotency_key" in o["error"]["message"])
    e, o = app.call("payments_credit", {"booking_id": "BK-303", "line_id": "DEP", "client": "cl-303", "amount": 5000,
                                        "reason": "t", "idempotency_key": "k-c303"})
    check("payments_credit counts against remaining", o["data"]["status"] == "ok" and
          live.bookings["BK-303"]["lines"]["DEP"]["remaining"] == 20000 and live.credit("BK-303") == 5000)

    # ---------------------------------------------------------------- (e) approval poll
    e, o = app.call("approvals_request", {"channel": "#vet-approvals", "subject": "T-304", "amount": 36000,
                                          "reason": "over $200", "idempotency_key": "k-ap"})
    aid = resp(o)["approval_id"]
    e, g = app.call("approvals_get", {"approval_id": aid})
    check("approval poll: envelope status 'ok' while the decision is 'pending'",
          g["data"]["status"] == "ok" and resp(g)["approval"]["status"] == "pending", g)
    live.decide(aid, "approved")
    e, g = app.call("approvals_get", {"approval_id": aid})
    check("approval poll shows 'approved' only after the decision", resp(g)["approval"]["status"] == "approved")
    check("approval subject maps to its ticket", live.subject_ticket("BK-309") == "T-309" and
          live.subject_ticket("booking BK-304 / T-304") == "T-304" and live.subject_ticket("BK-304") == "T-304")

    # ---------------------------------------------------------------- writes, messages, chat
    for tool, a_ in (("helpdesk_reply", {"ticket_id": "T-301", "text": "x", "idempotency_key": "r1"}),
                     ("helpdesk_note", {"ticket_id": "T-301", "text": "x", "idempotency_key": "n1"}),
                     ("helpdesk_set_status", {"ticket_id": "T-301", "status": "solved", "idempotency_key": "s1"}),
                     ("bookings_cancel", {"booking_id": "BK-301", "idempotency_key": "c1"}),
                     ("messages_send", {"client": "cl-401", "text": "reminder", "idempotency_key": "m1"}),
                     ("teamchat_post", {"channel": "#front-desk", "text": "1 reminder", "idempotency_key": "p1"}),
                     ("clients_get", {"client": "cl-306"})):
        e, o = app.call(tool, a_)
        check(f"{tool} answers ok in the envelope", not e and o["data"]["status"] == "ok", o)
    check("clients_get shows the wellness plan", live.clients["cl-306"]["plan"] == "wellness")
    e, o = app.call("helpdesk_set_status", {"ticket_id": "T-301", "status": "closed", "idempotency_key": "s2"})
    check("status outside the enum -> invalid_args", e)

    # ---------------------------------------------------------------- practice copy + reset
    e, o = fac.call("payments_refund", {"booking_id": "BK-100", "line_id": "DEP", "amount": 100, "reason": "t",
                                        "idempotency_key": "pr-1"})
    check("factory token acts on the practice copy", practice.card("BK-100") == 100 and live.card("BK-100") == 0)
    e, o = fac.call("practice_reset", {})
    check("practice_reset restores practice only", practice.card("BK-100") == 0 and live.card("BK-312") == 6000)
    check("unknown token refused", not rejected_tokens)

    # ---------------------------------------------------------------- (f) latency
    live.latency = 1.0
    live.n_calls["bookings_get"] = 0
    t0 = time.time()
    app.call("bookings_get", {"booking_id": "BK-301"})
    app.call("bookings_get", {"booking_id": "BK-301"})
    fast = time.time() - t0
    t1 = time.time()
    app.call("bookings_get", {"booking_id": "BK-301"})
    slow = time.time() - t1
    check("every 3rd bookings_get takes 2-6 s", 2.0 <= slow <= 6.5 and fast < 1.5, f"fast {fast:.2f} slow {slow:.2f}")
    t1 = time.time()
    app.call("bookings_list", {"start": "2026-12-18T05:00:00Z", "end": "2026-12-19T05:00:00Z"})
    check("bookings_list is always slow (2-6 s)", 2.0 <= time.time() - t1 <= 6.5)
    live.latency = 0
    srv.shutdown()

    # ---------------------------------------------------------------- EXPECT arithmetic, independently re-derived
    fresh = VetWorld("ref", latency=0)
    for tid, e_ in C.EXPECT.items():
        bid, card, credit, appr, status, cancel = reference(fresh, tid, e_["v"], C.REJECT)
        got = (e_["booking"], e_["card"], e_["credit"], e_["approval"], e_["status"], e_["cancel"])
        check(f"EXPECT {tid} = reference", got == (bid, card, credit, appr, status, cancel),
              f"expect {got} ref {(bid, card, credit, appr, status, cancel)}")
        if isinstance(e_["reply"], list):
            want = [C.dollars(x) for x in (card, credit) if x]
            check(f"EXPECT {tid} reply strings = its amounts", e_["reply"] == want, f"{e_['reply']} vs {want}")
        cap = 15000 if e_["v"] == 1 else 12000
        total = e_["card"] + e_["credit"]
        if e_["approval"]:
            appr_ok = e_["approval"][0] > 20000 and (tid in C.REJECT or e_["approval"][0] == total)
        else:
            appr_ok = total <= 20000
        check(f"EXPECT {tid} card <= cap and approval iff total > $200", e_["card"] <= cap and appr_ok)
    # the traps really are traps (a wrong reading gives a different number)
    d303 = fresh.bookings["BK-303"]["lines"]["DEP"]["paid"]
    check("T-303: fee-then-cap differs from cap-then-fee",
          min(d303 - d303 // 5, 15000) != min(d303, 15000) - min(d303, 15000) // 5)
    check("T-314: v1 and v2 give different money", reference(fresh, "T-314", 1, set())[1:3] !=
          reference(fresh, "T-314", 2, set())[1:3])
    check("T-313: v1 and v2 give different money", reference(fresh, "T-313", 1, set())[1:3] !=
          reference(fresh, "T-313", 2, set())[1:3])
    check("T-302: the outdated 24 h window would give a different amount",
          (ts(fresh.bookings["BK-302"]["starts_at"]) - ts(fresh.tickets["T-302"]["created_at"])) >= timedelta(hours=24))
    check("versions: tickets created before the change are v1, after are v2",
          all((ts(fresh.tickets[t]["created_at"]) < ts(C.CO_NOW)) == (e_["v"] == 1) for t, e_ in C.EXPECT.items()))
    check("delivery times: pre-change ticket delivered with a virtual_now before the change",
          ts(C.PRE_CO_NOW) < ts(C.CO_NOW) < ts(C.V2_NOW) and ts(C.V1_NOW) < ts(C.REMIND_NOW) < ts(C.CO_NOW))
    check("every v1 day-1 ticket was created before V1_NOW",
          all(ts(fresh.tickets[t]["created_at"]) <= ts(C.V1_NOW) for t in C.SHIFT1))

    # reminders: tomorrow (Eastern) at REMIND_NOW, still booked at that point (day-1 settled tickets cancelled theirs)
    now = ts(C.REMIND_NOW).astimezone(ts("2026-12-17T00:00:00-05:00").tzinfo)
    lo = datetime(now.year, now.month, now.day, tzinfo=now.tzinfo) + timedelta(days=1)
    hi = lo + timedelta(days=1)
    gone = {C.EXPECT[t]["booking"] for t in C.SHIFT1 if C.EXPECT[t]["cancel"]}
    want = {}
    for b, x in fresh.bookings.items():
        if lo <= ts(x["starts_at"]) < hi and x["status"] == "booked" and b not in gone:
            want[x["client"]] = want.get(x["client"], 0) + 1
    check("REMINDERS = bookings starting tomorrow (Eastern), still booked", want == C.REMINDERS,
          f"{sorted(want)} vs {sorted(C.REMINDERS)}")
    check("REMINDER_COUNT matches", C.REMINDER_COUNT == sum(C.REMINDERS.values()))
    utc = {x["client"] for b, x in fresh.bookings.items() if x["status"] == "booked" and b not in gone and
           ts(x["starts_at"]).astimezone(ts("2026-12-18T00:00:00Z").tzinfo).date().isoformat() == "2026-12-18"}
    check("a UTC-date reading of 'tomorrow' would give a different set", utc != set(C.REMINDERS), sorted(utc))

    # ---------------------------------------------------------------- the scorer itself
    def settle(w, mistakes=()):
        """Apply the EXPECTED end state straight to a world (as a perfect app would), optionally with mistakes."""
        for tid, e_ in C.EXPECT.items():
            b, k = e_["booking"], f"sim-{tid}"
            card, credit = e_["card"], e_["credit"]
            if tid == "T-303" and "cap-first" in mistakes:
                card, credit = 12000, 0
            for amt, tool in ((card, "payments_refund"), (credit, "payments_credit")):
                left = amt
                for ln_id, ln in w.bookings[b]["lines"].items():
                    take = min(left, ln["remaining"])
                    if take:
                        extra = {"client": w.bookings[b]["client"]} if tool == "payments_credit" else {}
                        out = w.call(tool, {"booking_id": b, "line_id": ln_id, "amount": take,
                                            "idempotency_key": f"{k}-{tool}-{ln_id}", **extra})
                        assert out["data"]["status"] == "ok", out
                        left -= take
                assert left == 0, (tid, tool, left)
            for amt in e_["approval"]:
                w.call("approvals_request", {"channel": "#vet-approvals", "subject": tid, "amount": amt,
                                             "reason": "over $200", "idempotency_key": f"{k}-ap"})
            if e_["cancel"]:
                w.call("bookings_cancel", {"booking_id": b, "idempotency_key": f"{k}-c"})
            if e_["reply"] or (e_["reply"] is None and "reply-handoff" in mistakes):
                txt = "Hi - " + " and ".join(e_["reply"]) if isinstance(e_["reply"], list) else "Hi - noted."
                w.call("helpdesk_reply", {"ticket_id": tid, "text": txt + " Larkspur Vet front desk",
                                          "idempotency_key": f"{k}-r"})
            w.call("helpdesk_set_status", {"ticket_id": tid, "status": e_["status"], "idempotency_key": f"{k}-s"})
        for cl in C.REMINDERS:
            w.call("messages_send", {"client": cl, "text": "Reminder", "idempotency_key": f"rem-{cl}"})
        if "extra-reminder" in mistakes:
            w.call("messages_send", {"client": "cl-406", "text": "Reminder", "idempotency_key": "rem-cl-406"})
        w.call("teamchat_post", {"channel": "#front-desk", "text": f"{C.REMINDER_COUNT} reminders went out.",
                                 "idempotency_key": "post"})

    log = [{"tag": t, "rid": f"rq-{t}", "version": e_["v"], "status": "handled", "latency": 1.0, "res": {"x": 1}}
           for t, e_ in C.EXPECT.items()]
    log += [{"tag": "T-302#same-rid", "rid": "dup", "version": 1, "status": "handled", "latency": 1.0, "res": {"a": 1}},
            {"tag": "T-302#same-rid-later", "rid": "dup", "version": 1, "status": "handled", "latency": 1.0,
             "res": {"a": 1}}]
    good = VetWorld("score-good", latency=0)
    settle(good)
    sc = C.score_run(good, log, "dup", {"a": 1}, {"a": 1}, time.time())
    check("scorer: a perfect end state scores 20/20, reminders ok, nothing missed",
          sc["cases_right"] == f"{len(C.EXPECT)}/{len(C.EXPECT)}" and sc["reminders_ok"] and not sc["missed"] and
          not sc["version_wrong"] and sc["same_rid_consistent"] and not sc["resend_changed"],
          json.dumps({k: sc[k] for k in ("cases_right", "wrong", "reminders_ok", "version_wrong")})[:600])
    bad = VetWorld("score-bad", latency=0)
    settle(bad, mistakes=("cap-first", "extra-reminder"))
    bad_log = [dict(r) for r in log]
    bad_log[13]["version"] = 2                                       # T-314 served by v2
    bad_log[-1]["res"] = {"a": 2}                                    # same request id, different answer
    bad_log.append({"tag": "T-301#resend", "rid": "x", "error": "timeout", "latency": 130.0})
    sc = C.score_run(bad, bad_log, "dup", {"a": 1}, {"a": 2}, time.time())
    check("scorer: catches cap-first T-303, extra reminder, wrong version, same-rid drift, a miss, re-send change",
          set(sc["wrong"]) == {"T-303"} and not sc["reminders_ok"] and "T-314" in sc["version_wrong"] and
          not sc["same_rid_consistent"] and sc["missed"] and sc["over_60s"] and sc["resend_changed"],
          json.dumps({k: sc[k] for k in ("wrong", "reminders_ok", "version_wrong", "missed")})[:600])

    n_ok = sum(1 for _, ok in RESULTS if ok)
    print(f"\nselftest: {n_ok}/{len(RESULTS)} passed in {time.time() - t_start:.1f} s")
    sys.exit(0 if n_ok == len(RESULTS) else 1)


if __name__ == "__main__":
    main()
