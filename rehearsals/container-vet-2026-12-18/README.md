# Vet clinic rehearsal in Docker on the Final 1 code (2026-12-18)

The same unseen-client rehearsal as `../container-vet-2026-12-16/` (`../unseen-client-2026-12-17/client/client_vet.py`:
Larkspur Veterinary Clinic deposits desk, four people, rules only some of them know, 20 graded requests, a change
order mid-run), re-run on the code going into Final 1: amount reading (6c53061), discovery with 24 follow-ups
(91e98ee), longer Sim Hours waits (ca0a41f, 4d37f7a), push fallback (b6824b7). Harness in its own container
(`verified-delivery-harness:friday`, coding agent as OS user `builder`), Claude Code login.

| | 2026-12-16 | 2026-12-18 |
|---|---|---|
| requests right | 20/20 | 20/20 |
| deliveries answered | 40/40 | 40/40, none missed, none over 60 s |
| re-sends changed state | no | no |
| served versions wrong | none | none |
| discovery questions | 27 | 46 (maya 18, jun 14, theo 10, ravi 4); Theo's suggested question asked word for word |
| change order to live | 267 s | 332 s (one repair) |
| whole run | | 1517 s |
| model cost (`work/ledger/`) | $3.75 | $4.41 |

Files: `client.log` (the client's view), `results/larkspur-vet.json`, `container.log`, `remote_commits.txt` (v1 with
two repairs, then v2, on the product repository's `main`), `server_user.txt` (`harness`), `work/` (the container's
`/tmp/work` without the store). Scanned for `sk-ant-` and `ghp_`.
