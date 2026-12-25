# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Run a local regression suite with fixed short answers. Never save its conversations."""

import json
import random
import re
import sys
import time
from pathlib import Path

import cache_report
from agent import DEFAULT_MODEL, Proxy, ask, supported
from bridge import TinyError, clean

QUESTION = "Use the tools to verify the answer in this checkout. Return exactly one line: <value> | <repository-relative source path>. No quotes or line numbers. Express numbers in decimal digits without separators. Do not consult tests or benchmark files. If evidence is missing, return ?. "


def configure(commands):
    cli = commands.add_parser(
        "bench", help="score project questions with fixed answers"
    )
    cli.add_argument(
        "--list", action="store_true", help="show questions without model requests"
    )
    cli.add_argument("--case", action="append", default=[], help="case ID, repeatable")
    cli.add_argument(
        "--sample", type=int, help="pick N distinct cases before model runs"
    )
    cli.add_argument("--seed", type=int, help="repeat a sample (default 0)")
    cli.add_argument(
        "--model", action="append", default=[], help="compare pinned models"
    )
    cli.add_argument("--steps", type=int, choices=range(1, 13))
    cli.add_argument(
        "--suite",
        choices=("smoke", "v1", "bugs", "verified"),
        help="run a frozen benchmark instead of the current checkout",
    )
    cli.add_argument("--repeat", type=int, choices=range(1, 11), default=1)
    cli.add_argument("--round", help="reuse a saved Verified round")
    cli.add_argument("--history", action="store_true", help="show Verified coverage")
    cli.add_argument("--dataset", type=Path, help="pinned Verified.parquet")
    cli.add_argument("--worker", help="prod-code worker with Docker for Verified")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--compare", type=Path, metavar="BASELINE.json")
    mode.add_argument(
        "--export",
        type=Path,
        metavar="NEW_DIR",
        help="prepare inputs for other harnesses without a model call",
    )
    mode.add_argument(
        "--replay",
        type=Path,
        metavar="DIR",
        help="score trusted .diff or .answer files without a model call",
    )
    cli.add_argument(
        "--json", action="store_true", help="include replies and per-case numbers"
    )


def sample(cases, count, seed=None, *, key):
    """Choose once, independently of input order, model and repeat count."""
    if count is None:
        if seed is not None:
            raise TinyError("Use --seed with --sample")
        return cases
    if not 1 <= count <= len(cases):
        raise TinyError(f"Choose a sample of 1 to {len(cases)} cases")
    if len({key(c) for c in cases}) != len(cases):
        raise TinyError("Duplicate case ID")
    return random.Random(seed or 0).sample(sorted(cases, key=key), count)


def suite(root):
    if (root / "agent.py").is_file() and (root / "tiny").is_file():
        path = Path(__file__).resolve().parent / "benchmarks" / "tiny.json"
    else:
        folder = Path.home() / ".local" / "share" / "tiny" / "benchmarks"
        path = folder / f"{root.name}.json"
        if not path.is_file():
            raise TinyError("No questions for this checkout. Try --suite smoke.")
    return json.loads(path.read_text(encoding="utf-8"))


def matches(reply, expected, source):
    value, sep, path = reply.strip().replace("`", "").partition("|")
    if not sep:
        return False
    path = re.sub(r":\d+(?:-\d+)?$", "", path.strip().removeprefix("./"))
    return value.strip() == expected and path == source


def trial(model, servers, case, steps):
    key, q, expected, source = case
    stats = {"tokens": 0, "cached": 0, "tools": 0, "turns": 0, "input": 0}
    start = time.monotonic()
    error = None
    answer = ""
    try:
        answer = ask(
            servers,
            Proxy(model),
            QUESTION + q,
            steps,
            lambda _: None,
            stats=stats,
        )
    except (TinyError, OSError, KeyError, TypeError, ValueError) as exc:
        error = (
            clean(str(exc))[:160] if isinstance(exc, TinyError) else type(exc).__name__
        )
    return {
        "case": key,
        "model": model,
        "pass": matches(answer, expected, source),
        "seconds": round(time.monotonic() - start, 2),
        **stats,
        "error": error,
        "answer": answer,
    }


