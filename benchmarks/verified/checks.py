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


def named_files(root, tests, selector):
    """Resolve a path or test declaration. Never use a substring of the selector."""
    selected = selector.strip().partition("[")[0]
    prefix = selected.partition(":")[0].removeprefix("./")
    if prefix in tests:
        return [prefix]
    if prefix.endswith(".py"):
        return [s for s in tests if s.endswith("/" + prefix)]
    word = re.split(r"::|\.", selected)[-1]
    if not word.isidentifier():
        return []
    modules = [s for s in tests if Path(s).stem == word]
    if modules:
        return modules
    marker = re.compile(
        rb"^[ \t]*(?:async\s+def|def|class)\s+"
        + re.escape(word.encode())
        + rb"\s*[(\[:]",
        re.MULTILINE,
    )
    matches = []
    for path in tests:
        with (root / path).open("rb") as f:
            if marker.search(f.read(512000)):
                matches.append(path)
    return matches


def choose(root, changes, plan, filter_name):
    """Use only the current checkout, the user's request and the native test plan."""
    available = set(git(root, "ls-files", "-z").decode().strip("\0").split("\0"))

    def visible(s):
        return (
            s in available
            and re.fullmatch(r"\w[\w/.-]*\.py", s)
            and (
                Path(s).name.startswith(("test", "unittest_"))
                or Path(s).stem.endswith("_test")
            )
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
        named = named_files(root, tests, filter_name)
        selected = named[:1] + selected + named[1:]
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


def missing_module(text):
    match = re.search(
        r"ModuleNotFoundError: No module named ['\"]([A-Za-z_][\w.]{0,110})['\"]", text
    )
    return match[1] if match else None


def failures(text):
    # pytest summary lines and the verbose bin/test format used by SymPy.
    names = set(re.findall(r"^FAILED ([^\n]+?)(?: - |$)", text, re.MULTILINE))
    detailed = set(
        re.findall(r"^_+\s+([\w./-]+\.py:test_\w+)\s+_+$", text, re.MULTILINE)
    )
    short = set(re.findall(r"^(test_\w+)\s+[FE]\s*$", text, re.MULTILINE))
    return names | detailed | (short - {key.split(":")[-1] for key in detailed})


def visible_text(result):
    # Some project configurations force ANSI colors even when stdout is a pipe.
    # Keep the original receipt intact for the independent grading parser.
    return re.sub(r"\x1b\[[0-9;:]*m", "", logs(result))


def verdict(result, files):
    detail = "visible tests " + ", ".join(files)
    text = visible_text(result)
    if result["rc"] and (module := missing_module(text)):
        before = result.get("baseline")
        if (
            before
            and before["rc"] == 0
            and re.search(r"\b[1-9]\d* passed\b", visible_text(before))
        ):
            return Result(
                "failed",
                f"New import failure: {module}. Use dependencies available in this checkout.",
                True,
            )
        return Result(
            "unverified", f"Missing module: {module}. Cannot verify visible tests."
        )
    if result["rc"] not in (0, 1):
        return Result("unverified", f"Visible test runner exit {result['rc']}")
    counts = re.findall(r"\b(\d+) passed\b", text)
    if result["rc"] == 0 and counts and int(counts[-1]) > 0:
        return Result("passed", f"{detail} ({counts[-1]} passed)")
    if result["rc"] == 1 and "baseline" in result:
        old = result["baseline"]

        if old["rc"] in (0, 1):
            current, previous = failures(text), failures(visible_text(old))
            # A truncated summary may retain only the bare SymPy function.
            # Do not classify a change in log detail as a new failure.
            short = {name.split(":")[-1] for name in previous if ".py:test_" in name}
            new = {
                test
                for test in current - previous - short
                if ".py:test_" not in test or test.split(":")[-1] not in previous
            }
            if new:
                return Result(
                    "failed",
                    "Visible tests newly failed: " + " ".join(sorted(new)[:3])[:320],
                    True,
                )
            if old["rc"] == 1 and current and current == previous:
                return Result("unverified", "Same failing tests on HEAD. " + detail)
            if old["rc"] == 1:
                return Result(
                    "unverified",
                    "Failure on HEAD or incomplete comparison in " + detail,
                )
    return Result("unverified", "No confirmed passes in " + detail)


def check_files(config, files, patch, baselines):
    """Reuse only the unmodified side of a comparison within this question."""
    key = (config["node"], config["snapshot"], config["image"], tuple(files))
    prior = baselines.get(key) if baselines is not None else None
    job = {"image": config["image"], "files": files}
    if prior:
        job["baseline_image"] = prior[0]
    result = execute(job, patch, config["node"])
    if result.get("reuse_baseline"):
        if not prior or result.get("image_id") != prior[0]:
            raise TinyError("Mismatched baseline receipt")
        result["baseline"] = prior[1]
        print("  Reused HEAD comparison", file=sys.stderr)
    elif baselines is not None and "baseline" in result:
        base = result["baseline"]
        if base["rc"] in (0, 1) and len(base["log"]) <= 1_000_000:
            baselines[key] = (result["image_id"], base)
    return result


def visible(code, changes, patch, name, *, required=None, baselines=None):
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
        if required is not None:
            files = list(dict.fromkeys([*required, *files]))[:3]
        if not files:
            return Result("unverified", "No affected tests in the base checkout")
        print(f"  Visible checks · {len(files)} test files", file=sys.stderr)
        start = time.monotonic()
        try:
            result = check_files(config, files, patch, baselines)
        finally:
            trace_time("visible_tests", start)
        report = verdict(result, files)
        if required is not None and report.status == "failed":
            required[:] = files
        return report
    except (OSError, TinyError, subprocess.SubprocessError, ValueError):
        return Result("unverified", "Isolated benchmark worker failed")
