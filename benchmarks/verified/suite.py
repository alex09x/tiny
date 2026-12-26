# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Run one pinned SWE-bench Verified round. Keep grading inputs outside agent checkouts."""

import concurrent.futures
import fcntl
import hashlib
import json
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from agent import supported
from benchmarks import HOME, commit, git
from benchmarks.runner import candidate, drop_copy
from bridge import TinyError

from .checks import execute, logs, missing_module
from .history import show, summarize
from .recovery import submit
from .review import achieved, completed, review, show_cost
from .rounds import DIGEST, STATE, reserve, save

SUFFIX = (
    "\n\nFix the reported behavior in production code. Keep existing tests unchanged. "
    "In propose use intent=fix. Include repro.source with one standalone Python function "
    "def test_tiny_regression(): using real behavior and assert with useful failure messages. "
    "Only imports and this function, no fixtures or decorators. Catch an unexpected exception and turn it into an assertion. "
    "Cover the example and related cases. The host runs it separately on HEAD and your patch. "
    "Use test to name an existing related test file. No network, external solutions, commits, pushes or delegation. "
    "An independent grader runs after you finish."
)


def dataset(path):
    import duckdb

    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != DIGEST:
        raise TinyError(
            "Missing or unrecognized Verified.parquet. See benchmarks/README.md."
        )
    columns = "instance_id,repo,base_commit,image,problem_statement,eval_script,log_parser,FAIL_TO_PASS,PASS_TO_PASS"
    data = duckdb.execute(
        f"SELECT {columns} FROM read_parquet(?) ORDER BY instance_id", [str(path)]
    ).fetchall()
    return {r[0]: dict(zip(columns.split(","), r, strict=True)) for r in data}


def extract(task, folder):
    repo, sha = task["repo"], task["base_commit"]
    url = f"https://codeload.github.com/{repo}/tar.gz/{sha}"
    with tempfile.TemporaryFile() as tmp:
        with urllib.request.urlopen(url, timeout=90) as reply:
            tmp.write(reply.read(180_000_000))
        tmp.seek(0)
        with tarfile.open(fileobj=tmp, mode="r:gz") as bundle:
            bundle.extractall(folder, filter="data")
    (src,) = folder.iterdir()
    if not src.name.endswith(sha) or not src.is_dir() or (src / ".git").exists():
        raise TinyError("Unexpected project archive")
    root = folder / "project"
    src.rename(root)
    git(root, "init", "-q", "-b", "main")
    commit(root, "Benchmark snapshot")
    return root


def grade(task, patch, node):
    from swebench.harness.log_parsers import PARSER_REGISTRY

    receipt = execute(
        {"image": task["image"], "evaluation": task["eval_script"]}, patch, node
    )
    log = logs(receipt)
    intro = ">>>>> Start Test Output"
    end = ">>>>> End Test Output"
    if "Applied patch" not in log or intro not in log or end not in log:
        raise TinyError("No complete test report from image")
    body = log.split(intro, 1)[1].split(end, 1)[0]
    parsed = PARSER_REGISTRY[task["log_parser"]](body, None)
    targets = set(task["FAIL_TO_PASS"] + task["PASS_TO_PASS"])
    if not targets.intersection(parsed) and (module := missing_module(body)):
        stage = "Candidate" if patch else "Baseline"
        raise TinyError(stage + " grade missing module: " + module)
    if patch and not parsed:
        raise TinyError("No tests found in grade")
    result = measure(task, parsed)
    if not patch and not parsed:
        # A crash before collection must not prevent grading the submitted patch.
        result["no_test_report"] = True
    result["sha"] = receipt["sha"]
    result["network_error_seen"] = any(
        x in body
        for x in (
            "Network is unreachable",
            "NameResolutionError",
            "Failed to establish a new connection",
            "Temporary failure in name resolution",
        )
    )
    return result


