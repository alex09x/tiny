# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Plan read-only relation queries from explicit symbols, never from model JSON."""

import re
from dataclasses import dataclass

from bridge import TinyError

SYMBOL = re.compile(
    r"(?<![\w./:])([A-Za-z_]\w*(?:(?:::|\.)[A-Za-z_]\w*)*)(?![\w/]|[.:]\w)"
)
INCOMING = re.compile(
    r"\b(?:callers?|who calls?|what calls|which (?:method|function) calls|"
    r"called (?:by|from)|where (?:is|are) .{1,60}? called|"
    r"кто вызыва\w*|откуда вызыва\w*|где вызыва\w*|места вызова)\b",
    re.IGNORECASE,
)
OUTGOING = re.compile(
    r"\b(?:dependencies|dependency|depends on|callees?|call (?:chain|graph)|"
    r"what does .{1,70}? call|what .{1,50}? calls does|"
    r"зависимост\w*|зависит|что вызыва\w*|цепочк\w* вызов\w*|граф вызов\w*)\b",
    re.IGNORECASE,
)
COMPARE = re.compile(r"\b(compare|contrast|сравни\w*|сопостав\w*)\b", re.IGNORECASE)
FLOW = re.compile(
    r"\b(?:data[- ]?flow (?:of|for)|поток данных (?:для )?)\s*"
    r"[\x60'\"]?([A-Za-z_]\w*)\b",
    re.IGNORECASE,
)
LINE = re.compile(r"\b(?:line|строк[аеуи])\s*[:#]?\s*([1-9]\d{0,6})\b", re.IGNORECASE)


@dataclass(frozen=True)
class Plan:
    symbols: tuple
    path: str | None
    callers: bool
    dependencies: bool
    variable: str | None = None
    line: int | None = None

    @property
    def tool(self):
        return (
            "code_workflow" if self.callers or len(self.symbols) > 1 else "code_slice"
        )


def choose(question, files, suffixes):
    text = question[:6000]
    incoming = bool(INCOMING.search(text))
    outgoing = bool(OUTGOING.search(text))
    compare = bool(COMPARE.search(text))
    flow = FLOW.search(text)
    line = LINE.search(text)
    if len(files) > 1 or not (incoming or outgoing or compare or (flow and line)):
        return None
    terms = []
    for m in SYMBOL.finditer(text):
        name = m[1]
        if len(name) > 100 or name.isupper() or (flow and name == flow[1]):
            continue
        if "." in name and name.rsplit(".", 1)[1] in suffixes:
            continue
        quoted = m.start() and text[m.start() - 1] == "\x60"
        if name not in terms and (
            quoted
            or "_" in name
            or "::" in name
            or "." in name
            or text[m.end() :].startswith("(")
            or re.search(r"[a-z][A-Z]", name)
        ):
            terms.append(name)
    if not terms or len(terms) > 3 or (len(terms) > 1 and not compare):
        return None
    if compare and len(terms) == 1 and not (incoming or outgoing):
        return None
    path = next(iter(files), None)
    if flow and line and len(terms) == 1 and not incoming:
        return Plan(tuple(terms), path, False, True, flow[1], int(line[1]))
    return Plan(tuple(terms), path, incoming, outgoing or incoming)


def manual_slice(data):
    args = dict(data, depth=1, max_bytes=3200)
    if "variable" in args or "line" in args:
        if "line" not in args or not args.get("variable", "").isidentifier():
            raise TinyError("Provide both a variable and target line")
        args.update(
            dataflow=True, target_var=args.pop("variable"), target_line=args.pop("line")
        )
    return args


def arguments(plan):
    scope = {"path": plan.path} if plan.path else {}
    if plan.tool == "code_slice":
        args = dict(scope, symbol=plan.symbols[0], depth=1, max_bytes=4300)
        if plan.variable:
            args.update(dataflow=True, target_var=plan.variable, target_line=plan.line)
        return args

    steps = []
    for i, symbol in enumerate(plan.symbols):
        seed = f"seed{i}"
        steps.append(
            {
                "id": seed,
                "tool": "resolve",
                "args": dict(scope, symbol=symbol),
                "on_error": "continue",
            }
        )
        position = {k: {"$ref": f"{seed}#/{k}"} for k in ("path", "line", "character")}
        when = {"step": seed, "status": "ok"}
        if plan.dependencies:
            what, args = "code_slice", dict(position, depth=1, max_bytes=4300)
        else:
            what, args = "code_definition", position
        steps.append(
            {
                "id": f"body{i}",
                "tool": what,
                "args": args,
                "when": when,
                "on_error": "continue",
            }
        )
        if plan.callers:
            steps.append(
                {
                    "id": f"calls{i}",
                    "tool": "code_callers",
                    "args": dict(position, depth=1),
                    "when": when,
                    "on_error": "continue",
                }
            )
    return {
        "steps": steps,
        "outputs": [step["id"] for step in steps],
        "structured": True,
        "max_bytes": 22000,
        "timeout_ms": 3800,
    }
