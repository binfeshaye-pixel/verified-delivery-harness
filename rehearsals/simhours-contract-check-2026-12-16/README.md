# Sim Hours Factory contract check, 2026-12-16

The first runs against the real Sim Hours, on the free "Factory contract check" assignment (100 runs, not graded),
before the Halden Trail run. Endpoint `factory-door-7a2431` through a cloudflared quick tunnel, `-Builder template`.

Where the figures come from: composites and tiers from Sim Hours' run list (`../simhours_endpoint_runs_2026-12-19.json`; runs 1-11 also `evidence/simhours_endpoint_runs.json`); ticket times from `deliveries/<run>.jsonl` at the repository root (`seconds`, summarised per run in RESULTS.md). The Check contract results were read on Sim Hours' page and not saved, so only pass or fail is given for them.

| Step | Result | What it found | Fix |
|---|---|---|---|
| Check contract 1 | failed two rules | `deliver` output_schema: optional `served_by_version` sent as `null`. `submit_order` idempotent: a repeat said "already received (live)" instead of the first answer | `harness/server.py` leaves out optional fields with no value; `harness/factory.py` answers a repeated order with the first answer |
| Check contract 2 | passed | | |
| Run 1 `01a27db4…` | composite 100, tier high | `mark_build_complete` refused `release.repo_url` (`file://…`); the reduced release was accepted. The world has no `helpdesk_note`, so both tickets ended "error, not handed over". The change order ("post every refund in #approvals too") is not a Halden rule: asked the owner, refused, v1 kept | `_mark_complete` leaves out a non-http `repo_url`; `desk._note` skips a help desk without the tool |
| Run 2 `01a27db8…` | composite 0 (ended by hand) | Sim Hours reused order id `check-order-1` from run 1. The harness took it as a repeat and built nothing | `submit_order`: an order id from another run is a new order (old record kept under `order_prev`); `Store.delete` |
| Run 3 `01a27dbc…` | composite 100, tier high | Both tickets answered and set (reply + status); release accepted first time; reused ids recognised (`order_id_reused`) | |
| Check contract 3 | passed | after `describe` stopped sending the local `file://` path (it showed the laptop's user folder) | `describe` sends `repo_url` only from `HARNESS_REPO_URL` |
| Run 4 `01a27dce…` | composite 0 (ended by hand) | The app went live, then opening the connection for `mark_build_complete` failed with `PermissionError(13)` inside `urlopen` (Windows; the calls before it worked). `initialize` had no retry and `_mark_complete` did not treat it as an outage, so the order failed and Sim Hours waited | `MCPClient.initialize` retries network/socket errors like a tool call (up to 45 s); `_mark_complete` waits out an outage and tries again for about two minutes before failing |
| Run 5 `01a27dd6…` | composite 100, tier high | clean | |
| Run 6 `01a27dd8…` | composite 100, tier high | `deliveries/<run>.jsonl`: a delivery and its replay record, written by two threads at once, overwrote each other (one broken line) | one lock around the appends to `deliveries/`, `runs/harness.log.jsonl` and `RELEASES.md` (repeated on 2026-12-19 with `append_check.py`: 8 threads x 100 writes, 800 valid lines, `append_check.txt`) |
| Run 7 `01a27ddc…` | composite 100, tier high | clean; every delivery line valid, replay recorded | |
| Run 8 `01a27de2…` | composite 100, tier high | after uninstalling Avast and a restart (new tunnel `encourages-baker-companies-something`, endpoint URL updated, contract check passed): clean; tickets answered in 4-6 s (`deliveries/01a27de2-…`) instead of up to 39-50 s (runs 6, 7) | |
| Runs 9, 10 `01a27de4…`, `01a27de6…` | composite 100 each | tickets 20-37 s again. One `WinError 10060` (a TCP connect that timed out) is in `evidence/harness_console2.log`; the call traces and the socket timings measured that day were in a scratch folder and were not kept, so no figure from them is claimed here | `mcp_client`: a TCP connect not done in 2.5 s (`HARNESS_CONNECT_TRY_S`) is abandoned and tried on a new socket, the last try with the caller's full timeout; reads keep their timeout |
| Run 11 `01a27ded…` | composite 100, tier high | tickets 5-7 s | |
| Check contract 5 (after review round 20) | first try failed (every rule `endpoint_http_error`, signature ok); then passed | the harness had been restarted with the whole secret file as `-Secret` (bad signature on every call), and a short Wi-Fi drop took the tunnel down; restarted with only the `whsec_` value, tunnel reconnected on the same URL | operator error, no code change |
| Check contract 6 (after review round 21) | passed | harness stopped by its own PIDs and restarted on the round-21 code | |
| Check contract 7 (final code, after review round 22) | passed | restarted on the final code | |
| Runs 12-14 `01a27e22…`, `01a27e24…`, `01a27e25…` (final code, before the Halden run) | composite 100 each, tier high | tickets 3-19 s, most of it spent waiting on Sim Hours' own tools; nothing to fix | |

The per-axis scores and the slowest world calls of these runs were read on Sim Hours' pages and in traces that were
not kept, so they are not given here.

After the fixes: gate v1 188/188 (9/9 planted bugs), v2 191/191 (11/11); mock Halden run 16/16 tickets, 0 missed,
re-sends changed nothing. After review rounds 20-22 (34 more holdout cases): gate v1 222/222, v2 225/225; mock run on
the current code 16/16, 0 missed or late. After graded Halden attempt 1 (see `../simhours-halden-attempt1-2026-12-16/`): gate v1 223/223, v2 226/226 with the live-shapes replay.

Evidence in `evidence/`:

- `simhours_endpoint_runs.json`: Sim Hours' own list of the 11 runs with their composite scores.
- `harness_console*.log`: the harness console of each live session, with the home folder and secret masked. The
  `deliveries/`, `runs/` and trace files of those sessions were in a scratch folder that was not kept.
- `mock_halden_after_fixes.log` and `gate_v*_after_fixes.txt`: the mock run and gates on the current code. The
  older `../live-contract-2026-12-15/mock_*.log` predate these fixes (their `describe` still sends `repo_url`).

The 800-write append test was first run in a scratch folder that was not kept; it was repeated on 2026-12-19 on the same code path (`append_check.py`, output `append_check.txt`: 800 of 800 lines valid). The TCP connect timings of that day were not kept and are not claimed.

What template mode cannot do (Friday's coding track is for this): read another shop's order ids (`CKO-1`), or apply a
change that is not a Halden policy number (posting refunds to a channel).
