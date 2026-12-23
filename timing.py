# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Wall time of a question. Parallel reads count once."""

import os
import sys
import time

# Benchmark-only counters. No paths, arguments, model text or command output.
WORKFLOW = frozenset(
    ["apply", "plan_checks", "preview", "read", "rollback", "verify_changed"]
)
READS = frozenset(
    [
        "code_definition",
        "code_outline",
        "code_references",
        "code_search",
        "code_source",
        "code_grep",
        "code_symbols",
        "code_slice",
        "code_flow",
        "code_callers",
        "code_callees",
        "code_validate_edits",
    ]
)
BUCKETS = WORKFLOW | READS | {"git", "git_worktree", "mcp_start", "workflow", "other"}


def operation(method, params):
    if method in {"initialize", "tools/list"}:
        return "mcp_start"
    name = params.get("name")
    if name == "code_workflow":
        steps = params.get("arguments", {}).get("steps", [])
        kinds = {s.get("tool") for s in steps}
        if len(kinds) == 1 and kinds <= WORKFLOW:
            return kinds.pop()
        return "workflow"
    return name if name in READS else "other"


def trace_time(name, started):
    if os.environ.get("TINY_BENCH_TIMINGS") == "1" and name in BUCKETS:
        elapsed = round((time.monotonic() - started) * 1000)
        sys.stderr.write(f"Tiny timing · {name} · {elapsed} ms\n")


class Timings:
    def __init__(self):
        self.started = time.monotonic()
        self.prefetch = 0.0
        self.model = 0.0
        self.tools = 0.0
        self.turns = []

    def request(self, proxy, packet, final):
        then = time.monotonic()
        try:
            return proxy.complete(packet, final=final)
        finally:
            duration = time.monotonic() - then
            self.model += duration
            self.turns.append({"model_ms": round(duration * 1000), "tools_ms": 0})

    def update(self, start, stats):
        elapsed = time.monotonic() - start
        self.tools += elapsed
        self.turns[-1]["tools_ms"] = round(elapsed * 1000)
        if stats is not None:
            stats.update(self.export())

    def export(self):
        return {
            "prefetch_ms": round(self.prefetch * 1000),
            "model_ms": round(self.model * 1000),
            "tools_ms": round(self.tools * 1000),
            "turn_times": self.turns,
        }

    def display(self):
        return (
            f"Time · initial reads {self.prefetch:.2f}s · model {self.model:.2f}s · "
            f"tools {self.tools:.2f}s · total {time.monotonic() - self.started:.2f}s"
        )
