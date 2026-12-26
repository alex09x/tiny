# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Plan affected tests through prod-code. Keep test output out of model prompts."""

import ast
import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

import prefetch
from bridge import TinyError, clean
from check_route import runner
from discovery import declared
from edit_flow import call, idle_unsupported
from history import Git

NARROW = {"test file", "test files", "related tests", "test target"}
TEST_FILE = re.compile(
    r"^tests?_|^spec_|(?:^|[._-])(?:test|tests|spec)\.|tests?\.(?:java|cs|swift)$"
)
EMBEDDED = re.compile(
    rb"(?m)^[ \t]*(?:#\[(?:cfg\(test\)|(?:\w+::)?test)\]|(?:describe|it|test)\s*\(|def test_|class Test\w*)"
)
# A capital inside a word marks a name, such as TestAmount. Plain words are prose.
CAMEL = re.compile(r"[a-z][A-Z]")
# Attributes, comments and blank lines belong to the declaration below them.
HEADER = re.compile(rb"\s*(?:#\[.*\]|//.*)?\s*")
EXTERNAL = re.compile(rb"\s*(?:#\[.*\]\s*)?(?:pub(?:\(.*?\))?\s+)?mod\s+\w+\s*;\s*")


@dataclass(frozen=True)
class Result:
    status: str
    detail: str
    retryable: bool = False
    failures: frozenset = frozenset()
    scope: frozenset = frozenset()
    # No test ran, so a different selection can still find one.
    empty: bool = False


def gap(value):
    """The first reason why something was not checked."""
    items = [*(value.get("skipped") or []), *(value.get("uncertain") or [])]
    if not items:
        return ""
    first = items[0]
    return str(first.get("reason") if isinstance(first, dict) else first)[:220]


def tail(output):
    """The last lines, where Rust prints the compared values above a backtrace hint."""
    lines = [x.strip() for x in str(output or "").splitlines()]
    return " · ".join([x for x in lines if x and not x.startswith("note:")][-3:])[-300:]


def summary(value):
    rows = value.get("results") or []
    if not rows:
        return Result("unverified", "No test results")
    state = "passed"
    failed = False
    parts = []
    for r in rows:
        status = r.get("status", "unknown")
        counts = r.get("tests") or {}
        if status == "passed" and not counts.get("passed", 0):
            status = "no confirmed tests"
        if status != "passed":
            state = "unverified"
        named = counts.get("failed", 0) or r.get("failures") or r.get("diagnostics")
        if status == "failed" and named:
            failed = True
        parts.append(
            f"{r.get('project', '?')} {r.get('language', '?')} {status} "
            f"({counts.get('passed', 0)} passed, {counts.get('failed', 0)} failed)"
        )
        if r.get("stopped_by") == "idle_timeout_secs":
            parts.append("No progress for 60 seconds")
        elif r.get("stopped_by") == "timeout_secs":
            parts.append("Command time limit reached")
        if idle_unsupported(r):
            parts.append("Worker does not support the idle limit")
        if r.get("reason"):
            parts.append(str(r["reason"])[:220])
        elif status == "failed" and not named:
            # The tests did not start, for example because the compiler is too old.
            parts.append(tail(r.get("output")))
        for f in (r.get("failures") or [])[:3]:
            if not isinstance(f, dict):
                parts.append(str(f)[:180])
                continue
            # Include the failing test and its final assertion, never a full log.
            parts.append(str(f.get("test", ""))[:160] + " " + tail(f.get("output")))
        for item in (r.get("diagnostics") or [])[:3]:
            if not isinstance(item, dict):
                parts.append(str(item)[:180])
                continue
            parts.append(
                f"{item.get('file', '')}:{item.get('line', '')} {str(item.get('message', ''))[:150]}"
            )
    if (
        value.get("skipped")
        or value.get("uncertain")
        or value.get("status") not in ("passed", "ok")
    ):
        if gap(value):
            # The reason for the status comes first.
            place = 0 if state == "passed" else len(parts)
            parts.insert(place, "incomplete coverage: " + gap(value))
        state = "unverified"
    return Result("failed" if failed else state, clean("\n".join(parts))[:1500], failed)


def too_broad(checks, changes, test_name):
    """Say why a planned command covers more than the change."""
    folders = {PurePosixPath(x["path"]).parent for x in changes}
    for c in checks:
        extent = c.get("extent")
        if extent in NARROW or (test_name and extent in ("package", "name filter")):
            continue
        if extent != "package":
            return f"Refused broad test scope: {extent}"
        # A named package can span a whole crate. Only accept an explicit
        # directory target containing a changed file.
        targets = c.get("targets") or []
        project = PurePosixPath(c.get("project") or ".")
        if not targets or not all(
            (t == "." or t.startswith("./")) and project / t in folders for t in targets
        ):
            return "Package-wide tests require --test NAME"
    return ""


