"""Checks for the GitHub App (harness/github_app.py, the factory's GitHub steps, tools/publish_github.py).

Local only: a fake GitHub API (a thread on 127.0.0.1) and local bare repositories stand in for GitHub; a throwaway
RSA key is made with openssl for the run. No network call leaves the machine.
    python -B tools/github_app_check.py        (exit 1 on any failure)
"""
import base64, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
sys.path.insert(0, os.getcwd())
from harness import github_app, builder  # noqa: E402

R = {}
def ok(name, cond, info=""):
    R[name] = bool(cond)
    print(("PASS " if cond else "FAIL ") + name, info)

TMP = tempfile.mkdtemp(prefix="ghapp-check-")
KEY, PUB = os.path.join(TMP, "key.pem"), os.path.join(TMP, "pub.pem")
subprocess.run(["openssl", "genrsa", "-out", KEY, "2048"], capture_output=True, check=True)
subprocess.run(["openssl", "rsa", "-in", KEY, "-pubout", "-out", PUB], capture_output=True, check=True)
ORG, TOKEN = "test-org", "test-installation-token-123"
GITWEB = os.path.join(TMP, "gitweb")          # stands in for https://github.com: <org>/<repo>.git bare repositories


class Fake:
    repos, issues, comments, calls = {}, {}, {}, []
    slow = 0.0


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj=None):
        raw = json.dumps(obj).encode() if obj is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n)) if n else {}

    def do(self, method):
        if Fake.slow:
            time.sleep(Fake.slow)
        path = self.path.split("?")[0]
        Fake.calls.append((method, path))
        auth = self.headers.get("Authorization", "")
        if path == f"/orgs/{ORG}/installation":
            return self._send(200 if auth.startswith("Bearer ") and auth.count(".") == 2 else 401, {"id": 7})
        if path == "/app/installations/7/access_tokens" and method == "POST":
            return self._send(201, {"token": TOKEN})
        if auth != f"token {TOKEN}":
            return self._send(401, {"message": "bad credentials"})
        m = re.match(rf"^/repos/{ORG}/([^/]+)(/.*)?$", path)
        if path == f"/orgs/{ORG}/repos" and method == "POST":
            b = self._body()
            if b["name"] in Fake.repos:
                return self._send(422, {})
            Fake.repos[b["name"]] = b
            Fake.issues[b["name"]] = []
            os.makedirs(os.path.join(GITWEB, ORG), exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", os.path.join(GITWEB, ORG, b["name"] + ".git")], check=True)
            return self._send(201, {"name": b["name"], "private": b["private"]})
        if not m:
            return self._send(404, {})
        name, rest = m.group(1), m.group(2) or ""
        if name not in Fake.repos:
            return self._send(404, {})
        iss = Fake.issues[name]
        if rest == "" and method == "GET":
            return self._send(200, {"name": name, **Fake.repos[name]})
        if rest == "/issues" and method == "GET":
            return self._send(200, iss)
        if rest == "/issues" and method == "POST":
            b = self._body()
            it = {"number": len(iss) + 1, "title": b["title"], "body": b["body"], "state": "open",
                  "html_url": f"https://github.com/{ORG}/{name}/issues/{len(iss) + 1}"}
            iss.append(it)
            return self._send(201, it)
        mi = re.match(r"^/issues/(\d+)(/comments)?$", rest)
        if mi:
            it = iss[int(mi.group(1)) - 1]
            key = (name, it["number"])
            if mi.group(2) and method == "GET":
                return self._send(200, Fake.comments.get(key, []))
            if mi.group(2) and method == "POST":
                Fake.comments.setdefault(key, []).append({"body": self._body()["body"]})
                return self._send(201, {})
            if method == "PATCH":
                it.update(self._body())
                return self._send(200, it)
        mc = re.match(r"^/commits/([0-9a-f]{40})$", rest)
        if mc:
            p = subprocess.run(["git", "cat-file", "-e", mc.group(1) + "^{commit}"],
                               cwd=os.path.join(GITWEB, ORG, name + ".git"), capture_output=True)
            return self._send(200, {"sha": mc.group(1)}) if p.returncode == 0 else self._send(422, {})
        return self._send(404, {})

    def do_GET(self):
        self.do("GET")

    def do_POST(self):
        self.do("POST")

    def do_PATCH(self):
        self.do("PATCH")


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
srv.handle_error = lambda *a: None          # the slow test hangs up on purpose
threading.Thread(target=srv.serve_forever, daemon=True).start()
API = f"http://127.0.0.1:{srv.server_address[1]}"


def app_env(api=API, timeout="3", down="120"):
    os.environ.update({"HARNESS_GITHUB_APP_ID": "12345", "HARNESS_GITHUB_APP_KEY": KEY, "HARNESS_GITHUB_ORG": ORG,
                       "HARNESS_GITHUB_APP_SIGNER": "", "HARNESS_GITHUB_API": api,
                       "HARNESS_GITHUB_TIMEOUT_S": timeout, "HARNESS_GITHUB_DOWN_S": down})
    github_app.reset()


def commit_repo(path, msgs):
    os.makedirs(path, exist_ok=True)
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q", "-b", "main", path], check=True)
    shas = []
    for i, m in enumerate(msgs):
        with open(os.path.join(path, "f.txt"), "w") as f:
            f.write(str(i))
        subprocess.run(["git", "add", "-A"], cwd=path, check=True, env=env)
        subprocess.run(["git", "commit", "-q", "-m", m], cwd=path, check=True, env=env)
        shas.append(subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True,
                                   env=env).stdout.strip())
    return shas


