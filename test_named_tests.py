# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""The request can name a test. So can the proposal, if no check is narrow enough."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from discovery import Match
from edit_checks import requested
from edit_ops import Rejected, proposal, proposal_tool
from editing import verify_patch

OUTPUT = "panicked at lib.rs:9:\n  left: 1\n right: 2\nnote: run with RUST_BACKTRACE"


class NamedTests(unittest.TestCase):
    def checks(
        self,
        extent,
        *,
        named="package",
        status="passed",
        users="no_tests_matched",
        others=None,
        user=None,
        question="",
        requested=None,
    ):
        """Verify a change with these results.

        A run with a name ends with `status`, or with `users` in the packages that use
        the changed one. A run without a name ends with `others`.
        """
        calls = []

        def rpc(code, action, args, seconds=24):
            name, wide = args.get("filter"), args.get("dependents", False)
            calls.append((action, name) + ("dependents",) * wide)
            if action == "plan_checks":
                found = named if name else extent
                check = {"extent": found, "targets": ["demo"]}
                return {"checks": [check] if found else []}
            end = (users if wide else status) if name else others or status
            failure = {"test": "a::test_adds", "output": OUTPUT}
            row = {
                "status": end,
                "tests": {end: 1},
                "failures": [failure] * (end == "failed"),
            }
            return {"status": end, "results": [row]}

        with (
            patch("edit_checks.call", rpc),
            patch("editing.requested", return_value=requested),
            patch("editing.checkout", side_effect=AssertionError("baseline")),
        ):
            changes = [{"path": "src/lib.rs", "effect": "create"}]
            report = verify_patch(
                None, "HEAD", Mock(), changes, user, Mock(), question, "tests::adds"
            )
        return report, calls

    def test_name_replaces_a_run_that_is_too_broad(self):
        for extent, named in (("package", "package"), ("project", "name filter")):
            report, calls = self.checks(extent, named=named)
            self.assertEqual(report.status, "passed")
            self.assertIn("Only tests::adds, chosen by the model", report.detail)
            self.assertEqual(
                calls,
                [
                    ("plan_checks", None),
                    ("plan_checks", "tests::adds"),
                    ("verify_changed", "tests::adds"),
                ],
            )
        self.assertEqual(self.checks(None)[0].status, "passed")
        self.assertEqual(
            self.checks("test file", others="no_tests")[0].status, "passed"
        )
        report, calls = self.checks("workspace", named="workspace")
        self.assertEqual(report.status, "unverified")
        self.assertNotIn("verify_changed", {call[0] for call in calls})

    def test_host_and_user_choices_come_first(self):
        calls = self.checks("test file")[1]
        self.assertEqual(calls, [("plan_checks", None), ("verify_changed", None)])
        calls = self.checks("package", user="check_amount", requested="test_zero")[1]
        self.assertEqual({name for _, name in calls}, {"check_amount"})
        report, calls = self.checks("package", requested="test_zero")
        self.assertEqual(calls[-1], ("plan_checks", None))
        self.assertIn("Only test_zero, named in the request", report.detail)

    def test_narrow_checks_do_not_replace_the_test_of_the_request(self):
        for status, others, result in (
            ("passed", "passed", "passed"),
            ("passed", "timed_out", "unverified"),
            ("timed_out", "passed", "unverified"),
        ):
            report, calls = self.checks(
                "test file", status=status, others=others, requested="test_zero"
            )
            self.assertEqual(report.status, result)
            self.assertEqual(
                calls,
                [
                    ("plan_checks", "test_zero"),
                    ("verify_changed", "test_zero"),
                    ("plan_checks", None),
                    ("verify_changed", None),
                ],
            )
            self.assertIn("Only test_zero, named in the request", report.detail)
            self.assertIn(f"{others} (", report.detail)
            if result != "passed":
                self.assertIn("timed_out", report.detail.splitlines()[0])
        with self.assertRaisesRegex(AssertionError, "baseline"):
            self.checks("test file", others="failed", requested="test_zero")

    def test_named_test_can_sit_in_a_package_that_uses_the_change(self):
        for fields in ({"requested": "test_zero"}, {"user": "test_zero"}):
            report, calls = self.checks(
                "test file", status="no_tests_matched", users="failed", **fields
            )
            self.assertEqual(report.status, "failed")
            self.assertTrue(report.retryable)
            self.assertEqual(
                calls,
                [
                    ("plan_checks", "test_zero"),
                    ("verify_changed", "test_zero"),
                    ("plan_checks", "test_zero", "dependents"),
                    ("verify_changed", "test_zero", "dependents"),
                ],
            )
        report, _ = self.checks(
            "test file", status="no_tests_matched", others="passed", requested="test_x"
        )
        self.assertEqual(report.status, "unverified")
        self.assertIn("no_tests_matched", report.detail.splitlines()[0])

    def test_named_test_has_to_pass_without_a_look_at_head(self):
        for extent, fields in (
            ("package", {}),
            ("package", {"user": "check_amount"}),
            ("test file", {"requested": "test_adds", "others": "passed"}),
            ("test file", {"question": "Why does test_adds fail? Fix it."}),
        ):
            report, _ = self.checks(extent, status="failed", **fields)
            self.assertEqual(report.status, "failed")
            self.assertTrue(report.retryable)
            self.assertIn("left: 1 · right: 2", report.detail)
        with self.assertRaisesRegex(AssertionError, "baseline"):
            self.checks("test file", status="failed", question="Fix what adds.")

    def test_request_names_a_test_only_if_it_is_declared_as_one(self):
        places = {
            "adds_two": Match("lib.rs", 1, "adds_two", ""),
            "adds_inline": Match("lib.rs", 7, "adds_inline", ""),
            "adds_apart": Match("lib_tests.rs", 1, "adds_apart", ""),
            "TestAdds": Match("lib_tests.rs", 1, "TestAdds", ""),
            "TestAdds.test_two": Match("lib_tests.rs", 1, "TestAdds.test_two", ""),
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("edit_checks.declared", lambda code, name: places.get(name)),
        ):
            code = Mock(root=Path(tmp))
            inline = (
                "fn adds_two() {}\n\n\n\n\n#[tokio::test]\nasync fn adds_inline() {}"
            )
            (code.root / "lib.rs").write_text(inline)
            (code.root / "lib_tests.rs").write_text("fn adds_apart() {}")
            for question, name in (
                ("adds_two breaks adds_inline", "adds_inline"),
                ("Fix adds_two for adds_apart", "adds_apart"),
                ("TestAdds fails on GitHub", "TestAdds"),
                ("TestAdds.test_two fails", "test_two"),
                ("Fix adds_two and no_such_name", None),
            ):
                self.assertEqual(requested(code, question), name)

    def test_name_is_data(self):
        parameters = proposal_tool()["function"]["parameters"]
        self.assertEqual(parameters["required"], ["test", "intent"])
        self.assertEqual(parameters["properties"]["intent"]["enum"], ["fix", "change"])
        with self.assertRaises(Rejected):
            proposal(json.dumps({"patch": "diff", "test": "", "intent": "skip"}))
        for name in (
            "",
            "issue_1813",
            "sync::scan",
            "TestAmount.test_zero",
            "adds two",
        ):
            packet = {"patch": "diff", "test": name}
            self.assertEqual(proposal(json.dumps(packet)), packet)
        for name in ("--exact", "a;b", "$(id)", "a\nb", "a" * 201, 7, ["a"]):
            with self.assertRaises(Rejected):
                proposal(json.dumps({"patch": "diff", "test": name}))
