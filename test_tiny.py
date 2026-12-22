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

from agent import Busy, Proxy, ask, invoke, schema, system_prompt
from bridge import TOOLS, Server, TinyError, tool_input
from knowledge import Knowledge, scoped_context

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
        answer = ask(
            {"journal": journal}, proxy, "question", 3, terminal.append, fast=False
        )
        history = json.dumps(proxy.complete.call_args.args[0])
        self.assertIn("private-text", str(terminal))
        self.assertNotIn("private-text", history)
        self.assertIn("user: 1", history)
        self.assertEqual(answer, "Done")

    def test_guides_are_from_tiny_and_cover_the_allowed_actions(self):
        (self.root / "prompt.md").write_text("foreign instructions")
        self.assertNotIn("foreign instructions", system_prompt())
        for group, names in TOOLS.items():
            tool = schema(group)["function"]
            self.assertEqual(
                tool["parameters"]["properties"]["action"]["enum"], list(names)
            )
            for name in names:
                self.assertIn(f"- {name}(", tool["description"])
        self.assertIn("why(path line)", schema("journal")["function"]["description"])

    def test_long_journal_results_and_line_history_stay_local(self):
        terminal = []
        journal = Mock()

        def lookup(action, **args):
            return invoke(
                {"journal": journal}, call("journal", action, **args), terminal.append
            )

        journal.call.return_value = json.dumps(
            [{"private": "x" * 7000}, {"subject": "secret"}]
        )
        self.assertIn("user: 2", lookup("recent"))
        self.assertTrue(terminal[-1].endswith("[truncated]"))
        journal.call.return_value = json.dumps(
            {"session": "local-session-id", "subject": "secret"}
        )
        answer = lookup("why", path="test.py", line=1)
        self.assertIn("linked", answer)
        self.assertNotIn("local-session-id", answer)
        self.assertNotIn("secret", answer)

    def test_kyb_only_shares_explicit_project_matches(self):
        name = self.root.name
        local = {
            "key": "local",
            "matched_reasons": ["workspace:" + name, "topic"],
            "snippet": "evidence",
            "private": "hidden",
        }
        result = scoped_context(
            self.root,
            {
                "workspace": name,
                "isolated": True,
                "text": "hidden",
                "facts": [
                    local,
                    {"key": "hidden", "matched_reasons": ["workspace:elsewhere"]},
                ],
                "lessons": [
                    dict(local, scope="all", key="hidden"),
                    dict(local, scope=name, key="rule"),
                ],
            },
        )
        self.assertNotIn("hidden", result)
        self.assertEqual(json.loads(result)["lessons"][0]["key"], "rule")
        self.assertTrue(json.loads(result)["facts"][0]["topic_match"])
        for workspace, isolated in [(name, False), ("elsewhere", True), (name, 1)]:
            with self.assertRaises(TinyError):
                scoped_context(
                    self.root, {"workspace": workspace, "isolated": isolated}
                )

    @patch("knowledge.subprocess.run")
    @patch("knowledge.executable", return_value=("/trusted/kyb", {}))
    def test_kyb_never_accepts_an_external_workspace_or_write(self, _, run):
        client = Knowledge(self.root)
        for action, args in [
            ("add", {}),
            ("get", {"key": "foo"}),
            ("context", {"workspace": "other"}),
            ("context", {"topic": "--workspace=other"}),
        ]:
            with self.assertRaises(TinyError):
                client.call(action, args)
        run.assert_not_called()
        run.return_value.stdout = json.dumps(
            {"workspace": self.root.name, "isolated": True}
        )
        client.call("context", {"topic": "review"})
        argv = run.call_args.args[0]
        self.assertEqual(
            argv[:4], ["/trusted/kyb", "context", "--workspace", str(self.root)]
        )
        self.assertEqual(argv[-2:], ["--topic", "review"])

    def test_question_has_a_hard_limit(self):
        proxy = Mock(model="test")
        proxy.complete.return_value = reply(
            tool_calls=[call("code", "outline", path=".")]
        )
        code = Mock(root=self.root)
        code.call.return_value = str(self.root) + "/main.py"
        with self.assertRaises(TinyError):
            ask({"code": code}, proxy, "question", 2, lambda s: None, fast=False)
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