# ---- 1. the JWT is signed with the App key (verified with the public key) and short-lived
app_env()
jwt = github_app.app_jwt(now=1_800_000_000)
h, b, s = jwt.split(".")
pad = lambda x: x + "=" * (-len(x) % 4)
payload = json.loads(base64.urlsafe_b64decode(pad(b)))
open(os.path.join(TMP, "in"), "wb").write(f"{h}.{b}".encode())
open(os.path.join(TMP, "sig"), "wb").write(base64.urlsafe_b64decode(pad(s)))
v = subprocess.run(["openssl", "dgst", "-sha256", "-verify", PUB, "-signature", os.path.join(TMP, "sig"),
                    os.path.join(TMP, "in")], capture_output=True, text=True)
ok("1 JWT RS256 signature verifies with the App's public key", "Verified OK" in v.stdout, v.stdout.strip())
ok("1 JWT iss is the App id, lifetime <= 10 min", payload["iss"] == "12345" and payload["exp"] - payload["iat"] <= 600,
   payload)

# ---- 2. installation token minted once and cached
Fake.calls.clear()
t1, t2 = github_app.token(), github_app.token()
ok("2 installation token minted and cached", t1 == t2 == TOKEN and
   sum(1 for c in Fake.calls if c[1].endswith("/access_tokens")) == 1, Fake.calls)

# ---- 3. repositories: created once, found after
Fake.calls.clear()
r1, r2 = github_app.ensure_repo("acme-app"), github_app.ensure_repo("acme-app")
ok("3 ensure_repo twice makes one public repository", r1 and r2 and
   sum(1 for c in Fake.calls if c == ("POST", f"/orgs/{ORG}/repos")) == 1 and Fake.repos["acme-app"]["private"] is False)

# ---- 4. the factory: issue opened when planned, closed with the commit when live; fallback left open
from harness.factory import Factory  # noqa: E402
fac_root = os.path.join(TMP, "fac")
fac = Factory(fac_root)
o = {"order_id": "acme-order-1", "run_id": "run-1", "product_id": "acme-shop-app-abc123"}
it = fac._gh_plan_issue(o, o["product_id"], "1", "new", "Build the acme shop app", "Refund what is asked.")
it_again = fac._gh_plan_issue(o, o["product_id"], "1", "new", "Build the acme shop app", "Refund what is asked.")
ok("4 issue opened at planning time in the product's repository, once", it and it == it_again and
   len(Fake.issues.get("acme-shop-app", [])) == 1 and Fake.issues["acme-shop-app"][0]["state"] == "open", it)
fac._gh_release_issue(o["product_id"], "acme-order-1", "1", "a" * 40, "run-1")
fac._gh_release_issue(o["product_id"], "acme-order-1", "1", "a" * 40, "run-1")    # again: no second comment
cm = Fake.comments.get(("acme-shop-app", 1), [])
ok("4 live release closes the issue with one comment naming the commit",
   Fake.issues["acme-shop-app"][0]["state"] == "closed" and len(cm) == 1 and "a" * 40 in cm[0]["body"], cm)
o2 = {"order_id": "acme-change-1", "run_id": "run-1", "product_id": "acme-shop-app-abc123"}
fac._gh_plan_issue(o2, o2["product_id"], "2", "change", "Change refunds", "New limit.")
fac._gh_release_issue(o2["product_id"], "acme-change-1", "2", "b" * 40, "run-1",
                      fallback="Released with known omissions ['C3'].")
