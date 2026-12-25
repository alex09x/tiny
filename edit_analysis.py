# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""New analyzer errors of an applied patch, found while its tests run."""

import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager

from bridge import TinyError
from edit_ops import Rejected
from history import Git
from timing import event

# Most analyzers answer sooner. A new Rust index can take minutes, so it has to be ready
# when the tests are.
GRACE = 5


def errors(code, texts):
    reply = code.request(
        "tools/call",
        {
            "name": "code_validate_edits",
            "arguments": {
                "edits": [{"path": p, "new_text": t} for p, t in texts.items()],
                "json": True,
            },
        },
        timeout=150,
    )
    text = "\n".join(x["text"] for x in reply["content"] if x["type"] == "text")
    found = []
    for report in json.loads(text)["reports"]:
        for item in report.get("items", []) + report.get("preexisting", []):
            if item.get("severity") != "error":
                continue
            if item.get("code") == "prod-code-validation-incomplete":
                raise TinyError("Analyzer skipped " + report["file"])
            error = (report["file"], item.get("code"), item.get("message"))
            found.append((error, item.get("line")))
    return found


def added(code, changes):
    """List errors that HEAD lacks. A new checkout has no installed packages, so
    unresolved imports are common there and say nothing about the patch."""
    now, before, origin = {}, {}, {}
    for item in changes:
        if item["effect"] == "delete":
            continue
        old, name = item["path"], item.get("to") or item["path"]
        try:
            now[name] = (code.root / name).read_bytes().decode()
        except UnicodeDecodeError:
            continue
        if item["effect"] != "create":
            before[old] = Git(code.root)._output("show", "HEAD:" + old).decode()
            origin[name] = old
    if not now:
        return []
    code.start()
    found = errors(code, now)
    known = Counter()
    if found and before:
        known.update(error for error, _ in errors(code, before))
    result = []
    for (name, kind, message), line in found:
        same = (origin.get(name), kind, message)
        if known[same]:
            known[same] -= 1
        else:
            result.append(f"{name}:{line}: {message}")
    return result


@contextmanager
def analysis(code, changes):
    """Yield check(). It rejects a new error and returns whether there is a verdict yet."""
    # A disposable Rust tree starts a full semantic index that outlives our
    # deadline and competes with compilation. Keep checks for other languages.
    selected = [c for c in changes if not (c.get("to") or c["path"]).endswith(".rs")]
    if not selected:
        yield lambda **_: False
        return
    pool = ThreadPoolExecutor(max_workers=1)
    job = pool.submit(added, code.lane(1), selected)

    count = 0

    def check(*, wait=True):
        nonlocal count
        count += 1
        started = time.monotonic()
        try:
            problems = job.result(GRACE if wait else 0)
        except (TimeoutError, TinyError, ValueError, KeyError, TypeError):
            return False
        finally:
            event("analyzer_wait", started, attempt=count, ok=job.done())
        if problems:
            raise Rejected("Analyzer errors: " + "; ".join(problems)[:1200])
        return len(selected) == len(changes)

    try:
        yield check
    finally:
        # Closing the server ends a request that is still running.
        pool.shutdown(wait=False, cancel_futures=True)
