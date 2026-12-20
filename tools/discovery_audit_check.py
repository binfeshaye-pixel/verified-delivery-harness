"""Offline checks for the source audit run before the build (discover.audit_sources), its wording check on a change
order's changed requirements (discover.analyse_change), and the mold saved before the build
(factory._save_mold). No model, no world.

Run: python tools/discovery_audit_check.py   (exit 0 = all pass)
"""
import copy
import glob
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "tools"))
from harness import discover  # noqa: E402
from strengthen_replay import Replay  # noqa: E402

QA = [{"n": 1, "persona_id": "aoife", "answer": "Refunds of EUR 300.00 or more need my approval in #accounts."},
      {"n": 2, "persona_id": "declan", "answer": "Boxes close Sunday 18:00."},
      {"n": 3, "persona_id": "roisin", "answer": ""}]


def req(i, text, src, params=None, default=False):
    return {"id": i, "text": text, "params": params or {}, "source": src, "default": default}


def main():
    results = []

    def check(name, ok, detail=""):
        ok = bool(ok)
        results.append(ok)
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))

    reqs = [req("R1", "Refunds of 300.00 or more need Aoife (e.g. 299.99 needs none).", {"persona_id": "aoife",
                                                                                          "question": 1},
                {"threshold_minor": 30000}),
            req("R2", "Refunds above 15.00 need Tomas.", {"persona_id": "aoife", "question": 1}),
            req("R3", "Cutoff Sunday 18:00.", {"persona_id": "declan", "question": 2}),
            req("R4", "Sign replies.", {"persona_id": "roisin", "question": 3}),
            req("R5", "Hand off.", {"persona_id": "tomas", "question": 9}),
            req("R6", "Refund window 7 days.", {"page": "changes"}),
            req("R7", "Hold at 40.", {"persona_id": "aoife", "question": 1}, default=True),
            req("R8", "Cutoff by Declan.", {"persona_id": "aoife", "question": 2})]
    notes = discover.audit_sources(reqs, QA, samples={"policy_get": {"result": "contact us within 7 days"}},
                                   request_text="")
    by = {r["id"]: r for r in reqs}
    check("a stated number (300.00, 30000 minor) and its one-cent boundary example stay stated",
          not by["R1"]["default"], by["R1"].get("audit"))
    check("a number nobody stated (15.00) makes it a default, with the number named",
          by["R2"]["default"] and by["R2"]["unstated_numbers"] == ["15.00"] and "15.00" in by["R2"]["reason"],
          str(by["R2"]))
    check("clock times are not policy numbers", not by["R3"]["default"], by["R3"].get("audit"))
    check("a cited answer that was empty makes it a default", by["R4"]["default"] and "no answer" in by["R4"]["audit"])
    check("a cited question never asked makes it a default", by["R5"]["default"] and "never asked" in by["R5"]["audit"])
    check("a policy-page number found in the sample records stays stated", not by["R6"]["default"])
    check("an existing default is left as it is", by["R7"].get("audit") is None)
    check("a citation naming the wrong person makes it a default",
          by["R8"]["default"] and "declan was asked it" in by["R8"]["audit"], by["R8"].get("audit"))
    check("one note per changed requirement", len(notes) == 4, str(notes))

    # the real attempt-5 mold: what the audit would have said before its build
    pid = "larkspur-pantry-app-afa6c032be"
    p = os.path.join(HERE, "molds", pid, "mold-v1.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            m = json.load(f)
        qa = []
        for fn in glob.glob(os.path.join(HERE, "conversations", pid, "*.jsonl")):
            with open(fn, encoding="utf-8") as f:
                qa += [d for d in map(json.loads, f) if "n" in d]
        rs = copy.deepcopy(m["requirements"])
        n = discover.audit_sources(rs, qa, m.get("samples"), m.get("view_excerpt"), m.get("request"))
        check("attempt 5's v1 mold: every stated requirement matches its source (no new defaults)", n == [], str(n))
        flagged = {r["id"]: r.get("unconfirmed_parts") or [] for r in rs}
        check("attempt 5's v1 mold: the parts nobody said in REQ-03 (merged-ticket replies) and REQ-07 (both "
              "approvals) are marked before the build",
              any("merged" in x for x in flagged.get("REQ-03", []))
              and any("both approvals" in x for x in flagged.get("REQ-07", [])), str(flagged))
        check("attempt 5's v1 mold: plain restatements (REQ-02 allergens, REQ-04 missing items, REQ-06 EUR 300) "
              "are not flagged", not any(flagged.get(k) for k in ("REQ-02", "REQ-04", "REQ-06")), str(flagged))
        from harness import builder
        spec = builder.render_spec({"requirements": rs})
        check("SPEC.md shows a flagged part as an assumption", "Assumption: these parts are not in the cited "
              "answer" in spec and "both approvals" in spec)

    # the mold is on file before the build
    root = tempfile.mkdtemp()
    f = Replay(root)
    f._save_mold("shop-abc", "1", {"requirements": [{"id": "R1", "default": True}]})
    with open(os.path.join(root, "molds", "shop-abc", "mold-v1.json"), encoding="utf-8") as fh:
        saved = json.load(fh)
    check("_save_mold writes molds/<product>/mold-v<n>.json stamped 'before build'",
          saved["saved"]["before"] == "build" and saved["requirements"][0]["default"] is True)

    # the plain questions (discover._ask_plain), word for word, to the person whose role matches, once each.
    # Larkspur's real roles, padded as Sim Hours sends them (conversations/larkspur-pantry-app-903ea7a316/)
    people = [{"persona_id": "roisin", "name": "roisin", "role": "customer-care-lead      "},
              {"persona_id": "declan", "name": "declan", "role": "kitchen-operations      "},
              {"persona_id": "aoife", "name": "aoife", "role": "accounts      "}]
    asked = []
    real_ask = discover._ask
    discover._ask = lambda fw, conv, oid, pid, q, rnd, why, qa, log: (asked.append((pid, q)), qa.append(
        {"persona_id": pid, "question": q, "answer": "stock"}))
    try:
        qa = [{"persona_id": "aoife", "question": "Which refunds can the desk pay without asking anyone?",
               "answer": "x"}]
        discover._ask_plain(None, None, "o1", people, qa, None)
        discover._ask_plain(None, None, "o1", people, qa, None)
    finally:
        discover._ask = real_ask
    check("plain question: accounts is asked 'What amount needs approval, and who is the approver?' word for word",
          ("aoife", "What amount needs approval, and who is the approver?") in asked, asked)
    check("plain question: one already asked in the same words is not asked again, and a second pass asks nothing",
          asked.count(("aoife", "What amount needs approval, and who is the approver?")) == 1 and
          ("aoife", "Which refunds can the desk pay without asking anyone?") not in asked, asked)
    check("plain question: kitchen gets the report and delivery-days questions; customer care gets none",
          ("declan", "Which report must we file each week, and what goes in it?") in asked and
          ("declan", "On which days of the week do you deliver?") in asked and
          not any(p == "roisin" for p, _ in asked), asked)
    check("plain question: the kitchen's questions avoid the words that drew the cutoff answer",
          not any(w in q.lower() for keys, qs in discover.PLAIN_QUESTIONS if "kitchen" in keys for q in qs
                  for w in ("packing", "cutoff", "box")))

    # questions that drew a rule in an earlier run of the same client (discover._ask_known)
    kq = discover.known_questions("larkspur pantry")
    check("known questions: found for the returning client, none for a new one",
          len(kq) >= 8 and discover.known_questions("Halden Trail") == [] and discover.known_questions("") == [])
    check("known questions: Declan's report rule and Aoife's EUR 300 rule are among them",
          any(k["persona_id"] == "declan" and "report" in k["drew"] for k in kq) and
          any(k["persona_id"] == "aoife" and "300" in k["drew"] for k in kq))
    asked = []
    discover._ask = lambda fw, conv, oid, pid, q, rnd, why, qa, log: (asked.append((pid, q)), qa.append(
        {"persona_id": pid, "question": q, "answer": "x"}))
    try:
        qa = [{"persona_id": kq[0]["persona_id"], "question": kq[0]["question"] + "  ", "answer": "x"}]
        discover._ask_known(None, None, "o1", people + [{"persona_id": "tomas", "name": "tomas", "role": "x"}], qa,
                            None, "Larkspur Pantry")
        discover._ask_known(None, None, "o1", people, qa, None, "Larkspur Pantry")
    finally:
        discover._ask = real_ask
    want = [(k["persona_id"], k["question"]) for k in kq[1:]]
    check("known questions: each asked once, word for word, to its own person; one already asked is skipped",
          asked == want, (len(asked), len(want)))
    check("known questions: the file lives where the builder may not read (checks/)",
          os.path.normpath(discover.KNOWN_DIR).endswith(os.path.join("checks", "questions")))

    # a change order's changed requirements get the wording check too (row grading by Gemini Helium, 2026-12-20)
    old = {"requirements": [{"id": "R1", "text": "Refunds of 300.00 or more need Aoife.", "default": False,
                             "source": {"persona_id": "aoife", "question": 1}, "unconfirmed_parts": ["stale"]},
                            {"id": "R2", "text": "Cutoff Sunday 18:00.", "default": False,
                             "source": {"persona_id": "declan", "question": 2}}], "people": []}
    reading = {"changed": [{"id": "R1", "text": "Refunds of 50.00 or more need Tomas. Never reply on a merged "
                                                "ticket.", "params": {}}], "removed": [], "unclear": []}
    real_cj = discover.complete_json
    discover.complete_json = lambda *a, **k: (copy.deepcopy(reading), [])
    try:
        new_reqs, changed, _, _, unresolved = discover.analyse_change(
            copy.deepcopy(old), "From today refunds of 50.00 or more need Tomas instead of Aoife.", None,
            lambda p, q: None, None, "change-1")
    finally:
        discover.complete_json = real_cj
    r1 = next(r for r in new_reqs if r["id"] == "R1")
    check("change order: wording nobody said in the changed requirement is flagged, the stale flag dropped",
          changed == ["R1"] and r1.get("unconfirmed_parts") == ["Never reply on a merged ticket"] and not unresolved,
          (changed, r1.get("unconfirmed_parts"), unresolved))
    check("change order: an unchanged requirement is left as it was",
          next(r for r in new_reqs if r["id"] == "R2") == old["requirements"][1])

    print(f"\n{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
