# Rehearsal: the sandbox image on the Friday code (2026-12-16)

The image from `Dockerfile` was rebuilt for linux/amd64 on the code as of 2026-12-16. It was then checked two ways. Local build note: as on 2026-12-15, this machine's antivirus re-signs HTTPS, so the local build trusted that root certificate in a copy of the Dockerfile. That copy adds four lines; every other line is the submitted `Dockerfile`.

## 1. The Halden shift, driven from outside the container
```
docker run -p 48800:8080 -e SIMHOURS_SECRET=devsecret -e SIMHOURS_WORKDIR=/tmp/work -e SIMHOURS_GIT_REMOTE=/tmp/remote \
  -e SIMHOURS_BUDGET_USD=5 -e HARNESS_ALLOW_HTTP_WORLD=1 verified-delivery-harness:friday
python tools/mock_simhours.py --door http://127.0.0.1:48800/mcp --secret devsecret \
  --world-bind 0.0.0.0 --world-host host.docker.internal --world-port 9191
```
`HARNESS_ALLOW_HTTP_WORLD=1` is needed because the mock world is plain http, which the harness otherwise treats as Sim Hours' synthetic contract check.

| File | What it shows |
|---|---|
| `mock_output.txt` | 16/16 tickets right, 88 deliveries answered, 0 missed, 0 late, re-sends changed nothing, change live 14.0 s after the order |
| `post_run_checks.txt` | The server's user (`harness`); both release commits (v1 `dc83fc5f`, v2 `9c675634`) on `main` of `/tmp/remote/halden-trail-refund-desk.git`, the same commits RELEASES.md lists; 0 `git_push_failed` |

**What it found.** The first attempt of this check pushed nothing. `SIMHOURS_GIT_REMOTE` was an empty folder, and the harness pushed to `<folder>/<product>.git`, which did not exist (`git_push_failed`). The 2026-12-15 rehearsal had passed only because that repository had been made by hand beforehand. The fix is in `harness/factory.py`, `_ensure_local_repo`: a remote that is a local folder now gets a bare repository per product, created on the first push. A remote that is itself a repository is left alone, and the push falls back to it as before. Both cases were tested outside the container too.

## 2. The coding agent against a metered model service
`stub_gateway.py` runs on the host and stands in for Sim Hours' Anthropic endpoint: it records each request and answers "ok". `in_container.py` runs inside the image as `harness`. It launches Claude Code the way the builder stage does, through `agents._child_env()` and `osuser.wrap()`, with `SIMHOURS_MODEL_ANTHROPIC_BASE_URL` and `SIMHOURS_MODEL_API_KEY` set.

| File | What it shows |
|---|---|
| `gateway_check.txt` | OS-user isolation on (`builder`); `ANTHROPIC_BASE_URL` mapped to the gateway and the key mapped; `id -un` as the agent = `builder`; Claude Code exit 0, answer `ok` |
| `gw.log` | The gateway saw `POST /v1/messages?beta=true` from `claude-cli/2.1.347` with the right key (`key_ok: true`) and model `claude-sonnet-5-5` (the first line is the curl test of the stub itself) |

**Not covered.** A full coded build inside the container with a real model (no metered key locally), the sandbox's CPU, memory and time limits, the OpenAI path (Codex), and Claude Code's bubblewrap sandbox.
