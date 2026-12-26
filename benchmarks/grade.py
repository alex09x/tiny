# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Independent scoring. Candidate paths are checked before the hidden checks arrive."""

import ast
import json
import re
import subprocess
from html.parser import HTMLParser
from types import SimpleNamespace

from check_route import permitted

from . import ROOT, apply_patch, git


def verdict(passed, total, why=""):
    return {
        "status": "pass" if total and passed == total else "fail",
        "passed": passed,
        "checks": total,
        "detail": why[:250],
    }


def error(detail):
    return {"status": "error", "passed": 0, "checks": 0, "detail": detail[:250]}


def remote(root, *args, node=None):
    pin = ["--pin-node", node] if node else []
    return subprocess.run(
        ["prod-code", "exec", *pin, "--timeout-secs", "600", "--no-pull", "--", *args],
        check=False,
        cwd=root,
        capture_output=True,
        timeout=640,
        text=True,
        errors="replace",
    )


def rust(root, task):
    if "hidden" in task:
        path = root / "crates/prod-code-mcp/src/verify/tests/plan.rs"
        with path.open("a") as f:
            f.write(task["hidden"])
    p = remote(
        root,
        "mitts",
        "test",
        "--locked",
        "-p",
        "prod-code-mcp",
        "--lib",
        "--",
        task["filter"],
    )
    log = p.stdout + p.stderr
    m = re.search(r"test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed;", log)
    if not m:
        compiler = re.search(r"error\[E\d+\]", log)
        return (
            verdict(0, 1, "compile " + compiler[0])
            if compiler
            else error("Rust verification did not finish")
        )
    ok, fail = map(int, m.groups())
    if ok + fail != task["checks"]:
        return error("unexpected Rust test count")
    if p.returncode and not fail:
        return error("verifier refused this run")
    return verdict(ok, ok + fail, "Rust regression" if fail else "")


def alternatives(root):
    try:
        status = json.loads(
            subprocess.check_output(
                ["prod-code", "status", "--json"],
                cwd=root,
                timeout=10,
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
        return permitted(SimpleNamespace(root=root, exclude=None), {status["remote"]})
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return []


def workers(root):
    yield None
    yield from alternatives(root)


def sandboxed(root, group, files):
    for node in workers(root):
        p = remote(
            root, "python3", "-I", "-B", "judge_tiny.py", group, *files, node=node
        )
        line = next(
            (s for s in p.stdout.splitlines() if s.startswith("TINY_SCORE ")), None
        )
        if p.returncode or not line:
            return {"error": "build node did not return a score"}
        data = json.loads(line[11:])
        if data != {"not_started": "missing_bwrap"}:
            return data
    return {"error": "missing Bubblewrap on permitted workers"}


def executable(root, task):
    files = list(task.get("tests", []))
    if "hidden" in task:
        files.append("tests/test_hidden.py")
        (root / files[-1]).write_text(task["hidden"])
    # Linux runner, using the standard library and a networkless container.
    (root / "judge_tiny.py").write_bytes((ROOT / "node.py").read_bytes())
    git(root, "add", "-f", "judge_tiny.py", *files)
    data = sandboxed(root, task["group"], files)
    if "error" in data:
        return error(data["error"])
    fail = data["failed"]
    if data["checks"] != task["checks"]:
        if fail:
            return verdict(0, task["checks"], str(fail[0]))
        return error("unexpected number of tests")
    return verdict(data["checks"] - len(fail), data["checks"], ", ".join(fail))


class Page(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.buttons = []
        self.text = []
        self.label = ""
        self.safe = True
        self.feed(body)
        self.close()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "button":
            self.buttons.append(values.get("type"))
        if tag == "section" and "results" in values.get("class", "").split():
            self.label = values.get("aria-label")
        if tag in ("script", "style") or any(
            a.startswith("on") or a == "style" for a in values
        ):
            self.safe = False

    def handle_data(self, data):
        self.text.extend(data.split())


def grade(root, task, output):
    if "expected" in task:
        try:
            value = json.loads(output)
            correct = json.dumps(value, sort_keys=True) == json.dumps(
                task["expected"], sort_keys=True
            )
        except (ValueError, UnicodeError):
            correct = False
        return verdict(int(correct), 1, "" if correct else "wrong answer or JSON")
    if problem := apply_patch(root, task, output):
        return verdict(0, task["checks"], problem)
    if task["group"] == "prod-code":
        return rust(root, task)
    if task["group"] == "repair":
        name = task["allow"][0]
        try:
            before = ast.parse(git(root, "show", "HEAD:" + name))
            after = ast.parse((root / name).read_bytes())
            value = after.body[-1].body[-1]
            before.body[-1].body[-1] = value
            if not isinstance(value, ast.Return) or ast.dump(before) != ast.dump(after):
                return verdict(0, task["checks"], "outside return expression")
        except (SyntaxError, IndexError, AttributeError, FileNotFoundError):
            return verdict(0, task["checks"], "invalid implementation")
    if task["group"] != "web":
        return executable(root, task)
    if not (root / task["allow"][0]).is_file():
        return verdict(0, task["checks"], "missing page or stylesheet")
    if task["allow"] == ["index.html"]:
        page = Page((root / "index.html").read_text())
        checks = {
            "preserved text": page.text
            == Page(git(root, "show", "HEAD:index.html").decode()).text,
            "button types": page.buttons == ["button", "button"],
            "accessible name": page.label == "Verification results",
            "no inline code": page.safe,
        }
    else:
        from .visual import layout

        checks = layout(root)
    missed = [k for k, ok in checks.items() if not ok]
    return verdict(len(checks) - len(missed), len(checks), ", ".join(missed))
