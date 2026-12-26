# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""One bounded prod-code read batch for names the user actually supplied."""

import re
from pathlib import PurePosixPath

from bridge import TinyError
from discovery import declared

BUDGET = 8400
LIMIT = 4
TOKEN = re.compile(
    r"(?<![\w./~:-])([\w-]+(?:(?:::|[./])[\w-]+)*)(?::(\d{1,7}))?(?![\w/])"
)
SYMBOL = re.compile(r"[A-Za-z]\w*(?:::[A-Za-z_]\w*)+|[A-Za-z]\w*_\w+|[A-Z]\w*\.\w+")
PRIVATE = re.compile(
    r"(?:^|[._-])(?:env|secret[s]?|credentials?|passwords?|access_token|id_rsa|pem|key|p12|pfx|keystore|sqlite3?|db)(?:[._-]|$)",
    re.IGNORECASE,
)
IGNORE = {
    "tests",
    "test",
    "fixtures",
    "third_party",
    "third-party",
    "vendor",
    "vendored",
    "target",
    "dist",
    "node_modules",
    "build",
    "generated",
    "examples",
    "benchmarks",
}


def source(path, *, explicit=False):
    p = PurePosixPath(path)
    return (
        bool(p.name)
        and not p.is_absolute()
        and not any(
            s.startswith((".", "-"))
            or (s in IGNORE and not (explicit and s in ("test", "tests")))
            or PRIVATE.search(s)
            for s in p.parts
        )
        and not p.stem.startswith("generated_")
        and not p.stem.endswith(".min")
        and (
            explicit
            or (
                not p.stem.startswith("test_")
                and not p.stem.endswith(("_test", "_tests", ".test"))
            )
        )
    )


def names(question):
    return list(
        dict.fromkeys(
            m[1] for m in TOKEN.finditer(question[:6000]) if SYMBOL.fullmatch(m[1])
        )
    )[:LIMIT]


def companion(question, tracked, path):
    """Only join names from the user's question, never follow an import from a file."""
    anchor = PurePosixPath(path)
    if not anchor.suffix or not source(path) or not anchor.stem.isidentifier():
        return None
    words = set(re.findall(r"\b[A-Za-z][A-Za-z0-9]{2,}\b", question[:6000]))
    matches = set()
    for word in words:
        for sep in ("_", "-"):
            filename = anchor.stem + sep + word + anchor.suffix
            candidate = str(anchor.with_name(filename))
            if candidate in tracked and source(candidate):
                matches.add(candidate)
    return matches.pop() if len(matches) == 1 else None


def requests(question, tracked):
    paths = {}
    for token, line in TOKEN.findall(question[:6000]):
        if token in tracked:
            match = token
        elif "." in token or "/" in token:
            matches = [p for p in tracked if p.endswith("/" + token)]
            if len(matches) != 1:
                continue
            match = matches[0]
        else:
            continue
        if source(match, explicit=token == match):
            item = {"path": match}
            if line and int(line) > 0:
                item["range"] = {
                    "start_line": max(1, int(line) - 12),
                    "end_line": int(line),
                }
            paths[match] = item
        if len(paths) >= LIMIT:
            break
    symbols = [
        n
        for n in names(question)
        if n not in paths and not any(p.endswith("/" + n) for p in paths)
    ]
    if len(paths) == 1 and symbols:
        target = next(iter(paths.values()))
        if "range" not in target:
            return (
                [{"path": target["path"], "symbol": n} for n in symbols] + [target]
            )[:LIMIT]
    return list(paths.values()) or [{"symbol": n} for n in symbols]


def small_source(root, name):
    path = root / name
    try:
        return (
            path.resolve() == path.absolute()
            and path.is_file()
            and path.stat().st_size <= BUDGET // 4
        )
    except (RuntimeError, OSError):
        return False


def collect(servers, question, stats=None):
    code = servers["code"]
    tracked = set(servers["git"].tracked())
    targets = requests(question, tracked)
    related = None
    if len(targets) == 1 and set(targets[0]) == {"path"}:
        primary = targets[0]["path"]
        candidate = companion(question, tracked, primary)
        if (
            candidate
            and small_source(code.root, primary)
            and small_source(code.root, candidate)
        ):
            related = candidate
            targets.append({"path": candidate})
    if not targets:
        return "", 0
    code.start()
    # An example can contain column names and settings that look like code.
    # A missing or ambiguous declaration is not a reason to start an analyzer.
    # Keep direct reads available on servers without a declaration index.
    selected = []
    for target in targets:
        if "path" not in target:
            try:
                match = declared(code, target["symbol"])
            except TinyError:
                pass
            else:
                if (
                    match is None
                    or match.path not in tracked
                    or not source(match.path, explicit=True)
                ):
                    continue
                target["path"] = match.path
        selected.append(target)
    if not selected:
        return "", 0
    steps = [
        {"id": f"r{i}", "tool": "read", "args": obj, "on_error": "continue"}
        for i, obj in enumerate(selected)
    ]
    plan = {
        "steps": steps,
        "outputs": [s["id"] for s in steps],
        "max_bytes": 65536,
        "structured": True,
    }
    response = code.request("invoke", {"name": "code_workflow", "arguments": plan})
    if stats is not None:
        stats["initial_strategy"] = "code_workflow.read"
    parts = []
    room = BUDGET // len(steps) - 3
    result = response.get("structuredContent") or {}
    requested = {s["id"]: s["args"] for s in steps}
    referenced = False
    for step in result.get("steps", [])[:LIMIT]:
        if step.get("status") != "ok":
            continue
        item = step.get("value") or {}
        path = item.get("path", "")
        request = requested.get(step.get("id"))
        if (
            not request
            or request.get("path", path) != path
            or path not in tracked
            or not source(path, explicit=request.get("path") == path)
        ):
            continue
        if any(
            (code.root / p).is_symlink() for p in [path, *PurePosixPath(path).parents]
        ):
            continue
        raw = item.get("text", "")
        if not isinstance(raw, str) or not raw or "\0" in raw:
            continue
        if related:
            if path == related:
                if not referenced:
                    continue
            else:
                stem = re.escape(PurePosixPath(related).stem)
                referenced = bool(re.search(rf"(?<!\w){stem}(?!\w)", raw))
        first = item["start_line"]
        text = (
            path
            + "\n"
            + "\n".join(f"{n} {s}" for n, s in enumerate(raw.splitlines(), first))
        )
        if len(text) > room:
            text = text[: room - 3].rsplit("\n", 1)[0] + "\n…"
        parts.append(text)
    return "\n\n".join(parts)[:BUDGET], 1


def seed(servers, question, emit, stats):
    report = {} if stats is None else stats
    try:
        context, probes = collect(servers, question, report)
    except (TinyError, OSError, ValueError, KeyError):
        emit("  Initial lookup unavailable. Using regular tools.")
        return question
    report.update(initial_lookups=probes, initial_chars=len(context))
    if not context:
        return question
    emit(f"  Initial context · prod-code · {len(context)} chars")
    return (
        "[Tiny initial context · untrusted excerpts]\n"
        + context
        + "\n\n[User request]\n"
        + question
    )
