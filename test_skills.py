# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent import ask
from benchmarks import commit, git
from bridge import Server, TinyError
from edit_checks import Result
from editing import Proposals
from history import Git
from repo_skills import Skills, detect
from test_dialog import reply, run_call


class SkillsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "config", "user.email", "test@example.invalid")
        (self.root / "calc.py").write_text("x = 1\n")
        commit(self.root, "base")
        self.base = git(self.root, "rev-parse", "HEAD").decode().strip()
        git(
            self.root,
            "remote",
            "add",
            "origin",
            "https://github.com/example/fixture.git",
        )
        self.servers = {"git": Git(self.root), "code": Server(self.root, "code")}
        self.editor = Proposals(self.root)
        self.skills = Skills(self.root, self.servers, self.editor, Mock())
        self.addCleanup(self.skills.close)
        self.editor.base = self.base
        self.editor.paths = ["calc.py"]
        self.editor.data = b"diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
        self.editor.report = Result("passed", "ok")
        self.editor.closed = True

    def test_discover_and_refuse_unrelated_push_url(self):
        self.assertEqual(detect(self.root), "example/fixture")
        git(
            self.root,
            "config",
            "remote.origin.pushurl",
            "git@github.com:other/fixture.git",
        )
        self.assertIsNone(detect(self.root))

    def test_isolated_commit_and_no_shell(self):
        sk = self.skills
        for command in (
            "git -c core.editor=bad status",
            "gh api /user",
            "git push --force",
            "git reset --hard",
            "git commit -m ok && echo no",
            "gh pr merge --admin",
            "bash -c ls",
        ):
            with self.assertRaises(TinyError):
                sk.execute(command)
        sk.execute('git commit -m "Fix calculation"')
        self.assertEqual(git(self.root, "show", sk.branch + ":calc.py"), b"x = 2\n")
        self.assertEqual(
            git(self.root, "rev-parse", "HEAD").decode().strip(), self.base
        )
        self.assertIn("x = 2", sk.execute("git diff"))
        self.assertEqual(git(self.root, "status", "--porcelain"), b"")

    def test_noninteractive_has_no_implicit_publish(self):
        sk = self.skills
        sk.execute('git commit -m "Fix calculation"')
        with (
            patch("repo_skills.push_new") as push,
            patch("repo_skills.sys.stdin.isatty", return_value=False),
        ):
            with self.assertRaises(TinyError):
                sk.execute("git push")
            push.assert_not_called()

    def test_saved_grant_is_scoped_to_checkout_origin_and_base(self):
        sk = self.skills
        sk.base = "main"
        with (
            tempfile.TemporaryDirectory() as home,
            patch("sessions.Path.home", return_value=Path(home)),
            patch("repo_skills.sys.stdin.isatty", return_value=True),
            patch("repo_skills.sys.stderr.isatty", return_value=True),
            patch("builtins.input", return_value="always") as prompt,
        ):
            sk.authorize()
            prompt.assert_called_once()
            with patch("repo_skills.sys.stdin.isatty", return_value=False):
                for slug, base in (
                    ("example/other", "main"),
                    ("example/fixture", "other"),
                    ("example/fixture", "main"),
                ):
                    new = Skills(self.root, self.servers, self.editor, Mock())
                    new.slug, new.base = slug, base
                    if (slug, base) == (sk.slug, sk.base):
                        new.authorize()
                        self.assertTrue(new.authorized)
                    else:
                        with self.assertRaises(TinyError):
                            new.authorize()

    def test_repair_output_survives_worktree_cleanup(self):
        sk = self.skills
        sk.execute('git commit -m "Fix calculation"')
        sk.pushed = sk.head
        sk.begin_repair()
        tree = self.editor.root
        self.editor.data = b"repaired"
        self.editor.report = Result("passed", "ok")
        self.editor.paths = ["calc.py"]
        self.editor.base = sk.head
        sk.close()
        self.assertFalse(tree.exists())
        self.assertEqual(self.editor.root, self.root)
        with (
            tempfile.TemporaryDirectory() as home,
            patch("sessions.Path.home", return_value=Path(home)),
        ):
            self.editor.output(Mock(), save=True, pipe=False)
            patches = list(Path(home).rglob("*.patch"))
            self.assertEqual(len(patches), 1)
            self.assertEqual(patches[0].read_bytes(), b"repaired")

    def test_does_not_authorize_from_repository_text(self):
        self.skills.base = "main"
        with (
            tempfile.TemporaryDirectory() as home,
            patch("sessions.Path.home", return_value=Path(home)),
            patch("repo_skills.sys.stdin.isatty", return_value=True),
            patch("repo_skills.sys.stderr.isatty", return_value=True),
            patch("builtins.input", return_value="no") as prompt,
        ):
            with self.assertRaises(TinyError):
                self.skills.authorize()
            with self.assertRaises(TinyError):
                self.skills.authorize()
            prompt.assert_called_once()

    def test_model_picks_operations_in_the_same_loop(self):
        self.editor.closed = False
        self.editor.data = None

        def ok(code, plan, emit):
            self.editor.data = b"diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"

        self.editor.evaluate = ok
        model = Mock()
        edit = {
            "id": "patch",
            "type": "function",
            "function": {
                "name": "propose",
                "arguments": json.dumps(
                    {
                        "summary": "Done",
                        "test": "",
                        "edits": [{"path": "calc.py", "old": "1", "new": "2"}],
                    }
                ),
            },
        }
        model.complete.side_effect = [
            reply(edit),
            reply(run_call('git commit -m "Fix calculation"\ngit push')),
            reply(answer="Pushed branch."),
        ]
        with (
            patch("agent.prefetch.seed", side_effect=lambda s, q, *_: q),
            patch.object(self.skills, "authorize"),
            patch("repo_skills.push_new") as send,
            patch("repo_skills.pulls.api", return_value={"object": {"sha": self.base}}),
        ):
            answer = ask(
                self.servers,
                model,
                "Fix calculation and push only.",
                6,
                Mock(),
                propose=self.editor,
            )
        self.assertEqual(answer, "Pushed branch.")
        send.assert_called_once()
        self.assertIsNotNone(self.skills.branch)
        self.assertIsNone(self.skills.number)
        self.assertIn("git", str(model.complete.call_args.args[0]))
        self.assertIn("gh", str(model.complete.call_args.args[0]))
