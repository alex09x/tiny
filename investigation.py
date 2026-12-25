# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""A fixed read-only trace. No model-supplied steps, globs or references."""

import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

from bridge import TinyError, clean
from discovery import parse_hits
from history import Git
from prefetch import source

TESTS = [
    "**/tests/**",
    "**/test/**",
    "**/spec/**",
    "**/test_*",
    "**/*_test.*",
    "**/*.test.*",
    "**/*.spec.*",
]
NAME = re.compile(r"(?:[^\W\d]\w*)(?:(?:::|\.)[^\W\d]\w*)*")
HIT = re.compile(r"^\s*• (.+?):(\d+):\d+\s+(.*)$")
LOCATION = re.compile(r"^\s*(?:•\s*)?([\w.:<>$-]+)\s+(.+?):(\d+(?::\d+)?)\b")
BUDGET = 4800


def plan(data, *, calls=True):
    name = data["symbol"]
    path = data.get("path")
    if not NAME.fullmatch(name) or len(name) > 180:
        raise TinyError("Use a symbol, optionally qualified, e.g. Include.run")
    if path and not source(path, explicit=True):
        raise TinyError("Choose a project source file")
    parts = re.split(r"::|\.", name)
    term = data.get("focus", parts[-1])
    target = {"symbol": name}
    if path:
        target["path"] = path
    steps = []

    def add(key, tool, **args):
        steps.append({"id": key, "tool": tool, "args": args, "on_error": "continue"})

    def checks(file):
        add("plan", "plan_checks", files=[file], checks=["test"], scope="affected")

    # Keep cheap evidence even if the analyzer never finishes on a new tree.
    if path:
        add("locations", "grep", pattern=parts[-1], path=path, limit=8)
        checks(path)
    add(
        "uses",
        "code_grep",
        pattern=term,
        fixed_strings=True,
        max_results=12,
        exclude=TESTS,
        **(
            {"include": ["*" + Path(path).suffix]}
            if path and re.fullmatch(r"\.\w+", Path(path).suffix)
            else {}
        ),
    )
    test_word = parts[-2] if len(parts) > 1 else parts[-1]
    # Match calls and test names, excluding incidental substrings in e.g. imports.
    add(
        "examples",
        "code_grep",
        pattern=rf"\b(?:test_?{test_word}(?:\b|_)|{test_word}\b\s*\()",
        max_results=32,
        include=TESTS,
        ignore_case=True,
    )
    add("defs", "code_search", query=name, limit=6, **({"path": path} if path else {}))
    add("body", "read", **target)
    if not path:
        checks({"$ref": "body#/path"})
    if calls:
        for edge in ("callers", "callees"):
            add(edge, "code_" + edge, **target, depth=1, max_candidates=1)
    return {
        "steps": steps,
        "outputs": [s["id"] for s in steps],
        "structured": True,
        "max_bytes": 65536,
    }


def clip(text, n):
    if len(text) <= n:
        return text
    head = n * 2 // 3
    return (
        text[:head].rsplit("\n", 1)[0]
        + "\n…\n"
        + text[-(n - head - 3) :].split("\n", 1)[-1]
    )


def nearby(code, path, name, hits, locations):
    """A lexical location is a lead, not proof of the declaration's extent."""
    key = name.replace("::", ".").casefold()
    choices = {(h.path, h.line) for h in hits if h.describes(key)}
    if not choices and path and not locations.get("truncated"):
        choices = {
            (path, item.get("match_line"))
            for item in locations.get("items", [])
            if item.get("path") == path
            and str(item.get("symbol")).replace("::", ".").casefold() == key
        }
    if len(choices) != 1:
        return ""
    file, line = choices.pop()
    if type(line) != int or line < 1:
        return ""
    try:
        snippet = code.call("read", {"path": file, "start": line, "end": line + 119})
    except TinyError:
        return ""
    rows = snippet.splitlines()
    # Long docstrings can fill the entire excerpt before the first real call.
    # Show short windows near call sites, preserving original line numbers.
    if len(snippet) > 2440:
        keep = set(range(7))
        for i, row in enumerate(rows):
            if re.search(r"\w\s*\(", row) and ">>>" not in row:
                keep.update(range(i - 1, i + 5))
        selected = [
            ("…\n" if i - 1 not in keep and i else "") + row
            for i, row in enumerate(rows)
            if i in keep
        ]
        if len(selected) > 7:
            snippet = "\n".join(selected)
    return "Nearby source (check extent):\n" + clip(snippet, 2440)


