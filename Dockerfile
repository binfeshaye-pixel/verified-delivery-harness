# Sandbox image (Final 2). Entrypoint serves the front door on $PORT.
# Build: docker build --platform linux/amd64 -t verified-delivery-harness .
#
# Inside the sandbox the coding harnesses (Claude Code, Codex) talk to Sim Hours' metered model service:
# harness/agents.py maps SIMHOURS_MODEL_ANTHROPIC_BASE_URL / SIMHOURS_MODEL_OPENAI_BASE_URL and
# SIMHOURS_MODEL_API_KEY onto ANTHROPIC_* / OPENAI_* for each child process, and SIMHOURS_BUDGET_USD is the
# kill switch (harness/agents.py Spend). Products and their repos live under SIMHOURS_WORKDIR.
FROM python:3.12-slim
# any failing step fails the build (a piped install script used to hide its own failure)
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# Node and npm from Debian's own packages (Node 20, enough for both CLIs): no third-party install script
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates bubblewrap socat nodejs npm \
    && npm install -g @anthropic-ai/claude-code @openai/codex \
    && claude --version && codex --version \
    && npm cache clean --force && rm -rf /var/lib/apt/lists/*
# Two OS users. The harness runs as `harness`; the coding agent, and every command that runs code it wrote,
# runs as `builder` (harness/osuser.py, through the sudo rule below). `builder` shares only the `shared` group,
# which owns the product repositories; the examiner's checks and every harness record are closed to it.
RUN apt-get update && apt-get install -y --no-install-recommends sudo && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10010 shared \
    && useradd -m -u 10001 -G shared harness \
    && useradd -m -u 10002 -g shared builder \
    && printf 'Defaults:harness umask=0007\nharness ALL=(builder) NOPASSWD:SETENV: ALL\n' > /etc/sudoers.d/harness \
    && chmod 0440 /etc/sudoers.d/harness && visudo -c \
    && git config --system safe.directory '*'
# A third user for the GitHub App's private key (harness/github_app.py). The apps the harness builds run inside the
# harness's own process, so the harness must not be able to read the key: only `ghsigner` can (0400, in a 0700
# folder), and sudo lets the harness run exactly one command as it, the openssl signature of a JWT. `builder`
# cannot use that rule. The key is copied in after the container starts (README), never baked into the image.
RUN apt-get update && apt-get install -y --no-install-recommends openssl && rm -rf /var/lib/apt/lists/* \
    && useradd -M -r -u 10003 -s /usr/sbin/nologin ghsigner \
    && install -d -o ghsigner -g ghsigner -m 0700 /opt/ghapp \
    && printf 'harness ALL=(ghsigner) NOPASSWD: /usr/bin/openssl dgst -sha256 -sign /opt/ghapp/key.pem\n' \
       > /etc/sudoers.d/ghsigner \
    && chmod 0440 /etc/sudoers.d/ghsigner && visudo -c
WORKDIR /app
COPY harness ./harness
COPY product_template ./product_template
COPY checks ./checks
COPY testkit ./testkit
COPY tools ./tools
# the harness code stays readable (the smoke test imports harness/store.py as `builder`); the Halden checks,
# the mock worlds and the mock clients (with their expected results) do not
RUN chown -R harness:harness /app && chmod -R o-rwx /app/checks /app/testkit /app/tools
USER harness
# IS_SANDBOX: Claude Code may run with bypassPermissions in this container (it is the sandbox).
# HARNESS_CC_SANDBOX=1 additionally turns on Claude Code's bubblewrap sandbox for shell commands (needs user
# namespaces in the container; off by default - the canary tripwire in harness/builder.py works everywhere).
ENV PORT=8080 PYTHONUNBUFFERED=1 IS_SANDBOX=1 DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    HARNESS_BUILDER_USER=builder HARNESS_GITHUB_APP_SIGNER=ghsigner HARNESS_GITHUB_APP_KEY=/opt/ghapp/key.pem
# Working files go to SIMHOURS_WORKDIR when Sim Hours provides it
CMD ["sh", "-c", "export HARNESS_ROOT=${SIMHOURS_WORKDIR:-/app/work}; mkdir -p $HARNESS_ROOT; exec python -m harness.server"]
