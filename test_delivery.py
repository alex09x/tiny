# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from benchmarks import commit, git
from bridge import TinyError
from delivery import deliver, destination, validate_options


class Delivery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "config", "user.email", "test@example.invalid")
        f = self.root / "lib.py"
        f.write_text("a = 1\n")
        commit(self.root, "base")
        base = git(self.root, "rev-parse", "HEAD").decode().strip()
        f.write_text("a = 2\n")
        data = git(self.root, "diff")
        f.write_text("a = 1\n")
        self.proposal = SimpleNamespace(
            base=base,
            paths=["lib.py"],
            data=data,
            error=None,
            report=SimpleNamespace(status="passed"),
        )
        self.origin = "https://github.com/example/fixture.git"
        git(self.root, "remote", "add", "origin", self.origin)

    def test_only_the_passed_change_on_a_new_branch(self):
        (self.root / "unrelated").write_text("not yours")
        git(self.root, "add", "unrelated")
        before = git(self.root, "status", "--porcelain")
        ref = deliver(self.root, self.proposal, "Adjust value", None, lambda _: None)
        self.assertTrue(ref.startswith("tiny/"))
        self.assertEqual(git(self.root, "show", ref + ":lib.py"), b"a = 2\n")
        self.assertEqual(
            git(self.root, "diff", "--name-only", "HEAD", ref), b"lib.py\n"
        )
        self.assertEqual(git(self.root, "status", "--porcelain"), before)
        self.assertEqual(git(self.root, "branch", "--show-current"), b"main\n")
        self.assertEqual(
            git(self.root, "worktree", "list", "--porcelain").count(b"worktree "), 1
        )
        self.assertEqual(
            git(self.root, "rev-parse", ref + "^"), git(self.root, "rev-parse", "HEAD")
        )

    def test_failed_stale_and_extra_paths_are_rejected(self):
        for status in ("unverified", "failed"):
            self.proposal.report.status = status
            with self.assertRaises(TinyError):
                deliver(self.root, self.proposal, "Fix", None, print)
        self.proposal.report.status = "passed"
        self.proposal.paths = ["unknown"]
        with self.assertRaises(TinyError):
            deliver(self.root, self.proposal, "Fix", None, print)
        self.proposal.paths = ["lib.py"]
        (self.root / "lib.py").write_text("dirty\n")
        with self.assertRaises(TinyError):
            deliver(self.root, self.proposal, "Fix", None, print)
        commit(self.root, "moved")
        with self.assertRaises(TinyError):
            deliver(self.root, self.proposal, "Fix", None, print)
        self.assertEqual(git(self.root, "branch", "--list", "tiny/*"), b"")

    def test_target_must_match_and_cannot_be_redirected(self):
        for target in (
            "other/fixture",
            "example/../escape",
            "https://other",
            "--mirror",
        ):
            with self.assertRaises(TinyError):
                destination(self.root, target)
        self.assertEqual(destination(self.root, "example/fixture"), self.origin)
        git(
            self.root,
            "config",
            "remote.origin.pushurl",
            "https://github.com/example/else.git",
        )
        with self.assertRaises(TinyError):
            destination(self.root, "example/fixture")

    def test_no_branch_on_rejected_or_empty_draft(self):
        for reason in ("no patch", "rejected"):
            editor = self.proposal if reason == "rejected" else None
            if editor:
                editor.error = "last change rejected"
            with self.assertRaises(TinyError):
                deliver(self.root, editor, "Fix", None, print)
        self.assertEqual(git(self.root, "branch", "--list", "tiny/*"), b"")

    def test_push_is_bound_to_commit_and_local_branch_survives_failure(self):
        with patch("delivery.push_new", side_effect=TinyError("offline")) as push:
            with self.assertRaisesRegex(TinyError, "offline"):
                deliver(
                    self.root, self.proposal, "Fix", "example/fixture", lambda _: None
                )
            root, url, ref, sha = push.call_args.args
            self.assertEqual((root, url), (self.root, self.origin))
            self.assertTrue(ref.startswith("tiny/"))
            self.assertEqual(git(root, "rev-parse", ref).decode().strip(), sha)

    def test_explicit_only(self):
        args = runpy.run_path(str(Path(__file__).with_name("tiny")))["arguments"]
        for opts in (
            ["--push", "example/fixture", "fix"],
            ["--commit", "Adjust"],
            ["--read-only", "--commit", "Fix", "fix"],
            ["--commit", "x\ny", "fix"],
        ):
            with self.assertRaises(TinyError):
                validate_options(args(opts), self.root)
        a = args(["--commit", "Update", "--push", "example/fixture", "fix"])
        validate_options(a, self.root)
        self.assertEqual(a.question, "fix")
        self.assertIsNone(args(["ask", "commit and push"]).commit)
        for flags in [["--merge"], ["--fix-ci", "1"], ["--pr", "main"]]:
            with self.assertRaises(TinyError):
                validate_options(args([*flags, "Fix pagination"]), self.root)