def measure(task, parsed):
    passed = {"PASSED", "XFAIL"}

    def missing(field):
        return [x for x in task[field] if parsed.get(x) not in passed]

    bugs = missing("FAIL_TO_PASS")
    guards = missing("PASS_TO_PASS")
    # Some frozen node IDs stop at the first space of a parameter. Report
    # possible matches separately. Never reinterpret a failure as a pass.
    hints = {}
    for node_id in bugs + guards:
        if node_id in parsed or node_id.count("[") <= node_id.count("]"):
            continue
        candidates = [
            k for k in parsed if k.startswith(node_id + " ") and k.endswith("]")
        ]
        if len(candidates) == 1 and parsed[candidates[0]] in passed:
            hints[node_id] = candidates[0]
    return {
        "missing_fixes": bugs,
        "missing_regressions": guards,
        "possible_truncations": hints,
        "fixes": len(task["FAIL_TO_PASS"]),
        "regressions": len(task["PASS_TO_PASS"]),
    }


def verdict(base, result):
    if base.get("no_test_report") or not base["missing_fixes"]:
        return "invalid_base"
    if not result["missing_fixes"] and not result["missing_regressions"]:
        return "pass"
    return "fail"


def solve(task, model, steps, node):
    with tempfile.TemporaryDirectory(prefix="tiny-verified-") as folder:
        root = extract(task, Path(folder))
        try:
            head = git(root, "rev-parse", "HEAD").decode().strip()
            visible = {"snapshot": head, "image": task["image"], "node": node}
            start = time.monotonic()
            output, stats = candidate(
                {"question": task["problem_statement"] + SUFFIX, "verified": visible},
                root,
                model,
                steps,
            )
            stats["seconds"] = round(time.monotonic() - start, 3)
            if (
                git(root, "status", "--porcelain")
                or git(root, "rev-parse", "HEAD").decode().strip() != head
            ):
                raise TinyError("Checkout changed")
            return output, stats
        finally:
            drop_copy(root)


