# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import bench
from agent import Proxy, ask
from bridge import Server, TinyError
from history import JournalWriter
from test_dialog import action, reply
from usage import Usage


class TokenBudget(unittest.TestCase):
    def test_search_reuses_server_operation_and_keeps_source(self):
        server = Server(Path.cwd(), "code")
        server.start = Mock()
        server.names = {"code_search"}
        server.request = Mock(
            return_value={
                "content": [
                    {
                        "type": "text",
                        "text": " 1. src/main.rs:3  declaration #3, name or path #1\n    fn main(){}\n    attribution [score 0.03]: details",
                    }
                ]
            }
        )
        result = server.call("files", {"query": "main.rs"})
        self.assertEqual(result, " 1. src/main.rs:3\n    fn main(){}")
        self.assertEqual(
            server.request.call_args.args[1],
            {
                "name": "code_search",
                "arguments": {"query": "main.rs", "files": True, "limit": 5},
            },
        )
        result = server.call("search", {"query": "main"})
        self.assertNotIn("attribution", result)
        self.assertNotIn("files", server.request.call_args.args[1]["arguments"])

    def test_user_can_still_request_a_journal_note(self):
        writer = JournalWriter(Path.cwd(), "note")
        proxy = Mock()
        proxy.complete.side_effect = [
            reply(action("tools", "describe", group="journal")),
            reply(
                action(
                    "tools",
                    "call",
                    group="journal",
                    args={"action": "note", "text": "verified fact"},
                )
            ),
            reply(answer="done"),
        ]
        ask({}, proxy, "q", 3, lambda _: None, writer=writer, fast=False)
        self.assertIn("note(text)", str(proxy.complete.call_args))
        self.assertEqual(writer.note, "verified fact")

    @patch("agent.credential", return_value="fixture")
    def test_lazy_groups_keep_wire_prefix_and_journal_text_private(self, _):
        proxy = Proxy()
        journal = Mock()
        journal.call.return_value = '[{"prompt":"terminal only"}]'
        proxy.request = Mock(
            side_effect=[
                reply(action("tools", "describe", group="journal")),
                reply(
                    action("tools", "call", group="journal", args={"action": "recent"})
                ),
                reply(answer="done"),
            ]
        )
        emit = []
        stats = {}
        self.assertEqual(
            ask(
                {"journal": journal},
                proxy,
                "history",
                3,
                emit.append,
                fast=False,
                stats=stats,
                breakdown=True,
            ),
            "done",
        )
        first, second, last = [call.args[1] for call in proxy.request.call_args_list]
        names = [x["function"]["name"] for x in first["tools"]]
        self.assertEqual(names, ["code", "git", "tools"])
        self.assertNotIn("digest(session)", json.dumps(first))
        self.assertIn("digest(session)", second["messages"][-1]["content"])
        self.assertNotIn("terminal only", json.dumps(last))
        self.assertIn("terminal only", str(emit))
        self.assertEqual(first["tools"], second["tools"])
        self.assertEqual(second["tools"], last["tools"])
        self.assertEqual(last["tool_choice"], "none")
        self.assertEqual(
            last["messages"][: len(second["messages"])], second["messages"]
        )
        self.assertIn("journal.recent", stats["input_estimate"])
        self.assertEqual(
            stats["tool_requests"], {"describe.journal": 1, "journal.recent": 1}
        )
        self.assertNotIn("terminal only", json.dumps(stats))
        self.assertIn("Estimated input", str(emit))

    @patch("agent.credential", return_value="fixture")
    def test_one_shot_has_no_tool_overhead(self, _):
        proxy = Proxy()
        proxy.request = Mock(return_value=reply(answer="done"))
        ask({}, proxy, "last", 1, lambda _: None)
        body = proxy.request.call_args.args[1]
        self.assertNotIn("tools", body)
        self.assertNotIn("tool_choice", body)

    def test_nested_call_cannot_escape_or_grant_writes(self):
        bad = [
            action("tools", "call", group="code", args={"action": "exec"}),
            action("tools", "call", group="kyb", args={"action": "add"}),
            action(
                "tools",
                "call",
                group="journal",
                args={"action": "note", "text": "not recorded"},
            ),
            action("tools", "call", group="tools", args={"action": "call"}),
        ]
        writer = JournalWriter(Path.cwd(), "off")
        proxy = Mock()
        proxy.complete.side_effect = [reply(*bad), reply(answer="done")]
        ask({}, proxy, "q", 2, lambda _: None, writer=writer, fast=False)
        self.assertIsNone(writer.note)
        results = [
            m["content"]
            for m in proxy.complete.call_args.args[0]
            if m["role"] == "tool"
        ]
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r.startswith("Cannot run tool:") for r in results))

    def test_lazy_control_and_kyb(self):
        proxy = Mock()
        proxy.complete.side_effect = [
            reply(
                action(
                    "tools",
                    "call",
                    group="context",
                    args={"action": "checklist", "text": "check source"},
                ),
                action(
                    "tools",
                    "call",
                    group="kyb",
                    args={"action": "context", "topic": "review"},
                ),
            ),
            reply(answer="done"),
        ]
        kb = Mock(root=Path.cwd())
        kb.call.return_value = "allowed decision"
        ask({"kyb": kb}, proxy, "q", 2, lambda _: None, fast=False)
        kb.call.assert_called_once_with("context", {"topic": "review"})
        self.assertIn("Current checklist: check source", str(proxy.complete.call_args))
        self.assertIn("allowed decision", str(proxy.complete.call_args))

    def test_signature_omits_comment_and_body_and_rejects_mixed_args(self):
        server = Server(Path.cwd(), "code")
        server.start = Mock()
        server.names = {"code_definition"}
        server.request = Mock(
            return_value={
                "content": [
                    {
                        "type": "text",
                        "text": "📍 Definition: example.rs:8:3\n7 | /// ex\n8 | fn work(\n9 |    id:u8,\n10 | ) -> bool {\n11 |   true\n12 | }",
                    }
                ]
            }
        )
        out = server.call("definition", {"symbol": "work", "detail": "signature"})
        self.assertIn("id:u8", out)
        self.assertIn("-> bool", out)
        self.assertNotIn("true", out)
        self.assertNotIn("///", out)
        self.assertEqual(
            server.request.call_args.args[1]["arguments"], {"symbol": "work"}
        )
        self.assertIn(
            "true", server.call("definition", {"symbol": "work", "detail": "full"})
        )
        for args in ({"detail": "fuller"}, {"detail": "signature", "end": 10}):
            with self.assertRaises(TinyError):
                server.call("definition", {"symbol": "work", **args})

    def test_known_totals_do_not_double_count_cache_or_reasoning(self):
        meter = Usage(2)
        packet = [
            {"role": "system", "content": "instruction"},
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
            {"role": "user", "content": "more\n\n[Tiny turn 1/2]"},
        ]
        usage = {
            "prompt_tokens": 200,
            "completion_tokens": 30,
            "total_tokens": 230,
            "prompt_tokens_details": {
                "cached_tokens": 80,
                "cache_write_tokens": 100,
                "cached_creation_tokens": 100,
            },
            "completion_tokens_details": {"reasoning_tokens": 9},
        }
        meter.record(packet, [], usage, [])
        out = meter.export()
        self.assertEqual(out["cache_write"], 100)
        self.assertEqual(out["reasoning"], 9)
        self.assertEqual(out["output"], 30)
        self.assertEqual(out["input_excluding_cache_reads"], 120)
        self.assertEqual(sum(out["input_estimate"].values()), 200)
        self.assertIn("previous Q/A", out["input_estimate"])
        row = dict(
            out,
            tokens=230,
            input=200,
            cached=80,
            tools=0,
            turns=1,
            seconds=1,
            error=None,
        )
        row["pass"] = True
        total = bench.summary("fixture", [row, row])
        self.assertEqual(total["output"], 60)
        self.assertEqual(sum(total["input_estimate"].values()), 400)
        meter.record(packet, [], {}, [])
        self.assertIsNone(meter.export()["input_excluding_cache_reads"])
        self.assertIsNone(meter.export()["output"])
        self.assertFalse(meter.export()["input_estimate"])
