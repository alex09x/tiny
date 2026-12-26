# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""A bug needs a witness. Freeze it once it has reproduced on the original tree."""

import ast
import hashlib
import re
import time
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from bridge import clean
from edit_checks import Result, is_test_file, verify
from edit_flow import apply, call, diff, prepared
from edit_ops import Rejected, confined, path_name
from timing import trace_time

DEFAULT = "test_tiny_regression"
SUFFIXES = {".py", ".go", ".rs", ".ts", ".tsx", ".js", ".jsx", ".java", ".swift", ".rb"}
ADAPTER = """
import unittest as _unittest
class _TinyProbe(_unittest.TestCase):
    def test_tiny_regression(self):
        test_tiny_regression()
"""


@dataclass(frozen=True)
class Witness:
    path: str
    name: str
    source: str

    @classmethod
    def parse(cls, spec, benchmark):
        if not isinstance(spec, dict) or set(spec) - {"path", "name", "source"}:
            raise Rejected(
                "A fix needs repro with a test that fails on HEAD. Provide repro.source."
            )
        path = path_name(spec.get("path", DEFAULT + ".py"))
        name = spec.get("name", DEFAULT)
        source = spec.get("source", "")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_]\w{0,139}", name):
            raise Rejected("Use one test identifier for repro.name")
        if not isinstance(source, str) or len(source.encode()) > 12288:
            raise Rejected("Use a small test file for repro.source (at most 12 KiB)")
        file = PurePosixPath(path)
        if not is_test_file(path) or file.suffix not in SUFFIXES:
            raise Rejected("Use a project test file for repro.path")
        if benchmark:
            if path != DEFAULT + ".py" or name != DEFAULT or not source:
                raise Rejected(
                    "Supply only repro.source with def test_tiny_regression(): and an assertion"
                )
            check_function(source)
        if source and name not in source:
            raise Rejected("repro.source must define repro.name")
        if not source and not spec.get("path"):
            raise Rejected("Name an existing test file and test or supply repro.source")
        return cls(path, name, source)

    def install(self, code, benchmark, *, cleanup=None):
        target = confined(code.root, self.path)
        if not self.source:
            if not target.is_file():
                raise Rejected("Reproduction test does not exist on HEAD")
            return [{"path": self.path, "effect": "modify"}], b""
        if target.exists():
            raise Rejected(
                "Reproduction needs a new file. Leave existing tests intact."
            )
        text = (
            self.source
            + ("" if self.source.endswith("\n") else "\n")
            + (ADAPTER if benchmark else "")
        )
        edit = {"op": "create_file", "path": self.path, "text": text}
        written = apply(code, prepared(code, {"edits": [edit]}))
        if cleanup is not None:
            cleanup.callback(
                call, code, "rollback", {"checkpoint": written["checkpoint"]}
            )
        if written["touched"] != [self.path] or target.read_bytes() != text.encode():
            raise Rejected("The reproduction file differs from the proposal")
        return written["changes"], diff(code.root, written) if benchmark else b""


def check_function(source):
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as exc:
        raise Rejected("Invalid Python reproduction: " + str(exc)[:140]) from exc
    functions = [
        n for n in tree.body if not isinstance(n, (ast.Import, ast.ImportFrom))
    ]
    if (
        len(functions) != 1
        or not isinstance(functions[0], ast.FunctionDef)
        or functions[0].name != DEFAULT
        or functions[0].decorator_list
    ):
        raise Rejected(
            "Supply imports and a single def test_tiny_regression(): without decorators"
        )
    if not any(isinstance(child, ast.Assert) for child in ast.walk(functions[0])):
        raise Rejected(
            "Reproduce the user's symptom with an assert on observed behavior"
        )


def native(code, witness, changes):
    result = verify(code, changes, witness.name)
    if result.status == "failed" and not any(
        re.split(r"::|[./]", entry[-1])[-1].split("[")[0] == witness.name
        for entry in result.failures
    ):
        return Result("unverified", "No matched failing regression. " + result.detail)
    return result


