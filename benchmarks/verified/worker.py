# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Runs on a Docker-capable prod-code worker. No repository mounts."""

import base64
import gzip
import hashlib
import json
import re
import subprocess
from pathlib import Path

IMAGE = r"swebench/sweb\.eval\.x86_64\.[a-z0-9_.-]+:latest"


def command(job, patch):
    image = job["image"]
    if not re.fullmatch(IMAGE, image):
        raise ValueError("Unexpected benchmark image")
    argv = [
        "docker",
        "run",
        "--rm",
        "--network=none",
        "--memory=6g",
        "--pids-limit=512",
        "-i",
        "--entrypoint",
        "/bin/bash",
        image,
        "-s",
        "--",
    ]
    # Only an external grade receives a dataset script. Internal runs see
    # ordinary tracked tests and a patch, never benchmark test content.
    files = job.get("files")
    if files is not None:
        if not 1 <= len(files) <= 3 or any(
            not re.fullmatch(r"[\w][\w./-]*\.py", f) or ".." in f.split("/")
            for f in files
        ):
            raise ValueError("Invalid test file")
        argv.extend(files)
    script = b"cd /testbed || exit 41\nexport PIP_NO_INDEX=1 PIP_DISABLE_PIP_VERSION_CHECK=1\n"
    if patch:
        script += (
            b"echo "
            + base64.b64encode(patch)
            + b" | base64 -d | git apply - || exit 42\n"
        )
    if files is None:
        script += job["evaluation"].encode()
    else:
        script += b"""source /opt/miniconda3/bin/activate testbed || exit 43
export PYTHONPATH="/testbed/src:/testbed/lib:/testbed"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
if test -x bin/test && ! python -c 'import pytest' >/dev/null 2>&1; then
  exec bin/test -C --verbose "$@"
fi
exec python -m pytest -q -rA --tb=short -- "$@"
"""
    return argv, script


def run(job, patch):
    args, body = command(job, patch)
    result = subprocess.run(
        args,
        input=body,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=300,
        check=False,
    )
    return {
        "rc": result.returncode,
        "sha": hashlib.sha256(patch).hexdigest(),
        "log": base64.b64encode(gzip.compress(result.stdout)).decode(),
    }


if __name__ == "__main__":
    task = json.loads(Path("job.json").read_text())
    diff = base64.b64decode(task.pop("diff"))
    result = run(task, diff)
    if task.get("files") and result["rc"] == 1:
        result["baseline"] = run(task, b"")
    Path("result.json").write_text(json.dumps(result))
