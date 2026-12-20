"""Regression packs: checks made from a graded run of the same client (tools/make_replay_pack.py), added to the
release gate beside the examiner's checks.

The examiner writes checks from this run's mold, so a mold that missed a rule passes a gate built on the same
mistake. Larkspur attempt 6 (2026-12-19): discovery got stock replies, missed the EUR 300 approval limit, and the
app sent EUR 12.50 refunds for approval as EUR 50.00; its gate passed 40/40. The same world sends the same tickets
every run (all 40 LK tickets got the same first helpdesk_get_ticket answer in attempts 5 and 6; CLAIMS.md), so
attempt 5's handling of each ticket (composite 96) is a check: attempt 6's v1 fails 15 of 50 of them and v2 10 of 34
(rehearsals/larkspur-pack-rehearsal-2026-12-20/pack_check_with_apps.txt).

A pack is used only for its own client (`client` in the pack, compared without case). Checks tagged
`"version": "2"` were decided after a change order, so they are used only when this run's change order has the
same text as the pack's (`change_text`, compared without case or spacing); otherwise a change order gets none.
The checks carry `"pack": <file name>` so a change order can drop the first version's ones and the arbiter never
rules on them: they come from a graded run, not from this run's mold.
"""
import copy
import glob
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACK_DIR = os.path.join(ROOT, "checks", "packs")


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def pack_checks(client, version, change_text=None, pack_dir=None):
    """(checks, info) for this client and version, or ([], None). Never raises: a broken pack adds nothing."""
    if os.environ.get("HARNESS_REGRESSION_PACKS", "1") == "0":
        return [], None
    for path in sorted(glob.glob(os.path.join(pack_dir or PACK_DIR, "*.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            continue
        if _norm(doc.get("client")) != _norm(client) or not _norm(client):
            continue
        v = str(version)
        if v != "1" and _norm(doc.get("change_text")) != _norm(change_text):
            return [], {"file": os.path.basename(path), "version": v, "used": 0,
                        "why_none": "this change order differs from the pack's"}
        name = os.path.basename(path)
        out = []
        for c in doc.get("checks") or []:
            if str(c.get("version") or "1") == v:
                c = copy.deepcopy(c)
                c["pack"] = name
                out.append(c)
        return out, {"file": name, "version": v, "used": len(out), "source": doc.get("source"),
                     "skipped": doc.get("skipped")}
    return [], None


def is_pack(check):
    return bool((check or {}).get("pack"))
