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


def inspect(image):
    p = subprocess.run(
        ["docker", "image", "inspect", image],
        capture_output=True,
        check=False,
        timeout=30,
    )
    if p.returncode:
        if b"No such" in p.stderr:
            return None
        raise RuntimeError("Docker inspection failed")
    return json.loads(p.stdout)[0]


def manage(task):
    image = task["image"]
    if not re.fullmatch(IMAGE, image):
        raise ValueError("Unexpected benchmark image")
    current = inspect(image)
    if task["action"] == "prepare":
        if current is not None:
            return {"owned": False, "image_id": current["Id"]}
        subprocess.run(
            ["docker", "pull", image],
            check=True,
            timeout=540,
            stdout=subprocess.DEVNULL,
        )
        return {"owned": True, "image_id": inspect(image)["Id"]}
    if task["action"] != "release":
        raise ValueError("Unknown image operation")
    expected = task["image_id"]
    if (
        not current
        or current["Id"] != expected
        or current.get("RepoTags") != [image]
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", expected)
    ):
        return {"removed": False}
    p = subprocess.run(
        ["docker", "image", "rm", "--no-prune", expected],
        check=False,
        timeout=90,
        capture_output=True,
    )
    return {"removed": p.returncode == 0}


def command(job, patch, *, image_id=None):
    image = job["image"]
    if not re.fullmatch(IMAGE, image):
        raise ValueError("Unexpected benchmark image")
    if image_id is not None:
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
            raise ValueError("Invalid image identity")
        image = image_id
    argv = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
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
    if job.get("probe"):
        if files is not None or "evaluation" in job:
            raise ValueError("Reproduction has a fixed command")
        script += b"""source /opt/miniconda3/bin/activate testbed || exit 43
export PYTHONPATH="/testbed:/testbed/src:/testbed/lib:/testbed/tests"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
exec python -m unittest -v test_tiny_regression._TinyProbe.test_tiny_regression
"""
    elif files is None:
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


def run(job, patch, *, image_id=None):
    args, body = command(job, patch, image_id=image_id)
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


def check_visible(job, patch):
    # Resolve the tag once. Both containers have to use the very same image.
    if not re.fullmatch(IMAGE, job["image"]):
        raise ValueError("Unexpected benchmark image")
    found = inspect(job["image"])
    if not found:
        raise RuntimeError("Missing benchmark image")
    fingerprint = found["Id"]
    result = run(job, patch, image_id=fingerprint)
    result["image_id"] = fingerprint
    if result["rc"] in (1, 2, 4):
        if job.get("baseline_image") == fingerprint:
            result["reuse_baseline"] = True
        else:
            result["baseline"] = run(job, b"", image_id=fingerprint)
    return result


if __name__ == "__main__":
    task = json.loads(Path("job.json").read_text())
    diff = base64.b64decode(task.pop("diff"))
    if task.get("action"):
        result = {**manage(task), "sha": hashlib.sha256(diff).hexdigest()}
    elif task.get("files"):
        result = check_visible(task, diff)
    else:
        result = run(task, diff)
    Path("result.json").write_text(json.dumps(result))
