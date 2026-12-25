# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""A short diagnostic record per model, including unsuccessful attempts."""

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
