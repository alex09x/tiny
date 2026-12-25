# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Frozen inputs, isolated checkouts and path constraints for Tiny Bench."""

import hashlib
import io
import json
import os
import subprocess
import tarfile
from pathlib import Path

from bridge import TinyError

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "v1"
HOME = ROOT.parent
SUITES = ("smoke", "v1", "bugs")


def digest():
    h = hashlib.sha256()
    for name in ("cases.json", "projects.json", "bugs.json"):
        h.update((DATA / name).read_bytes())
    return h.hexdigest()


def cases(suite, selected=()):
    if digest() != (DATA / "sha256").read_text().strip():
        raise TinyError(
            "The v1 case pack changed. Restore the frozen files or publish a new version."
        )
    tasks = json.loads(
        (DATA / ("bugs.json" if suite == "bugs" else "cases.json")).read_text()
    )
    if suite == "smoke":
        tasks = [t for t in tasks if t.get("smoke")]
    if set(selected) - {t["id"] for t in tasks}:
        raise TinyError("Unknown task in this suite. See --list.")
    return [t for t in tasks if not selected or t["id"] in selected]


def git(path, *args, data=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_NO_LAZY_FETCH="1",
        GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
        GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
    )
    return subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        input=data,
        cwd=path,
        env=env,
        capture_output=True,
        check=True,
        timeout=90,
    ).stdout


def commit(path, message):
    git(path, "add", "-f", ".")
    # Large snapshots can trigger a detached repack that races teardown.
    git(
        path,
        "-c",
        "maintenance.auto=false",
        "-c",
        "gc.auto=0",
        "commit",
        "-qm",
        message,
    )


def checkout(path, task, repo):
    path.mkdir(mode=0o700)
    if "commit" in task:
        try:
            data = git(repo, "archive", "--format=tar", task["commit"])
        except subprocess.CalledProcessError:
            raise TinyError(
                "For bugs, pass --repo pointing at a full local clone of alex09x/prod-code."
            ) from None
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            if not hasattr(tarfile, "data_filter"):
                raise TinyError(
                    "The bugs suite requires a Python with tarfile.data_filter"
                )
            archive.extractall(path, filter="data")
        if "lock_patch" in task:
            git(path, "apply", "-", data=task["lock_patch"].encode())
    git(path, "init", "-q", "-b", "bench")
    if "commit" not in task:
        files = json.loads((DATA / "projects.json").read_text())[task["project"]]
        for name, content in files.items():
            dest = path / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(task.get("previous", {}).get(name, content))
        if task["group"] in ("web", "shell"):
            (path / "report.sh").chmod(0o755)
        if task.get("previous"):
            commit(path, "Initial policy")
            for name in task["previous"]:
                (path / name).write_text(files[name])
    commit(path, "Benchmark snapshot")


def apply_patch(path, task, patch):
    """Allow only a patch inside the candidate checkout, never the grading files."""
    if not patch.strip() or len(patch) > 1_000_000:
        return "missing or oversized patch"
    try:
        git(path, "apply", "--index", "--whitespace=nowarn", "-", data=patch)
    except subprocess.CalledProcessError:
        return "patch did not apply"
    names = (
        git(path, "diff", "--cached", "--no-renames", "--name-only", "-z")
        .decode()
        .split("\0")[:-1]
    )
    if not names:
        return "no changes"
    for name in names:
        if not any(
            name == key or (key.endswith("/") and name.startswith(key))
            for key in task["allow"]
        ):
            return "unexpected path"
        file = path / name
        if file.is_symlink() or (file.exists() and not file.is_file()):
            return "not a regular file"
        if "commit" in task and (
            not name.endswith(".rs")
            or "tests" in Path(name).parts
            or file.stem.endswith(("test", "tests"))
        ):
            return "unexpected path"
    return None
