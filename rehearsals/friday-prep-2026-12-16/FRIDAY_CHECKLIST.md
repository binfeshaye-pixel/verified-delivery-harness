# Friday morning checklist (Final 1 opens Friday 2026-12-18, 06:00 UTC = 09:00 EAT)

The graded run starts only when the user says so. Everything before step 6 is free.

## 1. Power and network (before anything else)
- [ ] Charger plugged in, and kept plugged in for the whole run (on battery, Wi-Fi goes into power saving and the driver drops it: attempt 3).
- [ ] One network only: Blen11, or a cable. Phone hotspots set to connect manually, so Windows cannot switch mid-run.
- [ ] Laptop set never to sleep while plugged in. No updates, big downloads or video calls during the run.
- [ ] Optional: Windows DNS set to `1.1.1.1` and `8.8.8.8`.
- [ ] Quick test: a website opens, and `ping 1.1.1.1` answers.

## 2. Stop the old harness, then start the new one (PowerShell, in the project folder)
Stop only the harness's own processes: the owner of port 48731, plus its python and powershell parents. Never stop processes by matching "harness.server".

```powershell
$s = (Select-String -Path C:\Users\Bibi\simhours_endpoint_secret.txt -Pattern 'whsec_\S+').Matches[0].Value
.\start.ps1 -Builder auto -Secret $s -GitRemoteBase https://github.com/binfeshaye-pixel -GitHubTokenFile C:\Users\Bibi\simhours_github_token.txt
```
- [ ] It prints `builder: auto` and `secret set: True`. **Never `-Builder template` on Friday:** that would give the new client a Halden refund desk.
- [ ] It prints `Releases push to https://github.com/binfeshaye-pixel/<product>.git`.

## 3. Tunnel
- [ ] The cloudflared window is running: `cloudflared tunnel --url http://127.0.0.1:48731`.
- [ ] If cloudflared was restarted, its `trycloudflare.com` address has changed: update the endpoint `factory-door-7a2431` in Sim Hours to the new `https://…/mcp`.
- [ ] `https://<tunnel>/health` opens in a browser and shows `"ok": true`.

## 4. Free checks (no graded run used)
- [ ] Sim Hours endpoint check: passes.
- [ ] One Factory contract-check run on `-Builder auto`: it closes, and the coded app answers its tickets (the debrief shows no `rejected`).
- [ ] Remember the limit: 20 endpoint runs per UTC day.

## 5. Read the new assignment (06:00 UTC)
- [ ] Read the client's brief and the Factory contract page. Note anything new: delivery kinds, money units (cents or dollars), the deadline, the run's time limit.
- [ ] If anything there contradicts how the harness works, stop and fix it before the graded run.

## 6. The graded run (only on the user's word)
- [ ] Start it from My agents → Endpoints.
- [ ] Watch the harness console and the tunnel window. In the rehearsals the first build took 8 to 13 minutes, and the change order 3 to 6 minutes. Deliveries answered "deferred" during a build are normal.
- [ ] Don't touch the code, the network or the harness during the run.

## 7. After the run
- [ ] Read the debrief: each measure, the misses with their delivery ids, the no-app baseline.
- [ ] Mark the run you submit (My agents → Endpoints → Runs → Submit as final). Only once.
- [ ] Copy the run's evidence into `rehearsals/` and run `python tools/report.py` (RESULTS.md, CLAIMS.md).
- [ ] Commit and push the harness repo. Check the product repo for Friday's client is on GitHub with every commit in RELEASES.md, all dated after Friday 06:00 UTC.
- [ ] Fill in the Final 1 answers in `INTERVIEW_NOTES_FINAL.md` from the debrief.
- [ ] Before Saturday 20:00 UTC: make the GitHub repos public (with the user's OK), then submit the links and the final commit.
