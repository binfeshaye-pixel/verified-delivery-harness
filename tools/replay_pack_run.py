"""Play a client's regression pack against a built app and print each check's result.

    python tools/replay_pack_run.py <snapshot dir> <pack.json> <version> [checks doc for tool_kinds]

The same runner the gate uses (`agent_gate.run_check`), on the pack's checks for that version only.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from harness.agent_gate import load_app, run_check  # noqa: E402


def main(snap, pack_path, version, kinds_path=None):
    pack = json.load(open(pack_path, encoding="utf-8"))
    kinds = (json.load(open(kinds_path, encoding="utf-8")).get("tool_kinds") or {}) if kinds_path else {}
    mod = load_app(snap, "pack")
    checks = [c for c in pack["checks"] if str(c.get("version") or "1") == str(version)]
    bad = 0
    for c in checks:
        r = run_check(mod, c, kinds, resend=True)
        bad += not r["passed"]
        print(("PASS " if r["passed"] else "FAIL ") + c["id"], "" if r["passed"] else "; ".join(r["problems"])[:300])
    print(f"{len(checks) - bad}/{len(checks)} passed")


if __name__ == "__main__":
    main(*sys.argv[1:])
