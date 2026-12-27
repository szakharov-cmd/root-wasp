"""Explicit, fast-forward-only updates from the public RootWasp repository."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("STUDIO_DATA", ROOT / "data")).resolve()
URL = "https://github.com/szakharov-cmd/root-wasp.git"
REF = "refs/rootwasp/update"
UNIT = "root-wasp-update.service"
PENDING = {"pending", "installing"}

def run(args, timeout=90, env=None):
    try:
        p = subprocess.run(args, cwd=ROOT, env=env, text=True, capture_output=True,
                           timeout=timeout, check=True)
        return p.stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        msg = getattr(e, "stderr", None) or str(e)
        raise ValueError(msg.strip()[-1800:] or "Command failed") from e

def git(*args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_ASKPASS="/bin/false")
    return run(["git", "-c", "credential.helper=", "-c", "core.hooksPath=/dev/null",
                "-c", "protocol.ext.allow=never", "-c", "protocol.file.allow=never",
                "-c", "http.followRedirects=false", *args], env=env)

def checkout():
    if not (ROOT / ".git").exists() or Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT:
        raise ValueError("Updates require a Git clone of RootWasp, not an extracted archive.")
    origin = git("config", "--local", "--get", "remote.origin.url")
    if origin not in (URL, URL.removesuffix(".git")):
        raise ValueError("Origin must be the official public RootWasp repository.")
    if git("branch", "--show-current") != "main":
        raise ValueError("Switch to the main branch before updating.")
    return git("rev-parse", "HEAD")

def clean():
    # Untracked files are not local edits to the distributed application.
    # git merge --ff-only --no-overwrite-ignore below still rejects collisions
    # with untracked *and* ignored files; never stash, reset or clean them.
    changes = git("status", "--porcelain", "--untracked-files=no")
    if changes:
        lines = changes.splitlines()
        details = "\n".join(lines[:12])
        if len(lines) > 12:
            details += f"\n... and {len(lines)-12} more"
        raise ValueError("Local changes detected in tracked files. Save them before updating:\n" + details)

def installed():
    if not (ROOT / ".rootwasp/runtime/bin/ollama").is_file():
        raise ValueError("UI updates require installation via ./install.sh.")
    directory = run(["systemctl", "--user", "show", "-p", "WorkingDirectory",
                     "--value", "root-wasp.service"], timeout=10)
    if Path(directory).resolve() != ROOT:
        raise ValueError("RootWasp service is not installed from this checkout.")

def fetch_latest():
    git("fetch", "--no-tags", "--no-recurse-submodules", URL, "+refs/heads/main:" + REF)
    return git("rev-parse", REF)

def validate_target(current, target):
    if not re.fullmatch(r"[a-f0-9]{40}", target):
        raise ValueError("Invalid update revision.")
    try:
        git("merge-base", "--is-ancestor", current, target)
    except ValueError as e:
        raise ValueError("Local branch has diverged from upstream; update manually.") from e
    for name in git("diff", "--name-only", "--no-renames", current, target).splitlines():
        # Never allow an application update to replace private files even if
        # a future upstream commit accidentally adds them to Git.
        if name.split("/")[0] in {"data", ".rootwasp", ".env"}:
            raise ValueError("Update would change private data paths; refusing.")

def check():
    current = checkout()
    installed()
    clean()
    latest = fetch_latest()
    validate_target(current, latest)
    return {"current": current, "latest": latest, "available": latest != current,
            "subject": git("log", "-1", "--format=%s", latest)}

def read_status():
    p = DATA / "update-status.json"
    try:
        s = json.loads(p.read_text())
    except (FileNotFoundError, ValueError, OSError):
        return {"state": "idle"}
    if s.get("state") in PENDING and time.time() - s.get("time", 0) > 15:
        try:
            run(["systemctl", "--user", "is-active", "--quiet", UNIT], timeout=10)
        except ValueError:
            return {**s, "state": "failed", "error": "Update process stopped. Check journalctl --user -u root-wasp-update.service."}
    return s

def write_status(state, **fields):
    DATA.mkdir(parents=True, exist_ok=True)
    p = DATA / "update-status.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"state": state, "time": time.time(), **fields}))
    tmp.replace(p)

def schedule(target):
    if not re.fullmatch(r"[a-f0-9]{40}", target):
        raise ValueError("Invalid update revision.")
    current = checkout()
    installed()
    clean()
    latest = fetch_latest()
    if target != latest or current == latest:
        raise ValueError("Version changed or already installed. Check updates again.")
    validate_target(current, target)
    if read_status().get("state") in PENDING:
        raise ValueError("An update is already running.")
    write_status("pending", target=target, previous=current)
    try:
        run(["systemd-run", "--user", "--collect", "--unit=" + UNIT,
             "--property=Type=exec", "--working-directory=" + str(ROOT),
             "--setenv=STUDIO_DATA=" + str(DATA),
             "--setenv=XDG_CONFIG_HOME=" + os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")),
             sys.executable, str(ROOT / "updater.py"), target], timeout=20)
    except ValueError as e:
        write_status("failed", target=target, error=str(e))
        raise
    return {"state": "pending", "target": target}

def apply(target):
    try:
        current = checkout()
        installed()
        clean()
        # The revision checked in the UI is the only one authorized.
        latest = fetch_latest()
        if latest != target or current == target:
            raise ValueError("Upstream changed or update already installed. Check again.")
        validate_target(current, target)
        write_status("installing", target=target, previous=current)
        git("merge", "--ff-only", "--no-overwrite-ignore", target)
        # Reconfigure and restart from a separate systemd unit; never request sudo
        # inside an unattended web-triggered update. Models remain untouched.
        run(["bash", str(ROOT / "install.sh"), "--no-model", "--non-interactive"], timeout=240)
        write_status("done", target=target, current=git("rev-parse", "HEAD"))
    except Exception as e:
        write_status("failed", target=target, error=str(e)[:1800])
        raise

if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: updater.py REVISION")
    apply(sys.argv[1])
