# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Isolated visible-test checks for the Verified runner only."""

import base64
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from agent import Proxy
from benchmarks import commit, git
from benchmarks.runner import drop_copy
from bridge import TinyError, executable
from edit_checks import Result
from edit_flow import call
from timing import trace_time


class VerifiedProxy(Proxy):
    """Hold effort and route fixed without changing the regular Tiny session."""

    def request(self, path, body=None):
        if path == "chat/completions" and body:
            body = {**body, "reasoning_effort": "medium"}
        result = super().request(path, body)
        if path == "chat/completions" and result.get("model") != self.model:
            raise TinyError("Benchmark model mismatch")
        return result


def execute(job, patch, node):
    with tempfile.TemporaryDirectory(prefix="tiny-check-") as tmp:
        base = Path(tmp).resolve()
        shutil.copyfile(Path(__file__).with_name("worker.py"), base / "worker.py")
        (base / "job.json").write_text(
            json.dumps({**job, "diff": base64.b64encode(patch).decode()})
        )
        git(base, "init", "-q", "-b", "main")
        commit(base, "Isolated check")
        exe, env = executable(base, "prod-code")
        cmd = [
            exe,
            "exec",
            *(["--pin-node", node] if node else []),
            "--timeout-secs",
            "660",
            "--",
            "python3",
            "-IB",
            "worker.py",
        ]
        try:
            p = subprocess.run(
                cmd,
                cwd=base,
                env=env,
                timeout=720,
                capture_output=True,
                check=False,
                stdin=subprocess.DEVNULL,
            )
            if p.returncode or not (base / "result.json").is_file():
                raise TinyError("Isolated benchmark worker failed")
            result = json.loads((base / "result.json").read_text())
            if result["sha"] != hashlib.sha256(patch).hexdigest():
                raise TinyError("Benchmark patch receipt mismatch")
            return result
        finally:
            drop_copy(base)


def logs(result):
    return gzip.decompress(base64.b64decode(result["log"])).decode(errors="replace")


def choose(root, changes, plan, filter_name):
    """Use only the current checkout, the user's request and the native test plan."""
    available = set(git(root, "ls-files", "-z").decode().strip("\0").split("\0"))

    def visible(s):
        return (
            s in available
            and re.fullmatch(r"\w[\w/.-]*\.py", s)
            and (Path(s).name.startswith("test") or Path(s).stem.endswith("_test"))
            and (root / s).resolve() == root / s
            and (root / s).is_file()
        )

    tests = sorted(s for s in available if visible(s))
    selected = []
    for c in plan.get("checks", []):
        for item in c.get("tests") or c.get("targets") or []:
            name = str(Path(c.get("project") or ".") / item)
            if name in tests:
                selected.append(name)
    if filter_name:
        word = re.split(r"\W+", filter_name)[-1]
        if word and word.isidentifier():
            named = [
                s
                for s in tests
                if Path(s).stem == word
                or word.encode() in (root / s).read_bytes()[:512000]
            ]
            selected = named + selected
    if not selected:
        stems = {Path(c["path"]).stem.strip("_") for c in changes}
        selected = [
            s
            for s in tests
            if Path(s).stem.removeprefix("test_").removesuffix("_test") in stems
        ]
    if not selected and len(tests) == 1:
        selected = tests
    return list(dict.fromkeys(selected))[:3]


def verdict(result, files):
    detail = "visible tests " + ", ".join(files)
    if result["rc"] not in (0, 1):
        return Result("unverified", f"Visible test runner exit {result['rc']}")
    text = logs(result)
    counts = re.findall(r"\b(\d+) passed\b", text)
    if result["rc"] == 0 and counts and int(counts[-1]) > 0:
        return Result("passed", f"{detail} ({counts[-1]} passed)")
    if result["rc"] == 1 and "baseline" in result:
        old = result["baseline"]

        def failures(log):
            return set(re.findall(r"^FAILED ([^\n]+?)(?: - |$)", log, re.MULTILINE))

        if old["rc"] in (0, 1):
            new = failures(text) - failures(logs(old))
            if new:
                return Result(
                    "failed",
                    "Visible tests newly failed: " + " ".join(sorted(new)[:3])[:320],
                    True,
                )
            if old["rc"] == 1:
                return Result(
                    "unverified",
                    "Failure on HEAD or incomplete comparison in " + detail,
                )
    return Result("unverified", "No confirmed passes in " + detail)


def visible(code, changes, patch, name):
    """The identity and runner are set outside the model and outside the checkout."""
    config = json.loads(os.environ["TINY_VERIFIED_CASE"])
    if git(code.root, "rev-parse", "HEAD").decode().strip() != config["snapshot"]:
        raise TinyError("Wrong benchmark snapshot")
    try:
        plan = call(
            code,
            "plan_checks",
            {"files": changes, "scope": "affected", "checks": ["test"]},
        )
        files = choose(code.root, changes, plan, name)
        if not files:
            return Result("unverified", "No affected tests in the base checkout")
        print(f"  Visible checks · {len(files)} test files", file=sys.stderr)
        start = time.monotonic()
        try:
            result = execute(
                {"image": config["image"], "files": files}, patch, config["node"]
            )
        finally:
            trace_time("visible_tests", start)
        return verdict(result, files)
    except (OSError, TinyError, subprocess.SubprocessError, ValueError):
        return Result("unverified", "Isolated benchmark worker failed")
