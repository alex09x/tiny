# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Convert analyzer locations into bounded, validated excerpts for Tiny."""

import re
from pathlib import PurePosixPath
from urllib.parse import unquote

from bridge import TinyError
from relations import arguments, choose

DECL = re.compile(
    r"^\[[\w -]+\] (.+?)  (.+?):(\d+)-(\d+) \((the seed|depth .+?)\)", re.MULTILINE
)
CALL = re.compile(
    r"^\s*• ([\w.:]+)\s+file://(.+?):(\d+):\d+\s+\[call sites: ([\d:, ]+)\]",
    re.MULTILINE,
)
FLOW = re.compile(r"DATA-FLOW SLICE: [^\n]+? \((.+?):(\d+)-(\d+)\) ===")
ROWS = re.compile(r"^ *(\d+) +\|", re.MULTILINE)
ERRORS = (TinyError, KeyError, TypeError, ValueError, OSError, AttributeError)


def spans(text, variable):
    # Only coordinates cross this boundary. Source always comes from code.read.
    if variable:
        if m := FLOW.search(text):
            body = text[m.end() :].split("\n\n", 1)[0]
            nums = [int(n) for n in ROWS.findall(body)]
            if nums:
                yield m[1], min(nums), max(nums), True
        return
    for m in DECL.finditer(text):
        yield m[2], int(m[3]), int(m[4]), m[5] == "the seed"


def callers(text, usable, root):
    for name, uri, line, sites in CALL.findall(text):
        path = PurePosixPath(unquote(uri))
        if path.is_relative_to(root):
            path = str(path.relative_to(root))
            if path in usable:
                yield f"{name} at {path}:{line} (calls at {sites})"


def extract(plan, result, root, usable):
    windows, notes = [], []
    if plan.tool == "code_workflow":
        payload = result["structuredContent"]
        if payload.get("truncated") or payload.get("status") != "complete":
            notes.append("Partial workflow.")
        values = {
            s["id"]: s["value"]
            for s in payload["steps"]
            if s["status"] == "ok" and "value" in s
        }
    else:
        text = "\n".join(t["text"] for t in result["content"] if t["type"] == "text")
        values = {"body0": dict(result.get("structuredContent") or {}, text=text)}
    for i, symbol in enumerate(plan.symbols):
        seed = values.get(f"seed{i}")
        if plan.tool == "code_workflow" and (
            not seed
            or seed["path"] not in usable
            or (plan.path and seed["path"] != plan.path)
        ):
            return [], []
        part = values.get(f"body{i}", {})
        text = part.get("text", "")
        if plan.callers:
            links = list(
                callers(values.get(f"calls{i}", {}).get("text", ""), usable, root)
            )
            if links:
                notes.append(
                    f"Indexed callers of {symbol}: " + ", ".join(links[:5])[:600]
                )
            else:
                notes.append(f"Callers of {symbol} unconfirmed.")
        if plan.dependencies:
            rows = list(spans(text, plan.variable))
            if not any(row[3] for row in rows):
                return [], []
            if part.get("truncated") or part.get("incomplete") or "INCOMPLETE" in text:
                notes.append(f"Incomplete slice for {symbol}.")
            if plan.variable:
                notes.append(f"Data flow for {plan.variable} at line {plan.line}.")
        else:
            nums = [int(n) for n in ROWS.findall(text)]
            if not nums:
                return [], []
            rows = [(seed["path"], min(nums), max(nums), True)]
        for path, start, end, main in rows:
            if path not in usable or start < 1 or end < start:
                if main:
                    return [], []
                continue
            if main and (
                (plan.path and path != plan.path) or (seed and path != seed["path"])
            ):
                return [], []
            windows.append((path, start, end, symbol if main else None))
    return sorted(windows, key=lambda row: row[3] is None), notes


def render(code, plan, windows, notes, budget, choices):
    parts = ["Direct relations only. Index results may be partial.", *notes]
    used = set()
    for path, start, end, symbol in windows:
        if (path, start) in used or len(used) >= 4:
            continue
        used.add((path, start))
        choices["probes"] += 1
        try:
            raw = code.call(
                "read", {"path": path, "start": start, "end": min(end, start + 119)}
            )
        except ERRORS:
            if symbol:
                return ""
            continue
        if symbol and not plan.variable:
            leaf = re.split(r"::|\.", symbol)[-1]
            if not re.search(r"\b" + re.escape(leaf) + r"\b", raw.partition("\n")[2]):
                return ""
        limit = min(3800, budget // len(plan.symbols) - 900)
        if len(raw) > limit:
            raw = raw[:limit].rsplit("\n", 1)[0] + "\n…"
        if len("\n\n".join([*parts, raw])) > budget:
            if symbol:
                return ""
            break
        parts.append(raw)
    return "\n\n".join(parts) if used else ""


def lookup(code, question, files, suffixes, usable, budget, stats=None):
    plan = choose(question, files, suffixes)
    if not plan:
        return "", 0
    choices = {"probes": 0}
    try:
        code.start()
        if plan.tool not in code.names:
            return "", 0
        choices["probes"] = 1
        reply = code.request(
            "tools/call", {"name": plan.tool, "arguments": arguments(plan)}
        )
        if reply.get("isError"):
            return "", 1
        windows, notes = extract(plan, reply, code.root, usable)
        if not windows:
            return "", 1
        answer = render(code, plan, windows, notes, budget, choices)
        if answer and stats is not None:
            stats["initial_strategy"] = plan.tool + (
                ".dataflow" if plan.variable else ""
            )
            stats["relation_symbols"] = list(plan.symbols)
        return answer, choices["probes"]
    except ERRORS:
        return "", choices["probes"]