def render(code, params, report, tracked, *, calls=True):
    root = code.root

    @lru_cache(maxsize=128)
    def allowed(path):
        if (
            not isinstance(path, str)
            or path not in tracked
            or not source(path, explicit=True)
        ):
            return False
        target = root / path
        return target.is_file() and target.resolve() == target.absolute()

    steps = {
        s["id"]: s for s in report.get("steps", []) if isinstance(s, dict) and "id" in s
    }

    def value(key):
        s = steps.get(key, {})
        v = s.get("value")
        return v if s.get("status") == "ok" and isinstance(v, dict) else {}

    def text(key):
        return str(value(key).get("text", ""))

    name = params["symbol"]
    path = params.get("path")
    body = value("body")
    file = body.get("path")
    lines = []
    first = body.get("start_line")
    if (
        allowed(file)
        and (not path or file == path)
        and isinstance(first, int)
        and first > 0
    ):
        raw = body.get("text", "")
        if isinstance(raw, str) and "\0" not in raw:
            lines = [f"{i} {line}" for i, line in enumerate(raw.splitlines(), first)]
    if lines:
        head = f"{file}:{first}\n" + clip("\n".join(lines), 2500)
    else:
        hits = [
            h
            for h in parse_hits(text("defs"))
            if allowed(h.path) and (not path or h.path == path)
        ]
        head = nearby(
            code, path if allowed(path) else None, name, hits, value("locations")
        )
        if not head:
            candidates = ", ".join(f"{h.path}:{h.line} {h.name}" for h in hits[:4])
            head = "Body unavailable. Candidates: " + (
                candidates[:420] or "none confirmed"
            )

    def examples(key):
        rows = []
        for line in text(key).splitlines():
            m = HIT.match(line)
            if not m or not allowed(m[1]):
                continue
            if lines and m[1] == file and first <= int(m[2]) < first + len(lines):
                continue
            literal = m[3].partition("—")[-1].strip()
            hint = bool(re.search(r"\[in (?:\w+\.)?test", m[3], re.IGNORECASE))
            noise = literal.startswith(("#", "//", "from ", "import "))
            if key == "examples" and noise:
                continue
            token = name.replace("::", ".").split(".")[0]
            test = bool(
                re.search(
                    r"\btest_?" + re.escape(token) + r"(?:\W|_)", m[3], re.IGNORECASE
                )
            )
            score = (
                noise,
                not test,
                m[1] not in planned if key == "examples" else False,
                not hint,
            )
            rows.append((score, m[1], f"{m[1]}:{m[2]} {m[3][:115]}"))
        ordered = sorted(rows, key=lambda item: item[0])
        if key == "examples":
            unique = {}
            for _, location, row in ordered:
                unique.setdefault(location, row)
            return "\n".join(list(unique.values())[:3])
        return "\n".join(v for _, _, v in ordered[:3])

    sections = [head]
    edges = (("callers", "Callers"), ("callees", "Calls")) if calls else ()
    for key, title in edges:
        evidence = []
        raw = text(key)
        for line in raw.splitlines():
            pos = LOCATION.match(line)
            if not pos:
                continue
            location = pos[2]
            if location.startswith(root.as_uri() + "/"):
                location = unquote(location[len(root.as_uri()) + 1 :])
            if allowed(location):
                evidence.append(f"{pos[1]}  {location}:{pos[3]}"[:165])
        if evidence:
            sections.append(title + ": " + clip("\n".join(evidence[:4]), 360))
        if (
            not evidence
            and re.search(r"\b0 (?:caller|callee)\(s\)", raw)
            and "truncated" not in raw.lower()
        ):
            sections.append(title + ": none reported")
        elif not evidence or "truncated" in raw.lower():
            sections.append(title + " incomplete")
    planned = []
    package = False
    for c in value("plan").get("checks", []):
        package |= c.get("extent") == "package"
        project = c.get("project") or "."
        for target in c.get("tests") or c.get("targets") or []:
            candidate = str(Path(project) / target)
            if allowed(candidate) and candidate not in planned:
                planned.append(candidate)
    scope = "package only" if package else "no confirmed file"
    sections.append("Test plan (not run): " + (", ".join(planned[:4])[:320] or scope))
    for key, title in (("examples", "Possible tests"), ("uses", "Text matches")):
        if excerpt := examples(key):
            sections.append(title + " (unverified):\n" + clip(excerpt, 540))
    if report.get("truncated") or report.get("status") != "complete":
        sections.append("Partial workflow. Use read for exact ranges.")
    return clean("\n".join(sections))[:BUDGET]


def trace(code, params):
    body = next(s["args"] for s in params["steps"] if s["id"] == "body")
    tracked = set(Git(code.root).tracked())
    if "path" in body and body["path"] not in tracked:
        raise TinyError("Trace requires a tracked source file")
    code.start()
    if "code_workflow" not in code.names:
        raise TinyError("Missing code_workflow")
    reply = code.request("invoke", {"name": "code_workflow", "arguments": params})
    result = reply.get("structuredContent")
    if reply.get("isError") or not isinstance(result, dict) or not result.get("steps"):
        raise TinyError("Workflow unavailable. Try a narrower definition or file.")
    return render(code, body, result, tracked, calls="callers" in params["outputs"])