def attempt(item, *, steps, node, folder, details, replay):
    task_id, model, index = item
    image = details[task_id]["image"]
    with (STATE / (task_id + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            receipt = execute({"action": "prepare", "image": image}, b"", node)
        except (TinyError, OSError, ValueError, subprocess.SubprocessError):
            row = {
                "instance_id": task_id,
                "model": model,
                "status": "error",
                "error": "image_prepare",
            }
            save(folder / f"{index:03d}-{task_id}.json", row)
            print(model, task_id, "image preparation failed", file=sys.stderr)
            return row
        try:
            row = submit(item, steps, node, folder, details, replay, run_one)
        finally:
            if receipt["owned"]:
                try:
                    result = execute(
                        {
                            "action": "release",
                            "image": image,
                            "image_id": receipt["image_id"],
                        },
                        b"",
                        node,
                    )
                    removed = result["removed"]
                except (TinyError, OSError, ValueError, subprocess.SubprocessError):
                    removed = False
                if not removed:
                    print("Image retained on worker:", image, file=sys.stderr)
        row["image_id"] = receipt["image_id"]
        row["image_cache"] = (
            "existing" if not receipt["owned"] else "removed" if removed else "retained"
        )
        save(folder / f"{index:03d}-{task_id}.json", row)
        return row


def run_one(item, *, steps, node, folder, details, replay):
    task_id, model, index = item
    task = details[task_id]
    dest = folder / f"{index:03d}-{task_id}"
    row = {"instance_id": task_id, "model": model, "status": "error"}
    try:
        if replay:
            output = (replay / (task_id + ".diff")).read_bytes()
        else:
            output, metrics = solve(task, model, steps, node)
            row["metrics"] = metrics
        if not output:
            row["status"] = "no_patch"
        else:
            dest.with_suffix(".diff").write_bytes(output)
            save(dest.with_suffix(".json"), {**row, "status": "grading"})
            then = time.monotonic()
            base = grade(task, b"", node)
            row["baseline"] = base
            result = grade(task, output, node)
            row.update(
                grade=result,
                status=verdict(base, result),
                grade_seconds=round(time.monotonic() - then, 3),
            )
            if not base.get("no_test_report"):
                row["new_failures"] = sorted(
                    test
                    for key in ("missing_fixes", "missing_regressions")
                    for test in set(result[key]) - set(base[key])
                )
    except (
        OSError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
        TinyError,
        tarfile.TarError,
    ) as e:
        row["error"] = type(e).__name__
        if isinstance(e, TinyError):
            row["reason"] = str(e)[:120]
    if not replay:
        row["achieved"] = achieved(row)
    save(dest.with_suffix(".json"), row)
    print(
        model,
        task_id,
        row["status"],
        "confirmed"
        if row.get("achieved")
        else "local=" + row.get("metrics", {}).get("stop", "unknown"),
        row.get("metrics", {}).get("seconds"),
        file=sys.stderr,
        flush=True,
    )
    return row


def run(args):
    details = dataset(args.dataset or STATE / "Verified.parquet")
    fields = ("instance_id", "repo", "base_commit", "image")
    catalog = [{k: t[k] for k in fields} for t in details.values()]
    if args.history:
        report = summarize(catalog)
        if args.json:
            print(json.dumps(report))
        else:
            show(report)
        return
    if (
        args.case
        or args.compare
        or (args.round and (args.seed is not None or args.sample is not None))
    ):
        raise TinyError(
            "Use --round to repeat an existing selection, or --sample and --seed for a new one"
        )
    if args.replay and (not args.round or args.model or args.repeat != 1):
        raise TinyError("Replay requires a frozen --round and one set of patches")
    if args.replay and not args.replay.is_dir():
        raise TinyError("Choose an existing directory of patches")
    models = ["replay"] if args.replay else args.model or ["claude-opus-5-6"]
    if not args.replay and not all(supported(m) for m in models):
        raise TinyError("Unsupported model")
    if args.export and args.export.exists():
        raise TinyError("Choose a fresh export folder")
    if not args.list and not args.export:
        import swebench.harness.log_parsers  # noqa: F401
    worker = args.worker
    if not worker and (STATE / "worker").is_file():
        worker = (STATE / "worker").read_text().strip()
    if not worker and not (args.list or args.export):
        raise TinyError(
            "Choose a Docker worker with --worker to keep the whole trial on one node"
        )
    manifest = reserve(
        catalog,
        10 if args.sample is None else args.sample,
        args.seed,
        round_id=args.round,
        preview=args.list,
    )
    batch = manifest["round"]
    print(f"Verified round {batch} · {len(manifest['tasks'])} tasks", file=sys.stderr)
    if args.list:
        if args.json:
            print(json.dumps(manifest))
            return
        for t in manifest["tasks"]:
            print(t["instance_id"])
        return
    if args.export:
        save(args.export / "manifest.json", manifest)
        for t in manifest["tasks"]:
            tid = t["instance_id"]
            folder = args.export / tid
            folder.mkdir()
            extract(t, folder)
            (folder / "question.txt").write_text(
                details[tid]["problem_statement"] + SUFFIX
            )
        return
    try:
        revision = git(HOME, "rev-parse", "HEAD").decode().strip()
    except subprocess.SubprocessError:
        revision = "unknown"
    if revision != "unknown" and git(HOME, "status", "--porcelain"):
        revision += "-dirty"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    folder = STATE / "rounds" / batch / "runs" / stamp
    folder.mkdir(parents=True, mode=0o700)
    steps = args.steps or 12
    report = {
        "round": batch,
        "revision": revision,
        "steps": steps,
        "models": models,
        "verification": "replay" if args.replay else "regression-v2",
        "repeat": args.repeat,
        "started": stamp,
        "effort": "medium",
        "prompt_sha256": hashlib.sha256(SUFFIX.encode()).hexdigest(),
    }
    save(folder / "run.json", report)
    jobs = []
    for i in range(args.repeat):
        for j, t in enumerate(manifest["tasks"]):
            off = (i + j) % len(models)
            for model in models[off:] + models[:off]:
                jobs.append((t["instance_id"], model, len(jobs)))

    def work(item):
        return attempt(
            item,
            steps=steps,
            node=worker,
            folder=folder,
            details=details,
            replay=args.replay,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        report["results"] = list(pool.map(work, jobs))
    report["review"] = review(report["results"])
    save(folder / "review.json", report["review"])
    save(folder / "run.json", report)
    print(json.dumps(report) if args.json else str(folder / "run.json"))
    if not args.replay and not args.json:
        show_cost(report["review"])
    states = {
        row["status"] if args.replay else completed(row) for row in report["results"]
    }
    if states != {"pass"}:
        raise SystemExit(2 if states & {"error", "invalid_base"} else 1)
