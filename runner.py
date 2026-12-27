"""Bounded, opt-in Python execution. Never fall back to host execution."""
import os
import pathlib
import re
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

TOOLS = ("run_python", "run_python_tests", "run_tests")
TEST_TOOLS = ("run_python_tests", "run_tests")
MAX_SOURCE = 64000
MAX_OUTPUT = 12000
MAX_FILES = 1000
MAX_BYTES = 64 * 1024**2
IGNORE = {".git", ".rootwasp", ".venv", "venv", "node_modules", ".godot",
          "__pycache__", ".pytest_cache", ".mypy_cache", ".ssh", ".aws", ".gnupg"}
# NPROC counts all threads of the real UID, including the desktop and Ollama.
PROCESS_HEADROOM = 64

def uid_threads(proc=pathlib.Path('/proc'), uid=None):
    uid = os.getuid() if uid is None else uid
    total = 0
    for entry in proc.iterdir():
        if not entry.name.isdigit(): continue
        try:
            fields = dict(line.split(':', 1) for line in (entry / 'status').read_text().splitlines() if ':' in line)
            if int(fields['Uid'].split()[0]) == uid:
                total += int(fields['Threads'].strip())
        except (OSError, KeyError, ValueError):
            continue  # process exited or belongs to an inaccessible user
    if total < 1: raise ValueError('Unable to count current user threads for safe process limit')
    return total

def process_limit(count, inherited):
    # Keep a small allowance above the live UID thread count; never raise inherited limits.
    target = count + PROCESS_HEADROOM
    return target if inherited == resource.RLIM_INFINITY else min(target, inherited)

# Separate trusted launcher avoids preexec_fn in the threaded web server.
LIMITS = """import os, resource, sys
for kind, limit in [(resource.RLIMIT_CPU, 30), (resource.RLIMIT_AS, 1024**3),
                    (resource.RLIMIT_FSIZE, 1024**2), (resource.RLIMIT_NOFILE, 64),
                    (resource.RLIMIT_NPROC, int(sys.argv[1])), (resource.RLIMIT_CORE, 0)]:
    soft, hard = resource.getrlimit(kind)
    if soft != resource.RLIM_INFINITY: limit = min(limit, soft)
    if hard != resource.RLIM_INFINITY: limit = min(limit, hard)
    resource.setrlimit(kind, (limit, limit))
os.execv(sys.argv[2], sys.argv[2:])
"""

def status():
    installed = sys.platform.startswith("linux") and bool(shutil.which("bwrap"))
    return {"installed": installed, "backend": "bubblewrap", "timeout": 30,
            "message": "Linux sandbox installed; availability verified on execution" if installed
            else "Install bubblewrap using ./install.sh --no-model. Execution is disabled until available."}

def excluded(name):
    low = name.lower()
    return (name in IGNORE or low.startswith(".env") or low in {"credentials", "secrets"}
            or low.endswith((".pem", ".key", ".p12", ".pfx")))

def snapshot(root, dest, max_bytes=MAX_BYTES, max_files=MAX_FILES):
    """Copy only bounded regular files; do not expose live repository or links."""
    count = total = 0
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not excluded(d) and not pathlib.Path(base, d).is_symlink()]
        target = dest / pathlib.Path(base).relative_to(root)
        target.mkdir(parents=True, exist_ok=True)
        for name in files:
            p = pathlib.Path(base, name)
            if excluded(name) or p.is_symlink(): continue
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            fd = os.open(p, flags)
            with os.fdopen(fd, "rb") as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode): continue
                count += 1
                if count > max_files or info.st_size > max_bytes-total:
                    raise ValueError(f"Repository snapshot exceeds {max_files} files or {max_bytes//1024**2} MiB")
                data = f.read(max_bytes-total+1)
                total += len(data)
                if total > max_bytes: raise ValueError("Repository snapshot exceeds byte limit")
                (target / name).write_bytes(data)

def source(value):
    if not isinstance(value, str) or not value.strip() or len(value.encode()) > MAX_SOURCE:
        raise ValueError("Provide nonempty Python source of up to 64 KB")
    return value

def command(bwrap, workspace, scripts, args):
    cmd = [bwrap, "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
           "--new-session", "--cap-drop", "ALL", "--clearenv", "--ro-bind", "/usr", "/usr"]
    for path in ("/bin", "/lib", "/lib64", "/etc/ld.so.cache"):
        if os.path.exists(path): cmd += ["--ro-bind", path, path]
    return cmd + ["--proc", "/proc", "--dev", "/dev", "--size", str(64*1024**2),
                  "--tmpfs", "/tmp", "--dir", "/home", "--ro-bind", str(workspace), "/workspace",
                  "--ro-bind", str(scripts), "/runner", "--chdir", "/workspace",
                  "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin:/bin",
                  "--setenv", "PYTHONPATH", "/runner:/workspace", "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
                  "--setenv", "PYTHONUNBUFFERED", "1", "--", "/usr/bin/python3", "-B", *args]

