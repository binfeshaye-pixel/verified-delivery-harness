"""Publish existing products (and, after the runs, the checks) to the harness's GitHub organisation, as the App.

    python tools/publish_github.py --products [--public] [--only <repo>] [--report <file>]
    python tools/publish_github.py --checks --runs-ended [--public] [--report <file>]

Needs the GitHub App configured (HARNESS_GITHUB_APP_ID, HARNESS_GITHUB_APP_KEY, HARNESS_GITHUB_ORG; see
harness/github_app.py). Running it again changes nothing that is already there: repositories are found before
they are made, branches and tags are pushed without force (a branch already there is left alone), and each issue
carries a marker it is found by.

--products, for each product in RELEASES.md (repository = product id without its run suffix):
  1. the repository in the organisation (private unless --public);
  2. every commit, unchanged: the branches of the product's earlier repository (PUBLISH_SOURCE_BASE, default
     https://github.com/binfeshaye-pixel, read without credentials) or, failing that, of the local
     products/<repo>; and a release tag `<product id>-v<version>` on every RELEASES.md commit, so a released
     commit is on GitHub even when no branch holds it. Commits are never rewritten: RELEASES.md names their ids;
  3. one issue per (product, order), opened and then closed with a comment naming the commit, saying it was
     published after the run (a fallback release: commented, left open);
  4. a check that every RELEASES.md commit id is on GitHub (API `commits/<sha>`), reported per release.
--checks: the examiner's checks and the gate records (`examiner/`, `runs/gate/`) to `<org>/delivery-checks`, as
one commit when anything changed. Only after the runs (the flag --runs-ended says so): the builder of a later run
must never be able to read them, and the harness itself never publishes them.
"""
import argparse
import datetime
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from harness import github_app  # noqa: E402

BOT = {"GIT_AUTHOR_NAME": "delivery-harness[bot]", "GIT_AUTHOR_EMAIL": "delivery-harness@users.noreply.local",
       "GIT_COMMITTER_NAME": "delivery-harness[bot]", "GIT_COMMITTER_EMAIL": "delivery-harness@users.noreply.local",
       "GIT_TERMINAL_PROMPT": "0"}
WEB = os.environ.get("PUBLISH_GITHUB_WEB", "https://github.com").rstrip("/")


def git(cwd, *args, auth=False, check=True, timeout=180):
    env = {**os.environ, **BOT}
    if auth:
        env = github_app.git_env(env)          # token as an env-passed header, never in the URL or on disk
    p = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode:
        raise RuntimeError(f"git {args[0]}: {(p.stderr or p.stdout)[-300:]}")
    return p


def base_of(pid):
    return re.sub(r"-[a-z0-9]{1,10}$", "", pid) if pid.count("-") >= 3 else pid


def releases(root):
    rows = []
    with open(os.path.join(root, "RELEASES.md"), encoding="utf-8") as f:
        for line in f:
            c = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(c) == 6 and re.fullmatch(r"[0-9a-f]{40}", c[2]):
                rows.append({"product": c[0], "version": c[1], "commit": c[2], "time": c[3], "run": c[4],
                             "order": c[5]})
    return rows


def fallback_reason(root, pid, version):
    """Why a past release was only a fallback (its issue then stays open), from its gate record; else ''."""
    if "." in version:
        return "The gate refused the policy read from the client's answers; the worked example's policy was released."
    p = os.path.join(root, "runs", "gate", f"{pid}-v{version}.json")
    try:
        with open(p, encoding="utf-8") as f:
            g = json.load(f)
    except (OSError, ValueError):
        return ""
    why = []
    if g.get("set_aside"):
        why.append("An earlier attempt was released after the arbiter set checks aside.")
    if g.get("released_with_omissions"):
        why.append(f"Released with known omissions {g['released_with_omissions']}.")
    if g.get("requirements_unjudged"):
        why.append(f"Requirements not tested by the gate: {g['requirements_unjudged']}.")
    return " ".join(why)