i2 = Fake.issues["acme-shop-app"][1]
ok("4 a fallback release comments and leaves the issue open", i2["state"] == "open" and
   "fallback" in Fake.comments[("acme-shop-app", 2)][0]["body"], i2["state"])

# ---- 5. commit messages name the issue and the run, with no closing keyword when the App is on
m_app = builder.commit_message("1", "Build", 1, "acme-order-1", "run-1", "sid", gh=it, app_on=True)
m_nogh = builder.commit_message("1", "Build", 3, "acme-order-1", "run-1", "sid", gh=None, app_on=True)
m_off = builder.commit_message("1", "Build", 1, "acme-order-1", "run-1", "sid")
ok("5 commit names the GitHub issue and the run, no 'closes'", f"{ORG}/acme-shop-app#1" in m_app and
   "run: run-1" in m_app and "issue-file: issues/001.md" in m_app and "close" not in m_app.lower(), m_app)
ok("5 GitHub unreachable: commit names the issue file and the run", "issues/003.md" in m_nogh and
   "run: run-1" in m_nogh and "close" not in m_nogh.lower().replace("could not be opened", ""), m_nogh)
ok("5 App off: the old message (closes #n, run)", "(closes #1)" in m_off and "run: run-1" in m_off)

# ---- 6. the token reaches git only through the environment (not the command line, URL or disk)
seen = []
real_run = subprocess.run
def spy(cmd, *a, **kw):
    seen.append((list(cmd), dict(kw.get("env") or {})))
    return subprocess.CompletedProcess(cmd, 0, "", "")
repo6 = os.path.join(TMP, "r6")
commit_repo(repo6, ["x"])
with patch("harness.factory.subprocess.run", side_effect=spy):
    fac._git(repo6, "ls-remote", f"https://github.com/{ORG}/acme-shop-app.git")
cmd, env = seen[-1]
hdr = env.get("GIT_CONFIG_VALUE_0", "")
ok("6 token only in GIT_CONFIG_* environment, never in argv or URL", TOKEN not in " ".join(cmd) and
   base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode() in hdr and
   env.get("GIT_CONFIG_KEY_0") == "http.https://github.com/.extraheader", cmd)
cfg = open(os.path.join(repo6, ".git", "config")).read()
ok("6 nothing written to the repository's git config", TOKEN not in cfg and "extraheader" not in cfg)

# ---- 7. GitHub down: every step returns fast, nothing raises, the build goes on
dead = socket.socket(); dead.bind(("127.0.0.1", 0)); port = dead.getsockname()[1]; dead.close()
app_env(api=f"http://127.0.0.1:{port}", timeout="2", down="120")
fac2 = Factory(os.path.join(TMP, "fac2"))
t0 = time.time()
it7 = fac2._gh_plan_issue({**o, "order_id": "o7"}, o["product_id"], "1", "new", "t", "b")
fac2._gh_release_issue(o["product_id"], "o7", "1", "c" * 40, "run-7")
first = time.time() - t0
t0 = time.time()
for _ in range(5):
    fac2._gh_plan_issue({**o, "order_id": "o7b"}, o["product_id"], "1", "new", "t", "b")
again = time.time() - t0
ok("7 GitHub down: no issue, no exception, first try within the time limit", it7 is None and first < 5,
   f"{first:.2f}s")
ok("7 GitHub down: later calls skip GitHub at once", again < 0.5, f"{again:.3f}s for 5 calls")
ok("7 GitHub down: token is empty, so pushes carry none", github_app.token() == "")

# ---- 8. GitHub slow: the API call is cut at its time limit
Fake.slow = 4.0
app_env(api=API, timeout="1", down="120")
t0 = time.time()
tok8 = github_app.token()
Fake.slow = 0.0
ok("8 GitHub slow: cut at the 1 s limit, release not held", tok8 == "" and time.time() - t0 < 3,
   f"{time.time() - t0:.2f}s")

# ---- 9. a push to a git server that never answers ends within the push deadline
hang = socket.socket(); hang.bind(("127.0.0.1", 0)); hang.listen(50); hport = hang.getsockname()[1]
held = []
def accept_forever():
    while True:
        try:
            c, _ = hang.accept(); held.append(c)
        except OSError:
            return
threading.Thread(target=accept_forever, daemon=True).start()
os.environ.update({"PRODUCT_GIT_REMOTE_BASE": f"http://127.0.0.1:{hport}/{ORG}", "HARNESS_GIT_TIMEOUT_S": "2",
                   "HARNESS_PUSH_DEADLINE_S": "6"})
