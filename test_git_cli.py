# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmarks import commit, git
from bridge import TinyError
from git_cli import dispatch


class GitCommands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.parse = runpy.run_path(str(Path.cwd() / "tiny"))["arguments"]
        git(self.root, "init", "-q", "-b", "main")
        (self.root / "file").write_text("original")
        commit(self.root, "Start")
        git(
            self.root,
            "remote",
            "add",
            "origin",
            "https://github.com/example/fixture.git",
        )

    def test_local_commands_preserve_index(self):
        (self.root / "file").write_text("draft")
        before = git(self.root, "status", "--porcelain")
        for op, word in [("status", "file"), ("branches", "main"), ("log", "Start")]:
            self.assertIn(word, dispatch(self.root, self.parse(["git", op])))
        self.assertEqual(git(self.root, "status", "--porcelain"), before)

    def test_read_only_and_wrong_remote(self):
        for op in ["fetch", "push"]:
            for argv in [
                ["--read-only", "git", op, "example/fixture", "tiny/1234567890abcdef"],
                ["git", op, "other/fixture", "main"],
            ]:
                with self.assertRaises(TinyError):
                    dispatch(self.root, self.parse(argv))

    def test_push_targets_only_tiny_branch(self):
        with patch("git_cli.push_new") as send:
            with self.assertRaises(TinyError):
                dispatch(
                    self.root, self.parse(["git", "push", "example/fixture", "main"])
                )
            send.assert_not_called()
