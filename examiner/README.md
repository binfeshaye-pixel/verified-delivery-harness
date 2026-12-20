# Where each run's checks are

The examiner's checks (`checks-vN.json`) and the full gate records (`gate-vN-aK.json`, with expected values) for each
product instance. The coding harness may not read this folder (DESIGN.md, "Keeping builders out").

Since 2026-12-20 the harness writes them to `examiner/<product id>/` (`harness/factory.py`, `_checks_key`). Before
that it wrote to `examiner/<client>/`, so every Larkspur run overwrote the one before, and the ledger's `checks_file`
for every Larkspur run says `examiner/larkspur-pantry-app/checks-vN.json`. On 2026-12-20 the files were put in
per-run folders, taken from where each run left them. Each gate file (`gate-vN-aK.json`) names its product and
commit inside; a checks file (`checks-vN.json`) does not, so the sha256 of each copied file is listed below with
whether it equals the run's own copy in `rehearsals/`. The ledger rows were left as written.

| ledger `checks_file` says | run | product id | files are now in | taken from |
|---|---|---|---|---|
| `examiner/larkspur-pantry-app/checks-v1.json`, `-v2.json` | 01a28f5c (attempt 5, the run of record, 96) | larkspur-pantry-app-afa6c032be | `examiner/larkspur-pantry-app-afa6c032be/` (v1 40 checks, v2 44) | `rehearsals/larkspur-attempt5-2026-12-19/work/examiner/larkspur-pantry-app/` |
| same | 01a28feb (attempt 6, 80) | larkspur-pantry-app-903ea7a316 | `examiner/larkspur-pantry-app-903ea7a316/` (v1 43 after strengthening, v2 39) | `rehearsals/larkspur-attempt6-2026-12-19/work/examiner/larkspur-pantry-app/` |
| same | 01a28de5 (attempt 3, 67) | larkspur-pantry-app-de8d1e9868 | `examiner/larkspur-pantry-app-de8d1e9868/` (v1 39, v2 42) | this folder's `larkspur-pantry-app/`, which it held when the runs stopped |
| same | 01a28e8d (attempt 4, nothing released) | larkspur-pantry-app-346f49924c | `rehearsals/larkspur-attempt4-2026-12-19/work/examiner/` | - |
| same | 01a28a24, 01a28987 (attempts 2 and 1) | f262e1934a, 2626a26770 | `rehearsals/larkspur-attempt2-2026-12-18/work/examiner/`, `rehearsals/larkspur-attempt1-2026-12-18/work/examiner/` | - |
| `examiner/contract-check-shop-app/...` | contract checks 2026-12-16 | 2bf9543833 (checks, gates), e2ebf1e390 (`gate-v1-a2.json`) | `examiner/contract-check-shop-app/` (mixed, left as is) | - |

The gate summaries without expected values are in `runs/gate/<product id>-vN.json`, one per product id (except the final-status lines in some of `runs/gate/attempts/` from 2026-12-19, which carried the expected ticket status; CLAIMS.md, Gaps).

## sha256 of the copied files (first 16 hex digits) against the run's own copy

| file | sha256 | the run's copy in `rehearsals/<attempt>/work/examiner/larkspur-pantry-app/` |
|---|---|---|
| `larkspur-pantry-app-afa6c032be/checks-v1.json` | `46e5c7de869e5365` | same |
| `larkspur-pantry-app-afa6c032be/checks-v2.json` | `da59920ae6ec59c2` | same |
| `larkspur-pantry-app-afa6c032be/gate-v1-a0.json` | `c00b83d829813bec` | same |
| `larkspur-pantry-app-afa6c032be/gate-v1-a1.json` | `6b5a3300e71cb4f6` | same |
| `larkspur-pantry-app-afa6c032be/gate-v1-a2.json` | `7d1c11397612757f` | same |
| `larkspur-pantry-app-afa6c032be/gate-v1-a3.json` | `44ac463c78f4fa7d` | same |
| `larkspur-pantry-app-afa6c032be/gate-v1-a4.json` | `6542471de7e21873` | same |
| `larkspur-pantry-app-afa6c032be/gate-v2-a0.json` | `79376d5dc3462d5c` | same |
| `larkspur-pantry-app-afa6c032be/gate-v2-a1.json` | `82466fe3ea627120` | same |
| `larkspur-pantry-app-903ea7a316/checks-v1.json` | `f65e29c5d57e6606` | same |
| `larkspur-pantry-app-903ea7a316/checks-v2.json` | `2bf442a5d5aed93c` | same |
| `larkspur-pantry-app-903ea7a316/gate-v1-a0.json` | `0cd927b811b5e468` | same |
| `larkspur-pantry-app-903ea7a316/gate-v1-a1.json` | `ef4ae32782604194` | same |
| `larkspur-pantry-app-903ea7a316/gate-v1-a2.json` | `a9dcceedb8ee7575` | same |
| `larkspur-pantry-app-903ea7a316/gate-v1-a3.json` | `8a41182ce918f586` | same |
| `larkspur-pantry-app-903ea7a316/gate-v1-astrengthen.json` | `de26e428698dd7f2` | same |
| `larkspur-pantry-app-903ea7a316/gate-v2-a0.json` | `39ec1286fdbb527d` | same |
| `larkspur-pantry-app-903ea7a316/gate-v2-a1.json` | `bbc4447939b00296` | same |
