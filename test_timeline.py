# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Deterministic benchmark telemetry. No providers, shell or MCP processes."""

import contextlib
import io
import json
import os
import unittest
from unittest.mock import Mock, patch

from agent import ask
from bench import sample
from benchmarks.report import aggregate
from benchmarks.runner import diagnostics
from benchmarks.timeline import interrupted, timeline
from bridge import TinyError
from test_dialog import reply, run_call
from transport import Transport


class Timeline(unittest.TestCase):
    def test_distinct_frozen_sample(self):
        ids = [str(i) for i in range(500)]

        def pick(rows, count=10, seed=20261224):
            return sample(rows, count, seed, key=str)

        self.assertEqual(pick(ids), pick(ids[::-1]))
        self.assertEqual(len(set(pick(ids))), 10)
        self.assertNotEqual(pick(ids), pick(ids, seed=12))
        self.assertIs(sample(ids, None, key=str), ids)
        for args in [(ids, 0), (ids, 501), (ids, None), (["x", "x"], 1)]:
            with self.assertRaises(TinyError):
                pick(*args)

    def test_concurrent_work_belongs_to_start_turn(self):
        def entry(kind, start, end, **attrs):
            return "Tiny event " + json.dumps(
                dict(kind=kind, start=start, end=end, **attrs)
            )

        log = "\n".join(
            [
                entry("start", 50, 50),
                entry("read", 50.1, 50.4, via="workflow"),
                entry("model", 51, 53, step=1, inp=51, out=4, total=55, cache=7),
                entry("analyzer_wait", 53, 54, attempt=1, ok=False),
                entry("tools", 53, 55, step=1),
                entry("model", 55, 56, step=2),
                entry("code_validate_edits", 53, 55.5, secret="redacted"),
                entry(
                    "workflow_step",
                    53,
                    55.4,
                    tool="code_callers",
                    duration_ms=804,
                    ordinal=1,
                    group=2,
                    ok=False,
                    query="secret",
                ),
                entry(
                    "workflow_step",
                    53,
                    55.5,
                    tool="private",
                    duration_ms=1000,
                    ordinal=2,
                    group=2,
                    ok=True,
                ),
                entry(
                    "workflow_step",
                    53,
                    55.6,
                    tool="read",
                    duration_ms=-44,
                    ordinal=3,
                    group=2,
                    ok=True,
                ),
                entry("private", 56, 57),
                "Tiny event broken",
            ]
        )
        data = timeline(log)
        first, second = data["timeline"]
        self.assertEqual(first["tools_ms"], 2000)
        self.assertEqual(second["tools_ms"], 0)
        self.assertEqual(first["cache"], 7)
        self.assertNotIn("inp", second)
        self.assertEqual([x["step"] for x in data["spans"]], [0, 1, 1])
        self.assertEqual(data["spans"][-1]["end_ms"], 5500)
        (child,) = data["workflow_steps"]
        self.assertEqual(
            (child["step"], child["kind"], child["duration_ms"]),
            (1, "code_callers", 804),
        )
        self.assertNotIn("private", str(data))
        self.assertNotIn("secret", str(data))

    def test_explicit_text_and_reference_fallback(self):
        client = Transport(None, "code")
        log = io.StringIO()
        with (
            patch.dict(os.environ, TINY_BENCH_TIMINGS="1"),
            contextlib.redirect_stderr(log),
            patch.object(client, "_request", return_value={}),
        ):
            from timing import Timings

            Timings()
            for fixed in (True, False):
                client.request(
                    "tools/call",
                    {
                        "name": "code_grep",
                        "arguments": {"pattern": "private", "fixed_strings": fixed},
                    },
                )
        self.assertNotIn("private", log.getvalue())
        self.assertEqual(
            [s["via"] for s in diagnostics(log.getvalue())["spans"]],
            ["literal", "references"],
        )

    def test_separate_calls_keep_the_command_budget(self):
        model = Mock()
        calls = [run_call("help code", str(i)) for i in range(5)]
        model.complete.side_effect = [reply(*calls), reply(answer="done")]
        log = io.StringIO()
        with (
            patch.dict(os.environ, TINY_BENCH_TIMINGS="1"),
            contextlib.redirect_stderr(log),
        ):
            answer = ask({}, model, "explain", 3, Mock())
        self.assertEqual(answer, "done")
        packets = model.complete.call_args.args[0]
        self.assertEqual(
            [p["tool_call_id"] for p in packets if p["role"] == "tool"], list("01234")
        )
        a, b = diagnostics(log.getvalue())["timeline"]
        self.assertEqual((a["step"], b["step"]), (1, 2))
        self.assertEqual(a["total"], 240)
        self.assertEqual(a["out"], 30)
        self.assertEqual(a["cache"], 100)
        self.assertIn("tools_ms", a)
        self.assertNotIn("explain", log.getvalue())

    def test_large_batch_stays_bounded(self):
        model = Mock()
        model.complete.return_value = reply(
            *(run_call("help code", str(i)) for i in range(17))
        )
        with self.assertRaisesRegex(TinyError, "Too many calls"):
            ask({}, model, "question", 3, Mock())

    def test_interrupted_run_has_measured_usage_only(self):
        step = {
            "start_ms": 320,
            "end_ms": 1320,
            "tools_ms": 0,
            "inp": 51,
            "total": 81,
            "out": 30,
        }
        self.assertEqual(interrupted([step])["tokens"], 81)
        self.assertEqual(interrupted([step])["model_seconds"], 1)
        self.assertNotIn("cached", interrupted([step]))
        row = dict(interrupted([step]), status="error", id="broken", checks=1, passed=0)
        self.assertNotIn("cache_pct", aggregate([row]))
        self.assertEqual(interrupted([step, {}]), {})
