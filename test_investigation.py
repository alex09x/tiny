# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Exercise the model-facing trace without requiring an analyzer."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import Server, TinyError, tool_input
from compact import parse
from investigation import BUDGET


def ok(key, **fields):
    return {"id": key, "status": "ok", "value": fields}


class Investigation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.files = ["src/core.py", "src/app.py", "tests/test_core.py", "private.key"]
        for p in self.files:
            target = self.root / p
            target.parent.mkdir(exist_ok=True)
            target.touch()
        self.code = Server(self.root, "code")
        self.code.start = Mock()
        self.code.names = {"code_workflow", "code_source"}
        self.code.request = Mock()
        tracked = patch("investigation.Git.tracked", return_value=self.files)
        tracked.start()
        self.addCleanup(tracked.stop)

    def lookup(
        self, *steps, command="trace add src/core.py", status="complete", extra=()
    ):
        self.code.request.side_effect = [
            {"structuredContent": {"status": status, "steps": steps}},
            *extra,
        ]
        group, args, _ = parse(command)
        self.assertEqual(group, "code")
        return self.code.call(args.pop("action"), args)

    def test_locate_uses_one_workflow_without_a_call_graph(self):
        output = self.lookup(
            ok(
                "body", path="src/core.py", start_line=20, text="def add(x): return x+2"
            ),
            ok("plan", checks=[{"tests": ["tests/test_core.py"]}]),
            ok("uses", text="  • src/app.py:9:7 — settings.get('default value')"),
            command="locate add src/core.py 'default value'",
        )
        self.code.request.assert_called_once()
        request = self.code.request.call_args.args[1]
        self.assertEqual(request["name"], "code_workflow")
        self.assertEqual(
            [s["tool"] for s in request["arguments"]["steps"]],
            ["grep", "plan_checks", "code_grep", "code_grep", "code_search", "read"],
        )
        for part in (
            "20 def add",
            "Test plan (not run): tests/test_core.py",
            "default value",
        ):
            self.assertIn(part, output)
        self.assertNotIn("Callers", output)
        self.assertNotIn("incomplete", output)

    def test_bundle_in_one_roundtrip(self):
        output = self.lookup(
            ok(
                "body",
                path="src/core.py",
                start_line=20,
                text="def add(x):\n    return plus(x, 2)",
            ),
            ok("plan", checks=[{"project": ".", "tests": ["tests/test_core.py"]}]),
            ok(
                "examples",
                text="  • tests/test_core.py:8:12  [in test_add] — assert add(2) == 4",
            ),
            ok("uses", text="  • src/app.py:9:7 — settings.get('default value')"),
            ok("callers", text="main  src/app.py:9:7"),
            ok("callees", text="plus  src/core.py:4:9"),
            command="trace add src/core.py 'default value'",
        )
        self.code.request.assert_called_once()
        plan = self.code.request.call_args.args[1]["arguments"]
        self.assertNotIn("apply", plan)
        self.assertTrue(plan["structured"])
        self.assertEqual(plan["outputs"], [s["id"] for s in plan["steps"]])
        self.assertTrue(all(s["on_error"] == "continue" for s in plan["steps"]))
        self.assertFalse(
            {"preview", "apply", "verify", "verify_changed"}
            & {s["tool"] for s in plan["steps"]}
        )
        uses = next(s for s in plan["steps"] if s["id"] == "uses")
        self.assertTrue(uses["args"]["fixed_strings"])
        self.assertEqual(uses["args"]["pattern"], "default value")
        for part in (
            "20 def add",
            "21     return plus",
            "Callers: main",
            "Calls: plus",
            "Test plan (not run): tests/test_core.py",
            "[in test_add]",
            "default value",
        ):
            self.assertIn(part, output)
        self.assertNotIn("incomplete", output)

    def test_call_tree_uri_must_be_in_checkout(self):
        output = self.lookup(
            ok(
                "callers",
                text=f"  • main  {self.root.as_uri()}/src/app.py:9:7  [call sites: 9:11]\n  • outside  file:///tmp/other.py:2:6",
            ),
            ok("callees", text=f"  • plus  {self.root.as_uri()}/src/core.py:4:9"),
            ok(
                "plan", checks=[{"project": ".", "extent": "package", "targets": ["."]}]
            ),
        )
        self.assertIn("main  src/app.py:9:7", output)
        self.assertIn("plus  src/core.py:4:9", output)
        self.assertIn("package only", output)
        self.assertNotIn("file://", output)
        self.assertNotIn("outside", output)

    def test_plan_without_file_only_follows_read(self):
        _, plan = tool_input(self.root, "code", "workflow", {"symbol": "Widget::add"})
        source = next(s for s in plan["steps"] if s["id"] == "body")
        checks = next(s for s in plan["steps"] if s["id"] == "plan")
        self.assertLess(plan["steps"].index(source), plan["steps"].index(checks))
        self.assertEqual(checks["args"]["files"], [{"$ref": "body#/path"}])

    def test_partial_keeps_locations_and_bounded_nearby_read(self):
        output = self.lookup(
            ok(
                "locations",
                items=[{"path": "src/core.py", "symbol": "add", "match_line": 20}],
            ),
            ok("uses", text="  • src/app.py:6:4 — x = add(y)"),
            {"id": "body", "status": "error", "error": "private diagnostic"},
            status="partial",
            extra=[
                {
                    "content": [
                        {
                            "type": "text",
                            "text": "20 |def add(x):\n21 |    return x + 1",
                        }
                    ]
                }
            ],
        )
        self.assertEqual(
            [c.args[1]["name"] for c in self.code.request.call_args_list],
            ["code_workflow", "code_source"],
        )
        self.assertIn("Nearby source", output)
        self.assertIn("return x + 1", output)
        self.assertIn("src/app.py:6", output)
        self.assertIn("Callers incomplete", output)
        self.assertIn("Partial workflow", output)
        self.assertNotIn("private diagnostic", output)

    def test_comments_and_imports_do_not_count_as_possible_tests(self):
        output = self.lookup(
            ok(
                "examples",
                text="  • tests/test_core.py:2:1 — # add(2)\n  • tests/test_core.py:3:1 — from api import add",
            )
        )
        self.assertNotIn("Possible tests", output)

    def test_ambiguous_symbol_is_not_guessed(self):
        defs = " 1. [function] X::add  src/core.py:11\n 2. [function] Y::add  src/app.py:13"
        text = self.lookup(ok("defs", text=defs), command="trace add")
        self.assertIn("src/core.py:11", text)
        self.assertIn("src/app.py:13", text)
        self.code.request.assert_called_once()

    def test_filter_untrusted_paths_and_noise(self):
        (self.root / "src/link.py").symlink_to(self.root / "src/core.py")
        self.files.append("src/link.py")
        hidden = [
            "/etc/passwd",
            "../a.py",
            "src/link.py",
            "private.key",
            "untracked.py",
        ]
        text = self.lookup(
            ok("body", path="src/app.py", start_line=1, text="wrong file"),
            ok("uses", text="\n".join(f" • {p}:10:20 — hidden" for p in hidden)),
            ok(
                "plan",
                checks=[
                    {
                        "tests": hidden,
                        "command": "raw command",
                        "available": {"node": "private address"},
                    }
                ],
            ),
            ok("callers", text="private.key:12 hidden"),
        )
        for value in [
            "wrong file",
            "hidden",
            "raw command",
            "private address",
            *hidden,
        ]:
            self.assertNotIn(value, text)
        for path in ["../secret", "private.key", "src/link.py", "src"]:
            with self.assertRaises(TinyError):
                self.code.call("workflow", {"symbol": "add", "path": path})
        self.code.request.assert_called_once()

    def test_big_body_keeps_both_ends_and_tests(self):
        output = self.lookup(
            ok(
                "body",
                path="src/core.py",
                start_line=20,
                text="def add():\n" + "long line\n" * 2000 + "return 22",
            ),
            ok("plan", checks=[{"tests": ["tests/test_core.py"]}]),
            ok("callers", text="0 caller(s) — truncated at depth 0"),
        )
        self.assertLessEqual(len(output), BUDGET)
        self.assertIn("def add", output)
        self.assertIn("return 22", output)
        self.assertIn("tests/test_core.py", output)
        self.assertIn("Callers incomplete", output)
