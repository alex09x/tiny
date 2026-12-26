# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Regression cases for prod-code 0.7.1 and the verification gate."""

import json
import unittest
from unittest.mock import Mock, patch

from bridge import TinyError
from edit_checks import summary, touched_tests, verify
from edit_flow import call
from edit_ops import Rejected, proposal

EXTERNAL = b"""use std::fs;

#[cfg(test)]
#[path = "unit_tests.rs"]
mod tests;

fn value() -> u32 { 1 }
"""
INLINE = b"""
#[cfg(test)]
mod inline {
    #[test]
    fn one() { assert_eq!(super::value(), 1) }
}
"""


class ExistingTests(unittest.TestCase):
    def touched(self, before, after, effect="modify", path="src/value.rs"):
        tree = Mock()
        tree.__truediv__ = Mock(return_value=Mock(read_bytes=lambda: after))
        with patch("edit_checks.Git") as git:
            git.return_value._output.return_value = before
            return touched_tests(tree, [{"effect": effect, "path": path}])

    def test_external_module_does_not_cover_the_code_below_it(self):
        fixed = EXTERNAL.replace(b"{ 1 }", b"{ 2 }")
        self.assertEqual(self.touched(EXTERNAL, fixed), [])
        self.assertEqual(self.touched(EXTERNAL + INLINE, fixed + INLINE), [])
        one_line = b"#[cfg(test)] pub(crate) mod tests;\nfn value() -> u32 { 1 }\n"
        self.assertEqual(self.touched(one_line, one_line.replace(b"1", b"2")), [])
        extra = b"#[cfg(test)]\nmod more_tests;\n"
        self.assertEqual(self.touched(EXTERNAL, extra + fixed), [])

    def test_external_declaration_stays_protected(self):
        declaration = EXTERNAL[EXTERNAL.index(b"#[cfg") : EXTERNAL.index(b"\nfn")]
        for new in (
            b"",
            b"mod tests;\n",
            declaration.replace(b"unit_tests", b"other_tests"),
            declaration.replace(b"mod tests", b"mod checks"),
            declaration.replace(b"cfg(test)", b"cfg(any())"),
            b"#[cfg(any())]\n" + declaration,
            b"#[cfg(any())]\n// Later\n\n" + declaration,
            b"#[cfg(any())]\nmod off {\n" + declaration + b"}\n",
            b"/*\n" + declaration + b"*/\n",
        ):
            with self.subTest(new=new):
                after = EXTERNAL.replace(declaration, new)
                self.assertNotEqual(after, EXTERNAL)
                self.assertEqual(self.touched(EXTERNAL, after), ["src/value.rs"])
        for effect in ("delete", "move"):
            self.assertEqual(self.touched(EXTERNAL, EXTERNAL, effect), ["src/value.rs"])

    def test_python_example_does_not_cover_production_code(self):
        path = "pkg/queue.py"
        doc = b'class Example:\n    """See this example::\n\n        def test_publish():\n            pass\n    """\n'
        old = doc + b"    def send(self): return 0\n"
        new = old.replace(b"return 0", b"return 1")
        self.assertEqual(self.touched(old, new, path=path), [])
        test = b"\ndef test_real():\n    assert Example().send() == 1\n"
        self.assertEqual(self.touched(old + test, new + test, path=path), [])
        self.assertEqual(self.touched(old + test, new, path=path), [path])
        self.assertEqual(
            self.touched(old + test, new + test.replace(b"== 1", b"== 0"), path=path),
            [path],
        )
        self.assertEqual(
            self.touched(old, new, path="tests/queue.py"), ["tests/queue.py"]
        )

    def test_ambiguous_python_test_markers_remain_protected(self):
        for body in (
            b'"""\n>>> run()\ndef test_x(): pass\n"""\n',
            b'source="""\ndef test_x(): pass\n"""\n',
            b"def test_x():\n    invalid !!!\n",
        ):
            self.assertEqual(self.touched(body, b"", path="pkg/app.py"), ["pkg/app.py"])

    def test_inline_tests_stay_protected(self):
        for before in (INLINE, EXTERNAL + INLINE):
            for new in (
                INLINE.replace(b"(), 1", b"(), 2"),
                INLINE.replace(b"    #[test]", b"    #[ignore]\n    #[test]"),
                b"",
            ):
                self.assertEqual(
                    self.touched(before, before.replace(INLINE, new)), ["src/value.rs"]
                )

    def test_file_of_an_external_module_is_a_test_file(self):
        for name in ("src/tests.rs", "src/unit_tests.rs", "src/tests_sync.rs"):
            self.assertEqual(self.touched(b"", b"x", path=name), [name])
        self.assertEqual(self.touched(b"", b"x", path="src/latest.rs"), [])


