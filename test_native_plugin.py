# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Native transport checks with scripted pipes, no provider requests."""

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from benchmarks.timeline import timeline
from bridge import Server, TinyError
from timing import event


class Plugin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.client = Server(Path(tmp.name), "code")
        self.addCleanup(self.client.close)
        self.process = Mock()
        self.process.poll.return_value = None
        self.process.stdin = io.BytesIO()
        self.hello = {
            "event": "ready",
            "abi": 1,
            "tools": ["code_workflow", "code_source"],
        }
        self.query = {
            "name": "code_workflow",
            "arguments": {"steps": [{"tool": "read"}]},
        }
        self.done = {
            "event": "result",
            "id": 1,
            "failed": False,
            "data": {"status": "complete"},
        }

    @contextlib.contextmanager
    def pipe(self, *events):
        with (
            patch("transport.subprocess.Popen", return_value=self.process) as start,
            patch("native_plugin.select.select", return_value=([1], [], [])),
            patch(
                "native_plugin.os.read",
                side_effect=[(json.dumps(row) + "\n").encode() for row in events],
            ),
        ):
            yield start

    def test_progress_is_not_model_content_or_an_mcp_exchange(self):
        log = io.StringIO()
        with (
            self.pipe(
                self.hello,
                {"event": "waiting", "id": 1},
                {
                    "event": "step",
                    "id": 1,
                    "step": "read",
                    "done": 1,
                    "total": 1,
                    "status": "ok",
                    "ms": 3000,
                },
                self.done,
            ) as start,
            contextlib.redirect_stderr(log),
        ):
            self.client.connect("/trusted/tiny-prod-code", [], {})
            answer = self.client.request("invoke", self.query)
            self.assertEqual(answer["structuredContent"], {"status": "complete"})
            self.assertEqual(answer["content"][0]["text"], "")
            self.assertEqual(start.call_args.args[0], ["/trusted/tiny-prod-code"])
            self.assertEqual(
                json.loads(self.process.stdin.getvalue()),
                {"id": 1, "op": "code_workflow", "args": self.query["arguments"]},
            )
        self.assertIn("waiting", log.getvalue())
        self.assertIn("1/1 read", log.getvalue())

    def test_workflow_reports_steps_separately_from_total_and_no_arguments(self):
        log = io.StringIO()
        query = {
            "name": "code_workflow",
            "arguments": {
                "steps": [
                    {"tool": "code_search", "args": {"query": "private"}},
                    {"tool": "read"},
                ]
            },
        }
        frames = [
            {
                "event": "step",
                "id": 1,
                "done": 1,
                "total": 2,
                "step": "code_search",
                "status": "ok",
                "ms": 11,
            },
            {
                "event": "step",
                "id": 1,
                "done": 2,
                "total": 2,
                "step": "read",
                "status": "error",
                "ms": 35,
            },
        ]
        with (
            self.pipe(self.hello, *frames, self.done),
            patch.dict(os.environ, TINY_BENCH_TIMINGS="1"),
            contextlib.redirect_stderr(log),
        ):
            event("start", time.monotonic())
            event("model", time.monotonic(), step=1)
            self.client.connect("/trusted/tiny-prod-code", [], {})
            self.client.request("invoke", query)
        metrics = timeline(log.getvalue())
        self.assertEqual(sum(s["kind"] == "workflow" for s in metrics["spans"]), 1)
        self.assertNotIn("private", str(metrics))
        a, b = metrics["workflow_steps"]
        self.assertEqual(a["group"], b["group"])
        self.assertEqual(
            (a["kind"], a["ordinal"], a["duration_ms"], a["ok"]),
            ("code_search", 1, 11, True),
        )
        self.assertEqual(
            (b["step"], b["kind"], b["ordinal"], b["duration_ms"], b["ok"]),
            (1, "read", 2, 35, False),
        )

    def test_no_retry_of_uncertain_write(self):
        with self.pipe(self.hello, {**self.done, "id": 17}) as start:
            self.client.connect("/trusted/tiny-prod-code", [], {})
            with self.assertRaises(TinyError):
                self.client.request(
                    "invoke", {"name": "code_workflow", "arguments": {"apply": True}}
                )
            start.assert_called_once()
            self.assertIsNone(self.client.process)

    def test_no_native_downgrade(self):
        with self.pipe({**self.hello, "abi": 5}) as start:
            with self.assertRaises(TinyError):
                self.client.connect("/trusted/tiny-prod-code", [], {})
            start.assert_called_once()
            self.assertFalse(self.client.names)

    def test_journal_keeps_its_transport(self):
        journal = Server(self.client.root, "journal")
        self.addCleanup(journal.close)
        with (
            patch("bridge.executable", return_value=("/trusted/kyb", {})) as locate,
            patch.object(journal, "connect") as start,
        ):
            journal.start()
            self.assertEqual(locate.call_args.args[1], "kyb")
            self.assertEqual(start.call_args.args[1], ["journal", "mcp"])

    def test_no_checkout_supplied_plugin(self):
        fake = self.client.root / "tiny-prod-code"
        fake.write_text("not executable by Tiny")
        fake.chmod(0o700)
        with (
            patch.dict("os.environ", {"PATH": str(self.client.root)}),
            patch("transport.subprocess.Popen") as launch,
        ):
            with self.assertRaises(TinyError):
                self.client.start()
            launch.assert_not_called()
