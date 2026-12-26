# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Test routing may change only before a check starts and inside its allowed pool."""

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bridge import TinyError
from check_route import permitted, runner


class Routing(unittest.TestCase):
    def setUp(self):
        self.channel = SimpleNamespace(
            root=Path("/project"), exclude=None, unsupported=set()
        )
        self.check = {
            "command": "pytest test_x.py",
            "extent": "test file",
            "targets": ["test_x.py"],
            "available": {"node": "a linux", "ok": False, "missing": ["pytest"]},
        }
        self.nodes = [
            {"remote": "a", "healthy": True},
            {"remote": "b", "healthy": True},
            {"remote": "c", "healthy": False},
        ]

    def candidates(self, nodes, env):
        with (
            patch("check_route.executable", return_value=("client", env)),
            patch(
                "check_route.subprocess.check_output",
                return_value=json.dumps({"nodes": nodes}),
            ),
        ):
            return permitted(self.channel, {"a"})

    def test_never_escape_a_pin_or_trust_an_unknown_cluster(self):
        self.assertEqual(self.candidates(self.nodes, {}), ["b"])
        self.assertEqual(self.candidates(self.nodes, {"PROD_CODE_PIN_NODE": "a"}), [])
        self.assertEqual(self.candidates(self.nodes[:1], {}), [])
        self.assertEqual(self.candidates(self.nodes[1:], {}), [])

    def test_only_the_same_check_on_a_capable_worker(self):
        check = {**self.check, "available": {"node": "b linux", "ok": True}}
        for different in [
            {"command": "pytest"},
            {"available": {"node": "a linux", "ok": True}},
            {"targets": []},
            {"extent": "package"},
        ]:
            with (
                patch("check_route.permitted", return_value=["b"]),
                patch("check_route.Server"),
                patch(
                    "check_route.call",
                    return_value={"checks": [{**check, **different}]},
                ),
                self.assertRaisesRegex(TinyError, "tool_unavailable"),
                runner(self.channel, [self.check], {}),
            ):
                self.fail("Different plan executed")

    def test_no_second_launch_on_error_after_switch(self):
        selected = Mock()
        plan = {**self.check, "available": {"node": "b linux", "ok": True}}
        with (
            patch("check_route.permitted", return_value=["b", "d"]),
            patch("check_route.Server", return_value=selected) as server,
            patch("check_route.call", return_value={"checks": [plan]}) as call,
        ):
            with (
                self.assertRaisesRegex(TinyError, "lost connection"),
                runner(self.channel, [self.check], {}) as code,
            ):
                self.assertEqual(code.endpoint, "b")
                raise TinyError("lost connection")
            server.assert_called_once()
            call.assert_called_once_with(selected, "plan_checks", {})
            selected.close.assert_called_once()
