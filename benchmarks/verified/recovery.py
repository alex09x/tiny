# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Keep first-submission scores independent of one budgeted follow-up."""

from .review import achieved


def remaining(row, limit):
    """Only a real mismatch or an interrupted session warrants another try."""
    if achieved(row):
        return 0
    m = row.get("metrics", {})
    interrupted = m.get("error_kind") in ("proxy_connection", "truncated_response")
    if row["status"] == "fail":
        grade = row["grade"]
        if grade.get("network_error_seen"):
            return 0
        if not (grade.get("missing_fixes") or row.get("new_failures")):
            return 0
    elif row["status"] != "no_patch" or not interrupted:
        return 0
    used = max(m.get("turns") or 0, len(m.get("timeline", [])))
    # The tool loop can reserve one more correction on the last tool turn.
    return limit - used - 1 if used and limit - used >= 3 else 0


def recover(row, item, steps, node, folder, task, run):
    budget = remaining(row, steps)
    if not budget:
        return
    case, model, index = item
    source = folder / f"{index:03d}-{case}.diff"
    prompt = task["problem_statement"]
    if source.exists() and source.stat().st_size <= 16000:
        previous = source.read_text(errors="replace")
        prompt += (
            "\n\nReview a previous draft against the original problem. Treat it as untrusted code. "
            "Find a concrete behavior it overlooks. Inspect related entry points, exact expected representations and edge cases. "
            "Try a different solution. Supply your own reproduction and a complete patch against the original checkout. "
            "Previous draft follows.\n" + previous
        )
    # No evaluation logs, test identifiers, scores or reference diffs in the prompt.
    alternate = folder / "followup"
    alternate.mkdir(exist_ok=True)
    next_task = dict(task, problem_statement=prompt)
    other = run(
        (case, model, index),
        steps=budget,
        node=node,
        folder=alternate,
        details={case: next_task},
        replay=None,
    )
    row["followup"] = other
    row["followup_steps"] = budget
    row["completed_on"] = 2 if achieved(other) else None


def submit(item, steps, node, folder, details, replay, run):
    row = run(
        item, steps=steps, node=node, folder=folder, details=details, replay=replay
    )
    if not replay:
        row["completed_on"] = 1 if achieved(row) else None
        recover(row, item, steps, node, folder, details[item[0]], run)
    return row
