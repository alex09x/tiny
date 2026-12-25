# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Check native verification and analysis budgets without running a build."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from bridge import Server
from discovery import Match
from edit_analysis import analysis
from edit_checks import requested, summary
from edit_flow import call
from editing import Proposals


class Budgets(unittest.TestCase):
    def setUp(self):
        self.code = Mock(
            names={"code_workflow"},
            idle_checks=True,
            unsupported=set(),
        )
        self.value = {"results": [{"status": "passed", "tests": {"passed": 1}}]}
        self.report = {
            "structuredContent": {
                "status": "complete",
                "steps": [{"status": "ok", "value": self.value}],
            }
        }

    def check(self):
        return call(self.code, "verify_changed", {"checks": ["test"]})

    def test_progress_aware_check_stays_on_one_connection(self):
        self.code.request.return_value = self.report
        self.assertEqual(self.check(), self.value)
        self.code.request.assert_called_once()
        request = self.code.request.call_args.args[1]["arguments"]
        self.assertNotIn("timeout_ms", request)
        self.assertEqual(
            request["steps"][0]["args"], {"checks": ["test"], "idle_timeout_secs": 60}
        )

    def test_unsupported_node_downgrades_next_check_only(self):
        self.value["results"][0]["diagnostics"] = [
            "warning: [idle-timeout-unsupported] Old worker"
        ]
        self.value["status"] = "passed"
        self.code.request.return_value = self.report
        result = summary(self.check())
        self.assertEqual(result.status, "passed")
        self.assertIn("Worker does not support", result.detail)
        self.code.request.assert_called_once()
        self.assertIn(
            "idle_timeout_secs",
            self.code.request.call_args.args[1]["arguments"]["steps"][0]["args"],
        )
        self.check()
        self.assertEqual(
            self.code.request.call_args.args[1]["arguments"]["steps"][0]["args"],
            {"checks": ["test"]},
        )

    def test_downgrade_survives_new_worktree_but_not_new_session(self):
        root = Path.cwd()
        index = Server(root, "code")
        initial = Proposals(root, index=index)
        initial.unsupported.add("idle_timeout_secs")
        index.disconnect()
        self.assertIn("idle_timeout_secs", Proposals(root, index=index).unsupported)
        self.assertFalse(Proposals(root, index=Server(root, "code")).unsupported)

    def test_partial_workflow_retains_idle_reason(self):
        self.code.request.return_value = {
            "isError": False,
            "structuredContent": {
                "status": "partial",
                "steps": [
                    {
                        "status": "error",
                        "value": {
                            "results": [
                                {
                                    "status": "timed_out",
                                    "stopped_by": "idle_timeout_secs",
                                }
                            ]
                        },
                    }
                ],
            },
        }
        verdict = summary(self.check())
        self.assertEqual(verdict.status, "unverified")
        self.assertIn("No progress", verdict.detail)

    def test_without_idle_support_only_the_command_cap_applies(self):
        self.code.idle_checks = False
        self.code.request.return_value = self.report
        self.check()
        request = self.code.request.call_args.args[1]["arguments"]
        self.assertNotIn("timeout_ms", request)
        self.assertEqual(request["steps"][0]["args"], {"checks": ["test"]})

    def test_idle_and_command_cap_are_distinct(self):
        for limit, text in (
            ("idle_timeout_secs", "No progress"),
            ("timeout_secs", "Command time limit"),
        ):
            r = summary({"results": [{"status": "timed_out", "stopped_by": limit}]})
            self.assertEqual(r.status, "unverified")
            self.assertIn(text, r.detail)

    def test_cold_rust_and_mixed_project(self):
        rust = {"path": "src/lib.rs", "effect": "modify"}
        python = {"path": "app.py", "effect": "modify"}
        with analysis(self.code, [rust]) as check:
            self.assertFalse(check(wait=False))
            self.assertFalse(check())
        self.code.lane.assert_not_called()
        with (
            patch("edit_analysis.added", return_value=[]) as added,
            analysis(self.code, [rust, python]) as check,
        ):
            self.assertFalse(check())
            added.assert_called_once_with(self.code.lane.return_value, [python])

    def test_only_final_check_waits(self):
        job = Mock()
        job.result.side_effect = [TimeoutError, []]
        with patch("edit_analysis.ThreadPoolExecutor") as pool:
            pool.return_value.submit.return_value = job
            with analysis(self.code, [{"path": "app.py"}]) as check:
                self.assertFalse(check(wait=False))
                self.assertTrue(check())
            self.assertEqual([x.args[0] for x in job.result.call_args_list], [0, 5])

    def test_resolve_test_from_existing_index(self):
        original = Mock()
        with TemporaryDirectory() as path:
            self.code.root = Path(path)
            (self.code.root / "lib.rs").write_text("#[test]\nfn check_count() {}")
            with patch(
                "edit_checks.declared",
                return_value=Match("lib.rs", 2, "check_count", ""),
            ) as lookup:
                self.assertEqual(
                    requested(self.code, "Fix check_count", index=original),
                    "check_count",
                )
                lookup.assert_called_once_with(original, "check_count")
