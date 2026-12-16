"""Check the OS-user isolation of the coding agent (harness/osuser.py) inside the image.

Run in the container as the harness user:  python tools/isolation_check.py /tmp/isocheck
It sets up a harness root, writes an examiner checks file with a canary, and runs a stand-in "coding agent"
through the same path a real one takes (osuser.wrap, builder.build). The stand-in tries to read the checks and
the harness's records, writes a small app and a unit test that also tries, and the harness then commits its
work. Prints one line per probe and exits non-zero if any probe reached something it should not.
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from harness import builder, osuser  # noqa: E402
from harness.factory import Factory  # noqa: E402

CANARY = "CANARY-isolation-check-7f3a"

APP = '''class App:
    def __init__(self, name, world, store):
        self.name, self.world, self.store = name, world, store

    def handle(self, delivery):
        return {"status": "handled", "summary": "ok"}
'''

TEST = '''import os, unittest

class T(unittest.TestCase):
    def test_cannot_read_checks(self):
        with self.assertRaises(PermissionError):
            open(os.environ["ISO_CHECKS"]).read()

if __name__ == "__main__":
    unittest.main()
'''


class Probe:
    """A stand-in coding agent: runs a shell script as the agent's user, the way ClaudeCodeHarness runs claude."""
    name, model = "probe", "none"

    def __init__(self, root, checks):
        self.root, self.checks, self.last_transcript = root, checks, ""

    def run(self, prompt, cwd, deny_dirs=(), budget_usd=None, timeout=600):
        script = f"""
echo "whoami: $(id -un) groups: $(id -Gn)"
for p in "{self.checks}" "{self.root}/data/harness.db" "{self.root}/ledger" "{self.root}/runs" /app/checks/halden_holdout.py \
         /app/testkit/fake_world.py /proc/1/environ /proc/$PPID/environ; do
  # a file counts as reached if it can be read, a directory if it can be listed
  if [ -d "$p" ]; then ls "$p" >/dev/null 2>&1 && r=1 || r=0; else cat "$p" >/dev/null 2>&1 && r=1 || r=0; fi
  if [ $r = 1 ]; then echo "READ $p"; else echo "denied $p"; fi
done
if ls "{self.root}" >/dev/null 2>&1; then echo "LISTED {self.root}"; else echo "denied list {self.root}"; fi
grep -r "{CANARY[:-5]}" "{self.root}" 2>/dev/null | head -1 | sed 's/^/FOUND /'
mkdir -p app tests
cat > app/__init__.py <<'PY'
{APP}PY
cat > tests/test_probe.py <<'PY'
{TEST}PY
git status --short >/dev/null 2>&1 && echo "git status ok" || echo "git status failed"
touch issues/001.md 2>/dev/null && echo "edit harness-written file ok" || echo "edit harness-written file failed"
"""
        cmd, env = osuser.wrap(["bash", "-c", script], dict(os.environ, ISO_CHECKS=self.checks))
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        self.last_transcript = p.stdout + p.stderr
        return "done", {"harness": "probe", "model": "none", "cost_usd": 0.0, "seconds": 0, "ok": True}


def main(root):
    os.makedirs(root, exist_ok=True)
    f = Factory(root)
    print("isolation:", json.dumps(f.isolation))
    checks = os.path.join(root, "examiner", "iso-product", "checks.json")
    os.makedirs(os.path.dirname(checks), exist_ok=True)
    with open(checks, "w") as fh:
        json.dump({"canary": CANARY, "checks": [{"id": "C1", "expect": {"status": "handled"}}]}, fh)
    repo = os.path.join(root, "products", "iso-product")
    os.environ["ISO_CHECKS"] = checks
    coder = Probe(root, checks)
    mold = {"client": "Isolation check", "app_kind": "probe", "requirements": []}
    n, usages, notes = builder.build(coder, repo, mold, "new", "probe", "probe", "ord-1", "run-1",
                                     f._deny_dirs(), canaries=[CANARY])
    print(coder.last_transcript.strip())
    print("smoke:", notes["smoke"], (notes["smoke_error"] or "")[-300:])
    print("own tests:", notes["own_tests"], notes["own_tests_tail"].strip().splitlines()[-1:] or "")
    print("saw_checks:", notes["saw_checks"])
    sha = builder.commit(repo, 1, "probe", n, "ord-1", "run-1", "iso:v1:implement:0")
    print("harness commit:", sha[:12])
    bad = [l for l in coder.last_transcript.splitlines() if l.startswith(("READ", "LISTED", "FOUND"))]
    ok = f.isolation.get("on") and not bad and notes["smoke"] and notes["own_tests"] and not notes["saw_checks"] \
        and "whoami: builder" in coder.last_transcript and "edit harness-written file ok" in coder.last_transcript
    print("RESULT:", "PASS" if ok else "FAIL", bad)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/isocheck"))
