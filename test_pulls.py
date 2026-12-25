# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge import TinyError
from pulls import create, merge, status

SLUG = "example/fixture"
BRANCH = "tiny/1234567890abcdef"
HEAD = "a" * 40
BASE = "b" * 40


class PullRequests(unittest.TestCase):
    def setUp(self):
        self.root = Path.cwd()
        self.info = {
            "number": 7,
            "state": "open",
            "draft": False,
            "merged": False,
            "mergeable": True,
            "mergeable_state": "clean",
            "head": {"sha": HEAD, "ref": BRANCH, "repo": {"full_name": SLUG}},
            "base": {"sha": BASE, "ref": "main", "repo": {"full_name": SLUG}},
        }
        self.checks = [{"status": "completed", "conclusion": "success"}]
        self.contexts = []
        self.write = []
        for target, effect in [
            ("pulls.destination", None),
            ("pulls.local_pair", lambda *_: (HEAD, BASE)),
            ("pulls.api", self.gh),
        ]:
            mock = patch(target, side_effect=effect)
            mock.start()
            self.addCleanup(mock.stop)

    def gh(self, root, slug, route, method="GET", body=None):
        self.assertEqual(slug, SLUG)
        if method != "GET":
            self.write.append((method, route, body))
            if method == "POST":
                return self.info
            return {"merged": True, "sha": "c" * 40}
        if route == "pulls/7":
            return self.info
        if "/check-runs" in route:
            return {"total_count": len(self.checks), "check_runs": self.checks}
        if "/status" in route:
            return {"total_count": len(self.contexts), "statuses": self.contexts}
        if route.startswith("git/ref/heads/"):
            return {"object": {"sha": BASE if route.endswith("main") else HEAD}}
        raise AssertionError(route)

    def test_create_and_merge_exact_commit(self):
        create(self.root, SLUG, BRANCH, "main", "Fix pagination")
        self.assertEqual(self.write[0][2]["head"], BRANCH)
        self.assertEqual(self.write[0][2]["base"], "main")
        self.assertIn(HEAD, status(self.root, SLUG, 7))
        self.assertEqual(len(self.write), 1)
        self.assertIn("c" * 40, merge(self.root, SLUG, 7, HEAD, "main", False))
        self.assertEqual(
            self.write[1],
            ("PUT", "pulls/7/merge", {"sha": HEAD, "merge_method": "merge"}),
        )

    def test_no_checks_is_explicit_and_never_overrides_failure(self):
        self.checks = []
        with self.assertRaises(TinyError):
            merge(self.root, SLUG, 7, HEAD, "main", False)
        self.contexts = [{"state": "pending"}]
        with self.assertRaises(TinyError):
            merge(self.root, SLUG, 7, HEAD, "main", True)
        self.contexts = []
        self.checks = [{"status": "completed", "conclusion": "failure"}]
        with self.assertRaises(TinyError):
            merge(self.root, SLUG, 7, HEAD, "main", True)
        self.assertFalse(self.write)
        self.checks = []
        merge(self.root, SLUG, 7, HEAD, "main", True)
        self.assertEqual(len(self.write), 1)

    def test_refuses_changed_head_base_fork_and_pending_review(self):
        for item, key, bad in (
            ("head", "sha", "d" * 40),
            ("head", "repo", {"full_name": "other/fixture"}),
            ("base", "ref", "release"),
            ("base", "sha", "e" * 40),
            (None, "mergeable", None),
            (None, "draft", True),
            (None, "state", "closed"),
            (None, "mergeable_state", "blocked"),
            (None, "mergeable_state", "dirty"),
        ):
            target = self.info[item] if item else self.info
            with (
                self.subTest(field=key),
                patch.dict(target, {key: bad}),
                self.assertRaises(TinyError),
            ):
                merge(self.root, SLUG, 7, HEAD, "main", False)
        self.assertFalse(self.write)

    def test_cannot_create_on_unrelated_remote_branch(self):
        with (
            patch("pulls.local_pair", return_value=("f" * 40, BASE)),
            self.assertRaises(TinyError),
        ):
            create(self.root, SLUG, BRANCH, "main", "Fix")
        self.assertFalse(self.write)

    def test_merged_status_reports_the_merge_commit(self):
        self.info.update(
            merged=True,
            state="closed",
            merge_commit_sha="c" * 40,
            mergeable_state="unknown",
        )
        text = status(self.root, SLUG, 7)
        self.assertIn("c" * 40, text)
        self.assertNotIn("unknown", text)
        self.assertFalse(self.write)

    def test_read_only_has_no_write_access(self):
        entry = runpy.run_path(str(self.root / "tiny"))
        from pulls import dispatch

        args = entry["arguments"](
            ["--read-only", "pr", "merge", SLUG, "7", "--head", HEAD, "--base", "main"]
        )
        with self.assertRaises(TinyError):
            dispatch(self.root, args)
        self.assertFalse(self.write)
