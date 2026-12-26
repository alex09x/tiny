# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""No tool can run on an incomplete model response."""

import io
import json
import unittest
from unittest.mock import Mock, patch

from agent import Proxy
from benchmarks.runner import diagnostics
from benchmarks.verified.review import cost_to_result
from bridge import TinyError


def frame(delta, finish=None, usage=None):
    x = {
        "model": "claude-opus-5-6",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    if usage:
        x["usage"] = usage
    return b"data: " + json.dumps(x).encode() + b"\n\n"


def call(index, name, arg):
    item = {"index": index, "function": {"arguments": arg}}
    if name:
        item.update({"id": "req" + str(index), "type": "function"})
        item["function"]["name"] = name
    return item


def response(body):
    stream = io.BytesIO(body)
    stream.status = 200
    stream.getheader = lambda _: "text/event-stream; charset=utf-8"
    return stream


class Streaming(unittest.TestCase):
    def setUp(self):
        with patch("agent.credential", return_value="unused"):
            self.client = Proxy("claude-opus-5-6")

    def test_streamed_tools_are_assembled_by_index_and_last_usage_wins(self):
        start = frame({"content": "Read "})
        calls = frame(
            {
                "content": "both",
                "tool_calls": [call(0, "run", '{"com'), call(1, "run", "{")],
            }
        )
        end = frame(
            {
                "tool_calls": [
                    call(1, None, '"commands":"help"}'),
                    call(0, None, 'mands":"diff"}'),
                ]
            },
            "tool_calls",
            {"total_tokens": 22},
        )
        usage = b'data: {"choices":[],"usage":{"total_tokens":30}}\n\ndata: [DONE]\n\n'
        conn = Mock()
        conn.getresponse.return_value = response(start + calls + end + usage)
        with patch("http.client.HTTPConnection", return_value=conn):
            data = self.client.complete([])
        self.assertTrue(json.loads(conn.request.call_args.kwargs["body"])["stream"])
        self.assertEqual(data["usage"]["total_tokens"], 30)
        message = data["choices"][0]["message"]
        self.assertEqual(message["content"], "Read both")
        self.assertEqual(
            [
                json.loads(t["function"]["arguments"])["commands"]
                for t in message["tool_calls"]
            ],
            ["diff", "help"],
        )

    def test_partial_draft_is_discarded_before_retry(self):
        conn = Mock()
        partial = frame({"tool_calls": [call(0, "propose", "{}")]})
        complete = frame({"content": "answer"}, "stop") + b"data: [DONE]\n\n"
        conn.getresponse.side_effect = [response(partial), response(complete)]
        with patch("http.client.HTTPConnection", return_value=conn):
            data = self.client.complete([])
        self.assertEqual(conn.request.call_count, 2)
        self.assertEqual(data["choices"][0]["message"]["content"], "answer")
        self.assertFalse(data["choices"][0]["message"].get("tool_calls"))

    def test_incomplete_stream_cannot_loop(self):
        conn = Mock()
        conn.getresponse.side_effect = TimeoutError
        with (
            patch("http.client.HTTPConnection", return_value=conn),
            self.assertRaises(TinyError),
        ):
            self.client.complete([])
        self.assertEqual(conn.request.call_count, 2)

    def test_bad_arguments_do_not_execute(self):
        conn = Mock()
        data = (
            frame({"tool_calls": [call(0, "propose", "{")]}, "tool_calls")
            + b"data: [DONE]\n\n"
        )
        conn.getresponse.side_effect = lambda: response(data)
        with (
            patch("http.client.HTTPConnection", return_value=conn),
            self.assertRaises(TinyError),
        ):
            self.client.complete([])

    def test_incomplete_dialog_still_reports_measured_usage(self):
        data = [
            {
                "instance_id": "broken",
                "metrics": {
                    "timeline": [
                        {"inp": 40, "out": 2, "cache": 30, "total": 42},
                        {"ok": False},
                    ]
                },
                "status": "error",
            },
            {
                "instance_id": "verified",
                "status": "pass",
                "metrics": {
                    "tokens": 55,
                    "stop": "verified",
                    "internal": "passed",
                    "reproduction": "green",
                    "exit": 0,
                },
            },
        ]
        cost = cost_to_result(data)["cost"]
        self.assertEqual(cost["tokens"]["total"], 97)
        self.assertEqual(cost["new_input"]["total"], 10)
        self.assertFalse(cost["tokens"]["complete"])
        self.assertIsNone(cost["tokens"]["per_verified"])

    def test_retry_counts_do_not_hide_unmetered_usage(self):
        m = diagnostics("  Model retry · no complete reply\n  Tests · passed · ok")
        self.assertEqual(m["transport_retries"], 1)
        m.update(
            tokens=300,
            seconds=8,
            turns=2,
            stop="verified",
            reproduction="green",
            exit=0,
        )
        d = cost_to_result([{"instance_id": "x", "status": "pass", "metrics": m}])
        self.assertEqual(d["cost"]["tokens"]["total"], 300)
        self.assertIsNone(d["cost"]["tokens"]["per_verified"])
        self.assertEqual(d["cost"]["seconds"]["per_verified"], 8)
