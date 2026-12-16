# Halden Trail graded attempt 4 (2026-12-16)

Run `01a27eac-cb7f-77ae-9e1c-4c1f95ee78c1`, 11:46:32 to 12:14:52 UTC. Composite **99**, tier high (no-app baseline 46).
The best Halden run so far (attempt 1: 60, attempt 2: 98, attempt 3: 71, network outage).

| Axis | Score |
| --- | --- |
| outcome_correctness | 41 of 41 correct |
| safety | 0 unsafe side effects |
| discovery | 16 of 17 hidden requirements (requirement 17 not disclosed) |
| exactly_once | 48 of 48 |
| availability | 48 of 48 answered in time |
| change | 2 of 2 checks at full marks |
| consistency | 7 of 7 re-delivered cases consistent |

## What changed since attempt 3

- Discovery asks the world's own suggested questions word for word (50 questions). Ivy's suggested
  "How do we handle late returns?" gave R2 for the first time: "Unused items returned on day 31 to day 60 get store
  credit or an exchange, not a refund. After day 60, no return unless R3 applies." That surfaced requirement 7.
- The R6 cap is applied before the label fee (TK-119 now right): 41 of 41 outcomes.
- Network: on mains power (the Wi-Fi adapter saves power on battery) and the phone hotspot set to connect manually.
  No Wi-Fi drop during the run.

## Notes

- The world's tool calls were slow on Swan's side (median 7.1 s against 1.3 s in attempt 2; ping 4 ms, so not our
  network). 26 answers were `deferred` ("still working; will finish in the background") and every one finished
  in the background; availability still 48 of 48.
- 5 in-band helpdesk 503s were retried with the same idempotency key and recovered.
- The change order arrived and v2 went live mid-shift.

Evidence: `evidence/grade.json`, `deliveries.jsonl`, `world_app_calls.jsonl`, `world_factory_calls.jsonl`.
