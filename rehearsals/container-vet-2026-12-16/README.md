# Rehearsal: a full coded build inside the sandbox image, OS-user isolation on (2026-12-16)

The first coded run inside the container with a real model. The harness ran in `verified-delivery-harness:friday`
(rebuilt from commit 4a88225), as user `harness`. Every coding session ran as the separate user `builder`, through
`harness/osuser.py`. The client was the unseen Larkspur Veterinary Clinic (`rehearsals/unseen-client-2026-12-17/`),
driven from the host. Model calls used a Claude Code login token passed into the container as
`CLAUDE_CODE_OAUTH_TOKEN`, an inherited variable that never appears on the command line. There was no metered
Sim Hours gateway.

```
docker run -d -p 48810:8080 -e SIMHOURS_SECRET=devsecret -e SIMHOURS_WORKDIR=/tmp/work \
  -e SIMHOURS_GIT_REMOTE=/tmp/remote -e HARNESS_ALLOW_HTTP_WORLD=1 -e CLAUDE_CODE_OAUTH_TOKEN \
  verified-delivery-harness:friday
python client_vet.py --door http://127.0.0.1:48810/mcp --world-port 49510 \
  --world-bind 0.0.0.0 --world-host host.docker.internal
```

## Result

| | |
|---|---|
| Requests right | **20/20** |
| Change order | live **267 s** after the order: the change was built in 28 s, and the gate passed 53/53 with 7/12 planted bugs caught |
| Version 1 | gate 40/40 with 10/12 planted bugs caught, after 3 repairs. On attempt 2 the arbiter was asked early (`arbiter_early`, check C39) and ruled the app wrong; the next repair passed |
| Deliveries | 40/40 answered, 0 missed, 0 over 60 s (8 `deferred`, all served) |
| Re-sends (new request ids, post-change time) and the repeated request id | changed nothing / consistent; versions as expected |
| Evening reminders | right |
| Discovery | 27 questions; Theo's suggested question asked word for word |
| Isolation | `listening`: `isolation.on = true`, `user = builder`, `group = shared`. Every `implement`, `repair` and `change` ledger row has `isolation: os-user`. The server ran as `harness` (`server_user.txt`) |
| Releases | the bare repository `/tmp/remote/larkspur-veterinary-clinic-app.git` was created on the first push (`local_remote_created`), with no `git_push_failed`. The 5 commits are in `product.gitlog.txt`, and the 2 releases in `RELEASES.md` |
| Model cost (`ledger/`) | $3.75 |

## Limits

- The remote's branch could not be listed after the run: a second clean-up step removed the container first. The
  push evidence is therefore the absence of `git_push_failed` plus the `local_remote_created` event.
- Claude Code's own bubblewrap sandbox (`HARNESS_CC_SANDBOX`) was off, as by default. The sandbox's CPU, memory and
  time limits were not reproduced.
- The model was reached through a Claude Code login, not Sim Hours' metered gateway (the gateway path was checked
  with a stub in `rehearsals/container-2026-12-16/`).
- The world was plain http on the host, so `HARNESS_ALLOW_HTTP_WORLD=1` was needed.