def publish_product(root, repo, rows, public, source_base, today):
    org = github_app.org()
    out = {"repo": f"{org}/{repo}", "releases": [], "issues": [], "pushed": [], "notes": []}
    if github_app.ensure_repo(repo, private=not public) is None:
        out["error"] = f"repository not available: {github_app.last_error()}"
        return out
    url = f"{WEB}/{org}/{repo}.git"
    work = tempfile.mkdtemp(prefix="publish-")
    try:
        git(work, "init", "-q", "--bare", ".")
        sources = []
        src = f"{source_base.rstrip('/')}/{repo}.git"
        if git(work, "fetch", "-q", src, "+refs/heads/*:refs/src/gh/*", check=False).returncode == 0:
            sources.append(("gh", src))
        local = os.path.join(root, "products", repo)
        if os.path.isdir(os.path.join(local, ".git")) and \
                git(work, "fetch", "-q", local, "+refs/heads/*:refs/src/local/*", check=False).returncode == 0:
            sources.append(("local", os.path.relpath(local, root)))
        for i, b in enumerate(sorted(glob.glob(os.path.join(root, "rehearsals", "**", f"{repo}*.bundle"),
                                               recursive=True))):
            if git(work, "fetch", "-q", b, "+refs/heads/*:refs/src/bundle%d/*" % i, check=False).returncode == 0:
                sources.append((f"bundle{i}", os.path.relpath(b, root)))
        out["sources"] = [s for _, s in sources]
        # branches: from the earlier GitHub repository if there was one, else from the local repository
        ns = "gh" if any(k == "gh" for k, _ in sources) else "local" if any(k == "local" for k, _ in sources) else None
        remote_heads = {l.split()[1]: l.split()[0] for l in
                        git(work, "ls-remote", url, auth=True).stdout.splitlines() if l.strip()}
        if ns:
            for line in git(work, "for-each-ref", "--format=%(objectname) %(refname)", f"refs/src/{ns}/").stdout.splitlines():
                sha, ref = line.split()
                branch = ref[len(f"refs/src/{ns}/"):]
                there = remote_heads.get(f"refs/heads/{branch}")
                if there == sha:
                    continue
                if there:
                    out["notes"].append(f"branch {branch} already on GitHub at {there[:12]}; left as it is")
                    continue
                git(work, "push", "-q", url, f"{sha}:refs/heads/{branch}", auth=True)
                out["pushed"].append(f"branch {branch} -> {sha[:12]}")
        for r in rows:
            tag, sha = f"{r['product']}-v{r['version']}", r["commit"]
            have = git(work, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0
            rec = {"product": r["product"], "version": r["version"], "commit": sha, "tag": tag}
            there = remote_heads.get(f"refs/tags/{tag}")
            if there and there != sha:
                rec["tag_conflict"] = there
            elif not there and have:
                git(work, "push", "-q", url, f"{sha}:refs/tags/{tag}", auth=True)
                out["pushed"].append(f"tag {tag}")
            elif not have and not there:
                rec["missing_locally"] = True
            out["releases"].append(rec)
        # issues after the commits are there (an old commit's `closes #n` closes nothing that does not exist yet)
        seen = set()
        for r in rows:
            key = f"{r['product']}:{r['order']}"
            last = [x for x in rows if f"{x['product']}:{x['order']}" == key][-1]
            if key in seen:
                continue
            seen.add(key)
            kind = "Change" if "change" in r["order"] else "Build"
            body = (f"Order `{r['order']}` for product `{r['product']}` (run `{r['run']}`).\n\nPublished after the "
                    f"run, on {today}, by `tools/publish_github.py`: during the run this issue was the file "
                    f"`issues/NNN.md` in the product repository, and the harness pushed with a token of the "
                    f"project's bot account, not this App. `#n` in this run's commit messages names that file, not "
                    f"the GitHub issue with the same number.")
            it = github_app.open_issue(repo, key, f"{kind} v{last['version']}: {r['order']} ({r['product']})", body)
            if not it:
                out["issues"].append({"key": key, "error": github_app.last_error() or "not opened"})
                continue
            fb = fallback_reason(root, last["product"], last["version"])
            text = (f"Released and live: version {last['version']}, commit {last['commit']} (run `{last['run']}`), "
                    f"{last['time']} UTC. Published to GitHub after the run.") if not fb else \
                   (f"Only a fallback was released: version {last['version']}, commit {last['commit']} (run "
                    f"`{last['run']}`). {fb} Published after the run; this issue stays open.")
            done = github_app.close_issue(repo, it["number"], text, close=not fb)
            out["issues"].append({"key": key, "number": it["number"], "url": it.get("url"),
                                  "state": "open" if fb else "closed", "updated": done})
        for rec in out["releases"]:
            rec["on_github"] = github_app.commit_exists(repo, rec["commit"])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out


def publish_checks(root, public, today):
    org, repo = github_app.org(), "delivery-checks"
    out = {"repo": f"{org}/{repo}"}
    if github_app.ensure_repo(repo, private=not public,
                              description="The examiner's checks and gate records, published after the runs") is None:
        out["error"] = f"repository not available: {github_app.last_error()}"
        return out
    url = f"{WEB}/{org}/{repo}.git"
    work = tempfile.mkdtemp(prefix="checks-")
    try:
        git(work, "init", "-q", "-b", "main", ".")
        if git(work, "fetch", "-q", url, "main", auth=True, check=False).returncode == 0:
            git(work, "reset", "-q", "--hard", "FETCH_HEAD")
        for sub in ("examiner", os.path.join("runs", "gate")):
            src, dst = os.path.join(root, sub), os.path.join(work, sub)
            if os.path.isdir(src):
                shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
        with open(os.path.join(work, "README.md"), "w", encoding="utf-8") as f:
            f.write("# Delivery checks\n\nThe examiner's checks (`examiner/<client>/checks-vN.json`) and the release "
                    "gates' records (`runs/gate/`) of the verified delivery harness, published by its GitHub App "
                    "only after the runs they gated: no builder could read them while it worked.\n")
        git(work, "add", "-A")
        if git(work, "diff", "--cached", "--quiet", check=False).returncode == 0:
            out["commit"] = None
            out["note"] = "nothing changed since the last publication"
            return out
        git(work, "commit", "-q", "-m", f"checks and gate records, published after the runs ({today})")
        git(work, "push", "-q", url, "HEAD:refs/heads/main", auth=True)
        out["commit"] = git(work, "rev-parse", "HEAD").stdout.strip()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("HARNESS_ROOT") or HERE)
    ap.add_argument("--products", action="store_true")
    ap.add_argument("--checks", action="store_true")
    ap.add_argument("--runs-ended", action="store_true", help="confirm no run is in progress (needed for --checks)")
    ap.add_argument("--public", action="store_true", help="make new repositories public (default private)")
    ap.add_argument("--only", default=None, help="one repository name")
    ap.add_argument("--source-base", default=os.environ.get("PUBLISH_SOURCE_BASE", "https://github.com/binfeshaye-pixel"))
    ap.add_argument("--report", default=None)
    a = ap.parse_args(argv)
    if not github_app.enabled():
        print("GitHub App not configured (HARNESS_GITHUB_APP_ID, HARNESS_GITHUB_APP_KEY, HARNESS_GITHUB_ORG)")
        return 2
    if a.checks and not a.runs_ended:
        print("--checks publishes the examiner's checks: only after the runs (add --runs-ended)")
        return 2
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    report = {"org": github_app.org(), "date": today, "products": [], "checks": None}
    if a.products:
        by = {}
        for r in releases(a.root):
            by.setdefault(base_of(r["product"]), []).append(r)
        for repo, rows in sorted(by.items()):
            if a.only and repo != a.only:
                continue
            report["products"].append(publish_product(a.root, repo, rows, a.public, a.source_base, today))
    if a.checks:
        report["checks"] = publish_checks(a.root, a.public, today)
    text = json.dumps(report, indent=1)
    print(text)
    if a.report:
        os.makedirs(os.path.dirname(os.path.abspath(a.report)), exist_ok=True)
        with open(a.report, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    bad = [r for p in report["products"] for r in p.get("releases", []) if not r.get("on_github")]
    return 1 if bad or any(p.get("error") for p in report["products"]) else 0


if __name__ == "__main__":
    sys.exit(main())
