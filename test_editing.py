# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import editing
from bridge import TinyError


class EditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.git("init", "-q")
        self.src = self.root / "app.py"
        self.src.write_text("number = 1\n")
        (self.root / "lib.py").write_text("x = 1\n")
        (self.root / ".hidden").write_text("number = 1\n")
        (self.root / "link.py").symlink_to("app.py")
        self.git("add", ".")
        self.git("commit", "-qm", "Fixture")
        self.src.write_text("number = 3\n")
        self.git("add", "app.py")
        self.src.write_text("number = 4\n")
        self.edit = {"path": "app.py", "old": "number = 1", "new": "number = 2"}

    def git(self, *args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                *args,
            ],
            cwd=self.root,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )

    def tearDown(self):
        self.assertEqual(self.src.read_text(), "number = 4\n")
        self.assertEqual(self.git("show", ":app.py"), b"number = 3\n")
        self.assertEqual(self.git("show", "HEAD:app.py"), b"number = 1\n")
        self.assertEqual(
            self.git("worktree", "list", "--porcelain").count(b"worktree "), 1
        )

    def test_preview_and_apply_only_in_disposable_tree(self):
        with editing.checkout(self.root) as (tree, base):
            self.assertNotEqual(tree, self.root)
            self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), base)
            code = Mock(root=tree, names={"code_workflow"})
            code.names = {"code_workflow"}
            digest = hashlib.sha256(b"number = 1\n").hexdigest()
            code.request.return_value = {
                "structuredContent": {
                    "status": "complete",
                    "steps": [
                        {
                            "value": {
                                "files": [{"path": "app.py", "base_sha256": digest}]
                            }
                        }
                    ],
                }
            }
            diff = editing.patch(tree, code, [self.edit])
            args = code.request.call_args.args[1]["arguments"]
            self.assertNotIn("apply", args)
            self.assertEqual([s["tool"] for s in args["steps"]], ["preview"])
            self.assertIn(b"+number = 2", diff)
            self.assertEqual((tree / "app.py").read_text(), "number = 2\n")
            self.assertEqual(self.src.read_text(), "number = 4\n")
        self.assertFalse(tree.exists())

    def test_invalid_paths_links_and_nonunique_edits(self):
        with editing.checkout(self.root) as (tree, _):
            code = Mock(root=tree)
            for path in (
                "../app.py",
                "link.py",
                ".hidden",
                "not-tracked.py",
                str(self.src),
            ):
                with self.subTest(path=path), self.assertRaises(TinyError):
                    editing.patch(tree, code, [dict(self.edit, path=path)])
            with self.assertRaises(TinyError):
                editing.patch(tree, code, [self.edit, self.edit])
            (tree / "app.py").write_text("number = 1\nnumber = 1\n")
            with self.assertRaises(TinyError):
                editing.patch(tree, code, [self.edit])
            code.request.assert_not_called()

    def test_rejects_changed_file_and_removes_tree_on_failure(self):
        def race(code, edits):
            (code.root / "app.py").write_text("number = 9\n")
            return {"app.py": hashlib.sha256(b"number = 1\n").hexdigest()}

        with (
            self.assertRaisesRegex(TinyError, "changed since preview"),
            editing.checkout(self.root) as (tree, _),
            patch("editing.preview", side_effect=race),
        ):
            editing.patch(tree, Mock(root=tree), [self.edit])
        self.assertFalse(tree.exists())

    def test_no_extra_instructions_or_unbounded_replacements(self):
        for obj in [
            {"steps": []},
            {"edits": [dict(self.edit, command="other")]},
            {"edits": [dict(self.edit, old=" ")]},
            {"edits": [self.edit] * 7},
        ]:
            with self.assertRaises(TinyError):
                editing.proposal(json.dumps(obj))
        self.assertEqual(
            editing.proposal(json.dumps({"edits": [self.edit]})), [self.edit]
        )

    def test_patch_private_outside_checkout(self):
        with (
            tempfile.TemporaryDirectory() as outside,
            patch("editing.directory", return_value=Path(outside)),
        ):
            result = Path(editing.save_patch(self.root, "abc", b"diff"))
            self.assertEqual(result.stat().st_mode & 0o777, 0o600)
            self.assertEqual(result.read_bytes(), b"diff")
