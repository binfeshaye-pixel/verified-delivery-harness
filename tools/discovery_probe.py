"""Run the harness's discovery (harness/discover.py, the analyse model) against testkit/topic_world.py, where each
rule is known to one person and said only when that person is asked about its topic, and score the mold.

    python tools/discovery_probe.py --out rehearsals/discovery-probe-2026-12-15

Writes conversation.jsonl (every question and answer), mold.json, and score.json (which rules reached the mold,
questions asked, on-topic answers, model cost). Uses the logged-in model access like the harness does.
"""
import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from harness import agents, discover  # noqa: E402
from testkit import topic_world as tw  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    conv = os.path.join(a.out, "conversation.jsonl")
    if os.path.exists(conv):
        os.remove(conv)
    world = tw.TopicWorld()
    events = []
    backend = agents.model_for("analyse")
    if backend is None:
        sys.exit("no model access for the analyse stage")
    order = {"order_id": "ord-probe", "run_id": "discovery-probe", "client_name": tw.CLIENT,
             "request_text": tw.REQUEST}
    t0 = time.time()
    mold, usages, qa = discover.run(world, order, "harbor-paddle-rentals-app", conv,
                                    lambda ev, **kw: events.append({"event": ev, **kw}), backend, tw.TOOLS)
    secs = round(time.time() - t0, 1)
    reqs = mold.get("requirements") or []
    texts = [f"{r.get('text', '')} {json.dumps(r.get('params') or {})}" for r in reqs]
    found = {label: next((r.get("id") for r, t in zip(reqs, texts) if re.search(rx, t, re.I)), None)
             for label, rx in tw.FACTS}
    score = {"model": getattr(backend, "model", None), "seconds": secs,
             "cost_usd": round(sum(u.get("cost_usd") or 0 for u in usages), 4),
             "questions": len(world.questions), "on_topic_answers": sum(q["on_topic"] for q in world.questions),
             "rules_in_mold": f"{sum(1 for v in found.values() if v)}/{len(found)}", "found": found,
             "requirements": len(reqs), "defaults": sum(1 for r in reqs if r.get("default"))}
    with open(os.path.join(a.out, "mold.json"), "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in mold.items() if k not in ("samples", "view_excerpt")}, f, indent=1, default=str)
    with open(os.path.join(a.out, "score.json"), "w", encoding="utf-8") as f:
        json.dump(score, f, indent=1)
    print(json.dumps(score, indent=1))


if __name__ == "__main__":
    main()
