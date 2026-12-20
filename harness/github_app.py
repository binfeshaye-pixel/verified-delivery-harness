"""The harness's own GitHub identity: a GitHub App installed on one organisation.

With the App configured, the harness (not a person, not a personal token) creates each product's repository in the
organisation, opens a GitHub issue when an order or change is planned, closes it with a comment naming the commit
when that release is live (left open when only a fallback was released), and pushes commits and release tags with a
short-lived installation token.

Configuration (ID, KEY and ORG needed; otherwise the App is off and the harness behaves as before; SIGNER is
optional outside the image):
  HARNESS_GITHUB_APP_ID          the App's numeric id
  HARNESS_GITHUB_APP_KEY         path of the App's private key (.pem)
  HARNESS_GITHUB_ORG             the organisation the App is installed on
  HARNESS_GITHUB_APP_SIGNER      OS user that alone can read the key (the image: `ghsigner`); empty = sign as the
                                 current user (local development and tests only)
Optional: HARNESS_GITHUB_API (default https://api.github.com), HARNESS_GITHUB_TIMEOUT_S (default 6),
HARNESS_GITHUB_DOWN_S (default 120: after a failure, GitHub is skipped for this long).

The private key. The apps the harness builds run inside the harness's own process, so anything the harness can
read, they can read. The harness therefore never reads the key: a JWT is signed by `openssl dgst -sha256 -sign`
run through `sudo -n -u <signer>`, and sudoers allows the harness exactly that one command (Dockerfile). The key
file belongs to the signer user, mode 0400. What code running as the harness can still do is ask for a signature
(the same sudo command); that yields at most an installation token with this App's three repository permissions on
this organisation, valid for an hour. CLAIMS.md says so.

Failure. Every call here has a short time limit and never raises: GitHub being down or slow must not stop a release.
After a failure GitHub is skipped for HARNESS_GITHUB_DOWN_S, so a down GitHub costs one time-out, not one per call.

Pattern credit: the JWT and installation-token steps follow GitHub's documentation ("Generating a JSON Web Token
(JWT) for a GitHub App", "Authenticating as a GitHub App installation"); see README.
"""
import base64
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request

_LOCK = threading.RLock()
_STATE = {"token": None, "token_exp": 0.0, "installation": None, "down_until": 0.0, "last_error": ""}


def config():
    return {"app_id": os.environ.get("HARNESS_GITHUB_APP_ID", "").strip(),
            "key": os.environ.get("HARNESS_GITHUB_APP_KEY", "").strip(),
            "org": os.environ.get("HARNESS_GITHUB_ORG", "").strip(),
            "signer": os.environ.get("HARNESS_GITHUB_APP_SIGNER", "").strip(),
            "api": (os.environ.get("HARNESS_GITHUB_API") or "https://api.github.com").rstrip("/"),
            "timeout": float(os.environ.get("HARNESS_GITHUB_TIMEOUT_S", "6")),
            "down_s": float(os.environ.get("HARNESS_GITHUB_DOWN_S", "120"))}


def enabled():
    c = config()
    return bool(c["app_id"] and c["key"] and c["org"])


def org():
    return config()["org"]


def reset():
    """Forget the cached token and the 'GitHub is down' mark (tests, and a new configuration)."""
    with _LOCK:
        _STATE.update(token=None, token_exp=0.0, installation=None, down_until=0.0, last_error="")


def last_error():
    return _STATE["last_error"]


def _b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _sign(data):
    """RS256 signature of `data` with the App key, made by openssl as the signer user (the harness never opens
    the key). Returns bytes or raises."""
    c = config()
    cmd = ["openssl", "dgst", "-sha256", "-sign", c["key"]]
    if c["signer"]:
        cmd = ["sudo", "-n", "-u", c["signer"], "/usr/bin/openssl", "dgst", "-sha256", "-sign", c["key"]]
    p = subprocess.run(cmd, input=data, capture_output=True, timeout=c["timeout"])
    if p.returncode or not p.stdout:
        raise RuntimeError("signing failed: " + p.stderr.decode(errors="replace")[-200:])
    return p.stdout


def app_jwt(now=None):
    """The App's own JWT (10 minutes at most; issued a minute in the past for clock drift)."""
    now = int(now or time.time())
    head = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": config()["app_id"]},
                              separators=(",", ":")).encode())
    signing_input = f"{head}.{body}".encode()
    return f"{head}.{body}." + _b64url(_sign(signing_input))


def _down():
    return time.time() < _STATE["down_until"]


def _mark_down(err):
    with _LOCK:
        _STATE["down_until"] = time.time() + config()["down_s"]
        _STATE["last_error"] = str(err)[-300:]


