# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Run the installed checkout's real CLI on disposable, frozen repositories."""

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from agent import DEFAULT_MODEL, supported
from bench import sample
from bridge import TinyError, executable
from timing import BUCKETS

from . import HOME, ROOT, cases, checkout, digest, git
from .grade import error, grade
from .timeline import interrupted, timeline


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


def diagnostics(log):
    """Capture bounded host diagnostics, never raw project output."""
    buckets = {}
    for name, ms in re.findall(
        r"^Tiny timing · (\w+) · (\d{1,9}) ms$", log, re.MULTILINE
    ):
        if name in BUCKETS:
            item = buckets.setdefault(name, {"calls": 0, "total_ms": 0, "max_ms": 0})
            item["calls"] += 1
            item["total_ms"] += int(ms)
            item["max_ms"] = max(item["max_ms"], int(ms))
    rows = re.findall(
        r"^  Tests · (passed|failed|unverified)(?: · (.*))?$", log, re.MULTILINE
    )
    state, detail = rows[-1] if rows else (None, "")
    excerpt = re.search(
        r"^  Initial context · prod-code · ([\d,]+) chars$", log, re.MULTILINE
    )
    info = {
        "internal": state,
        "initial_chars": int(excerpt[1].replace(",", "")) if excerpt else 0,
        "operation_times": buckets,
        "verification_requests": buckets.get("verify_changed", {}).get("calls", 0),
    }
    proof = re.findall(
        r"^  Fix result · (verified|budget|unchanged|blocked|incomplete) · (none|red|green|not_reproduced|unverified) · (\d+) attempts$",
        log,
        re.MULTILINE,
    )
    if proof:
        stop, state_of_probe, attempts = proof[-1]
        info.update(stop=stop, reproduction=state_of_probe, proposals=int(attempts))
        info["repeated_fixes_skipped"] = log.splitlines().count(
            "  Repeated fix · skipped without running checks"
        )
        info["deferred_checks"] = log.splitlines().count(
            "  Project checks deferred · regression still fails"
        )
    info["transport_retries"] = log.splitlines().count(
        "  Model retry · no complete reply"
    )
    visible = re.findall(r"^  Visible checks · (\d+) test files$", log, re.MULTILINE)
    if visible:
        info["baseline_reuses"] = log.splitlines().count("  Reused HEAD comparison")
        info["visible_checks"] = len(visible)
        info["visible_files"] = int(visible[-1])
        count = re.search(r"\((\d+) passed\)", detail or "")
        if count:
            info["visible_passed"] = int(count[1])
    if state == "unverified":
        reasons = {
            "Missing module:": "missing_module",
            "Visible test runner exit": "visible_runner_error",
            "Isolated benchmark worker failed": "visible_worker_error",
            "No confirmed passes": "no_confirmed_tests",
            "Failure on HEAD": "baseline_failure",
            "Package-wide tests require": "package_filter_required",
            "Existing test changed": "existing_test_changed",
            "No affected tests": "no_affected_tests",
            "Refused broad test scope": "broad_scope",
            "Same failing tests on HEAD": "baseline_failure",
            "Cannot establish a matching HEAD": "baseline_unavailable",
            "No test results": "no_results",
            "incomplete coverage": "incomplete_coverage",
            "no confirmed tests": "no_confirmed_tests",
            "tool_unavailable": "tool_unavailable",
            "timed_out": "timed_out",
            "no_tests_matched": "no_tests_matched",
            "no-tests-matched": "no_tests_matched",
            "not_started": "not_started",
            "MCP timeout": "mcp_timeout",
        }
        info["internal_reason"] = next(
            (label for text, label in reasons.items() if text in detail), "unknown"
        )
    info.update(timeline(log))
    return info


def candidate(task, root, model, steps):
    command = "ask" if "expected" in task else "edit"
    env = {**os.environ, "TINY_BENCH_TIMINGS": "1"}
    env.pop("TINY_BENCH_FIX", None)
    if task.get("group") in {"repair", "prod-code"}:
        env["TINY_BENCH_FIX"] = "1"
    env.pop("TINY_VERIFIED_CASE", None)
    if task.get("verified"):
        env["TINY_VERIFIED_CASE"] = json.dumps(task["verified"])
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
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=1200,
        check=False,
    )
    log = proc.stderr.decode(errors="replace")
    measurements = usage(log)
    measurements["exit"] = proc.returncode
    measurements.update(diagnostics(log))
    if proc.returncode and "tokens" not in measurements:
        measurements.update(interrupted(measurements.get("timeline", [])))
    if "turns" in measurements:
        measurements["extra_turns"] = max(0, measurements["turns"] - steps)
    if proc.returncode and not proc.stdout:
        reason = re.search(
            r"HTTP [45]\d\d|MCP timeout|No edits proposed|Analyzer errors|No such project path|Expected JSON with edits|preview:|Incomplete model response|Too many calls in one turn",
            log,
        )
        from .failure import explain

        measurements.update(explain(log, measurements, reason))
    return proc.stdout, measurements


def drop_copy(root):
    """Remove only this trial's node mirror, after local cleanup. Never mask its verdict."""
    try:
        exe, env = executable(HOME, "prod-code", exclude=root)
        result = subprocess.run(
            [exe, "drop", "--path", str(root), "--wait", "30"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=50,
            check=False,
        )
        if result.returncode == 0:
            return
    except (OSError, subprocess.SubprocessError, TinyError):
        pass
    print(
        f"Could not confirm node cleanup. Retry prod-code drop --path {shlex.quote(str(root))}",
        file=sys.stderr,
    )


def trial(task, repo, model, steps, attempt, replay):
    row = {"id": task["id"], "group": task["group"], "model": model, "attempt": attempt}
    try:
        with (
            ExitStack() as cleanup,
            tempfile.TemporaryDirectory(prefix="tiny-case-") as tmp,
        ):
            root = Path(tmp).resolve() / "project"
            cleanup.callback(drop_copy, root)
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
                # A returned patch still needs the independent grader, even when
                # Tiny already reported its own verification outcome.
                if not output and row.get("stop"):
                    if row["stop"] in {
                        "No edits proposed",
                        "Analyzer errors",
                        "Expected JSON with edits",
                        "preview:",
                        "Incomplete model response",
                        "Too many calls in one turn",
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

    tasks = sample(
        cases(args.suite, args.case),
        getattr(args, "sample", None),
        getattr(args, "seed", None),
        key=lambda c: c["id"],
    )
    steps = args.steps or (8 if args.suite == "bugs" else 6)
    info = contract(tasks, steps, args.repeat)
    if getattr(args, "sample", None) is not None:
        info["seed"] = args.seed or 0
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
