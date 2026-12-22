# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent import Busy, Proxy, ask, invoke
from bridge import Server, TinyError, tool_input

project = runpy.run_path(str(Path(__file__).with_name("tiny")))["project"]


def call(group, action, **kwargs):
    return {
        "id": "a1",
        "type": "function",
        "function": {
            "name": group,
            "arguments": json.dumps(dict(action=action, **kwargs)),
        },
    }


def reply(**message):
    return {"choices": [{"message": message}]}


class TinyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / ".git").mkdir()
        (self.root / "src").mkdir()
        (self.root / "src/main.py").touch()

    def test_nearest_project_including_linked_worktrees(self):
        self.assertEqual(project(self.root / "src"), self.root)
        (self.root / "src/.git").write_text("gitdir: /elsewhere")
        self.assertEqual(project(self.root / "src"), self.root / "src")
        (self.root / "src/.git").unlink()
        (self.root / ".git").rmdir()
        with self.assertRaises(TinyError):
            project(self.root)

    def test_tool_arguments_cannot_select_a_workspace_or_command(self):
        s = Server(self.root, "code")
        for action, args in [
            ("exec", {"command": "echo"}),
            ("outline", {"path": ".", "workspace": "external"}),
            ("workflow", {"apply": True}),
            ("test", {}),
            ("definition", {"symbol": "main", "build_index": True}),
        ]:
            with self.subTest(action=action), self.assertRaises(TinyError):
                s.call(action, args)
        self.assertIsNone(s.process)
        with self.assertRaises(TinyError):
            invoke({}, call("bash", "run"), lambda s: None)

    def test_path_boundaries(self):
        (self.root / "link").symlink_to(self.root.parent)
        for path in ["/tmp", "..", ".git", "src/../src", "link", "~", "a\nb"]:
            with self.subTest(path=path), self.assertRaises(TinyError):
                tool_input(self.root, "code", "outline", {"path": path})
        name, args = tool_input(self.root, "code", "outline", {"path": "src/main.py"})
        self.assertEqual(name, "code_outline")
        self.assertEqual(args["path"], "src/main.py")

    def test_journal_text_never_enters_the_model_history(self):
        proxy = Mock(model="test")
        proxy.complete.side_effect = [
            reply(tool_calls=[call("journal", "search", q="why")]),
            reply(content="Done"),
        ]
        journal = Mock()
        journal.call.return_value = '[{"first_prompt":"private-text"}]'
        terminal = []
        answer = ask({"journal": journal}, proxy, "question", 3, terminal.append)
        history = json.dumps(proxy.complete.call_args.args[0])
        self.assertIn("private-text", str(terminal))
        self.assertNotIn("private-text", history)
        self.assertIn("user: 1", history)
        self.assertEqual(answer, "Done")

    def test_question_has_a_hard_limit(self):
        proxy = Mock(model="test")
        proxy.complete.return_value = reply(
            tool_calls=[call("code", "outline", path=".")]
        )
        code = Mock(root=self.root)
        code.call.return_value = str(self.root) + "/main.py"
        with self.assertRaises(TinyError):
            ask({"code": code}, proxy, "question", 2, lambda s: None)
        self.assertEqual(proxy.complete.call_count, 2)
        self.assertEqual(code.call.call_count, 1)
        self.assertNotIn(str(self.root), json.dumps(proxy.complete.call_args.args[0]))

    @patch("agent.credential", return_value="example")
    def test_fallback_is_bounded_and_explicit_model_is_pinned(self, _):
        free = Proxy()
        free.turn = Mock(side_effect=[Busy(), "ok", Busy()])
        self.assertEqual(free.complete([]), "ok")
        self.assertEqual(free.model, "pi/gpt-6-luna")
        with self.assertRaises(Busy):
            free.complete([])
        pinned = Proxy("pi/other")
        pinned.turn = Mock(side_effect=Busy())
        with self.assertRaises(Busy):
            pinned.complete([])
        pinned.turn.assert_called_once()
