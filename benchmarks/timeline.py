# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Collect benchmark spans without retaining prompts, commands, paths or replies."""

import json
import math

from timing import BUCKETS, STEP_TOOLS

KINDS = BUCKETS | {"analyzer_wait", "start", "model", "tools", "workflow_step"}
VIA = {"workflow", "direct", "literal", "references"}
COUNTS = ("step", "inp", "out", "cache", "total", "attempt")


def events(log):
    for line in log.splitlines():
        if not line.startswith("Tiny event "):
            continue
        try:
            row = json.loads(line[11:])
            if not isinstance(row, dict) or row["kind"] not in KINDS:
                continue
            a, b = row["start"], row["end"]
            if not (0 <= a <= b <= 1e12 and math.isfinite(b)):
                continue
            item = {"kind": row["kind"], "start": a, "end": b}
            if row["kind"] == "workflow_step":
                if row.get("tool") not in STEP_TOOLS:
                    continue
                fields = ("group", "ordinal", "duration_ms")
                if not all(
                    type(row.get(k)) is int and 0 <= row[k] <= 10**12 for k in fields
                ):
                    continue
                if type(row.get("ok")) is not bool:
                    continue
                yield dict(
                    item, tool=row["tool"], ok=row["ok"], **{k: row[k] for k in fields}
                )
                continue
            for field in COUNTS:
                if type(row.get(field)) is int and row[field] >= 0:
                    item[field] = row[field]
            if row.get("via") in VIA:
                item["via"] = row["via"]
            if type(row.get("ok")) is bool:
                item["ok"] = row["ok"]
            yield item
        except (KeyError, TypeError, ValueError):
            continue


def timeline(log):
    """Intervals can overlap. Attribute each operation to the turn that started it."""
    ordered = sorted(events(log), key=lambda x: x["start"])
    origin = next((r["start"] for r in ordered if r["kind"] == "start"), None)
    if origin is None:
        return {}
    rows = []
    spans = []
    children = []
    for item in ordered:
        kind = item.pop("kind")
        start = round(1000 * (item.pop("start") - origin))
        end = round(1000 * (item.pop("end") - origin))
        if kind == "start":
            continue
        if kind == "model":
            if (
                "out" not in item
                and "total" in item
                and "inp" in item
                and item["total"] >= item["inp"]
            ):
                item["out"] = item["total"] - item["inp"]
            rows.append(dict(item, start_ms=start, end_ms=end, tools_ms=0))
        elif kind == "workflow_step":
            tool = item.pop("tool")
            children.append(
                dict(
                    item,
                    kind=tool,
                    step=len(rows),
                    request_start_ms=start,
                    received_ms=end,
                )
            )
        elif kind == "tools":
            if rows and item.get("step") == rows[-1].get("step"):
                rows[-1].update(
                    tools_ms=end - start, tools_start_ms=start, tools_end_ms=end
                )
        else:
            spans.append(
                dict(item, kind=kind, step=len(rows), start_ms=start, end_ms=end)
            )
    metrics = {"timeline": rows, "spans": spans}
    if children:
        metrics["workflow_steps"] = children
    return metrics


def interrupted(rows):
    """Keep complete, reported counts even when the CLI missed its final summary."""
    if not rows or any("total" not in r for r in rows):
        return {}
    fields = {"tokens": "total", "input": "inp", "cached": "cache", "output": "out"}
    counts = {
        name: sum(r[k] for r in rows)
        for name, k in fields.items()
        if all(k in r for r in rows)
    }
    if "input" in counts and "cached" in counts:
        counts["new_input"] = counts["input"] - counts["cached"]
    return {
        **counts,
        "turns": len(rows),
        "initial_seconds": rows[0]["start_ms"] / 1000,
        "model_seconds": sum(r["end_ms"] - r["start_ms"] for r in rows) / 1000,
        "tools_seconds": sum(r["tools_ms"] for r in rows) / 1000,
    }
