# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import prefetch
from agent import Proxy, ask
from bridge import Server, TinyError
from discovery import Match, parse_hits
from queries import declaration
from test_dialog import reply
from timing import Timings


class FastTest(unittest.TestCase):
    def setUp(self):
        self.code = Server(Path.cwd(), "code")
        self.addCleanup(self.code.close)
        self.git = Mock()
        self.git.tracked.return_value = [
            "lib/model.py",
            "other/model.py",
            "src/api.py",
            ".private/key.py",
            "vendor/api.py",
        ]
        self.clients = {"code": self.code, "git": self.git}

    def test_ranked_name_and_filename_results(self):
        text = (
            " 1. [function] Planner::run  lib with spaces/worker.rs:52\n"
            "    fn run(&self) {\n 2. src/api.ts:78  full text or path #1\n"
            "    export const setting = true\n"
        )
        hits = list(parse_hits(text))
        self.assertEqual([h.line for h in hits], [52, 78])
        self.assertTrue(hits[0].describes("run"))
        self.assertTrue(hits[0].describes("planner.run"))
        self.assertEqual(hits[0].path, "lib with spaces/worker.rs")
        self.assertEqual(hits[1].path, "src/api.ts")
        self.assertEqual(hits[1].excerpt, "export const setting = true")

    def test_qualified_method_wins_over_type(self):
        hits = [
            Match("a.py", 1, "Reader", ""),
            Match("a.py", 70, "Reader::open_stream", ""),
        ]
        self.assertEqual(
            declaration(hits, {"reader", "open_stream"}, "See Reader.open_stream"), 70
        )

    def test_mcp_lanes_keep_the_fast_setting(self):
        self.code.quick = True
        peer = self.code.lane(2)
        self.assertTrue(peer.quick)
        with patch(
            "discovery.search",
            return_value=[Match("lib/a.rs", 14, "Box::name", "fn name()")],
        ) as search:
            self.assertIn("Box::name", peer.call("symbols", {"query": "name"}))
            search.assert_called_once()
            self.assertIsNone(peer.process)
        self.code.quick = False
        self.assertFalse(self.code.lane(2).quick)

    def test_tracked_source_only_and_bounded_prefetch(self):
        for name in [
            "../x.py",
            "vendor/sdk.py",
            "tests/a.rs",
            "node_modules/x.py",
            ".private/a.py",
            "/etc/x.py",
            "fake.key",
        ]:
            self.assertFalse(prefetch.source(name))
        self.code.call = Mock(
            return_value="src/api.py\n42    def computation():\n43      return 1\n"
        )
        with patch("prefetch.search", return_value=[]):
            body, _ = prefetch.collect(self.clients, "Inspect src/api.py:42")
        self.assertIn("computation", body)
        self.assertLessEqual(len(body), prefetch.BUDGET)
        self.assertEqual(self.code.call.call_args.args[1]["path"], "src/api.py")
        self.assertLessEqual(self.code.call.call_args.args[1]["start"], 42)
        self.assertGreaterEqual(self.code.call.call_args.args[1]["end"], 42)

    @patch("agent.credential", return_value="fixture")
    def test_only_fast_performs_prefetch_and_sends_effort(self, _):
        proxy = Proxy()
        proxy.request = Mock(return_value=reply(answer="checked"))
        with patch(
            "prefetch.collect", return_value=("api.py\n23 return 42", 3)
        ) as collect:
            stats = {}
            ask(
                self.clients,
                proxy,
                "Inspect api.py",
                3,
                lambda _: None,
                fast=True,
                stats=stats,
            )
            packet = proxy.request.call_args.args[1]
            self.assertIn("return 42", packet["messages"][-1]["content"])
            self.assertEqual([x["function"]["name"] for x in packet["tools"]], ["run"])
            self.assertEqual(packet["reasoning_effort"], "low")
            self.assertEqual(stats["initial_lookups"], 3)
            self.assertIn("initial context", stats["input_estimate"])
            self.assertEqual(len(stats["turn_times"]), 1)
            self.assertEqual(stats["turns"], 1)
            ask(self.clients, proxy, "again", 3, lambda _: None)
            packet = proxy.request.call_args.args[1]
            self.assertNotIn("reasoning_effort", packet)
            self.assertNotIn("return 42", str(packet))
            self.assertFalse(self.code.quick)
            ask(self.clients, proxy, "no tools", 1, lambda _: None, fast=True)
            self.assertNotIn("tools", proxy.request.call_args.args[1])
            collect.assert_called_once()

    @patch("agent.credential", return_value="fixture")
    def test_no_index_keeps_normal_tool_loop(self, _):
        proxy = Proxy("pi/another-model")
        proxy.request = Mock()
        proxy.request.side_effect = [
            reply(
                {
                    "id": "r",
                    "function": {
                        "name": "run",
                        "arguments": '{"commands":"outline a.py"}',
                    },
                }
            ),
            reply(answer="ok"),
        ]
        self.code.call = Mock(return_value="ok")
        with patch("prefetch.collect", side_effect=TinyError("unavailable")):
            answer = ask(self.clients, proxy, "question", 2, lambda _: None, fast=True)
        self.assertEqual(answer, "ok")
        self.assertNotIn("reasoning_effort", proxy.request.call_args.args[1])

    def test_wall_clock_aggregation(self):
        proxy = Mock()
        with patch("timing.time.monotonic", side_effect=[0, 1, 3, 6, 7, 8]):
            t = Timings()
            t.request(proxy, [], False)
            t.update(3, {})
            t.request(proxy, [], True)
        self.assertEqual(t.export()["model_ms"], 3000)
        self.assertEqual(t.export()["tools_ms"], 3000)
        self.assertEqual(t.export()["turn_times"][-1]["tools_ms"], 0)
