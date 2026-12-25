# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Only compare like-for-like cohorts. Keep failures and infrastructure errors visible."""

import json
import statistics
import sys

from bridge import TinyError

METRICS = (
    "tokens",
    "input",
    "cached",
    "new_input",
    "output",
    "turns",
    "tool_calls",
    "operations",
    "seconds",
    "initial_seconds",
    "model_seconds",
    "tools_seconds",
    "grade_seconds",
)


def compare(path, info, models):
    if not path:
        return None
    old = json.loads(path.read_text())
    if old.get("contract") != info or old.get("models") != models:
        raise TinyError(
            "Incompatible baseline: match cases, scorer, model order, repeats and step budget"
        )
    expected = {
        (c, m, r)
        for c in info["ids"]
        for m in models
        for r in range(1, info["repeat"] + 1)
    }
    actual = [key(row) for row in old["results"]]
    if len(expected) != len(actual) or set(actual) != expected:
        raise TinyError("Incomplete or duplicate baseline results")
    return old


def key(row):
    return row["id"], row["model"], row["attempt"]


def aggregate(rows):
    passed = sum(r["status"] == "pass" for r in rows)
    errors = sum(r["status"] == "error" for r in rows)
    data = {
        "trials": len(rows),
        "passes": passed,
        "errors": errors,
        "failures": len(rows) - errors - passed,
        "checks": sum(r["checks"] for r in rows),
        "passed_checks": sum(r["passed"] for r in rows),
    }
    cases = {r["id"] for r in rows}
    data["cases"] = len(cases)
    data["passed_every_time"] = len(
        cases - {r["id"] for r in rows if r["status"] != "pass"}
    )
    for name in METRICS:
        data[name] = (
            round(sum(r[name] for r in rows), 3)
            if all(name in r for r in rows)
            else None
        )
    if data["input"] and data["cached"] is not None:
        data["cache_pct"] = round(100 * data["cached"] / data["input"], 1)
    if data["seconds"] is not None:
        data["median_seconds"] = round(statistics.median(r["seconds"] for r in rows), 3)
    return data


def summaries(report):
    groups = dict.fromkeys(r["group"] for r in report["results"])
    for model in report["models"]:
        for group in ("all", *groups):
            rows = [
                r
                for r in report["results"]
                if r["model"] == model and group in ("all", r["group"])
            ]
            yield dict(model=model, group=group, **aggregate(rows))


def delta(report, old):
    prior = {key(r): r for r in old["results"]}
    rows = report["results"]
    if any(
        prior[key(r)]["snapshot"] != r["snapshot"]
        for r in rows
        if "snapshot" in r and "snapshot" in prior[key(r)]
    ):
        raise TinyError("Input checkout changed")
    out = []
    for m in report["models"]:
        sample = [r for r in rows if r["model"] == m]
        wins = [r for r in sample if r["status"] == prior[key(r)]["status"] == "pass"]
        changed = [
            f"{r['id']}#{r['attempt']} {prior[key(r)]['status']}→{r['status']}"
            for r in sample
            if prior[key(r)]["status"] != r["status"]
        ]
        row = {"model": m, "both_passed": len(wins), "transitions": changed}
        for k in ("tokens", "seconds", "turns"):
            before = sum(prior[key(r)][k] for r in wins)
            row[k + "_percent"] = (
                round((sum(r[k] for r in wins) / before - 1) * 100, 2)
                if before
                else None
            )
        out.append(row)
    return out


def finish(report, old, args):
    report["summary"] = list(summaries(report))
    if old:
        report["comparison"] = delta(report, old)
        if old.get("prod_code") != report["prod_code"]:
            print("prod-code version changed since baseline", file=sys.stderr)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print(
        "Model                     Group      Pass    Error  Checks      Tokens   Calls  Seconds"
    )
    for s in report["summary"]:
        print(
            f"{s['model']:25} {s['group']:10} {s['passes']:2}/{s['trials']:<3} "
            f"{s['errors']:>5} {s['passed_checks']:4}/{s['checks']:<4} "
            f"{s['tokens'] or '-':>9} {s['turns'] or '-':>5} {s['seconds'] or '-':>8}"
        )
    for c in report.get("comparison", []):
        print(
            f"{c['model']} · {c['both_passed']} paired successes · "
            f"tokens {c['tokens_percent']}% · seconds {c['seconds_percent']}% · turns {c['turns_percent']}%"
        )
        for change in c["transitions"]:
            print(" ", change)
