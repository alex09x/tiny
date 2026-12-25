# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Exercise old and new MCP contracts without starting a build."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from bridge import TinyError
from discovery import Match
from edit_analysis import analysis
from edit_checks import requested, summary
from edit_flow import call
from transport import Transport


def reply(text):
    return {"content": [{"type": "text", "text": text}], "isError": False}


class Budgets(unittest.TestCase):
    def setUp(self):
        self.code = Mock(names={"code_run_result", "code_workflow"}, idle_checks=True)
        self.value = {"results": [{"status": "passed", "tests": {"passed": 1}}]}
        self.report = {
            "structuredContent": {
                "status": "complete",
                "steps": [{"status": "ok", "value": self.value}],
            }
        }
        self.pending = reply(
            "code_workflow is still running after 240s, as run `run-3`; it goes on"
        )
        self.wait = reply(
            "code_workflow run `run-3` is still running, 480s after it started; call code_run_result again."
        )

    def check(self):
        return call(self.code, "verify_changed", {"timeout_secs": 140}, seconds=148)

    def test_server_must_advertise_both_capabilities(self):
        client = Transport(Path.cwd(), "code")
        for advertised, collector in ((True, True), (False, True), (True, False)):
            names = [
                {
                    "name": "code_workflow",
                    "inputSchema": {
                        "description": "idle_timeout_secs"
                        if advertised
                        else "timeout_secs"
                    },
                }
            ]
            if collector:
                names.append({"name": "code_run_result"})
            with (
                patch("transport.subprocess.Popen"),
                patch.object(client, "write"),
                patch.object(client, "request", side_effect=[{}, {"tools": names}]),
            ):
                client.connect("stub", [], {})
            self.assertEqual(client.idle_checks, advertised and collector)
            client.disconnect()
            self.assertFalse(client.idle_checks)

    def test_wait_for_same_run_no_resubmission(self):
        self.code.request.side_effect = [self.pending, self.wait, self.report]
        with patch("edit_flow.time.monotonic", side_effect=[0, 240, 480]):
            self.assertEqual(self.check(), self.value)
        first, second, third = self.code.request.call_args_list
        request = first.args[1]["arguments"]
        self.assertEqual(request["timeout_ms"], 600000)
        self.assertEqual(first.kwargs["timeout"], 250)
        self.assertEqual(
            request["steps"][0]["args"], {"idle_timeout_secs": 60, "timeout_secs": 540}
        )
        for rpc in (second, third):
            self.assertEqual(rpc.args[1]["name"], "code_run_result")
            self.assertEqual(rpc.args[1]["arguments"]["run"], "run-3")
            self.assertLessEqual(rpc.kwargs["timeout"], 250)

    def test_old_client_uses_original_limits(self):
        self.code.idle_checks = False
        self.code.request.return_value = self.report
        self.check()
        request = self.code.request.call_args.args[1]["arguments"]
        self.assertEqual(request["timeout_ms"], 148000)
        self.assertEqual(request["steps"][0]["args"], {"timeout_secs": 140})

    def test_deadline_and_wrong_id_stop_without_replay(self):
        self.code.request.side_effect = [self.pending]
        with (
            patch("edit_flow.time.monotonic", side_effect=[0, 606]),
            self.assertRaisesRegex(TinyError, "deadline"),
        ):
            self.check()
        self.code.request.side_effect = [
            self.pending,
            reply("code_workflow run `run-4` is still running, 480s"),
        ]
        with self.assertRaisesRegex(TinyError, "Incomplete"):
            self.check()
        self.assertEqual(self.code.request.call_count, 3)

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
