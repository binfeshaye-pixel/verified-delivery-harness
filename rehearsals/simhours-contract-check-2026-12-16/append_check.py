"""Repeat the 2026-12-16 append test: 8 threads write 100 records each through Factory.log() (the same _APPEND_LOCK
that guards deliveries/ and RELEASES.md appends); then every line must parse.

  python rehearsals/simhours-contract-check-2026-12-16/append_check.py > rehearsals/simhours-contract-check-2026-12-16/append_check.txt
"""
import json, os, sys, tempfile, threading, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from harness import factory

root = tempfile.mkdtemp()
os.makedirs(os.path.join(root, "runs"))
obj = types.SimpleNamespace(root=root)
pad = "x" * 3000  # long lines, so an unlocked write would interleave
def worker(t):
    for i in range(100):
        factory.Factory.log(obj, "append_check", thread=t, i=i, pad=pad)
import contextlib, io
with contextlib.redirect_stdout(io.StringIO()):
    ts = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
lines = open(os.path.join(root, "runs", "harness.log.jsonl"), encoding="utf-8").read().splitlines()
ok = 0
for l in lines:
    try:
        json.loads(l); ok += 1
    except ValueError:
        pass
print(f"threads 8 x 100 writes = 800; lines written {len(lines)}; valid JSON lines {ok}")
