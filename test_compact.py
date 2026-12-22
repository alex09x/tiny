# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import agent
from bridge import Server, TinyError
from compact import LIMIT, Runs, direct, parse
from history import JournalWriter
from test_dialog import reply
from working import WorkingSet


def run_call(commands, ident="job"):
    return {
        "id": ident,
        "type": "function",
        "function": {"name": "run", "arguments": json.dumps({"commands": commands})},
    }


class Compact(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.code = Mock(root=self.root)
        self.code.call.side_effect = lambda op, args: args.get(
            "symbol", args.get("query", "text")
        )
        self.servers = {"code": self.code}

    @patch("agent.credential", return_value="local-test")
    def test_six_commands_one_schema_one_result(self, _):
        p = agent.Proxy()
        commands = "\n".join(f"def Thing{i}" for i in range(6))
        p.request = Mock(side_effect=[reply(run_call(commands)), reply(answer="done")])
        stats = {}
        agent.ask(self.servers, p, "q", 2, lambda _: None, compact=True, stats=stats)
        first, last = [req.args[1] for req in p.request.call_args_list]
        self.assertEqual([t["function"]["name"] for t in first["tools"]], ["run"])
        self.assertIn(f"up to {LIMIT}", first["messages"][0]["content"])
        self.assertEqual(first["tools"], last["tools"])
        self.assertEqual(last["tool_choice"], "none")
        results = [m for m in last["messages"] if m["role"] == "tool"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["tool_call_id"], "job")
        offsets = [results[0]["content"].index(f"Thing{i}") for i in range(6)]
        self.assertEqual(offsets, sorted(offsets))
        self.assertEqual(stats["turns"], 2)
        self.assertEqual(stats["tools"], 1)
        self.assertEqual(stats["operations"], 6)
        self.assertEqual(stats["lookups"], 6)
        self.assertEqual(stats["tool_requests"], {"run": 1})
        self.assertEqual(stats["operation_counts"], {"code.definition": 6})

    def test_one_rejected_line_does_not_cancel_siblings(self):
        proxy = Mock()
        proxy.complete.side_effect = [
            reply(run_call("def Foo\nbash echo nope\ndef Foo\nfiles bars")),
            reply(answer="ok"),
        ]
        stats = {}
        agent.ask(
            self.servers, proxy, "q", 2, lambda _: None, stats=stats, compact=True
        )
        self.assertEqual(stats["operations"], 3)
        self.assertEqual(stats["rejected"], 1)
        self.assertEqual(stats["lookups"], 2)
        output = proxy.complete.call_args.args[0][-1]["content"]
        self.assertIn("Unknown Tiny command", output)
        self.assertIn("Already seen", output)
        self.assertIn("bars", output)

    def test_quota_shared_by_all_run_calls_in_a_turn(self):
        commands = "\n".join(f"def F{i}" for i in range(LIMIT))
        proxy = Mock()
        proxy.complete.side_effect = [
            reply(run_call(commands), run_call("def more", "overflow")),
            reply(answer="ok"),
        ]
        agent.ask(self.servers, proxy, "q", 2, lambda _: None, compact=True)
        self.assertEqual(self.code.call.call_count, LIMIT)
        self.assertIn(
            "Split the batch", proxy.complete.call_args.args[0][-1]["content"]
        )

    def test_context_controls_change_prior_result_in_place(self):
        self.code.call.side_effect = lambda *_: "before-" + "s" * 400 + "-after"
        work = WorkingSet(5)
        runs = Runs()
        messages = []
        for turn, op in enumerate(
            ["def X @120", "restore r1", "summarize r1 relevant", "drop r1"], 1
        ):
            runs.execute(
                messages,
                work,
                self.servers,
                [run_call(op)],
                turn,
                lambda _: None,
                False,
                agent.invoke,
                None,
            )
            text = runs.packet(messages)[0]["content"]
            if turn == 1:
                self.assertIn("[truncated]", text)
                self.assertNotIn("-after", text)
            if turn == 2:
                self.assertIn("-after", text)
            if turn == 3:
                self.assertIn("relevant", text)
                self.assertNotIn("before-", text)
            if turn == 4:
                self.assertIn("dropped", text)
                self.assertNotIn("relevant", text)
        self.code.call.assert_called_once()

    def test_journal_and_writer_stay_private(self):
        journal = Mock(root=self.root)
        journal.call.return_value = '[{"text":"private material"}]'
        kb = Mock(root=self.root)
        kb.call.return_value = "verified guidance"
        proxy = Mock()
        proxy.complete.side_effect = [
            reply(run_call("recent\nkyb release\nnote decision accepted")),
            reply(answer="ok"),
        ]
        writer = JournalWriter(self.root, "note")
        terminal = []
        agent.ask(
            {"journal": journal, "kyb": kb},
            proxy,
            "q",
            2,
            terminal.append,
            compact=True,
            writer=writer,
        )
        self.assertEqual(writer.note, "decision accepted")
        self.assertIn("private material", str(terminal))
        self.assertNotIn("private material", str(proxy.complete.call_args))
        self.assertIn("verified guidance", str(proxy.complete.call_args))
        with self.assertRaises(TinyError):
            direct({}, ["note disabled"], agent.invoke)

    def test_budget_keeps_the_sent_prefix_while_new_results_shrink(self):
        work = WorkingSet(4, budget=1000)
        runs = Runs()
        messages = []
        self.code.call.side_effect = lambda *_: "data" * 180
        previous = []
        for i in range(3):
            runs.execute(
                messages,
                work,
                self.servers,
                [run_call(f"def X{i}")],
                i + 1,
                lambda _: None,
                False,
                agent.invoke,
                None,
            )
            packet = runs.packet(messages)
            if i:
                self.assertEqual(packet[:-1], previous)
                self.assertIn("[truncated]", packet[-1]["content"])
            previous = packet
        self.assertEqual(work.entries["r1"].state, "full")
        self.assertEqual(work.entries["r3"].state, "excerpt")
        self.assertIn("data" * 180, work.entries["r3"].original)

    def test_no_escape_hatch(self):
        s = Server(self.root, "code")
        for line in (
            "outline ../",
            "def Foo /tmp/x",
            "exec uname",
            "rm file",
            "outline .git",
            "def foo ; pwd",
            "git reset HEAD",
            "help exec",
            "at foo x y",
            "files z @99999",
        ):
            with self.subTest(line=line), self.assertRaises(TinyError):
                direct({"code": s}, [line], agent.invoke)
        self.assertIsNone(s.process)

    def test_syntax(self):
        self.assertEqual(
            parse('sig Foo "dir name/a.py" @490'),
            (
                "code",
                {
                    "action": "definition",
                    "symbol": "Foo",
                    "detail": "signature",
                    "path": "dir name/a.py",
                },
                490,
            ),
        )
        self.assertEqual(parse("def M::f file.rs 42:56")[1]["end"], 56)
        self.assertEqual(parse("at x.rs 3 10")[1]["character"], 10)
        self.assertEqual(parse("find code selection")[1]["query"], "code selection")
        self.assertEqual(parse("blame a.py 9")[1]["line"], 9)
        self.assertEqual(parse("why a.py 9")[0], "journal")

    def test_malformed_packet(self):
        proxy = Mock()
        proxy.complete.side_effect = [
            reply(run_call("def foo\n" * 1500)),
            reply(answer="ok"),
        ]
        agent.ask(self.servers, proxy, "q", 2, lambda _: None, compact=True)
        self.code.call.assert_not_called()
        self.assertIn("8192", proxy.complete.call_args.args[0][-1]["content"])
