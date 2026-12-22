# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent import DEFAULT_MODEL, Proxy, ask, schema, supported
from bridge import Server, TinyError
from sessions import HISTORY_CHARS, Session, listing
from working import WorkingSet


def action(tool, op, **values):
    return {
        "id": "test-id",
        "type": "function",
        "function": {"name": tool, "arguments": json.dumps({"action": op, **values})},
    }


def run_call(commands, ident="job"):
    return {
        "id": ident,
        "type": "function",
        "function": {"name": "run", "arguments": json.dumps({"commands": commands})},
    }


def reply(*calls, answer=None):
    return {
        "model": DEFAULT_MODEL,
        "choices": [{"message": {"tool_calls": list(calls), "content": answer}}],
        "usage": {
            "prompt_tokens": 210,
            "total_tokens": 240,
            "prompt_tokens_details": {"cached_tokens": 100},
        },
    }


class DialogTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        patcher = patch("sessions.Path.home", return_value=home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = home / "one" / "same"
        self.other = home / "two" / "same"
        for root in (self.root, self.other):
            (root / ".git").mkdir(parents=True)

    def test_sessions_are_private_and_scoped(self):
        first = Session(self.root)
        first.append("remember 521", "ok")
        self.assertEqual(first.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            Session(self.root, latest=True).history()[0]["content"], "remember 521"
        )
        self.assertEqual(Session(self.root, resume=first.id).pairs, first.pairs)
        self.assertEqual(Session(self.root).history(), [])
        self.assertEqual(listing(self.other), [])
        for bad in (first.id, "../abc", "bad"):
            with self.assertRaises(TinyError):
                Session(self.other, resume=bad)
        first.path.chmod(0o644)
        with self.assertRaises(TinyError):
            Session(self.root, resume=first.id)

    def test_parallel_resume_cannot_erase_new_messages(self):
        one = Session(self.root)
        one.append("first", "answer")
        two = Session(self.root, latest=True)
        one.append("later", "saved")
        with self.assertRaises(TinyError):
            two.append("stale", "not saved")
        self.assertEqual(Session(self.root, latest=True).pairs[-1], ["later", "saved"])

    def test_no_save_and_history_window(self):
        session = Session(self.root, save=False)
        for i in range(12):
            session.append(str(i), "ok")
        self.assertEqual(len(session.history()), 16)
        self.assertEqual(session.history()[0]["content"], "4")
        session.append("latest", "a" * 50000)
        self.assertEqual(
            sum(len(m["content"]) for m in session.history()), HISTORY_CHARS
        )
        self.assertEqual(listing(self.root), [])

    @patch("agent.credential", return_value="fixture")
    def test_last_turn_has_no_tools_and_uses_the_real_proxy_id(self, _):
        proxy = Proxy()
        self.assertEqual(proxy.model, "claude-sonnet-5-6")
        self.assertTrue(supported(proxy.model))
        self.assertFalse(supported("ant/claude-sonnet-5-6"))
        proxy.request = Mock(
            side_effect=[
                reply(run_call("outline .")),
                reply(answer="verified"),
            ]
        )
        code = Mock(root=self.root)
        code.call.return_value = "source evidence"
        self.assertEqual(
            ask({"code": code}, proxy, "why", 2, lambda _: None), "verified"
        )
        first, last = [c.args[1] for c in proxy.request.call_args_list]
        self.assertEqual(first["model"], DEFAULT_MODEL)
        self.assertEqual(
            {t["function"]["name"] for t in first["tools"]},
            {"run"},
        )
        self.assertEqual(first["tools"], last["tools"])
        self.assertNotIn("tool_choice", first)
        self.assertEqual("none", last["tool_choice"])
        self.assertEqual(last["messages"][: len(first["messages"])], first["messages"])
        meter = last["messages"][-1]["content"]
        for part in (
            "source evidence",
            "turn 2/2",
            "210 tokens",
            "100 cached",
            "Final answer",
        ):
            self.assertIn(part, meter)
        self.assertNotIn("bash", [a["function"]["name"] for a in first["tools"]])

    def test_repeat_uses_original_result_and_extension_is_bounded(self):
        code = Mock(root=self.root)
        code.call.return_value = "unique snippet"
        same = run_call("outline .")
        grant = run_call("extend more evidence", "grant")
        proxy = Mock()
        proxy.complete.side_effect = [
            reply(same, grant),
            reply(same, grant),
            reply(answer="answer"),
        ]
        ask({"code": code}, proxy, "why", 2, lambda _: None, extra=1)
        code.call.assert_called_once()
        packet = proxy.complete.call_args.args[0]
        text = str(packet)
        self.assertIn("Already seen: r1 turn 1", text)
        self.assertEqual(text.count("unique snippet"), 1)
        self.assertIn("No extra turns available", text)
        self.assertTrue(proxy.complete.call_args.kwargs["final"])

    def test_context_management_preserves_ids_and_protects_pins(self):
        w = WorkingSet(4, budget=2400)

        def add(op, k):
            return w.handle(
                action("code", op, symbol=k), lambda: k * 650, 1, lambda _: None
            )

        a = add("definition", "a")
        w.control({"action": "pin", "id": "r1"})
        b = add("definition", "b")
        c = add("search", "c")
        original = c["content"]
        d = add("definition", "d")
        self.assertIn("full", a["content"])
        self.assertIn("full", b["content"])
        self.assertEqual(c["content"], original)
        self.assertIn("full", c["content"])
        self.assertIn("excerpt", d["content"])
        self.assertLessEqual(len(d["content"]), 480)
        w.control({"action": "restore", "id": "r4"})
        self.assertIn("d" * 650, d["content"])
        self.assertIn("pinned", w.control({"action": "list"}))
        w.control({"action": "summarize", "id": "r2", "text": "verified result"})
        self.assertIn("verified result", b["content"])
        w.control({"action": "drop", "id": "r2"})
        self.assertNotIn("verified result", b["content"])
        w.control({"action": "restore", "id": "r2"})
        self.assertIn("b" * 650, b["content"])
        self.assertEqual(b["tool_call_id"], "test-id")
        with self.assertRaises(TinyError):
            w.control({"action": "drop", "id": "system"})
        self.assertIn("extend(reason)", schema("context")["function"]["description"])

    def test_definition_window_is_local(self):
        server = Server(self.root, "code")
        server.start = Mock()
        server.names = {"code_definition"}
        server.request = Mock(
            return_value={
                "content": [{"type": "text", "text": " 2 | two\n 3 | three\n 4 | four"}]
            }
        )
        self.assertEqual(
            server.call("definition", {"symbol": "fn", "start": 3, "end": 3}),
            " 3 | three",
        )
        self.assertEqual(
            server.request.call_args.args[1]["arguments"], {"symbol": "fn"}
        )
