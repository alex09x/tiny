# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Independent checks on the build node. No candidate code runs in this process."""

import json
import shutil
import subprocess
import sys
from pathlib import Path


def isolated(argv):
    if not shutil.which("bwrap"):
        raise RuntimeError("Bubblewrap unavailable")
    cmd = [
        "bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/bin",
        "--tmpfs",
        "/tmp",
        "--ro-bind",
        str(Path.cwd()),
        "/case",
        "--chdir",
        "/case",
        "--",
    ]
    return subprocess.run(
        cmd + argv, input=b"", capture_output=True, timeout=10, check=False
    )


def shell():
    script = Path("report.sh")
    if not script.is_file() or not script.stat().st_mode & 0o111:
        return ["executable mode"]
    tests = [[], ["x y", "-n", "", "*", "a\\b", " leading "], ["$HOME", "--", "a\tb"]]
    failures = []
    for n, args in enumerate(tests):
        p = isolated(["/bin/sh", "report.sh", *args])
        if p.stderr.startswith(b"bwrap:"):
            raise RuntimeError("Bubblewrap unavailable")
        if p.returncode or p.stdout != "".join(s + "\n" for s in args).encode():
            failures.append(f"argument vector {n}")
    return failures


def python(files):
    script = """
import json,runpy,sys
sys.path.insert(0,".")
checks=[]
for name in sys.argv[1:]:
    for key,fn in runpy.run_path(name).items():
        if key.startswith("test_"):
            try:
                fn()
                checks.append(None)
            except Exception:
                checks.append(name+"::"+key)
print(json.dumps(checks))
"""
    p = isolated(["/usr/bin/python3", "-I", "-B", "-c", script, *files])
    if p.stderr.startswith(b"bwrap:"):
        raise RuntimeError("Bubblewrap unavailable")
    if p.returncode:
        return ["candidate import failed"]
    return json.loads(p.stdout)


if __name__ == "__main__":
    # This is the only safe point to ask for another worker. No candidate
    # process has started, and no command will run without its sandbox.
    if not shutil.which("bwrap"):
        print('TINY_SCORE {"not_started":"missing_bwrap"}')
        sys.exit(0)
    try:
        if sys.argv[1] == "shell":
            failures = shell()
            result = {"checks": 4, "failed": failures}
        else:
            items = python(sys.argv[2:])
            result = {"checks": len(items), "failed": [f for f in items if f]}
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        result = {"error": "node sandbox or test runner unavailable"}
    print("TINY_SCORE " + json.dumps(result))