class Proof:
    def __init__(self):
        self.required = False
        self.locked = None
        self.overlay = b""
        self.state = "none"
        self.before = None
        self.current = None
        self.reminders = 0
        self.redirected = False
        self.offered_summary = False

    def review(self, status, reuse=False):
        self.offered_summary = reuse
        finish = (
            "If the patch is complete and your proposed summary is accurate, reply only ACCEPT. "
            "Tiny will show that summary. If only the wording is wrong, give a corrected summary."
            if reuse
            else "Otherwise summarize or continue only the requested Git actions."
        )
        return (
            status
            + "\nThe locked example failed on HEAD and passed here. Before finishing, compare the fix with every requested behavior. "
            "Look for an analogous path or boundary the example misses. Check existing contracts and tests. "
            "Use run if needed. If incomplete, propose a corrected full patch with repro omitted. "
            + finish
        )

    def final_text(self, editor, answer):
        if (
            self.offered_summary
            and editor.stop == "verified"
            and self.state == "green"
            and editor.summary
            and isinstance(answer, str)
            and answer.strip() == "ACCEPT"
        ):
            return editor.summary
        return answer

    def redirect_repeat(self, report):
        """Give a failed fix one chance to change direction without running it twice."""
        if self.redirected or self.state != "red" or not self.locked:
            return None
        if not report or report.status != "failed" or not report.retryable:
            return None
        self.redirected = True
        return (
            "This proposal was already tested. Latest failure: "
            + report.detail[:450]
            + "\nInspect the implementation and an existing example before retrying. "
            "Find the assumption that failed. Submit a different complete fix or explain the blocker. "
            "The regression is locked. Repeating a previous draft again stops the repair."
        )

    def retry_text(self, editor, messages, answer, left):
        if editor.stop or not (editor.open or self.required):
            return False
        if left < 2 or self.reminders >= 2:
            return False
        self.reminders += 1
        messages.extend(
            [
                {"role": "assistant", "content": answer or ""},
                {
                    "role": "user",
                    "content": "Host checks are still incomplete. Correct the last failure and submit a full proposal. Explain a concrete blocker if you cannot continue.",
                },
            ]
        )
        return True

    def incomplete(self, editor, answer, final):
        editor.stop = editor.stop or ("budget" if final else "blocked")
        cause = editor.error or (editor.report.detail if editor.report else answer)
        return f"Fix not verified ({editor.stop}). {cause or 'No patch.'}"

    def select(self, intent, spec, benchmark):
        if benchmark or intent == "fix" or spec is not None:
            self.required = True
        if not self.required:
            return
        if self.locked and spec is None:
            self.current = self.locked
        else:
            self.current = Witness.parse(spec, benchmark)
            if self.locked and self.current != self.locked:
                raise Rejected(
                    "The test reproduced on HEAD and is locked. Omit repro to reuse it."
                )

    def establish(self, control, benchmark, emit):
        witness = self.current
        start = time.monotonic()
        try:
            changes, overlay = witness.install(control, benchmark)
            if benchmark:
                from benchmarks.verified.probe import run_probe

                result = run_probe(control, overlay)
            else:
                result = native(control, witness, changes)
        finally:
            trace_time("repro_base", start)
        emit(
            "  Reproduction on HEAD · "
            + result.status
            + " · "
            + clean(result.detail)[:350]
        )
        if result.status != "failed":
            self.state = "not_reproduced"
            raise Rejected(
                "The regression must fail on unchanged HEAD. "
                + result.status
                + ": "
                + clean(result.detail)[:360]
                + ". Correct the test and resubmit the full change."
            )
        self.locked = witness
        self.before = result
        self.overlay = overlay
        self.state = "red"

    def check(self, code, data, paths, benchmark, emit):
        witness = self.locked
        if witness.path in paths:
            raise Rejected("A fix cannot change its reproduction file")
        start = time.monotonic()
        try:
            if benchmark:
                from benchmarks.verified.probe import run_probe

                result = run_probe(code, data + self.overlay)
            else:
                with ExitStack() as cleanup:
                    changes, _ = witness.install(code, False, cleanup=cleanup)
                    result = native(code, witness, changes)
                if witness.source and confined(code.root, witness.path).exists():
                    raise Rejected("Temporary test still present after rollback")
                if result.scope != self.before.scope:
                    result = Result(
                        "unverified",
                        "The regression runner changed between HEAD and the candidate.",
                    )
        finally:
            trace_time("repro_patch", start)
        self.state = {"passed": "green", "failed": "red"}.get(
            result.status, "unverified"
        )
        emit(
            "  Reproduction on patch · "
            + result.status
            + " · "
            + clean(result.detail)[:350]
        )
        if self.state == "green":
            return None
        return replace(
            result,
            retryable=True,
            detail="Locked regression on patch: " + result.detail[:400],
        )

    def project_selector(self, suggested):
        # The temporary test is absent when the project checks run.
        if (
            self.locked
            and self.locked.source
            and suggested in (self.locked.name, self.locked.path)
        ):
            return None
        return suggested

    def verify_candidate(self, code, data, paths, benchmark, emit, project_checks):
        failure = self.check(code, data, paths, benchmark, emit)
        emit("  Regression · " + self.receipt())
        if failure and failure.status == "failed":
            emit("  Project checks deferred · regression still fails")
            return failure
        report = project_checks()
        if failure is None:
            return (
                report if report.status == "passed" else replace(report, retryable=True)
            )
        return replace(
            failure,
            detail=f"{failure.detail}\nOther checks: {report.status} {report.detail[:250]}",
        )

    def receipt(self):
        if not self.locked:
            return self.state
        return (
            self.state
            + " · "
            + hashlib.sha256(repr(self.locked).encode()).hexdigest()[:12]
        )
