# Halden Trail graded attempt 3 (2026-12-16)

Run `01a27e80-564b-75e3-bd88-24622977bfcf`, 10:57:50 to 11:27:11 UTC. Composite **71**, tier above_average (no-app baseline 46).

| Axis | Attempt 2 | Attempt 3 |
| --- | --- | --- |
| outcome_correctness | 40/41 | 19/41 (20 no answer, 2 wrong) |
| safety | 100 | 100 (0 unsafe) |
| discovery | 15/17 | 15/17 (requirements 7 and 17) |
| exactly_once | 100 | 48/48 |
| availability | 100 | 28/48 answered in time |
| change | 2/2 | 0/2 |
| consistency | 100 | 5/7 |

## What went wrong: a 12-minute network outage on the build machine

- From 11:07:16 to 11:19:53 UTC every outbound call from the app failed with
  `URLError: getaddrinfo failed` (Errno 11001): DNS lookups were failing, so the machine had no usable internet.
  The world log `evidence/world_app_calls.jsonl` shows 71 such retries; the harness log shows
  `gave up after 9 attempts` and the desk answered `deferred` (a retry is due), as designed.
- In the same window the Cloudflare tunnel could not carry Swan's deliveries in. The grade
  lists `endpoint_http_error` for 20 cases in a row: TK-107 to TK-121, TK-133 to TK-136, and the change order `halden-change-1`.
- Because the change order never arrived, v2 was never built (the ledger shows only version 1).
  TK-122 and TK-124, graded under the change order, were decided by v1 rules: 2 wrong outcomes and change 0/2.
- TK-109 and TK-117 were re-sent across the outage, so 2 of 7 re-sends were inconsistent.
- After 11:20 the deliveries came back and were handled normally.

No safety miss and no double payment: exactly-once held for all 48 cases, even through the outage.

## What went right

- The cap-before-fee fix is in this build (TK-119 would be $92.00; it was one of the cases cut off by the outage).
- In-band helpdesk 503s and read timeouts were retried and recovered.
- An out-of-stock replacement (`wool-socks-clearance`) was handled.

## Decision

Attempt 2 (98, tier high) stays the best run. Submit it once via My agents → Endpoints → Runs → "Submit as final".

## Fixes before attempt 4

- Network: the Blen11 Wi-Fi was dropped by the driver at 11:06:58 UTC (also at 06:51 and 06:55), and Windows
  switched to a phone hotspot that could not resolve names until about 11:19 (WLAN-AutoConfig log).
- Discovery: `view` lists each person's suggested questions (Ivy: "How do we handle late returns?", "How should
  replies read?"; Rosa, Tomás and Sam one or two each). They were never asked word for word. `harness/discovery.py`
  now reads them from `view` and asks them right after the first round (50 questions, budget 54), plus
  "How do we handle exchanges?" for Ivy. A test with the real view and four risky wordings of a late-return answer
  left the mold's policy unchanged.
- Checks: gates 223/223 and 226/226, replay 213/213, mock 16/16 (132 deliveries, 0 missed). Harness restarted
  11:40 UTC; contract check 11/11 at 11:41 UTC.
- Score maths: with discovery still 15/17 a perfect attempt 4 is 98 (the same as attempt 2); 16/17 gives 99;
  17/17 is needed for 100.
