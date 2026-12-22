# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Regression cases for prod-code 0.7.1 and the verification gate."""

import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import TinyError
from edit_checks import summary, verify
from edit_flow import call, prepared
from edit_ops import Rejected, proposal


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
        self.assertEqual(
            summary(
                {"status": "passed", "results": [ok], "uncertain": ["schema"]}
            ).status,
            "unverified",
        )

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

    def test_only_complete_change_sets_may_wait_for_disk(self):
        code = Mock()
        code.root = Path.cwd()
        issue = {"severity": "error", "code": "reportMissingImports"}
        v = {
            "accepted": False,
            "analyzer_errors": 1,
            "reports": [{"file": "a.py", "items": [issue]}],
        }
        draft = {
            "files": [{}],
            "changes": [{"path": "a.py", "effect": "modify"}],
            "validation": v,
        }
        with (
            patch("edit_flow.call", return_value=draft),
            patch.object(Path, "is_file", return_value=True),
        ):
            with self.assertRaises(Rejected):
                prepared(code, {})
            draft["changes"].append({"path": "b.py", "effect": "create"})
            self.assertEqual(prepared(code, {})["recheck"], ["a.py"])
            issue["code"] = "unresolved_dependency"
            draft["changes"][1]["path"] = "new.module"
            self.assertEqual(prepared(code, {})["recheck"], ["a.py"])
            v["analyzer_errors"] = 2
            with self.assertRaises(Rejected):
                prepared(code, {})
