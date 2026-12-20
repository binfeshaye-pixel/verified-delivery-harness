# Source audit clause check replayed on saved molds (2026-12-20)

`flagged.json` is written by `python tools/clause_audit_replay.py` (no model, no world). It replays the source
audit's clause check (`harness/discover.py`, `unconfirmed_parts`) on every saved Larkspur mold and lists the
requirement parts that no answer confirms. Cited in `molds/README.md` and CLAIMS.md (Gaps). It has not run in a
graded run.
