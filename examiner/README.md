# Where each run's checks are

The examiner's checks (`checks-vN.json`) and the full gate records (`gate-vN-aK.json`, with expected values) for each
product instance. The coding harness may not read this folder (DESIGN.md, "Keeping builders out").

Since 2026-12-20 the harness writes them to `examiner/<product id>/` (`harness/factory.py`, `_checks_key`). Before
that it wrote to `examiner/<client>/`, so every Larkspur run overwrote the one before, and the ledger's `checks_file`
for every Larkspur run says `examiner/larkspur-pantry-app/checks-vN.json`. On 2026-12-20 the files were put in
per-run folders, taken from where each run left them; each file names its product and commit inside. The ledger rows
were left as written.

| ledger `checks_file` says | run | product id | files are now in | taken from |
|---|---|---|---|---|
| `examiner/larkspur-pantry-app/checks-v1.json`, `-v2.json` | 01a28f5c (attempt 5, the run of record, 96) | larkspur-pantry-app-afa6c032be | `examiner/larkspur-pantry-app-afa6c032be/` (v1 40 checks, v2 44) | `rehearsals/larkspur-attempt5-2026-12-19/work/examiner/larkspur-pantry-app/` |
| same | 01a28feb (attempt 6, 80) | larkspur-pantry-app-903ea7a316 | `examiner/larkspur-pantry-app-903ea7a316/` (v1 43 after strengthening, v2 39) | `rehearsals/larkspur-attempt6-2026-12-19/work/examiner/larkspur-pantry-app/` |
| same | 01a28de5 (attempt 3, 67) | larkspur-pantry-app-de8d1e9868 | `examiner/larkspur-pantry-app-de8d1e9868/` (v1 39, v2 42) | this folder's `larkspur-pantry-app/`, which it held when the runs stopped |
| same | 01a28e8d (attempt 4, nothing released) | larkspur-pantry-app-346f49924c | `rehearsals/larkspur-attempt4-2026-12-19/work/examiner/` | - |
| same | 01a28a24, 01a28987 (attempts 2 and 1) | f262e1934a, 2626a26770 | `rehearsals/larkspur-attempt2-2026-12-18/work/examiner/`, `rehearsals/larkspur-attempt1-2026-12-18/work/examiner/` | - |
| `examiner/contract-check-shop-app/...` | contract checks 2026-12-16 | 2bf9543833 (checks, gates), e2ebf1e390 (`gate-v1-a2.json`) | `examiner/contract-check-shop-app/` (mixed, left as is) | - |

The gate summaries without expected values are in `runs/gate/<product id>-vN.json`, one per product id.
