# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Run the installed checkout's real CLI on disposable, frozen repositories."""

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from agent import DEFAULT_MODEL, supported
from bridge import TinyError

from . import HOME, ROOT, cases, checkout, digest, git
from .grade import error, grade


def usage(log):
    values = re.findall(
        r"^Tokens · in ([\d,]+) · out ([\d,]+) · total ([\d,]+)", log, re.MULTILINE
    )
    counts = re.findall(
        r"^  (\d+) model turns · (\d+) (?:run|tool) calls · (\d+) operations",
        log,
        re.MULTILINE,
    )
    cache = re.findall(r"^  cached reads ([\d,]+)", log, re.MULTILINE)
    if not values or len(counts) != len(values) or len(cache) != len(values):
        return {}

    def number(xs):
        return sum(int(x.replace(",", "")) for x in xs)

    inp, out, total = (number(x[i] for x in values) for i in range(3))
    turns, tools, ops = (number(x[i] for x in counts) for i in range(3))
    cached = number(cache)
    if inp + out != total or cached > inp:
        return {}
    phases = re.findall(
        r"^Time · initial reads ([\d.]+)s · model ([\d.]+)s · tools ([\d.]+)s",
        log,
        re.MULTILINE,
    )
    times = (
        {
            name: round(sum(float(r[i]) for r in phases), 3)
            for i, name in enumerate(
                ("initial_seconds", "model_seconds", "tools_seconds")
            )
        }
        if len(phases) == len(values)
        else {}
    )
    return dict(
        **times,
        input=inp,
        output=out,
        tokens=total,
        cached=cached,
        new_input=inp - cached,
        turns=turns,
        tool_calls=tools,
        operations=ops,
        retries=max(
            len(values) - 1,
            number(re.findall(r" · (\d+) proposals$", log, re.MULTILINE)) - 1,
        ),
    )


def candidate(task, root, model, steps):
    command = "ask" if "expected" in task else "edit"
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(HOME / "tiny"),
            "--repo",
            str(root),
            command,
            "--model",
            model,
            "--steps",
            str(steps),
            "--no-save",
            "--tokens",
            task["question"],
        ],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=480,
        check=False,
    )
    log = proc.stderr.decode(errors="replace")
    measurements = usage(log)
    measurements["exit"] = proc.returncode
    measurements["internal"] = next(
        iter(re.findall(r"^  Tests · (\w+)", log, re.MULTILINE)[-1:]), None
    )
    if proc.returncode and not proc.stdout:
        reason = re.search(
            r"HTTP [45]\d\d|MCP timeout|No edits proposed|Analyzer errors|No such project path|Expected JSON with edits|preview:|Incomplete model response",
            log,
        )
        measurements["stop"] = reason[0] if reason else "CLI error"
    return proc.stdout, measurements


def trial(task, repo, model, steps, attempt, replay):
    row = {"id": task["id"], "group": task["group"], "model": model, "attempt": attempt}
    try:
        with tempfile.TemporaryDirectory(prefix="tiny-case-") as tmp:
            root = Path(tmp) / "project"
            checkout(root, task, repo)
            row["snapshot"] = git(root, "rev-parse", "HEAD").decode().strip()
            if replay:
                extension = "answer" if "expected" in task else "diff"
                result = replay / (task["id"] + "." + extension)
                if not result.is_file():
                    return row | error("missing candidate file")
                output = result.read_bytes()
            else:
                start = time.monotonic()
                output, stats = candidate(task, root, model, steps)
                row.update(stats, seconds=round(time.monotonic() - start, 3))
                if row.get("stop"):
                    if row["stop"] in {
                        "No edits proposed",
                        "Analyzer errors",
                        "Expected JSON with edits",
                        "preview:",
                        "Incomplete model response",
                    }:
                        return row | {
                            "status": "fail",
                            "passed": 0,
                            "checks": task["checks"],
                            "detail": row["stop"],
                        }
                    return row | error(row["stop"])
                if "tokens" not in row:
                    return row | error("incomplete usage")
            row["output_sha256"] = hashlib.sha256(output).hexdigest()
            start = time.monotonic()
            verdict = grade(root, task, output)
            row["grade_seconds"] = round(time.monotonic() - start, 3)
            return row | verdict
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return row | error(type(exc).__name__)


def contract(tasks, steps, repeat):
    scorer = hashlib.sha256()
    for name in ("__init__.py", "grade.py", "node.py", "visual.py"):
        scorer.update((ROOT / name).read_bytes())
    return {
        "version": 1,
        "data": digest(),
        "grader": scorer.hexdigest(),
        "ids": [c["id"] for c in tasks],
        "steps": steps,
        "repeat": repeat,
    }


def export(tasks, repo, target, info):
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = []
    for task in tasks:
        checkout(target / task["id"], task, repo)
        manifest.append(
            {
                "id": task["id"],
                "question": task["question"],
                "output": "answer" if "expected" in task else "diff",
            }
        )
    (target / "tasks.json").write_text(
        json.dumps({"contract": info, "tasks": manifest}, indent=2)
    )


def run(args):
    from .report import compare, finish

    tasks = cases(args.suite, args.case)
    steps = args.steps or (8 if args.suite == "bugs" else 6)
    info = contract(tasks, steps, args.repeat)
    if args.list:
        for task in tasks:
            print(f"{task['id']:4} {task['group']:10} {task['question']}")
        return
    if args.export:
        export(tasks, args.repo.resolve(), args.export, info)
        return
    if args.replay and (args.model or args.repeat != 1 or args.compare):
        raise TinyError("Replay grades one set of answers without model timing")
    models = args.model or [DEFAULT_MODEL]
    if len(set(models)) != len(models) or not all(supported(m) for m in models):
        raise TinyError("Choose distinct pinned models from tiny models")
    if args.replay:
        models = ["replay"]
    baseline = compare(args.compare, info, models)
    started = datetime.now(timezone.utc).isoformat()
    try:
        rev = git(HOME, "rev-parse", "HEAD").decode().strip()
        if git(HOME, "status", "--porcelain"):
            rev += "-dirty"
    except subprocess.CalledProcessError:
        rev = None
    version = subprocess.check_output(
        ["prod-code", "--version"], text=True, timeout=10
    ).strip()
    rows = []
    for attempt in range(1, args.repeat + 1):
        for i, task in enumerate(tasks):
            offset = (i + attempt - 1) % len(models)
            for model in models[offset:] + models[:offset]:
                row = trial(
                    task, args.repo.resolve(), model, steps, attempt, args.replay
                )
                rows.append(row)
                print(
                    f"{model} {task['id']} #{attempt} {row['status']} "
                    f"{row['passed']}/{row['checks']} {row.get('tokens', '-')} tokens "
                    f"{row.get('seconds', '-')}s {row['detail']}",
                    file=sys.stderr,
                    flush=True,
                )
    report = {
        "suite": args.suite,
        "contract": info,
        "revision": rev,
        "prod_code": version,
        "started": started,
        "models": models,
        "results": rows,
    }
    finish(report, baseline, args)
    if any(x["status"] == "error" for x in rows):
        raise SystemExit(2)
    if any(x["status"] == "fail" for x in rows):
        raise SystemExit(1)
