# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""A short diagnostic record per model, including unsuccessful attempts."""

import sys
from collections import Counter


def measured(rows, key):
    entries = [(row["instance_id"], row.get("metrics", {}).get(key)) for row in rows]
    known = [(i, value) for i, value in entries if isinstance(value, (int, float))]
    if not known:
        return {"reported": 0, "sum": None, "largest": None}
    highest = max(known, key=lambda item: item[1])
    return {
        "reported": len(known),
        "sum": round(sum(v for _, v in known), 3),
        "largest": {"instance_id": highest[0], "value": highest[1]},
    }


def longest_operation(rows, field="spans"):
    slow = None
    for row in rows:
        for op in row.get("metrics", {}).get(field, []):
            ms = (
                op["duration_ms"]
                if field == "workflow_steps"
                else op["end_ms"] - op["start_ms"]
            )
            if slow is None or ms > slow["duration_ms"]:
                slow = {
                    "instance_id": row["instance_id"],
                    "kind": op["kind"],
                    "step": op["step"],
                    "duration_ms": ms,
                }
    return slow


def achieved(row):
    metrics = row.get("metrics", {})
    return (
        row["status"] == "pass"
        and metrics.get("internal") == "passed"
        and metrics.get("reproduction") == "green"
        and metrics.get("stop") == "verified"
        and metrics.get("exit") == 0
    )


def completed(row):
    if achieved(row) or ("followup" in row and achieved(row["followup"])):
        return "pass"
    final = row.get("followup", row)
    return "fail" if final["status"] == "pass" else final["status"]


def known_usage(metrics, key):
    value = metrics.get(key)
    if isinstance(value, (float, int)):
        return value
    timeline = metrics.get("timeline", [])
    if key == "turns" and timeline:
        return len(timeline)
    field = {"tokens": "total", "input": "inp", "output": "out", "cached": "cache"}.get(
        key
    )
    if field:
        values = [step[field] for step in timeline if isinstance(step.get(field), int)]
        if values:
            return sum(values)
    if key == "new_input":
        values = [
            step["inp"] - step["cache"]
            for step in timeline
            if "inp" in step and "cache" in step
        ]
        if values:
            return sum(values)
    return None


def cost_to_result(rows):
    """Charge unsuccessful work too. Missing measurements never count as zero."""
    tasks = len(rows)
    count = sum(completed(row) == "pass" for row in rows)
    rows = rows + [r["followup"] for r in rows if "followup" in r]
    retries = sum(r.get("metrics", {}).get("transport_retries", 0) for r in rows)
    costs = {}
    for key in (
        "turns",
        "tool_calls",
        "proposals",
        "tokens",
        "input",
        "cached",
        "new_input",
        "output",
        "seconds",
        "model_seconds",
        "tools_seconds",
    ):
        value = measured(rows, key)
        observed = [known_usage(row.get("metrics", {}), key) for row in rows]
        known = [number for number in observed if number is not None]
        unit = None
        unmetered = retries and key in {
            "tokens",
            "input",
            "cached",
            "new_input",
            "output",
        }
        if count and value["reported"] == len(rows) and not unmetered:
            unit = round(value["sum"] / count, 3)
        costs[key] = {
            "reported": value["reported"],
            "total": round(sum(known), 3) if known else None,
            "complete": not unmetered and value["reported"] == len(rows),
            "per_verified": unit,
        }
    return {
        "verified": count,
        "tasks": tasks,
        "attempts": len(rows),
        "transport_retries": retries,
        "cost": costs,
    }


def show_cost(summary):
    for model, data in summary.items():
        score = data["to_result"]
        print(
            model,
            f"{score['verified']}/{score['tasks']} verified in {score['attempts']} submissions",
            file=sys.stderr,
        )
        if score["verified"]:
            print(
                "Per verified result including unsuccessful work",
                *(
                    f"{k}={score['cost'][k]['per_verified']}"
                    for k in ("tokens", "turns", "seconds")
                ),
                file=sys.stderr,
            )


def review(results):
    summary = {}
    for model in dict.fromkeys(row["model"] for row in results):
        rows = [r for r in results if r["model"] == model]
        missed = []
        regressions = []
        blocked = []
        visible_failed = []
        confirmed, conflicts, unverified = [], [], []
        for row in rows:
            case = row["instance_id"]
            metrics = row.get("metrics", {})
            visible = metrics.get("internal")
            if row["status"] == "pass":
                if visible == "passed":
                    confirmed.append(case)
                elif visible == "failed":
                    conflicts.append(case)
                else:
                    unverified.append(case)
            if visible == "failed":
                visible_failed.append(case)
            if row["status"] in ("error", "invalid_base", "no_patch"):
                blocked.append(case)
            if row["status"] != "fail":
                continue
            if row.get("new_failures"):
                regressions.append(case)
            if visible == "passed" and row["grade"]["missing_fixes"]:
                missed.append(case)
        summary[model] = {
            "to_result": cost_to_result(rows),
            "attempts": len(rows),
            "outcomes": dict(Counter(r["status"] for r in rows)),
            "strict_and_visible_passed": confirmed,
            "strict_pass_with_visible_failures": conflicts,
            "strict_pass_without_visible_verdict": unverified,
            "visible_passed_but_bug_tests_failed": missed,
            "new_failures": regressions,
            "visible_failed": visible_failed,
            "inconclusive_or_no_patch": blocked,
            "longest_operation": longest_operation(rows),
            "longest_workflow_step": longest_operation(rows, "workflow_steps"),
            **{
                key: measured(rows, key)
                for key in (
                    "seconds",
                    "initial_seconds",
                    "model_seconds",
                    "tools_seconds",
                    "turns",
                    "tokens",
                    "new_input",
                    "output",
                )
            },
        }
    return summary
