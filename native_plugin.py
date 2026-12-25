# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""The native code plugin owns operation deadlines. Only a lost pipe ends a wait here."""

import itertools
import json
import os
import select
import sys
import time

from timing import STEP_TOOLS, event, operation

MAX_FRAME = 4_000_000
_groups = itertools.count(1)


def receive(channel):
    while b"\n" not in channel.pending:
        if not select.select([channel.process.stdout], [], [], 60)[0]:
            raise OSError("Native plugin stopped responding")
        chunk = os.read(channel.process.stdout.fileno(), 65536)
        if not chunk or len(channel.pending) + len(chunk) > MAX_FRAME:
            raise OSError("Native plugin closed or sent an oversized result")
        channel.pending += chunk
    line, channel.pending = channel.pending.split(b"\n", 1)
    item = json.loads(line)
    if not isinstance(item, dict):
        raise TypeError("Invalid native packet")
    return item


def initialize(channel):
    hello = receive(channel)
    if hello.get("event") == "unavailable":
        raise OSError("Worker placement failed")
    if hello.get("event") != "ready" or hello.get("abi") != 1:
        raise ValueError("Expected tiny-prod-code protocol 1")
    channel.names = set(hello["tools"])
    channel.idle_checks = hello.get("idle_checks") is True


def invoke(channel, params):
    op = params["name"]
    if op not in channel.names:
        raise ValueError("Unavailable native operation")
    channel.counter += 1
    request = channel.counter
    packet = {"id": request, "op": op, "args": params.get("arguments", {})}
    data = json.dumps(packet, ensure_ascii=False).encode() + b"\n"
    if len(data) > MAX_FRAME:
        raise ValueError("Native request too large")
    while data:
        n = channel.process.stdin.write(data)
        if not n:
            raise OSError("Native pipe closed")
        data = data[n:]
    label = operation("", params)
    start = time.monotonic()
    group = next(_groups) if os.environ.get("TINY_BENCH_TIMINGS") == "1" else None
    done = 0
    while True:
        row = receive(channel)
        if row.get("id") != request:
            raise ValueError("Unexpected native response ID")
        kind = row.get("event")
        if kind == "waiting":
            elapsed = int(time.monotonic() - start)
            print(
                f"  {label} · waiting {elapsed}s · plugin connected",
                file=sys.stderr,
                flush=True,
            )
            continue
        if kind == "step":
            steps = packet["args"].get("steps", [])
            if (
                row.get("done") != done + 1
                or row.get("total") != len(steps)
                or done >= len(steps)
                or row.get("step") != steps[done]["tool"]
            ):
                raise ValueError("Unexpected native step")
            done += 1
            status = "ok" if row.get("status") == "ok" else "incomplete"
            if group and row["step"] in STEP_TOOLS:
                # A plugin duration is exact, a receipt time includes pipe latency.
                # Anchor all children to this request even if the model advances.
                event(
                    "workflow_step",
                    start,
                    group=group,
                    tool=row["step"],
                    ordinal=done,
                    duration_ms=row["ms"],
                    ok=status == "ok",
                )
            print(
                f"  {label} · {done}/{len(steps)} {row['step']} · {status} · {int(row['ms'])} ms",
                file=sys.stderr,
                flush=True,
            )
            continue
        if kind != "result" or type(row.get("failed")) is not bool:
            raise ValueError("Invalid native result")
        # Existing Tiny parsers consume this in-memory representation.
        reply = {
            "isError": row["failed"],
            "content": [{"type": "text", "text": row.get("text", "")}],
        }
        if row.get("data") is not None:
            reply["structuredContent"] = row["data"]
        return reply
