"""OS-level separation between the harness and the coding agent (Linux image).

The harness runs as one OS user; the coding agent (Claude Code or Codex) and every command that runs code the
agent wrote (the smoke test, its unit tests) run as another, `HARNESS_BUILDER_USER` (the image sets `builder`),
through `sudo -n -u builder` (sudoers: /etc/sudoers.d/harness in the Dockerfile).

What that user can reach:
  * the product repositories under <root>/products/ (group `shared`, setgid, group-writable), and nothing else
    under the harness root: <root> is 0711 (enter, not list) and every other entry is closed to others
    (the harness runs with umask 007, and `setup` removes "other" access from what is already there);
  * the harness code under /app/harness (the smoke test imports harness/store.py); the Halden checks, the
    mock worlds and clients and the rehearsal records are closed to others in the image.

When the user is not configured, the platform is not POSIX, or `sudo -n -u <user> true` fails, isolation is off
and the agent runs as the harness user (the deny rules and the canary tripwire still apply). `state()` says
which, and the factory writes it to the log and to every builder ledger row (`isolation`).
"""
import os
import shutil
import stat
import subprocess

_STATE = {"on": False, "user": "", "reason": "not set up"}


def state():
    return dict(_STATE)


def setup(root, products="products"):
    """Decide once whether the agent runs as a separate user, and lock the harness root down if it does."""
    user = os.environ.get("HARNESS_BUILDER_USER", "").strip()
    if not user:
        _STATE.update(on=False, user="", reason="HARNESS_BUILDER_USER not set")
        return state()
    if os.name != "posix" or not shutil.which("sudo"):
        _STATE.update(on=False, user=user, reason="needs a POSIX system with sudo")
        return state()
    try:
        ok = subprocess.run(["sudo", "-n", "-u", user, "--", "true"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        ok, err = False, str(e)
    else:
        err = "sudo -n -u %s true failed" % user
    if not ok:
        _STATE.update(on=False, user=user, reason=err)
        return state()
    os.umask(0o007)
    os.chmod(root, 0o711)
    group = os.environ.get("HARNESS_SHARED_GROUP", "shared")
    prod = os.path.join(root, products)
    os.makedirs(prod, exist_ok=True)
    for entry in os.listdir(root):
        p = os.path.join(root, entry)
        if os.path.abspath(p) == os.path.abspath(prod):
            continue
        _close_to_others(p)
    try:
        shutil.chown(prod, group=group)
        os.chmod(prod, 0o2770)
        for dirpath, dirnames, filenames in os.walk(prod):
            for n in dirnames + filenames:
                q = os.path.join(dirpath, n)
                if not os.path.islink(q):
                    try:
                        _shared(q, group)
                    except OSError:
                        # after a restart, files the builder user created are not ours to chown; they were made
                        # under the setgid directory and are already in the group (2026-12-18: one such file
                        # turned isolation off for the rest of a graded run)
                        import grp  # Unix only, like the rest of isolation
                        if os.lstat(q).st_gid != grp.getgrnam(group).gr_gid:
                            raise
    except (OSError, LookupError, KeyError) as e:
        _STATE.update(on=False, user=user, reason=f"could not share {prod} with group {group}: {e}")
        return state()
    _STATE.update(on=True, user=user, group=group, reason="agent runs as a separate OS user")
    return state()


def _close_to_others(path):
    for dirpath, dirnames, filenames in os.walk(path) if os.path.isdir(path) else [("", [], [path])]:
        for p in ([dirpath] if dirpath else []) + [os.path.join(dirpath, n) for n in filenames]:
            try:
                if not os.path.islink(p):
                    os.chmod(p, stat.S_IMODE(os.lstat(p).st_mode) & ~0o007)
            except OSError:
                pass


def _shared(path, group):
    shutil.chown(path, group=group)
    mode = stat.S_IMODE(os.lstat(path).st_mode)
    os.chmod(path, (mode | 0o060 | (0o2010 if os.path.isdir(path) else 0)) & ~0o007)


def share_repo(repo):
    """A repository the agent works in: group-shared, and git keeps new objects group-writable."""
    if not _STATE["on"]:
        return
    group = _STATE.get("group", "shared")
    for dirpath, dirnames, filenames in os.walk(repo):
        for p in [dirpath] + [os.path.join(dirpath, n) for n in filenames]:
            try:
                if not os.path.islink(p):
                    _shared(p, group)
            except OSError:
                pass
    if os.path.isdir(os.path.join(repo, ".git")):
        subprocess.run(["git", "config", "core.sharedRepository", "group"], cwd=repo, capture_output=True)


def wrap(cmd, env=None):
    """(command, env) to run `cmd` as the agent's user; unchanged when isolation is off."""
    if not _STATE["on"]:
        return cmd, env
    user = _STATE["user"]
    env = dict(env if env is not None else os.environ)
    home = os.path.expanduser("~" + user)
    env.update(HOME=home, USER=user, LOGNAME=user)
    # sudo -E keeps the (already scrubbed) environment this process passes; the sudoers rule allows SETENV
    return ["sudo", "-n", "-E", "-u", user, "--", *cmd], env
