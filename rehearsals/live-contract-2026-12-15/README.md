# Live-contract rehearsal (2026-12-15, after BlenCouncil review rounds 9 and 10)

Checks of the fixes that make the harness match the Factory contract as live Sim Hours serves it (Practice → Help →
factory-contract), where it differs from the Week 2 brief. No Sim Hours run was used; everything is local.

| File | What it shows |
|---|---|
| `mock_plain.log` | `tools/mock_simhours.py`, Standard Webhooks signing, dollar amounts, approvals through `deliver` |
| `mock_cents.log` | `--cents`: the world speaks integer US cents with bare field names and says so in its payments tool descriptions |
| `mock_centswh.log` | `--cents --webhooks`: approvals arrive as signed world webhooks at `/webhook/<product>`, each sent as first copy, same-id retry and new-id re-send |
| `mock_quiet.log` | `--cents-quiet`: cents that no tool calls cents; only the money arguments' integer type tells (approvals through `deliver`) |
| `mock_pinned.log` | `--cents-quiet --webhooks` with `HARNESS_MONEY_CENTS=1`, as `start.ps1 -Builder template` now starts it |
| `traces_check.txt` | every line of each run's world traces (`runs/<run>/world_*.jsonl`) parsed with `json.loads`: counts per run |
| `halden-trail-refund-desk-*-v1.json`, `-v2.json` | the gate records of the plain run (175 holdout cases plus property checks; planted bugs) |
| `probe_contract.py` | Check contract's synthetic `world.mcp_url` (any non-https URL unless `HARNESS_ALLOW_HTTP_WORLD=1`): orders, status, deliver, repeat and change answered without world calls; four concurrent copies of one `webhook-id` get one answer. Usage: `python probe_contract.py <door url> <whsec secret> <world url>` |

All five mock runs: 16/16 tickets right, no delivery missed or late, re-sends moved no money, identical money totals
(refunded $1,173.43, credited $82, 2 approvals). Gate 188/188 checks and 9/9 planted bugs for v1, 191/191 and 11/11 for v2 (re-run after the BlenCouncil round 19 fixes; the mock now also fails a ticket on any money, credit or replacement it did not expect, re-sends are compared on money, approvals, goods and replies, and a late delivery fails the run). Every line of each run's world traces parsed (`traces_check.txt`); the traces themselves were not copied into this folder.

Run it again (two windows; any free ports; `HARNESS_ROOT` keeps state out of `data/`):

```
$env:HARNESS_ALLOW_HTTP_WORLD="1"; $env:HARNESS_ROOT="$env:TEMP\mockrun"; $env:HARNESS_BUILDER="template"; $env:SIMHOURS_SECRET="whsec_<redacted>"; $env:HARNESS_PUBLIC_URL="https://door.example.test"; $env:PORT="48791"; python -m harness.server
python tools/mock_simhours.py --door http://127.0.0.1:48791/mcp --secret whsec_<redacted> --cents --webhooks
```