def execute(tool, args, root=None, timeout=30, cancel=None):
    start = time.monotonic()
    result = {"tool": tool, "status": "error", "exit_code": None, "test_count": 0, "output": ""}
    try:
        bwrap = shutil.which("bwrap") if sys.platform.startswith("linux") else None
        if not bwrap: raise ValueError(status()["message"])
        if tool not in TOOLS: raise ValueError("Unknown execution tool")
        timeout = min(30, float(timeout))
        if timeout <= 0: raise ValueError("Time budget exhausted")
        with tempfile.TemporaryDirectory(prefix="rootwasp-exec-") as temp:
            scripts, workspace = pathlib.Path(temp, "scripts"), pathlib.Path(temp, "workspace")
            scripts.mkdir(); workspace.mkdir()
            if tool == "run_python":
                (scripts / "main.py").write_text(source(args.get("code")), encoding="utf-8")
                argv = ["/runner/main.py"]
            elif tool == "run_python_tests":
                (scripts / "solution.py").write_text(source(args.get("code")), encoding="utf-8")
                (scripts / "test_solution.py").write_text(source(args.get("tests")), encoding="utf-8")
                argv = ["-m", "unittest", "discover", "-s", "/runner", "-p", "test_solution.py"]
            else:
                if root is None: raise ValueError("A connected repository and read permission are required")
                rel = pathlib.PurePosixPath(args.get("directory") or ".")
                if rel.is_absolute() or ".." in rel.parts or any(excluded(p) for p in rel.parts):
                    raise ValueError("Test directory must be inside the project")
                snapshot(root, workspace)
                if not (workspace / rel).is_dir(): raise ValueError("Test directory not found in snapshot")
                argv = ["-m", "unittest", "discover", "-s", "/workspace/" + str(rel), "-p", "test*.py"]
            threads = uid_threads()
            inherited = resource.getrlimit(resource.RLIMIT_NPROC)[0]
            nproc_limit = process_limit(threads, inherited)
            if nproc_limit < threads + 8:
                raise ValueError(f"Insufficient inherited process limit: {threads} user threads, RLIMIT_NPROC={inherited}. Close unused applications or check systemd resource limits.")
            remaining=timeout-(time.monotonic()-start)
            if remaining<=0: raise ValueError("Time budget exhausted during snapshot")
            with tempfile.TemporaryFile() as output:
                proc = subprocess.Popen([sys.executable, "-I", "-S", "-c", LIMITS, str(nproc_limit), *command(bwrap, workspace, scripts, argv)],
                                        stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                        start_new_session=True, env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"})
                end=time.monotonic()+remaining
                while True:
                    try:
                        result["exit_code"] = proc.wait(timeout=min(0.25,max(0,end-time.monotonic())) if cancel else remaining)
                        break
                    except subprocess.TimeoutExpired:
                        if cancel and cancel(): result["status"]="cancelled"
                        elif time.monotonic()>=end or not cancel: result["status"]="timeout"
                        else: continue
                        try: os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError: pass
                        proc.wait()
                        break
                output.seek(0)
                data = output.read(MAX_OUTPUT+1)
                result["output"] = data[:MAX_OUTPUT].decode("utf-8", errors="replace")
                if len(data)>MAX_OUTPUT: result["output"] += "\n[output truncated]"
            if tool in TEST_TOOLS:
                match = re.findall(r"^Ran (\d+) tests? in ", result["output"], re.M)
                result["test_count"] = int(match[-1]) if match else 0
            if result["status"] not in ("timeout","cancelled"):
                if result["exit_code"] == 0:
                    if tool in TEST_TOOLS:
                        skipped = sum(int(n) for n in re.findall(r"(?:skipped|expected failures)=(\d+)", result["output"]))
                        result["status"] = "passed" if result["test_count"] > skipped else "failed"
                        if result["status"] == "failed": result["output"] += "\nNo confirmed non-skipped tests executed."
                    else: result["status"] = "completed"
                else:
                    result["status"] = "failed"
                    if result["output"].startswith("bwrap:"):
                        result["status"] = "error"
                        result["output"] += "\nSandbox unavailable; no host fallback."
                        if "Resource temporarily unavailable" in result["output"]:
                            result["output"] += f"\nUID threads before launch: {threads}; runner NPROC ceiling: {nproc_limit}; inherited NPROC: {inherited}. Check user namespace/cgroup process limits."
    except (OSError, ValueError, TypeError, UnicodeError) as e:
        result["output"] = str(e)
    result["duration"] = round(time.monotonic()-start, 3)
    return result