def run(code, changes, args):
    """Run the planned checks, unless they cover more than the change."""
    plan = call(code, "plan_checks", args)
    checks = plan.get("checks") or []
    refusal = too_broad(checks, changes, args.get("filter"))
    if not checks:
        refusal = "No affected tests. " + gap(plan)
    if refusal:
        return Result("unverified", refusal, empty=True)
    with runner(code, checks, args) as selected:
        result = call(selected, "verify_changed", args)
    scope = frozenset(
        (
            c.get("project"),
            c.get("language"),
            c.get("command"),
            tuple(c.get("targets", [])),
        )
        for c in checks
    )
    rows = result.get("results") or []
    report = replace(
        summary(result),
        failures=failures(result),
        scope=scope,
        empty=bool(rows)
        and all(r.get("status") in ("no_tests", "no_tests_matched") for r in rows),
    )
    if report.status == "passed" and (len(rows) < len(checks) or gap(plan)):
        detail = f"incomplete coverage: {gap(plan)}\n{report.detail}"
        return Result("unverified", detail)
    return report


def verify(code, changes, test_name=None):
    args = {"files": changes, "scope": "affected", "checks": ["test"]}
    if test_name:
        args["filter"] = test_name
    try:
        report = run(code, changes, args)
        if test_name and report.empty:
            # The test can belong to a package that uses the changed one.
            wider = run(code, changes, {**args, "dependents": True})
            report = report if wider.empty else wider
        return report
    except TinyError as exc:
        return Result("unverified", str(exc)[:300])


def external_modules(text):
    """Set apart test modules that a Rust file declares but keeps in other files.

    Production code can follow them. Their depth changes if a new block or comment
    encloses them, so an edit cannot disable them unnoticed.
    """
    found, rest, item, depth = set(), [], b"", 0
    for line in text.splitlines(keepends=True):
        item += line
        if HEADER.fullmatch(line):
            continue
        if b"#[cfg(test)]" in item and EXTERNAL.fullmatch(line):
            found.add((depth, item.strip()))
        else:
            rest.append(item)
        for opening, closing in ((b"{", b"}"), (b"/*", b"*/")):
            depth += line.count(opening) - line.count(closing)
        item = b""
    return found, b"".join(rest) + item


def is_test_file(name):
    path = PurePosixPath(name.lower())
    folders = {"test", "tests", "__tests__", "spec", "specs", "testing"}
    return bool(folders & set(path.parts) or TEST_FILE.search(path.name))


def requested(code, question, *, index=None):
    """Find a test that the user's request names."""
    words = [x for x in re.findall(r"\w+", question[:6000]) if CAMEL.search(x)]
    for name in dict.fromkeys(prefetch.names(question) + words[: prefetch.LIMIT]):
        try:
            match = declared(index if index is not None else code, name)
            if match is None:
                continue
            lines = (code.root / match.path).read_bytes().splitlines()[: match.line]
        except (TinyError, OSError):
            return None
        if is_test_file(match.path) or EMBEDDED.search(b"\n".join(lines[-4:])):
            # pytest matches one part of TestAmount.test_zero at a time.
            return name.rpartition(".")[2]
    return None


def awaited(report, question):
    """Tell if the request names a test that failed. Its failure on HEAD is no excuse."""
    words = set(re.findall(r"\w+", question))
    ids = (re.split(r"::|[./]", failure[-1])[-1] for failure in report.failures)
    return any(x in words and ("_" in x or CAMEL.search(x)) for x in ids)


def embedded_marker(name, code):
    """A Python docstring can show a test without declaring one."""
    first = EMBEDDED.search(code)
    if not first or not name.endswith(".py"):
        return first
    try:
        parsed = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, UnicodeError):
        return first
    examples = set()
    for node in ast.walk(parsed):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            doc = ast.get_docstring(node, clean=False)
            if doc and ">>>" not in doc:
                text = node.body[0].value
                examples.update(range(text.lineno + 1, text.end_lineno + 1))
    line = 1
    start = 0
    for match in EMBEDDED.finditer(code):
        line += code.count(b"\n", start, match.end())
        start = match.end()
        if line not in examples:
            return match
    return None


def touched_tests(tree, changes):
    """Existing tests cannot certify their own replacement, removal or move."""
    names = []
    for item in changes:
        if item["effect"] == "create":
            continue
        name = item["path"]
        if is_test_file(name):
            names.append(name)
            continue
        # Embedded test suites have no dedicated path. Compare the test section.
        modules, code = external_modules(Git(tree)._output("show", "HEAD:" + name))
        marker = embedded_marker(name, code)
        if not modules and not marker:
            continue
        if item["effect"] == "modify":
            kept, now = external_modules((tree / name).read_bytes())
            if modules <= kept and (not marker or now.endswith(code[marker.start() :])):
                continue
        names.append(name)
    return names


def failures(value):
    result = set()
    for row in value.get("results", []):
        if row.get("status") != "failed":
            continue
        count = (row.get("tests") or {}).get("failed", 0)
        ids = row.get("failures") or []
        if not count or len(ids) != count:
            return frozenset()
        for f in ids:
            if not isinstance(f, dict) or not f.get("test"):
                return frozenset()
            result.add((row.get("project"), row.get("language"), f["test"]))
    return frozenset(result)


def relative(report, before):
    if not report.retryable:
        return report
    if before.status == "passed":
        return report
    if not report.failures or not before.failures or before.scope != report.scope:
        return Result(
            "unverified", "Cannot establish a matching HEAD baseline. " + report.detail
        )
    old = report.failures & before.failures
    new = report.failures - before.failures
    if not new:
        return Result("unverified", "Same failing tests on HEAD. " + report.detail)
    if old:
        names = ", ".join(sorted(x[-1] for x in new))
        return Result(
            "failed", "New failing tests: " + names + ". " + report.detail, True
        )
    return report
