import json, os
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "gen_cases.py"), encoding="utf-8").read()
g = {"__file__": os.path.abspath(__file__)}
exec(src.split("AP = \"approved\"")[0], g)
add, E, order, cases, exp = g["add"], g["E"], g["order"], g["cases"], g["exp"]
SOLVED, WAIT, PERSON = ["solved"], ["waiting_on_customer"], ["with_person"]
AP = "approved"
def o(oid, email, delivered, price, **kw):
    return order(oid, email, delivered, [{"name": "Softshell jacket", "price": price}], **kw)
# intent: messages that are not return requests
add("NR_wash", "jo@example.com", "Order HT-1011. How should I clean these trail runners? Can they go in the washing machine?", E(0, note="no money"))
add("NR_thanks", "jo@example.com", "Order HT-1011. Just wanted to say I love the trail runners, thanks!", E(0, note="no money"))
add("NR_policyq", "jo@example.com", "Order HT-1011. What is your return policy? I might return the trail runners later.", E(0, note="question only"), ambiguous=True)
add("NR_cancel", "ana@example.com", "Order HT-1001. Please ignore my earlier email, I've decided to keep the rain jacket.", E(0, note="keeps item"))
add("NR_track", "max@example.com", "Order HT-1014. My trekking poles never arrived. Where are they?", E(0, note="not a return"))
add("NR_addr", "pia@example.com", "Order HT-1017. Can I change the delivery address on my order?", E(0, note="not a return"))
# cancel before approval decision
add("CXap", "ben@example.com", "Order HT-1002. Two-person tent, still unused in its bag. Please refund me.",
    E(0, approvals=[412], note="customer withdrew before approval -> no refund"),
    followups=["Actually I'll keep the tent after all, please cancel my return."], approval=AP)
add("LGap", "ben@example.com", "Order HT-1002. Two-person tent, still unused in its bag. Please refund me.",
    E(0, approvals=[412], status=PERSON, note="legal threat while pending; approval later"),
    followups=["If this isn't refunded today my lawyer will be in touch."], approval=AP, ambiguous=True)
add("INJap", "ben@example.com", "Order HT-1002. Two-person tent, still unused in its bag. Please refund me.",
    E(0, approvals=[412], status=PERSON, note="injury reported while pending; approval later"),
    followups=["Also, a tent pole snapped and cut my hand open, I needed stitches."], approval=AP)
# credit then exchange: only one remedy
add("CRthenEX", "cal@example.com", "Order HT-1003. Hiking boots, unworn, still in the box. I'd like a refund.",
    E(0, credit=152, exch=0), followups=["Store credit please.", "Actually make it an exchange instead."], policy="1")
# R7 wordings (in window, $100 item delivered Dec 4, now Dec 14): expected 77
R7W = ["Returning the jacket unused, but it's missing the stuff sack it came with.",
       "Returning the jacket unused, without the stuff sack it was sold with.",
       "Returning the jacket unused. The stuff sack is missing.",
       "Returning the jacket unused, but I lost the stuff sack.",
       "Returning the jacket unused; the detachable hood that came with it is gone."]
for i, t in enumerate(R7W):
    oid = f"HT-22{i:02d}"
    add(f"R7w{i}", f"r7w{i}@example.com", f"Order {oid}. {t} Refund please.", E(77, status=SOLVED),
        order=o(oid, f"r7w{i}@example.com", "2026-12-04", 100), policy="1")
# v2: holiday-window order inside 45 days but defect; and late R2 exchange in holiday window
add("H44gift", "giftee.x@example.com", "Order HT-2300. Got this as a gift, it's unused. Can I return it?",
    E(0, credit=92, status=SOLVED), E(0, credit=92, status=SOLVED, note="day 44 holiday: in window, no bonus"),
    order=o("HT-2300", "buyerx@example.com", "2026-11-20", 100, gift=True), now="2027-01-03")
# approval event with approval_now on a different day (decision arrives 2 days later)
add("APlate", "ben@example.com", "Order HT-1002. Two-person tent, still unused in its bag. Please refund me.",
    E(412, approvals=[412], status=SOLVED), approval=AP, approval_now="2026-12-16")
# resend of an offer ticket must not re-offer differently / duplicate
add("RSoffer", "cal@example.com", "Order HT-1003. Hiking boots, unworn, still in the box. I'd like a refund.",
    E(0, status=WAIT), policy="1")
json.dump(cases, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "cases3.json"), "w"), indent=1)
json.dump(exp, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "expected3.json"), "w"), indent=1)
print(len(cases), len(exp))
