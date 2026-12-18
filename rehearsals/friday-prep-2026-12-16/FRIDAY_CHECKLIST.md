# Friday morning checklist (Final 1 opens Friday 2026-12-18, 06:00 UTC = 09:00 EAT)

The graded run starts only when the user says so. Everything before step 6 is free.

## 1. Power and network (before anything else)
- [ ] Charger plugged in, and kept plugged in for the whole run (on battery, Wi-Fi goes into power saving and the driver drops it: attempt 3).
- [ ] One network only: Blen11, or a cable. Phone hotspots set to connect manually, so Windows cannot switch mid-run.
- [ ] Laptop set never to sleep while plugged in. No updates, big downloads or video calls during the run.
- [ ] Optional: Windows DNS set to `1.1.1.1` and `8.8.8.8`.
- [ ] Quick test: a website opens, and `ping 1.1.1.1` answers.

## 2. Stop the old harness, then start the new one in Docker (PowerShell, in the project folder)
Stop only the harness's own processes: the owner of port 48731, plus its python and powershell parents. Never stop processes by matching "harness.server". Port 48731 must be free before the container starts.

**Why Docker:** inside the image the coding agent runs as a separate Linux user (`builder`) that cannot open the hidden checks; on Windows it runs as you. Rehearsed: `rehearsals/container-vet-2026-12-16/` (20/20, isolation on).

- [ ] Docker Desktop is running (`docker info` answers).
- [ ] If the code changed since the last build, rebuild the image first (the scratchpad build context adds this PC's antivirus certificate; see `rehearsals/container-2026-12-16/README.md`).

```powershell
# the three secrets go in as environment variables, never on the command line
$env:SIMHOURS_SECRET = (Select-String -Path C:\Users\Bibi\simhours_endpoint_secret.txt -Pattern 'whsec_\S+').Matches[0].Value
$env:CLAUDE_CODE_OAUTH_TOKEN = (Get-Content -Raw C:\Users\Bibi\simhours_claude_oauth_token.txt).Trim()
$env:HARNESS_GITHUB_TOKEN = (Get-Content -Raw C:\Users\Bibi\simhours_github_token.txt).Trim()
docker rm -f friday-harness 2>$null
docker run -d --name friday-harness -p 48731:8080 -e SIMHOURS_SECRET -e CLAUDE_CODE_OAUTH_TOKEN -e HARNESS_GITHUB_TOKEN `
  -e PRODUCT_GIT_REMOTE_BASE=https://github.com/binfeshaye-pixel -e SIMHOURS_WORKDIR=/tmp/work verified-delivery-harness:friday
Remove-Item Env:SIMHOURS_SECRET, Env:CLAUDE_CODE_OAUTH_TOKEN, Env:HARNESS_GITHUB_TOKEN
docker logs friday-harness 2>&1 | Select-String listening
```
- [ ] The `listening` line shows `"secret_set": true` and `"isolation": {"on": true, "user": "builder", ...}`.
- [ ] `http://127.0.0.1:48731/health` opens and shows `"ok": true`.
- [ ] No `--rm`: the container must still exist after the run, so its records can be copied out (step 7).

**Fallback (only if Docker fails):** the Windows harness, isolation off, as on Wednesday:
```powershell
$s = (Select-String -Path C:\Users\Bibi\simhours_endpoint_secret.txt -Pattern 'whsec_\S+').Matches[0].Value
.\start.ps1 -Builder auto -Secret $s -GitRemoteBase https://github.com/binfeshaye-pixel -GitHubTokenFile C:\Users\Bibi\simhours_github_token.txt
```
- [ ] It prints `builder: auto` and `secret set: True`. **Never `-Builder template` on Friday:** that would give the new client a Halden refund desk.

**Claude quota:** the plan is shared. Ask that nobody else uses it heavily during the graded run.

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
- [ ] Watch the harness console and the tunnel window. In the rehearsals the first build took 8 to 15 minutes, and the change order 4 to 11 minutes (vet clinic: 267 s in Docker, 683 s with three repairs). Deliveries answered "deferred" during a build are normal.
- [ ] Don't touch the code, the network or the harness during the run.

### Lessons from Larkspur attempts 1 and 2 (2026-12-18)
- Start the container from PowerShell (step 2). From Git Bash, set `MSYS_NO_PATHCONV=1` first, or
  `SIMHOURS_WORKDIR=/tmp/work` is rewritten to a Windows path inside the container.
- While a graded run is open: **no harness restart and no hand-made connections to the run's world**. A restart
  reloads live apps but cuts deliveries finishing in the background; a fix waits for the next attempt.
- Before starting, check that `docker logs friday-harness` shows `"isolation": {"on": true`.

## 7. After the run
- [ ] Read the debrief: each measure, the misses with their delivery ids, the no-app baseline.
- [ ] Mark the run you submit (My agents → Endpoints → Runs → Submit as final). Only once.
- [ ] Copy the records out of the container before anything else: `docker cp friday-harness:/tmp/work rehearsals\final1-2026-12-18\work` and `docker logs friday-harness > rehearsals\final1-2026-12-18\container.log`. Scan them for secrets (`sk-ant-`, `whsec_`, `ghp_`) before committing. Only then `docker rm -f friday-harness`.
- [ ] Copy the ledger, conversations, deliveries and RELEASES.md to the repository root and run `python tools/report.py` (RESULTS.md, CLAIMS.md).
- [ ] Commit and push the harness repo. Check the product repo for Friday's client is on GitHub with every commit in RELEASES.md, all dated after Friday 06:00 UTC.
- [ ] Fill in the Final 1 answers in `INTERVIEW_NOTES_FINAL.md` from the debrief.
- [ ] Before Saturday 20:00 UTC: make the GitHub repos public (with the user's OK), then submit the links and the final commit.