def summary(model, records):
    sums = {
        k: sum(row[k] for row in records)
        for k in ("tokens", "cached", "input", "tools", "turns", "seconds")
    }
    sums["seconds"] = round(sums["seconds"], 2)
    for key in (
        "prefetch_ms",
        "model_ms",
        "tools_ms",
        "initial_lookups",
        "initial_chars",
    ):
        sums[key] = sum(row.get(key, 0) for row in records)
    sums.update(
        cache_report.summary(
            [step for row in records for step in row.get("usage_steps", [])]
        )
    )
    for name in ("output", "cache_write", "input_excluding_cache_reads", "reasoning"):
        values = [row.get(name) for row in records]
        sums[name] = sum(values) if all(v is not None for v in values) else None
    for field in ("lookups", "operations", "reused", "rejected"):
        sums[field] = sum(row.get(field, 0) for row in records)
    for name in ("input_estimate", "tool_requests", "operation_counts"):
        totals = {}
        for row in records:
            for k, v in row.get(name, {}).items():
                totals[k] = totals.get(k, 0) + v
        sums[name] = totals
    return {
        "model": model,
        "correct": sum(row["pass"] for row in records),
        "cases": len(records),
        "errors": sum(bool(r["error"]) for r in records),
        **sums,
    }


def run(root, servers, args):
    if args.repeat != 1 or args.export or args.replay or args.compare:
        raise TinyError("Use --suite for repeat, compare, export or replay")
    args.steps = args.steps or 4
    cases = suite(root)
    if args.case:
        unknown = set(args.case) - {row[0] for row in cases}
        if unknown:
            raise TinyError("Unknown case. See tiny bench --list")
        cases = [row for row in cases if row[0] in args.case]
    cases = sample(
        cases,
        getattr(args, "sample", None),
        getattr(args, "seed", None),
        key=lambda c: c[0],
    )
    if args.list:
        for key, q, _, _ in cases:
            print(f"{key:12} {q}")
        return
    models = args.model or [DEFAULT_MODEL]
    if any(not supported(model) for model in models):
        raise TinyError("Use a pinned model from tiny models")
    results = []
    totals = []
    for model in models:
        group = []
        for case in cases:
            row = trial(model, servers, case, args.steps)
            group.append(row)
            results.append(row)
            status = row["error"] or ("pass" if row["pass"] else "miss")
            print(
                f"{model} {row['case']:12} {status} · {row['seconds']}s · {row['tokens']} tokens",
                file=sys.stderr,
            )
        totals.append(summary(model, group))
    if args.json:
        print(
            json.dumps(
                {
                    "protocol": "run",
                    "results": results,
                    "summary": totals,
                },
                ensure_ascii=False,
            )
        )
    else:
        print(
            "model                      correct  tokens  seconds  cache/input  prefix≈   peak in   tools   ops  lookups   errors"
        )
        for row in totals:
            ratio = cache_report.percent(row["cache_share"])
            reuse = cache_report.percent(row["prefix_reuse"])
            peak = cache_report.count(row["peak_input"])
            print(
                f"{row['model']:26} {row['correct']:>2}/{row['cases']:<3} {row['tokens']:>8}  {row['seconds']:>6}   {ratio:>8} {reuse:>8} {peak:>9} {row['tools']:>7} {row['operations']:>5} {row['lookups']:>8} {row['errors']:>7}"
            )
            print(
                f"  Initial reads {row['prefetch_ms'] / 1000:.2f}s ({row['initial_lookups']} probes) · model {row['model_ms'] / 1000:.2f}s · tools {row['tools_ms'] / 1000:.2f}s"
            )