repo9 = os.path.join(TMP, "r9")
commit_repo(repo9, ["release"])
t0 = time.time()
pushed = fac2._push("acme-shop-app-abc123", repo9, tag="acme-shop-app-abc123-v1")
took = time.time() - t0
hang.close()
for k in ("PRODUCT_GIT_REMOTE_BASE", "HARNESS_GIT_TIMEOUT_S", "HARNESS_PUSH_DEADLINE_S"):
    os.environ.pop(k)
ok("9 git server hangs: push gives up within its deadline and the release goes on", pushed is False and took < 20,
   f"{took:.1f}s")

# ---- 10. publishing existing products twice creates nothing twice and keeps commit ids
app_env()
import tools.publish_github as P  # noqa: E402
P.WEB = GITWEB
root = os.path.join(TMP, "proot"); os.makedirs(root)
src_base = os.path.join(TMP, "oldgh")                    # the product's earlier repository (bare)
work = os.path.join(TMP, "w10")
shas = commit_repo(work, ["v1: build (closes #1)\n\nissue: #1\nrun: r10", "v2: change (closes #2)\n\nissue: #2\nrun: r10"])
os.makedirs(src_base)
subprocess.run(["git", "clone", "-q", "--bare", work, os.path.join(src_base, "zeta-desk-app.git")], check=True)
with open(os.path.join(root, "RELEASES.md"), "w") as f:
    f.write("| product | version | commit | time (UTC) | Sim Hours run | order |\n|---|---|---|---|---|---|\n"
            f"| zeta-desk-app-aa11 | 1 | {shas[0]} | 2026-12-18 10:00:00 | r10 | zeta-order-1 |\n"
            f"| zeta-desk-app-aa11 | 2 | {shas[1]} | 2026-12-18 10:05:00 | r10 | zeta-change-1 |\n")
rep1 = os.path.join(TMP, "rep1.json"); rep2 = os.path.join(TMP, "rep2.json")
with open(os.devnull, "w") as dn, patch("sys.stdout", dn):
    c1 = P.main(["--root", root, "--products", "--source-base", src_base, "--report", rep1])
    n_issues, n_comments = len(Fake.issues["zeta-desk-app"]), sum(len(v) for k, v in Fake.comments.items() if k[0] == "zeta-desk-app")
    c2 = P.main(["--root", root, "--products", "--source-base", src_base, "--report", rep2])
r1, r2 = json.load(open(rep1)), json.load(open(rep2))
p1, p2 = r1["products"][0], r2["products"][0]
remote = os.path.join(GITWEB, ORG, "zeta-desk-app.git")
ids_there = all(subprocess.run(["git", "cat-file", "-e", s + "^{commit}"], cwd=remote).returncode == 0 for s in shas)
tags = subprocess.run(["git", "tag"], cwd=remote, capture_output=True, text=True).stdout.split()
ok("10 first publish: commits with the same ids, tags, issues closed", c1 == 0 and ids_there and
   sorted(tags) == ["zeta-desk-app-aa11-v1", "zeta-desk-app-aa11-v2"] and n_issues == 2 and
   all(i["state"] == "closed" for i in Fake.issues["zeta-desk-app"]) and
   all(x["on_github"] for x in p1["releases"]), p1)
ok("10 second publish: nothing new (no push, no issue, no comment)", c2 == 0 and not p2["pushed"] and
   len(Fake.issues["zeta-desk-app"]) == n_issues and
   sum(len(v) for k, v in Fake.comments.items() if k[0] == "zeta-desk-app") == n_comments and
   sum(1 for c in Fake.calls if c == ("POST", f"/orgs/{ORG}/repos")) >= 1, p2)
ok("10 published repository is private unless --public", Fake.repos["zeta-desk-app"]["private"] is True)

# ---- 11. checks are published only with --runs-ended
with open(os.devnull, "w") as dn, patch("sys.stdout", dn):
    refused = P.main(["--root", root, "--checks"])
ok("11 checks are not published without --runs-ended", refused == 2 and "delivery-checks" not in Fake.repos)

srv.shutdown()
for k in [k for k in os.environ if k.startswith("HARNESS_GITHUB")]:
    os.environ.pop(k)
try:
    fac.pool.shutdown(wait=False); fac.store._db.close(); fac2.pool.shutdown(wait=False); fac2.store._db.close()
except Exception:
    pass
shutil.rmtree(TMP, ignore_errors=True)
print(f"RESULT {sum(R.values())} / {len(R)}")
sys.exit(0 if all(R.values()) else 1)
