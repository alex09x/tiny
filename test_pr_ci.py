# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

import contextlib
import io
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge import TinyError
from pr_ci import actions_log, excerpt, follow
from test_pulls import BASE, BRANCH, HEAD, SLUG

NEXT = "c" * 40


def snap(head=HEAD, checks=("success",), **values):
    pr = {
        "state": "open",
        "draft": False,
        "merged": False,
        "mergeable": True,
        "mergeable_state": "clean",
        "head": {"sha": head, "ref": BRANCH, "repo": {"full_name": SLUG}},
        "base": {"sha": BASE, "ref": "main", "repo": {"full_name": SLUG}},
    }
    pr.update(values)
    return (
        pr,
        list(checks),
        [
            {
                "name": "build",
                "app": {"slug": "github-actions"},
                "id": 22,
                "head_sha": head,
                "conclusion": "failure",
            }
        ]
        if "failure" in checks
        else [],
    )


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.root = Path.cwd()
        self.args = runpy.run_path(str(self.root / "tiny"))["arguments"]
        self.emit = lambda _: None
        for name in (
            "snapshot",
            "repair",
            "actions_log",
            "merge",
            "time.sleep",
            "check_branch",
        ):
            mock = patch("pr_ci." + name)
            obj = mock.start()
            self.addCleanup(mock.stop)
            setattr(self, name.split(".")[-1], obj)
        self.actions_log.return_value = "AssertionError in sample"
        self.repair.return_value = NEXT
        self.merge.return_value = "merged"

    def run_flow(self, attempts=1, landing=True):
        return follow(
            self.root, SLUG, 7, HEAD, "main", attempts, landing, 45, None, self.emit
        )

    def test_repair_then_wait_then_merge_new_sha(self):
        self.snapshot.side_effect = [
            snap(checks=[]),
            snap(checks=["pending"]),
            snap(checks=["failure"]),
            snap(NEXT, ["pending"]),
            snap(NEXT),
        ]
        self.assertEqual(self.run_flow(), "merged")
        self.repair.assert_called_once()
        self.merge.assert_called_once_with(self.root, SLUG, 7, NEXT, "main", False)

    def test_github_can_show_old_head_temporarily_after_push(self):
        self.snapshot.side_effect = [
            snap(checks=["failure"]),
            snap(),
            snap(NEXT, ["pending"]),
            snap(NEXT),
        ]
        self.run_flow()
        self.repair.assert_called_once()
        self.merge.assert_called_once_with(self.root, SLUG, 7, NEXT, "main", False)

    def test_old_head_after_new_head_is_not_propagation(self):
        self.snapshot.side_effect = [
            snap(checks=["failure"]),
            snap(NEXT, ["pending"]),
            snap(),
        ]
        with self.assertRaises(TinyError):
            self.run_flow()
        self.merge.assert_not_called()

    def test_wait_never_writes_or_calls_model(self):
        self.snapshot.return_value = snap(checks=["failure"])
        with self.assertRaises(TinyError):
            self.run_flow(0, False)
        self.actions_log.assert_not_called()
        self.repair.assert_not_called()
        self.merge.assert_not_called()

    def test_repeat_and_changed_refs_stop(self):
        for second in [
            snap(NEXT, ["failure"]),
            snap("e" * 40),
            snap(
                NEXT, base={"sha": "d" * 40, "ref": "main", "repo": {"full_name": SLUG}}
            ),
        ]:
            self.snapshot.side_effect = [snap(checks=["failure"]), second]
            with self.assertRaises(TinyError):
                self.run_flow()
        self.merge.assert_not_called()

    def test_no_checks_never_counts_as_success(self):
        self.snapshot.return_value = snap(checks=[])
        with (
            patch("pr_ci.time.monotonic", side_effect=[0, 55, 99, 120]),
            self.assertRaises(TinyError),
        ):
            self.run_flow()
        self.merge.assert_not_called()

    def test_expired_wait_cannot_merge_late_success(self):
        self.snapshot.return_value = snap()
        with (
            patch("pr_ci.time.monotonic", side_effect=[0, 46]),
            self.assertRaises(TinyError),
        ):
            self.run_flow()
        self.merge.assert_not_called()

    def test_wrong_commit_in_actions_api_is_not_shared(self):
        with (
            patch("pr_ci.destination"),
            patch(
                "pr_ci.api", return_value={"head_sha": NEXT, "conclusion": "failure"}
            ),
            patch("pr_ci.executable") as exe,
        ):
            with self.assertRaises(TinyError):
                actions_log(self.root, SLUG, {"id": 22, "head_sha": HEAD})
            exe.assert_not_called()

    def test_cancelled_and_untrusted_failures_do_not_trigger_repair(self):
        for state in ("cancelled", "timed_out", "skipped", "error", "neutral"):
            self.snapshot.return_value = snap(checks=[state])
            with self.assertRaises(TinyError):
                self.run_flow()
        self.snapshot.return_value = snap(checks=["failure"])[0], ["failure"], []
        with self.assertRaises(TinyError):
            self.run_flow()
        self.repair.assert_not_called()

    def test_cli_flags(self):
        a = self.args(
            [
                "--commit",
                "fix",
                "--push",
                SLUG,
                "--pr",
                "main",
                "--fix-ci",
                "1",
                "--merge",
                "fix math",
            ]
        )
        self.assertEqual(
            (a.pr, a.fix_ci, a.merge, a.question), ("main", 1, True, "fix math")
        )
        self.assertEqual(self.args(["pr", "wait", SLUG, "7"]).action, "wait")
        recovery = self.args(
            ["pr", "fix", SLUG, "7", "--base", "main", "--head", HEAD, "--merge"]
        )
        self.assertTrue(recovery.merge_repair)
        self.assertFalse(recovery.merge)
        for flag in ("--merge", "--fix-ci"):
            with (
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                self.args(["pr", "status", SLUG, "7", flag])

    def test_log_limits(self):
        raw = (
            "line\n" * 10000
            + "\x1b[31mAssertionError: expected 5\x1b[0m\nAuthorization: Bearer dummy\nhttps://u:p@example.invalid/path\nMY_TOKEN=example\n"
        )
        clean = excerpt(raw)
        self.assertIn("expected 5", clean)
        for word in ("dummy", "u:p", "MY_TOKEN", "\x1b"):
            self.assertNotIn(word, clean)
        self.assertLessEqual(len(clean), 4000)
