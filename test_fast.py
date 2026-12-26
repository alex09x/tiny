# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import prefetch
from agent import Proxy, ask
from bridge import Server, TinyError
from discovery import Match, parse_hits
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

    def test_qualified_name_is_sent_intact(self):
        self.assertEqual(
            prefetch.requests("See Reader.open_stream", set()),
            [{"symbol": "Reader.open_stream"}],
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
        self.code.start = Mock()
        self.code.request = Mock(
            return_value={
                "structuredContent": {
                    "steps": [
                        {
                            "id": "r0",
                            "status": "ok",
                            "value": {
                                "path": "src/api.py",
                                "start_line": 42,
                                "text": "def computation():\n    return 1",
                            },
                        }
                    ]
                }
            }
        )
        body, _ = prefetch.collect(self.clients, "Inspect src/api.py:42")
        self.assertIn("computation", body)
        args = self.code.request.call_args.args[1]["arguments"]["steps"][0]["args"]
        self.assertEqual(args["path"], "src/api.py")
        self.assertEqual(args["range"]["end_line"], 42)

    def test_batch_limit_and_workflow_boundary(self):
        paths = {f"f{i}.data" for i in range(7)}
        self.git.tracked.return_value = sorted(paths)
        self.code.start = Mock()
        self.code.request = Mock(
            return_value={
                "structuredContent": {
                    "steps": [
                        {
                            "id": "r0",
                            "status": "ok",
                            "value": {
                                "text": "x" * 12000,
                                "start_line": 1,
                                "path": "f0.data",
                            },
                        },
                        {
                            "id": "r1",
                            "status": "ok",
                            "value": {
                                "text": "wrong",
                                "start_line": 1,
                                "path": "f0.data",
                            },
                        },
                        {
                            "id": "r2",
                            "status": "ok",
                            "value": {
                                "text": "leak",
                                "start_line": 1,
                                "path": "../evil",
                            },
                        },
                        {"id": "r3", "status": "error", "error": "private log"},
                    ]
                }
            }
        )
        text, n = prefetch.collect(self.clients, " ".join(sorted(paths)))
        self.assertEqual(n, 1)
        self.assertLessEqual(len(text), prefetch.BUDGET)
        self.assertNotIn("wrong", text)
        self.assertNotIn("leak", text)
        self.assertNotIn("private", text)
        self.assertIn("f0.data", text)
        plan = self.code.request.call_args.args[1]
        self.assertEqual(plan["name"], "code_workflow")
        args = plan["arguments"]
        self.assertNotIn("apply", args)
        self.assertEqual([s["tool"] for s in args["steps"]], ["read"] * 4)

    def test_filenames_are_language_independent(self):
        tracked = {
            "lib/x.py",
            "ui/x.py",
            "app.css",
            "View.vue",
            "build.sh",
            "Makefile",
            "data.unknown",
        }
        self.assertEqual(prefetch.requests("edit x.py", tracked), [])
        for f in sorted(tracked):
            self.assertEqual(prefetch.requests("Edit " + f, tracked), [{"path": f}])
        self.assertEqual(prefetch.requests("change something please", tracked), [])
        self.assertEqual(
            prefetch.requests("worker_limit worker_limit", tracked),
            [{"symbol": "worker_limit"}],
        )

    def test_named_companion_stays_in_the_same_folder_and_language(self):
        files = {
            "src/queue.rs",
            "src/queue_limits.rs",
            "other/queue_limits.rs",
            "src/queue_limits.sh",
        }
        self.assertEqual(
            prefetch.companion("Check its limits", files, "src/queue.rs"),
            "src/queue_limits.rs",
        )
        self.assertIsNone(
            prefetch.companion("Read src/queue.rs", files, "src/queue.rs")
        )
        for name in (
            "src/queue_secrets.rs",
            "src/queue_test.rs",
            "src/queue_LIMITS.rs",
        ):
            selected = prefetch.companion(
                "Check limits, secrets and test", files | {name}, "src/queue.rs"
            )
            self.assertNotEqual(name, selected)
        ambiguous = files | {"src/queue-limits.rs"}
        self.assertIsNone(
            prefetch.companion(
                "Check limits in src/queue.rs", ambiguous, "src/queue.rs"
            )
        )

    def test_companion_needs_explicit_hint_small_files_and_a_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.code.root = root = Path(tmp).resolve()
            names = ["model.py", "model_limits.py"]
            self.git.tracked.return_value = names
            for name in names:
                (root / name).write_text("sample")
            self.code.start = Mock()

            def collect(primary, question="Check limits for model.py"):
                replies = [
                    {
                        "id": f"r{i}",
                        "status": "ok",
                        "value": {"text": s, "start_line": 1, "path": names[i]},
                    }
                    for i, s in enumerate([primary, "LIMIT = 4"])
                ]
                self.code.request = Mock(
                    return_value={"structuredContent": {"steps": replies}}
                )
                text, _ = prefetch.collect(self.clients, question)
                return text, len(
                    self.code.request.call_args.args[1]["arguments"]["steps"]
                )

            ref = "from model_limits import LIMIT"
            text, n = collect(ref)
            self.assertEqual(n, 2)
            self.assertIn("LIMIT = 4", text)
            self.assertNotIn(
                "LIMIT = 4", collect("from model_limits_extra import *")[0]
            )
            self.assertNotIn("LIMIT = 4", collect(ref, "Read model.py")[0])
            self.assertEqual(collect(ref, "Read limits in model.py:7")[1], 1)
            (root / names[1]).write_text("x" * prefetch.BUDGET)
            self.assertEqual(collect(ref)[1], 1)
            (root / names[1]).unlink()
            (root / names[1]).symlink_to(root / names[0])
            self.assertEqual(collect(ref)[1], 1)

    def test_no_follow_of_imports_or_untrusted_paths(self):
        self.code.start = Mock()
        self.code.request = Mock(
            return_value={
                "structuredContent": {
                    "steps": [
                        {
                            "id": "r0",
                            "status": "ok",
                            "value": {
                                "text": "from policy import *",
                                "start_line": 1,
                                "path": "src/api.py",
                            },
                        }
                    ]
                }
            }
        )
        self.git.tracked.return_value = ["src/api.py", "policy.py", "api.key"]
        text, n = prefetch.collect(self.clients, "Read imports from api.py")
        self.assertIn("from policy", text)
        self.assertEqual(n, 1)
        self.assertEqual(
            len(self.code.request.call_args.args[1]["arguments"]["steps"]), 1
        )
        self.assertEqual(prefetch.collect(self.clients, "Read api.key"), ("", 0))

    @patch("agent.credential", return_value="fixture")
    def test_default_performs_prefetch_and_sends_effort(self, _):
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
            self.assertTrue(self.code.quick)
            ask(self.clients, proxy, "no tools", 1, lambda _: None)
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
            answer = ask(self.clients, proxy, "question", 2, lambda _: None)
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
