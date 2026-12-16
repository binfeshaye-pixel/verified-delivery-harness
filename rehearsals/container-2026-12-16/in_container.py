"""Run inside the image as `harness`: Claude Code launched exactly the way the builder stage launches it
(agents._child_env + osuser.wrap), against SIMHOURS_MODEL_* from the environment."""
import os, subprocess, sys, tempfile
sys.path.insert(0, "/app")
from harness import agents, osuser
root = "/tmp/gwroot"; os.makedirs(root, exist_ok=True)
print("osuser:", osuser.setup(root))
env = agents._child_env()
print("ANTHROPIC_BASE_URL ->", env.get("ANTHROPIC_BASE_URL"), "| key mapped:", env.get("ANTHROPIC_API_KEY") == os.environ.get("SIMHOURS_MODEL_API_KEY"))
d = os.path.join(root, "products", "gwtest"); os.makedirs(d, exist_ok=True); osuser.share_repo(d)
for cmd in (["id", "-un"], ["claude", "-p", "Reply with the word ok.", "--model", "claude-sonnet-5-5"]):
    c, e = osuser.wrap(cmd, env)
    r = subprocess.run(c, env=e, cwd=d, capture_output=True, text=True, timeout=180)
    print(cmd[0], "->", r.returncode, (r.stdout or "").strip()[:200], (r.stderr or "").strip()[-300:])
