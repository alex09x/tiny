# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Choose a test runner before execution, within prod-code's effective node list."""

import json
import subprocess
from contextlib import contextmanager

from bridge import Server, TinyError, executable
from edit_flow import call


def permitted(code, unavailable):
    cli, env = executable(code.root, "prod-code", exclude=code.exclude)
    if env.get("PROD_CODE_PIN_NODE") not in (None, "", "auto"):
        return []
    try:
        cluster = json.loads(
            subprocess.check_output(
                [cli, "cluster", "--json"],
                cwd=code.root,
                env=env,
                timeout=10,
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
        nodes = cluster["nodes"]
        by_address = {node["remote"]: node for node in nodes}
        # A strict pin, a stale route, or an unknown identity cannot expand the pool.
        if not unavailable or not unavailable.issubset(by_address) or len(nodes) < 2:
            return []
        return [
            n["remote"]
            for n in sorted(nodes, key=lambda n: n.get("congestion_score", 0))
            if n.get("healthy") is True and n["remote"] not in unavailable
        ]
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.SubprocessError,
    ):
        return []


def scope(checks):
    keys = (
        "project",
        "language",
        "tool",
        "check",
        "extent",
        "command",
        "targets",
        "tests",
    )
    return [[check.get(k) for k in keys] for check in checks]


@contextmanager
def runner(code, checks, args):
    missing = [
        c["available"] for c in checks if (c.get("available") or {}).get("ok") is False
    ]
    if not missing:
        yield code
        return
    nodes = {str(c.get("node", "")).partition(" ")[0] for c in missing}
    for remote in permitted(code, nodes):
        alternate = Server(code.root, "code", exclude=code.exclude)
        alternate.endpoint = remote
        alternate.unsupported = code.unsupported
        try:
            try:
                plan = call(alternate, "plan_checks", args)
            except TinyError:
                continue
            options = plan.get("checks") or []
            if (
                not plan.get("skipped")
                and not plan.get("uncertain")
                and scope(options) == scope(checks)
                and all(
                    (c.get("available") or {}).get("ok") is True
                    and str(c["available"].get("node", "")).partition(" ")[0] == remote
                    for c in options
                )
            ):
                # Never retry an ambiguous failure after launching a command.
                yield alternate
                return
        finally:
            alternate.close()
    absent = ", ".join(str(x) for a in missing for x in a.get("missing", []))
    raise TinyError("tool_unavailable on the permitted workers: " + absent[:180])
