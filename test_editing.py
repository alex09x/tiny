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
from edit_flow import apply, diff, prepared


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
            code = Mock(root=tree)
            code.names = {"code_workflow"}
            digest = hashlib.sha256(b"number = 1\n").hexdigest()
            files = [{**self.edit, "base_sha256": digest}]
            sequence = []

            def server(method, request):
                self.assertNotIn("timeout_ms", request["arguments"])
                self.assertEqual(method, "invoke")
                self.assertEqual(request["name"], "code_workflow")
                args = request["arguments"]
                (step,) = args["steps"]
                sequence.append(step["tool"])
                if step["tool"] == "preview":
                    self.assertNotIn("apply", args)
                    self.assertEqual(step["args"], {"edits": [self.edit]})
                    value = {
                        "files": files,
                        "changes": [{"path": "app.py", "effect": "modify"}],
                    }
                else:
                    self.assertEqual(step["tool"], "apply")
                    self.assertTrue(args["apply"])
                    self.assertEqual(step["args"], {"files": files})
                    (tree / "app.py").write_text("number = 2\n")
                    value = {
                        "touched": ["app.py"],
                        "checkpoint": "demo",
                        "changes": [{"path": "app.py", "effect": "modify"}],
                    }
                return {
                    "structuredContent": {
                        "status": "complete",
                        "steps": [{"status": "ok", "value": value}],
                    }
                }

            code.request.side_effect = server
            draft = prepared(code, {"edits": [self.edit]})
            written = apply(code, draft)
            data = diff(tree, written)
            self.assertEqual(sequence, ["preview", "apply"])
            self.assertIn(b"+number = 2", data)
            (tree / "app.py").write_text("changed by test\n")
            with self.assertRaisesRegex(TinyError, "Unexpected content"):
                diff(tree, written)
            self.assertEqual(self.src.read_text(), "number = 4\n")
        self.assertFalse(tree.exists())

    def test_invalid_paths_links_and_nonunique_edits(self):
        with editing.checkout(self.root) as (tree, _):
            code = Mock(root=tree)
            code.names = {"code_workflow"}
            for name in ("../app.py", "link.py", ".hidden", str(self.src)):
                with self.subTest(name=name), self.assertRaises(TinyError):
                    prepared(code, {"edits": [dict(self.edit, path=name)]})
            (tree / "app.py").write_text("number = 1\nnumber = 1\n")
            digest = hashlib.sha256((tree / "app.py").read_bytes()).hexdigest()
            for path in ("not-tracked.py", "app.py"):
                with self.assertRaises(TinyError):
                    apply(
                        code,
                        {"files": [dict(self.edit, path=path, base_sha256=digest)]},
                    )
            code.request.assert_not_called()

    def test_rejects_changed_file_and_removes_tree_on_failure(self):
        with (
            self.assertRaisesRegex(TinyError, "changed since preview"),
            editing.checkout(self.root) as (tree, _),
        ):
            digest = hashlib.sha256((tree / "app.py").read_bytes()).hexdigest()
            (tree / "app.py").write_text("number = 9\n")
            apply(Mock(root=tree), {"files": [dict(self.edit, base_sha256=digest)]})
        self.assertFalse(tree.exists())

    def test_isolated_server_and_lanes_exclude_original_project_from_path(self):
        local = self.root / "bin"
        local.mkdir()
        with tempfile.TemporaryDirectory() as external:
            for folder in (local, Path(external)):
                binary = folder / "prod-code"
                binary.write_text("fixture")
                binary.chmod(0o700)
                plugin = folder / "tiny-prod-code"
                plugin.write_text("fixture")
                plugin.chmod(0o700)
            with (
                editing.isolated(self.root, None) as code,
                patch.dict(
                    os.environ, {"PATH": os.pathsep.join((str(local), external))}
                ),
            ):
                for lane in (code, code.lane(1)):
                    with patch.object(lane, "connect") as start:
                        lane.start()
                    exe, _, env = start.call_args.args
                    self.assertEqual(exe, str(Path(external) / "tiny-prod-code"))
                    self.assertEqual(
                        env["TINY_PROD_CODE_CLI"], str(Path(external) / "prod-code")
                    )
                    self.assertNotIn(str(local), env["PATH"].split(os.pathsep))

    def test_node_copy_goes_after_the_tree_also_on_failure(self):
        with (
            patch("editing.executable", return_value=("prod-code", {})) as trusted,
            patch("editing.subprocess") as process,
        ):
            with editing.isolated(self.root, None):
                pass
            process.Popen.assert_not_called()

            def drop(args, **_):
                self.assertFalse(Path(args[3]).exists())

            process.Popen.side_effect = drop
            with (
                self.assertRaisesRegex(TinyError, "bad edit"),
                editing.isolated(self.root, None) as code,
            ):
                self.assertTrue(code.root.exists())
                code.counter = 1
                raise TinyError("bad edit")
        trusted.assert_called_once_with(self.root, "prod-code")
        self.assertEqual(
            process.Popen.call_args.args[0],
            ["prod-code", "drop", "--path", str(code.root), "--wait", "60"],
        )

    def test_reject_dirty_file_and_preserve_the_index(self):
        with self.assertRaisesRegex(TinyError, "local changes"):
            editing.clean_base(
                self.root,
                self.git("rev-parse", "HEAD").decode().strip(),
                {"files": [{"path": "app.py"}]},
            )

    def test_no_extra_instructions_or_unbounded_replacements(self):
        for obj in [
            {"steps": []},
            {"edits": [dict(self.edit, command="other")]},
            {"edits": [dict(self.edit, old=" ")]},
            {"edits": [self.edit] * 129},
            {"edits": [{"op": "refactor", "tool": "code_exec", "args": {}}]},
            {
                "edits": [
                    {
                        "op": "refactor",
                        "tool": "code_move",
                        "args": {"workspace": "elsewhere"},
                    }
                ]
            },
            {"edits": [{"op": "create_file", "path": "../out", "text": "bad"}]},
        ]:
            with self.assertRaises(TinyError):
                editing.proposal(json.dumps(obj))
        obj = {
            "edits": [self.edit, {"op": "append", "path": "app.py", "text": "n = 1"}]
        }
        self.assertEqual(editing.proposal(json.dumps(obj)), obj)

    def test_patch_private_outside_checkout(self):
        with (
            tempfile.TemporaryDirectory() as outside,
            patch("editing.directory", return_value=Path(outside)),
        ):
            result = Path(editing.save_patch(self.root, "abc", b"diff"))
            self.assertEqual(result.stat().st_mode & 0o777, 0o600)
            self.assertEqual(result.read_bytes(), b"diff")
