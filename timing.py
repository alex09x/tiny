# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Wall time of a question. Parallel reads count once."""

import json
import os
import sys
import time

# Benchmark-only counters. No paths, arguments, model text or command output.
STEP_TOOLS = frozenset(
    (
        "code_search",
        "code_grep",
        "code_callers",
        "code_callees",
        "grep",
        "read",
        "plan_checks",
    )
)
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
BUCKETS = (
    WORKFLOW
    | READS
    | {
        "git",
        "git_worktree",
        "mcp_start",
        "workflow",
        "other",
        "visible_tests",
        "repro_base",
        "repro_patch",
    }
)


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


def event(kind, started, *, ended=None, **fields):
    if os.environ.get("TINY_BENCH_TIMINGS") == "1":
        row = {
            "kind": kind,
            "start": started,
            "end": time.monotonic() if ended is None else ended,
            **fields,
        }
        sys.stderr.write("Tiny event " + json.dumps(row, separators=(",", ":")) + "\n")


def trace_time(name, started, **fields):
    if os.environ.get("TINY_BENCH_TIMINGS") == "1" and name in BUCKETS:
        end = time.monotonic()
        elapsed = round((end - started) * 1000)
        sys.stderr.write(f"Tiny timing · {name} · {elapsed} ms\n")
        event(name, started, ended=end, **fields)


class Timings:
    def __init__(self):
        self.started = time.monotonic()
        event("start", self.started, ended=self.started)
        self.prefetch = 0.0
        self.model = 0.0
        self.tools = 0.0
        self.turns = []

    def request(self, proxy, packet, final):
        then = time.monotonic()
        response = None
        try:
            response = proxy.complete(packet, final=final)
            return response
        finally:
            end = time.monotonic()
            duration = end - then
            self.model += duration
            self.turns.append({"model_ms": round(duration * 1000), "tools_ms": 0})
            if os.environ.get("TINY_BENCH_TIMINGS") == "1":
                usage = (response or {}).get("usage") or {}
                event(
                    "model",
                    then,
                    ended=end,
                    step=len(self.turns),
                    ok=response is not None,
                    inp=usage.get("prompt_tokens"),
                    out=usage.get("completion_tokens"),
                    cache=(usage.get("prompt_tokens_details") or {}).get(
                        "cached_tokens"
                    ),
                    total=usage.get("total_tokens"),
                )

    def update(self, start, stats):
        elapsed = time.monotonic() - start
        self.tools += elapsed
        event("tools", start, ended=start + elapsed, step=len(self.turns))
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
