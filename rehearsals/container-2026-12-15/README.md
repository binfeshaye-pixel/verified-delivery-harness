# Rehearsal: the sandbox image (2026-12-15)

The image from `Dockerfile` was built for linux/amd64 and driven by `tools/mock_simhours.py` from outside the container, the way Sim Hours drives the sandbox:

```
docker run -p 48800:8080 -e SIMHOURS_SECRET=devsecret -e SIMHOURS_WORKDIR=/tmp/work \
  -e SIMHOURS_GIT_REMOTE=/tmp/remote -e SIMHOURS_BUDGET_USD=5 verified-delivery-harness:review
python tools/mock_simhours.py --door http://127.0.0.1:48800/mcp --secret devsecret \
  --world-bind 0.0.0.0 --world-host host.docker.internal --world-port 9191
```

| File | What it shows |
|---|---|
| `mock_output.txt` | The mock's score against the container: 16/16 tickets right, 71 deliveries answered, 0 missed, 0 late, re-sends moved no money, change live 10.7 s after the order, the ticket sent during the change-over decided by version 2 |
| `post_run_checks.txt` | Commands run inside the container after the mock, with their output: the server's user (`harness`), the commits on `main` of the remote under `SIMHOURS_GIT_REMOTE` (v1 and v2; the v2 commit is the one the mock saw go live), the harness event log `runs/harness.log.jsonl` (where a failed push would be written as `git_push_failed`) with 0 such rows, the gate verdicts under `SIMHOURS_WORKDIR` (v1 136/136 checks and 9/9 planted bugs caught, v2 139/139 and 11/11), the last two rows of `RELEASES.md` there, and the modes of the harness root (enter-only), `products/` (group `shared`) and two record directories (closed to others) |
| `isolation_check.txt` | `tools/isolation_check.py` run inside the same container as the harness user: a stand-in coding agent, run through the same path as Claude Code (`osuser.wrap`, `builder.build`), is `builder`; it is denied the examiner's checks file, the database, the ledger, the run records, the Halden checks, the mock world and the harness processes' environment, and cannot list the root; its app passes the smoke test and its own unit test (which also tries the checks file and is refused), and the harness commits its work. Result PASS |
| `build_excerpt.txt` | The build's own version checks (`claude --version`, `codex --version`), from the build that installed the CLIs; the last rebuild reused that layer from Docker's cache |

In short (see `post_run_checks.txt`): the harness served on `$PORT` (8080) as the non-root `harness` user, wrote its ledger, gate verdicts and `RELEASES.md` under `SIMHOURS_WORKDIR`, pushed both release commits to `main` of the remote under `SIMHOURS_GIT_REMOTE`, and no push failed.

What this does not cover: the coding-harness track inside the container with a model (Claude Code or Codex against the metered model service; the isolation check uses a stand-in agent because there are no model credentials locally), the sandbox's CPU, memory and time limits, and Claude Code's bubblewrap sandbox. The app still runs inside the harness's process during the gate and in live traffic, outside the builder user's limits.

Local build note: this machine's antivirus re-signs HTTPS, so the local build added that root certificate in a copy of the Dockerfile (three lines and a comment, not part of the submitted `Dockerfile`). Every other line was the submitted Dockerfile.
