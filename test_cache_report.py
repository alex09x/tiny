# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import unittest
from itertools import pairwise
from unittest.mock import Mock

import bench
from agent import DEFAULT_MODEL, ask
from cache_report import context_line, summary
from test_dialog import action, reply
from usage import Usage


def observe(accounting, packet, amount, cached, model=DEFAULT_MODEL, catalog=None):
    accounting.record(
        packet,
        catalog or [],
        {
            "prompt_tokens": amount,
            "prompt_tokens_details": {"cached_tokens": cached},
            "completion_tokens": 10,
            "total_tokens": amount + 10,
        },
        [],
        model=model,
    )


class CacheReportTest(unittest.TestCase):
    def test_warm_start_and_weighted_reuse_from_real_counters(self):
        report = Usage(0)
        packet = []
        for sent, read in [
            (1665, 1663),
            (6042, 1663),
            (9812, 6040),
            (12800, 9810),
            (16864, 12798),
            (20209, 16862),
            (24321, 20207),
        ]:
            packet.append({"role": "user", "content": str(sent)})
            observe(report, packet, sent, read)
        result = report.export()
        self.assertIsNone(report.steps[0]["prefix_reuse"])
        self.assertAlmostEqual(result["cache_share"], 69043 / 91713)
        self.assertEqual(result["prefix_pairs"], 6)
        self.assertEqual(result["prefix_base"], 67392)
        self.assertEqual(result["prefix_reused"], 67380)
        self.assertAlmostEqual(result["prefix_reuse"], 67380 / 67392)
        self.assertEqual(result["peak_input"], 24321)
        self.assertEqual(result["prefix_changes"], 0)
        self.assertIn("24,321 / 1,000,000", context_line(report.steps))
        self.assertIn("99.98%", report.display())

    def test_content_changes_and_cache_misses_are_independent(self):
        report = Usage(0)
        packet = [{"role": "user", "content": "first"}]
        observe(report, packet, 500, 0)
        packet.append({"role": "tool", "content": "answer"})
        observe(report, packet, 600, 0)
        self.assertIs(report.steps[-1]["prefix_unchanged"], True)
        self.assertEqual(report.steps[-1]["prefix_reuse"], 0)
        packet[1]["content"] = "edit"
        packet.append({"role": "tool", "content": "next\n\n[Tiny turn 3/4]"})
        observe(report, packet, 400, 300)
        step = report.steps[-1]
        self.assertFalse(step["prefix_unchanged"])
        self.assertEqual(step["prefix_reuse"], 0.5)
        self.assertEqual(step["input_delta"], -200)
        self.assertIn("prefix changed", context_line(report.steps))
        self.assertEqual(step["new_tool_chars"], 4)
        self.assertEqual(step["tool_chars"], 8)
        self.assertNotIn("first", str(report.export()))
        observe(report, packet, 600, 401, catalog=[{"name": "new"}])
        self.assertFalse(report.steps[-1]["prefix_unchanged"])
        self.assertEqual(report.steps[-1]["prefix_reuse"], 1)

    def test_switch_models_and_missing_metadata(self):
        report = Usage(0)
        observe(report, [], 200, 0)
        observe(report, [], 300, 250, model="other")
        self.assertEqual(report.steps[-1]["prefix_reuse"], 0)
        self.assertIsNone(report.steps[-1]["context_window"])
        self.assertFalse(report.steps[-1]["prefix_unchanged"])
        report.record([], [], {}, [], model="other")
        self.assertIsNone(report.steps[-1]["prefix_reuse"])
        self.assertIsNone(report.export()["cache_share"])
        self.assertIn("cache share —", context_line(report.steps))
        self.assertIsNone(summary([])["prefix_reuse"])

    def test_aggregate_does_not_join_questions(self):
        def case(length, cached):
            acc = Usage(0)
            observe(acc, [], length, 5)
            observe(acc, [], length + 10, cached)
            return dict(
                acc.export(),
                tokens=2 * length + 30,
                input=2 * length + 10,
                cached=cached + 5,
                tools=0,
                turns=2,
                seconds=1,
                error=None,
                **{"pass": True},
            )

        total = bench.summary("test", [case(100, 50), case(900, 900)])
        self.assertEqual(total["prefix_pairs"], 2)
        self.assertEqual(total["prefix_reuse"], 0.95)
        self.assertAlmostEqual(total["cache_share"], 960 / 2020)
        self.assertEqual(total["peak_context"], 920)

    def test_normal_mode_prefix_survives_results_budget(self):
        proxy = Mock(model=DEFAULT_MODEL)
        messages = []

        def complete(packet, final):
            messages.append(packet)
            if final:
                return reply(answer="done")
            return reply(
                *(
                    action("code", "symbols", query=f"q{len(messages)}-{i}")
                    for i in range(4)
                )
            )

        proxy.complete.side_effect = complete
        code = Mock()
        code.call.return_value = "x" * 6000
        data = {}
        lines = []
        ask(
            {"code": code},
            proxy,
            "test",
            4,
            lines.append,
            live=True,
            stats=data,
            fast=False,
        )
        self.assertEqual(len(messages), 4)
        for older, newer in pairwise(messages):
            self.assertEqual(older, newer[: len(older)])
        self.assertTrue(any("[truncated]" in str(m) for m in messages[-1]))
        self.assertEqual(data["prefix_changes"], 0)
        self.assertIn("prefix reuse", str(lines))
        self.assertGreater(data["tool_chars"], data["new_tool_chars"])
