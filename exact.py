# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Resolve named declarations before paying for broad semantic excerpts."""

import re
from pathlib import PurePosixPath

from bridge import TinyError
from discovery import search
from queries import QUALIFIED

UPPER = re.compile(r"\b[A-Z][A-Z0-9_]{3,47}\b")
SKIP = {"JSON", "HTTP", "HTML", "YAML", "TODO", "NOTE", "ONLY", "TRUE", "FALSE"}
HIT = re.compile(r"^ +• (.+?):(\d+):\d+ +", re.MULTILINE)


def names(text, suffixes):
    text = text[:6000]
    matches = [m[0] for m in QUALIFIED.finditer(text) if m[2].lower() not in suffixes]
    matches.extend(m[0] for m in UPPER.finditer(text) if m[0] not in SKIP)
    unique = list(dict.fromkeys(matches))
    return unique if len(unique) <= 4 else []


def locations(code, term, usable, hints):
    if not UPPER.fullmatch(term):
        key = term.replace("::", ".").casefold()
        return [
            (m.path, m.line)
            for m in search(code, term)
            if m.path in usable and m.describes(key)
        ]
    code.start()
    if "code_structural_search" not in code.names:
        return []
    # Match declarations, not imports or uses. The identifier is alphanumeric.
    args = {"pattern": "const " + term}
    res = code.request(
        "tools/call", {"name": "code_structural_search", "arguments": args}
    )
    if res.get("isError"):
        return []
    text = "\n".join(x["text"] for x in res["content"] if x["type"] == "text")
    hits = [(p, int(n)) for p, n in HIT.findall(text) if p in usable]
    scoped = [(p, n) for p, n in hits if PurePosixPath(p).stem.casefold() in hints]
    return scoped or hits


def snippet(code, term, path, line):
    constant = bool(UPPER.fullmatch(term))
    start = max(1, line - 3) if constant else line
    end = line + (5 if constant else 95)
    raw = code.call("read", {"path": path, "start": start, "end": end})
    leaf = re.split(r"::|\.", term)[-1]
    lines = raw.splitlines()[1:]
    docs = []
    while lines and not lines[0].startswith(f"{line} "):
        row = lines.pop(0)
        if row.partition(" ")[2].lstrip().startswith(("//", "# ", "*")):
            docs.append(row)
        else:
            docs.clear()
    if not lines or not re.search(r"\b" + re.escape(leaf) + r"\b", lines[0]):
        return ""
    if constant and not re.search(r"\bconst\s+" + re.escape(term) + r"\b", lines[0]):
        return ""
    kept = [path]
    for row in lines:
        n, _, src = row.partition(" ")
        if not n.isdecimal():
            continue
        indent = len(src) - len(src.lstrip())
        if len(kept) == 1:
            start_indent = indent
        elif not constant and indent <= start_indent:
            if path.endswith(".py"):
                break
            if src.strip() in ("}", "};"):
                kept.append(row)
                break
        kept.append(row)
        if constant and ";" in src:
            break
    kept[1:1] = docs
    return "\n".join(kept) if len(kept) > 1 else ""


def usage_windows(code, targets, usable):
    """Include small use sites for constants. Stop at four files and four reads."""
    paths = {p for _, p, _ in targets}
    seen = {(p, n) for _, p, n in targets}
    parts = []
    calls = reads = 0
    for term in dict.fromkeys(t for t, _, _ in targets if UPPER.fullmatch(t)):
        if reads >= 4:
            break
        try:
            calls += 1
            res = code.request(
                "tools/call",
                {"name": "code_structural_search", "arguments": {"pattern": term}},
            )
            if res.get("isError"):
                continue
            body = "\n".join(x["text"] for x in res["content"] if x["type"] == "text")
            samples = 0
            for path, number in HIT.findall(body):
                n = int(number)
                if path not in usable or (path, n) in seen:
                    continue
                if path not in paths and len(paths) >= 4:
                    continue
                seen.add((path, n))
                paths.add(path)
                calls += 1
                reads += 1
                raw = code.call(
                    "read", {"path": path, "start": max(1, n - 1), "end": n + 1}
                )
                if term in raw and len(raw) <= 600 and "const " + term not in raw:
                    parts.append(raw)
                    samples += 1
                if samples == 2 or reads >= 4:
                    break
        except (OSError, TinyError, ValueError, KeyError):
            continue
    return parts, calls


def excerpts(code, wanted, usable, hints, budget):
    """Read through the usual path checks, never pass raw analyzer output on."""
    count = 0
    targets = []
    try:
        for term in wanted:
            count += 1
            hits = locations(code, term, usable, hints)
            if not hits or len(hits) + len(targets) > 4:
                return "", count
            # Return all remaining candidates. Never resolve ambiguity by rank.
            targets.extend((term, p, line) for p, line in hits)
        parts = []
        for term, path, line in targets:
            count += 1
            raw = snippet(code, term, path, line)
            if not raw:
                return "", count
            limit = min(4200, budget // len(targets) - 2)
            if len(raw) > limit:
                raw = raw[: limit - 3].rsplit("\n", 1)[0] + "\n…"
            parts.append(raw)
        extra, probes = usage_windows(code, targets, usable)
        for value in extra:
            if len("\n\n".join([*parts, value])) <= budget:
                parts.append(value)
        return "\n\n".join(parts), count + probes
    except (OSError, TinyError, ValueError, KeyError):
        return "", count


def imports(code, question, path, text, usable):
    """One hop to a tracked Python module. Never load or evaluate project code."""
    if not path.endswith(".py") or not re.search(
        r"\b(import\w*|dependenc\w*|импорт\w*|зависимост\w*)", question[:6000], re.IGNORECASE
    ):
        return [], 0
    paths = []
    parent = PurePosixPath(path).parent
    for module in re.findall(r"^\d+ +from (\.?\w+) import ", text, re.MULTILINE):
        # An absolute import is resolved only at the root of the checkout.
        prefix = parent if module.startswith(".") else PurePosixPath(".")
        name = str(prefix / (module.lstrip(".") + ".py"))
        if name in usable and name != path and name not in paths:
            paths.append(name)
    parts = []
    for name in paths[:2]:
        try:
            value = code.call("read", {"path": name, "start": 1, "end": 40})
            if value and len(value) <= 1600:
                parts.append(value)
        except (OSError, TinyError, ValueError, KeyError):
            continue
    return parts, min(2, len(paths))


def focus(text, terms):
    if not terms or len(text) < 2400:
        return None
    path, _, rest = text.partition("\n")
    lines = rest.splitlines()
    if len(lines) < 48 or not all(row.partition(" ")[0].isdecimal() for row in lines):
        return None
    needle = re.compile(r"\b(?:" + "|".join(map(re.escape, terms)) + r")\b")
    hits = [i for i, row in enumerate(lines) if needle.search(row)]
    if not hits:
        return None
    keep = set()
    for i in hits:
        keep.update(range(max(0, i - 6), min(len(lines), i + 10)))
    if len(keep) * 4 > len(lines) * 3:
        return None
    output = [path, "Matches only. Use restore with the result ID for the full read."]
    last = -1
    for i in sorted(keep):
        if i != last + 1:
            output.append("…")
        output.append(lines[i])
        last = i
    if last + 1 < len(lines):
        output.append("…")
    return "\n".join(output)