def _request(method, path, auth, body=None):
    """One API call. Returns (status, json-or-None); raises on network failure or time-out."""
    c = config()
    url = path if path.startswith("http") else c["api"] + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": auth, "Accept": "application/vnd.github+json", "User-Agent": "delivery-harness",
        "X-GitHub-Api-Version": "2022-11-28", **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=c["timeout"]) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw) if raw else None
        except ValueError:
            return e.code, None


def token():
    """An installation token for the organisation ('' when the App is off or GitHub cannot be reached). Cached
    until five minutes before it expires; kept in memory only."""
    if not enabled() or _down():
        return ""
    with _LOCK:
        if _STATE["token"] and time.time() < _STATE["token_exp"] - 300:
            return _STATE["token"]
        try:
            jwt = app_jwt()
            if not _STATE["installation"]:
                st, js = _request("GET", f"/orgs/{org()}/installation", f"Bearer {jwt}")
                if st != 200 or not js or not js.get("id"):
                    raise RuntimeError(f"installation lookup: HTTP {st}")
                _STATE["installation"] = js["id"]
            st, js = _request("POST", f"/app/installations/{_STATE['installation']}/access_tokens", f"Bearer {jwt}")
            if st != 201 or not js or not js.get("token"):
                raise RuntimeError(f"installation token: HTTP {st}")
            _STATE["token"] = js["token"]
            _STATE["token_exp"] = time.time() + 3600       # GitHub's tokens last an hour
            return _STATE["token"]
        except Exception as e:       # noqa: BLE001 - GitHub down, slow, or the key refused: the release goes on
            _mark_down(e)
            return ""


def api(method, path, body=None):
    """An API call as the installation. Returns (status, json) or (None, None) when GitHub is down/off; never
    raises."""
    tok = token()
    if not tok:
        return None, None
    try:
        return _request(method, path, f"token {tok}", body)
    except Exception as e:           # noqa: BLE001
        _mark_down(e)
        return None, None


def git_env(env=None, tok=None):
    """Environment for one git process: the token as an http.extraheader scoped to github.com, passed through
    GIT_CONFIG_* variables (never in the command line, the remote URL or any config file on disk)."""
    env = dict(env if env is not None else os.environ)
    tok = tok if tok is not None else token()
    if tok:
        env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                    "GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic "
                    + base64.b64encode(f"x-access-token:{tok}".encode()).decode()})
    return env


def ensure_repo(name, private=False, description="Made by the verified delivery harness"):
    """The organisation's repository `name`, created if missing. Returns the repo's JSON or None."""
    st, js = api("GET", f"/repos/{org()}/{name}")
    if st == 200:
        return js
    if st != 404:
        return None
    st, js = api("POST", f"/orgs/{org()}/repos", {"name": name, "private": bool(private), "auto_init": False,
                                                   "has_issues": True, "description": description})
    if st == 201:
        return js
    if st == 422:                    # made meanwhile (a second order for the same client)
        st, js = api("GET", f"/repos/{org()}/{name}")
        return js if st == 200 else None
    return None


def _marker(key):
    return f"<!-- delivery-harness:{key} -->"


def find_issue(repo, key):
    """The issue the harness opened for `key` (any state), or None. Up to 1,000 issues are searched."""
    for page in range(1, 11):
        st, js = api("GET", f"/repos/{org()}/{repo}/issues?state=all&per_page=100&page={page}")
        if st != 200 or not isinstance(js, list):
            return None
        for it in js:
            if _marker(key) in (it.get("body") or "") and not it.get("pull_request"):
                return it
        if len(js) < 100:
            return None
    return None


def open_issue(repo, key, title, body):
    """Open (or find, if already opened) the issue for `key`. Returns {"number", "url", "repo"} or None."""
    it = find_issue(repo, key)
    if it is None:
        st, it = api("POST", f"/repos/{org()}/{repo}/issues", {"title": title[:250],
                                                                "body": f"{body}\n\n{_marker(key)}"})
        if st != 201 or not it:
            return None
    return {"number": it["number"], "url": it.get("html_url"), "repo": f"{org()}/{repo}", "state": it.get("state")}


def close_issue(repo, number, comment, close=True):
    """Comment on the issue, then close it (close=False: comment only, the issue stays open). The same comment is
    not posted twice. Returns True when everything asked was done."""
    st, js = api("GET", f"/repos/{org()}/{repo}/issues/{number}/comments?per_page=100")
    if st != 200:
        return False
    if not any((c.get("body") or "").strip() == comment.strip() for c in js or []):
        st, _ = api("POST", f"/repos/{org()}/{repo}/issues/{number}/comments", {"body": comment})
        if st != 201:
            return False
    if not close:
        return True
    st, _ = api("PATCH", f"/repos/{org()}/{repo}/issues/{number}", {"state": "closed", "state_reason": "completed"})
    return st == 200


def commit_exists(repo, sha):
    st, js = api("GET", f"/repos/{org()}/{repo}/commits/{sha}")
    return st == 200 and isinstance(js, dict) and js.get("sha") == sha
