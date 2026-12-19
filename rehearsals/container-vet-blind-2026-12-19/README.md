# Blind vet clinic practice, 2026-12-19 (harness at e4b2f5b)

Local only (mock world, real Claude login, sandbox image with OS-user isolation). No Sim Hours.

- First practice of the day (c83187c): **15/20**. The five post-change tickets (T-315..T-319) got the old $150
  card cap: the change analysis wrote "before today keeps the old rules" as "created on or after 2026-12-19"
  (the machine's date) while the world's date was 2026-12-18 (`CHANGE_DATE = "2026-12-19"` in the v2 app).
- Fix e4b2f5b: the change analysis and the change build get the order's virtual time ("today" means it, never
  the real date); the builder docs say every date decision uses `virtual_now` and record timestamps.
- This practice, on e4b2f5b: **20/20** requests right, 40/40 deliveries answered, none over 60 s, re-sends changed
  nothing, served versions all right, 56 questions (discovery stops 4 under the world's 60), change live in 320 s.
