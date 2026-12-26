# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import json
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import bench
from agent import ask, invoke, schema
from batch import batch
from bridge import Server, TinyError
from history import Git, JournalWriter
from test_dialog import action, reply, run_call
from working import WorkingSet


class Experiment(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.code = Mock(root=self.root)
        self.w = WorkingSet(4)

    def dispatch(self, *calls):
        for i, c in enumerate(calls):
            c["id"] = str(i)
        return list(
            batch(
                self.w,
                {"code": self.code},
                calls,
                1,
                lambda _: None,
                True,
                invoke,
                None,
            )
        )

    def test_zipped_batch_closes_pool_on_its_calling_thread(self):
        closed = []

        class Pool(ThreadPoolExecutor):
            def shutdown(self, *args, **kwargs):
                closed.append(threading.get_ident())
                return super().shutdown(*args, **kwargs)

        self.code.call.return_value = "read"
        commands = [action("code", "definition", symbol="item")]
        with patch("batch.ThreadPoolExecutor", Pool):
            replies = batch(
                self.w,
                {"code": self.code},
                commands,
                1,
                lambda _: None,
                False,
                invoke,
                None,
            )
            # zip stops on the finite left side. A suspended generator would
            # leave the executor for whichever thread collects it later.
            self.assertEqual(len(list(zip(commands, replies))), 1)
            self.assertEqual(closed, [threading.get_ident()])

    def test_independent_reads_overlap_and_stay_in_order(self):
        barrier = threading.Barrier(2, timeout=3)

        def run(op, fields):
            barrier.wait()
            return fields["query"]

        self.code.call.side_effect = run
        results = self.dispatch(
            *(action("code", "symbols", query=q) for q in ("first", "second", "first"))
        )
        self.assertEqual([x["tool_call_id"] for x in results], ["0", "1", "2"])
        self.assertTrue(results[0]["content"].endswith("first"))
        self.assertTrue(results[1]["content"].endswith("second"))
        self.assertIn("Already seen: r1", results[2]["content"])
        self.assertEqual(self.code.call.call_count, 2)

    def test_failed_reads_are_cached_only_for_the_exact_question(self):
        self.code.call.side_effect = [TinyError("missing declaration"), "new result"]
        bad = action("code", "definition", symbol="bad")
        before = self.dispatch(bad, bad.copy())
        self.assertIn("missing declaration", before[0]["content"])
        self.assertIn("Same query skipped", before[1]["content"])
        after = self.dispatch(bad, action("code", "definition", symbol="Type::bad"))
        self.assertIn("Same query skipped", after[0]["content"])
        self.assertIn("new result", after[1]["content"])
        self.assertEqual(self.code.call.call_count, 2)

    def test_ambiguity_and_location(self):
        server = Server(self.root, "code")
        self.assertIsNot(server.lane(1), server)
        self.assertIs(server.lane(1), server.lane(1))
        self.addCleanup(server.close)
        server.start = Mock()
        server.names = {"code_definition"}
        server.request = Mock(
            side_effect=[
                {
                    "isError": True,
                    "content": [
                        {
                            "type": "text",
                            "text": "x is ambiguous (2 candidates) app.rs:12:3",
                        }
                    ],
                },
                {"content": [{"type": "text", "text": "12 | x"}]},
            ]
        )
        (self.root / "app.rs").touch()
        out = server.call("definition", {"symbol": "x"})
        self.assertIn("code.location", out)
        args = {"path": "app.rs", "line": 12, "character": 3}
        self.assertEqual(server.call("location", args), "12 | x")
        self.assertEqual(
            server.request.call_args.args[1],
            {"name": "code_definition", "arguments": args},
        )

    def test_live_checklist_and_stats(self):
        proxy = Mock()
        proxy.complete.side_effect = [
            reply(run_call("checklist open: retry")),
            reply(answer="ok"),
        ]
        lines = []
        stats = {}
        ask({}, proxy, "q", 2, lines.append, live=True, stats=stats)
        self.assertIn("open: retry", proxy.complete.call_args.args[0][-1]["content"])
        self.assertIn("cache", str(lines))
        self.assertEqual(
            {
                k: stats[k]
                for k in ("tokens", "input", "cached", "turns", "tools", "output")
            },
            {
                "tokens": 480,
                "input": 420,
                "cached": 200,
                "turns": 2,
                "tools": 1,
                "output": 60,
            },
        )
        self.assertEqual(sum(stats["input_estimate"].values()), 420)
        self.assertEqual(stats["input_excluding_cache_reads"], 220)

    @patch("history.executable", return_value=("/trusted/kyb", {}))
    @patch("history.subprocess.run")
    def test_local_capture_modes(self, run, _):
        disabled = JournalWriter(self.root, "off")
        self.assertFalse(disabled.commit("abcd", "original", "reply"))
        self.assertNotIn(
            "note",
            schema("journal")["function"]["parameters"]["properties"]["action"]["enum"],
        )
        writer = JournalWriter(self.root, "note")
        self.assertFalse(writer.commit("abcd", "original", "reply"))
        proxy = Mock()
        proxy.complete.side_effect = [
            reply(run_call("note stable decision")),
            reply(answer="reply"),
        ]
        ask({}, proxy, "original", 2, lambda _: None, writer=writer)
        run.assert_not_called()
        self.assertTrue(writer.commit("abcd", "original", "reply"))
        self.assertEqual(run.call_args.args[0], ["/trusted/kyb", "journal", "import"])
        data = [json.loads(l) for l in run.call_args.kwargs["input"].splitlines()]
        self.assertEqual([x["type"] for x in data], ["prompt", "reply"])
        self.assertEqual(data[1]["data"], {"reply": "stable decision"})
        self.assertNotIn("original", str(data))
        writer = JournalWriter(self.root, "answer")
        self.assertTrue(writer.commit("abcd", "original", "final"))
        self.assertIn(b"original", run.call_args.kwargs["input"])

    def test_git_limits_history_and_rejects_options(self):
        def git(*args):
            return (
                subprocess.check_output(
                    [
                        "git",
                        "-c",
                        "user.name=Tiny",
                        "-c",
                        "user.email=test@example.org",
                        "-c",
                        "commit.gpgsign=false",
                        "-c",
                        "core.hooksPath=/dev/null",
                        *args,
                    ],
                    cwd=self.root,
                )
                .decode()
                .strip()
            )

        git("init", "-q")
        file = self.root / "file.txt"
        file.write_text("before\n")
        git("add", "file.txt")
        git("commit", "-qm", "first")
        first = git("rev-parse", "HEAD")
        file.write_text("after\n")
        git("commit", "-qam", "second")
        file.write_text("private unsaved change\n")
        g = Git(self.root)
        self.assertIn("second", g.call("history", {"path": "file.txt"}))
        self.assertIn("first", g.call("show", {"revision": first[:8]}))
        self.assertIn("after", g.call("blame", {"path": "file.txt", "line": 1}))
        diff = g.call("diff", {"revision": "HEAD~1", "path": "file.txt"})
        self.assertIn("+after", diff)
        self.assertNotIn("private", diff)
        for ref in ("--config", "HEAD:file.txt", "--all", "other-branch"):
            with self.assertRaises(TinyError):
                g.call("show", {"revision": ref})
        with self.assertRaises(TinyError):
            g.call("reset", {})

    def test_bench_english_and_strict(self):
        (self.root / "agent.py").touch()
        (self.root / "tiny").touch()
        cases = bench.suite(self.root)
        self.assertEqual(len({c[0] for c in cases}), 5)
        for _, question, expected, path in cases:
            self.assertTrue(question.isascii())
            self.assertTrue(bench.matches(f"{expected} | {path}:5", expected, path))
            self.assertFalse(bench.matches(f"{expected} | wrong.rs", expected, path))
            self.assertFalse(
                bench.matches(f"maybe {expected} | {path}", expected, path)
            )
