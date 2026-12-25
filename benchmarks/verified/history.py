# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Report task coverage separately from repeated measurements."""

from collections import Counter

from .rounds import STATE, history, read


def summarize(catalog, state=STATE):
    index = {item["instance_id"]: item["repo"] for item in catalog}
    reserved = history(state)
    seen = set()
    solved = set()
    runs = []
    for path in sorted(state.glob("rounds/*/runs/*/run.json")):
        record = read(path)
        items = record.get("results")
        if items is None:
            items = [read(f) for f in sorted(path.parent.glob("[0-9]*.json"))]
        counts = Counter(item["status"] for item in items)
        for item in items:
            if item["status"] in ("pass", "fail", "no_patch"):
                seen.add(item["instance_id"])
            if item["status"] == "pass":
                solved.add(item["instance_id"])
        runs.append(
            {
                "round": record["round"],
                "started": record["started"],
                "complete": "results" in record,
                "counts": dict(counts),
            }
        )
    return {
        "available": len(catalog),
        "reserved": len(reserved),
        "evaluated": len(seen),
        "ever_solved": len(solved),
        "remaining": len(catalog) - len(reserved),
        "by_repo": dict(sorted(Counter(index[i] for i in seen).items())),
        "runs": runs,
    }


def show(report):
    print(
        f"{report['evaluated']}/{report['available']} distinct tasks evaluated in "
        f"{len(report['by_repo'])} repositories, {report['reserved']} reserved, "
        f"{report['remaining']} unused."
    )
    for run in report["runs"]:
        counts = " ".join(f"{k}={v}" for k, v in run["counts"].items())
        print(
            run["round"],
            run["started"],
            counts,
            "" if run["complete"] else "(in progress)",
        )
