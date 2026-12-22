# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Plan affected tests through prod-code. Keep test output out of model prompts."""

from dataclasses import dataclass
from pathlib import PurePosixPath

from bridge import TinyError, clean
from edit_flow import call


@dataclass(frozen=True)
class Result:
    status: str
    detail: str
    retryable: bool = False


def summary(value):
    rows = value.get("results") or []
    if not rows:
        return Result("unverified", "No test results")
    state = "passed"
    failed = False
    parts = []
    for r in rows:
        status = r.get("status", "unknown")
        counts = r.get("tests") or {}
        if status == "passed" and not counts.get("passed", 0):
            status = "no confirmed tests"
        if status != "passed":
            state = "unverified"
        if status == "failed" and (
            counts.get("failed", 0) or r.get("failures") or r.get("diagnostics")
        ):
            failed = True
        parts.append(
            f"{r.get('project', '?')} {r.get('language', '?')} {status} "
            f"({counts.get('passed', 0)} passed, {counts.get('failed', 0)} failed)"
        )
        if status == "not_started":
            parts.append("Check worker capacity and timeout")
        for f in (r.get("failures") or [])[:3]:
            if not isinstance(f, dict):
                parts.append(str(f)[:180])
                continue
            # Include the failing test and a short final assertion, never a full log.
            msg = str(f.get("output", "")).strip().splitlines()
            parts.append(
                str(f.get("test", ""))[:160] + " " + (msg[-1][:180] if msg else "")
            )
        for item in (r.get("diagnostics") or [])[:3]:
            if not isinstance(item, dict):
                parts.append(str(item)[:180])
                continue
            parts.append(
                f"{item.get('file', '')}:{item.get('line', '')} {str(item.get('message', ''))[:150]}"
            )
    if (
        value.get("skipped")
        or value.get("uncertain")
        or value.get("status") not in ("passed", "ok")
    ):
        state = "unverified"
        if value.get("skipped") or value.get("uncertain"):
            parts.append("Partial project coverage")
    return Result("failed" if failed else state, clean("\n".join(parts))[:1500], failed)


def verify(code, changes, test_name=None):
    args = {
        "files": changes,
        "scope": "affected",
        "checks": ["test"],
    }
    if test_name:
        args["filter"] = test_name
    try:
        plan = call(code, "plan_checks", args)
        checks = plan.get("checks") or []
        if not checks:
            return Result(
                "unverified",
                "No affected tests. "
                + str(plan.get("skipped") or plan.get("uncertain") or "")[:220],
            )
        folders = {PurePosixPath(x["path"]).parent for x in changes}
        for c in checks:
            if c.get("extent") not in {
                "test file",
                "test files",
                "related tests",
                "test target",
                "package",
            }:
                return Result(
                    "unverified", f"Refused broad test scope: {c.get('extent')}"
                )
            # A named package can span a whole crate. Only accept an explicit
            # directory target containing a changed file, or a user filter.
            if c.get("extent") == "package" and not test_name:
                targets = c.get("targets") or []
                project = PurePosixPath(c.get("project") or ".")
                if not targets or not all(
                    (t == "." or t.startswith("./")) and project / t in folders
                    for t in targets
                ):
                    return Result(
                        "unverified", "Package-wide tests require --test NAME"
                    )
        result = call(code, "verify_changed", args, seconds=120)
        report = summary(result)
        if report.status == "passed" and (
            len(result["results"]) < len(checks)
            or plan.get("skipped")
            or plan.get("uncertain")
        ):
            return Result("unverified", report.detail + " · incomplete coverage")
        return report
    except TinyError as exc:
        return Result("unverified", str(exc)[:300])
