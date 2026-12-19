# Larkspur Pantry, graded attempt 1 (2026-12-18)

Run `01a28987-3e58-771d-a171-3985212626a2`, started 14:21 UTC, closed 16:28 UTC with no score.

What happened: at the order's start Sim Hours answered `tools/list` with a 502 (it was overloaded), the harness read
the service list only once, and the whole order was planned with an empty list (`world_tools.json` is `[]`).
Discovery still asked the four people 43 questions, but the examiner's checks and the build had to guess the
service names (`get_ticket`, `refund_card`, ...; the real ones are `helpdesk_*`, `payments_*`, ...). The gate went
0 -> 2 -> 18 -> 26 of 34 over three repairs and refused version 1 at 14:53; the app never went live.

Fixes after this attempt:
- `4d07dbd` the service list is asked again for about ten minutes before discovery goes on without it
- `8311ce1` record sampling retries an outage like any call and samples up to 20 read tools

`work/data` (holds world tokens and webhook secrets) and `work/products` (git repos) are left out.

## Its commits are not on GitHub

The ledger (`ledger/larkspur-pantry-app-2626a26770.jsonl`) names four commits for version 1: `c12ed60392`
(implement) and `bf3fefc043`, `5b022322ef`, `b6a5628a6e` (repairs 1 to 3). None is in the GitHub repository
`larkspur-pantry-app`: the harness pushes only a commit that passed its gate (`harness/factory.py`, the two calls to
`_push`), and this run's gate refused all four. The local product repository that held them was inside the container
and was not kept, so they cannot be checked from this repository.