class WorkflowTests(unittest.TestCase):
    def test_change_set_language(self):
        edits = [
            {"op": "insert_after", "path": "a.py", "anchor": "a", "text": "b"},
            {"op": "append", "path": "a.py", "text": "c"},
            {
                "op": "delete_range",
                "path": "x.go",
                "range": {"start_line": 4, "end_line": 6},
            },
            {"op": "create_file", "path": "p/x.py", "text": "n=1"},
            {"op": "move_file", "path": "a.py", "to": "lib/a.py"},
            {"op": "replace_body", "symbol": "A::f", "text": "return true"},
            {"op": "set_doc", "symbol": "A::f", "text": "Test"},
            {"op": "add_import", "path": "a.py", "import": "from p import x"},
            {"op": "replace", "handle": "p/x.py#1-1@aaaa.bbbb", "text": "n=2"},
            {
                "op": "refactor",
                "tool": "code_rename",
                "args": {"symbol": "A", "new_name": "B"},
            },
        ]
        self.assertEqual(proposal(json.dumps({"edits": edits}))["edits"], edits)
        self.assertEqual(proposal('{"patch":"diff text"}'), {"patch": "diff text"})
        for change in (
            {"op": "move_file", "path": "a.py", "to": "../lib/a.py"},
            {"op": "replace", "old": "a", "path": "x", "new": "b", "apply": True},
            {"op": "refactor", "tool": "code_move", "args": {"force": True}},
            {"op": "refactor", "tool": "code_move", "args": {"path": {"$ref": "a"}}},
        ):
            with self.assertRaises(Rejected):
                proposal(json.dumps({"edits": [change]}))

    def test_rust_no_match_diagnostic_is_a_string(self):
        report = summary(
            {
                "results": [
                    {
                        "status": "no_tests_matched",
                        "diagnostics": ["No Rust tests matched"],
                    }
                ]
            }
        )
        self.assertIn("No Rust tests matched", report.detail)
        self.assertEqual(report.status, "unverified")
        self.assertFalse(report.retryable)

    def test_run_that_never_reached_the_tests_says_why(self):
        output = "Mitts Build test\n  rustc 1.97.1 is not supported by demo@1.0\n"
        row = {"status": "failed", "tests": {"failed": 0}, "output": output}
        report = summary({"status": "failed", "results": [row]})
        self.assertIn("rustc 1.97.1 is not supported", report.detail)
        self.assertEqual((report.status, report.retryable), ("unverified", False))

    def test_no_matching_test_is_never_a_pass(self):
        for s in (
            "no_tests",
            "no_tests_matched",
            "not_started",
            "tool_unavailable",
            "timed_out",
            "not_confirmed",
            "passed",
        ):
            report = summary(
                {"status": "passed", "results": [{"status": s, "tests": {"passed": 0}}]}
            )
            self.assertEqual(report.status, "unverified")
            self.assertFalse(report.retryable)

    def test_partial_results_keep_success_and_failure(self):
        ok = {"status": "passed", "project": "python", "tests": {"passed": 2}}
        fail = {
            "status": "failed",
            "project": "go",
            "tests": {"failed": 1},
            "failures": [{"test": "TestAmount", "output": "expected 12"}],
        }
        report = summary({"status": "failed", "results": [ok, fail]})
        self.assertEqual(report.status, "failed")
        self.assertIn("TestAmount", report.detail)
        self.assertIn("2 passed", report.detail)
        self.assertTrue(report.retryable)
        report = summary({"status": "passed", "results": [ok], "uncertain": ["schema"]})
        self.assertEqual(report.status, "unverified")
        self.assertTrue(report.detail.startswith("incomplete coverage: schema"))

    def test_first_line_has_the_reason_for_the_status(self):
        late = {"status": "timed_out", "project": "."}
        refused = {"status": "not_started", "project": ".", "reason": "disk is full"}
        for row, reason in ((late, "timed_out"), (refused, "not_started")):
            report = summary({"results": [row], "uncertain": ["schema"]})
            self.assertIn(reason, report.detail.splitlines()[0])
            self.assertIn("incomplete coverage: schema", report.detail)
        self.assertIn("disk is full", report.detail)

    def test_plan_precedes_execution_and_keeps_filter(self):
        changes = [{"effect": "modify", "path": "src/lib.rs"}]
        plan = {"checks": [{"extent": "package", "language": "rust"}]}
        with patch("edit_checks.call", return_value=plan) as rpc:
            self.assertEqual(verify(None, changes).status, "unverified")
            self.assertEqual(rpc.call_count, 1)
        result = {
            "status": "passed",
            "results": [{"status": "passed", "tests": {"passed": 1}}],
        }
        with patch("edit_checks.call", side_effect=[plan, result]) as rpc:
            self.assertEqual(verify(None, changes, "check_amount").status, "passed")
            self.assertEqual(
                [a.args[1] for a in rpc.call_args_list],
                ["plan_checks", "verify_changed"],
            )
            for a in rpc.call_args_list:
                self.assertEqual(a.args[2]["filter"], "check_amount")
                self.assertEqual(a.args[2]["scope"], "affected")
                self.assertEqual(a.args[2]["files"], changes)

    def test_package_scope_follows_the_plan_without_language_dispatch(self):
        plan = {
            "checks": [{"extent": "package", "project": "demo", "targets": ["./pkg"]}]
        }
        result = {
            "status": "passed",
            "results": [{"status": "passed", "tests": {"passed": 1}}],
        }
        changes = [{"path": "demo/pkg/file.any", "effect": "modify"}]
        with patch("edit_checks.call", side_effect=[plan, result]):
            self.assertEqual(verify(None, changes).status, "passed")
        for target in ("./pkg/...", "./other", "named-package"):
            plan["checks"][0]["targets"] = [target]
            with patch("edit_checks.call", return_value=plan) as rpc:
                self.assertEqual(verify(None, changes).status, "unverified")
                self.assertEqual(rpc.call_count, 1)

    def test_refused_call_keeps_the_reason_of_prod_code(self):
        code = Mock(root="/work/tree", names={"code_workflow"})
        text = "Call in /work/tree timed out after 150s\n\nPlease report prod-code bugs"
        code.request.return_value = {
            "isError": True,
            "content": [{"type": "text", "text": text}],
        }
        reason = r"^verify_changed: Call in \. timed out after 150s$"
        with self.assertRaisesRegex(TinyError, reason):
            call(code, "verify_changed", {})

    def test_truncated_preview_never_authorizes_writing(self):
        code = Mock()
        code.names = {"code_workflow"}
        code.request.return_value = {
            "structuredContent": {
                "truncated": True,
                "status": "complete",
                "steps": [{}],
            }
        }
        with self.assertRaises(TinyError):
            call(code, "preview", {})
        self.assertNotIn("apply", code.request.call_args.args[1]["arguments"])
