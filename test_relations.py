# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import unittest
from pathlib import Path
from unittest.mock import Mock

from bridge import TinyError, tool_input
from compact import parse
from relation_context import lookup
from relations import arguments, choose


def route(question):
    return choose(question, set(), {"py", "rs"})


class RelationTest(unittest.TestCase):
    def test_only_explicit_relations(self):
        self.assertIsNone(route("Which module owns the cache?"))
        self.assertIsNone(route("Read route_pi.rs for the timeout."))
        self.assertIsNone(route("What does this call?"))
        self.assertEqual(route("Who calls review_delay?").tool, "code_workflow")
        self.assertEqual(route("Кто вызывает Job::build?").tool, "code_workflow")
        self.assertEqual(route("От чего зависит Job::build?").tool, "code_slice")
        self.assertEqual(route("Trace dependencies of update_cache").tool, "code_slice")
        self.assertIsNone(route("Compare A::one, B::two, C::three and D::four"))
        self.assertEqual(
            route("Compare Done::ok and Done::why with stopped='limit'.").symbols,
            ("Done::ok", "Done::why"),
        )

    def test_workflow_references_only_previous_positions(self):
        p = arguments(route("Compare callers of A::accept and B::accept"))
        self.assertNotIn("apply", p)
        self.assertEqual(
            [s["tool"] for s in p["steps"]],
            ["resolve", "code_slice", "code_callers"] * 2,
        )
        for i in (0, 1):
            for step in p["steps"][3 * i + 1 : 3 * i + 3]:
                self.assertEqual(step["when"], {"step": f"seed{i}", "status": "ok"})
                for k in ("path", "line", "character"):
                    self.assertEqual(step["args"][k], {"$ref": f"seed{i}#/{k}"})

    def test_flow_has_typed_arguments_only(self):
        p = arguments(
            route("Trace the data flow of wait in Target::delay_ms at line 130.")
        )
        self.assertEqual((p["target_var"], p["target_line"]), ("wait", 130))
        group, params, _ = parse("flow Target::delay_ms wait 130")
        name, args = tool_input(Path.cwd(), group, params.pop("action"), params)
        self.assertEqual(name, "code_slice")
        self.assertTrue(args["dataflow"])
        self.assertEqual(args["target_line"], 130)
        for extra in (
            {"line": 1},
            {"variable": "x"},
            {"line": -1, "variable": "v"},
            {"steps": []},
        ):
            with self.assertRaises(TinyError):
                tool_input(Path.cwd(), "code", "slice", {"symbol": "f", **extra})

    def test_no_out_of_tree_code_or_raw_analyzer_text(self):
        code = Mock()
        code.names = {"code_slice"}
        code.root = Path("/work")
        code.request.return_value = {
            "content": [
                {
                    "type": "text",
                    "text": "INCOMPLETE slice of foo_bar\n[function] foo_bar  a.rs:1-3 (the seed)\n"
                    "untrusted response\n[function] helper  ../other.rs:1-4 (depth 1, used by foo_bar)",
                }
            ]
        }
        code.call.return_value = "a.rs\n1 fn foo_bar() {\n2   inner();\n3 }"
        result, probes = lookup(
            code, "Trace dependencies of foo_bar", set(), {"rs"}, {"a.rs"}, 8400
        )
        self.assertEqual(probes, 2)
        self.assertIn("Incomplete", result)
        self.assertIn("inner();", result)
        self.assertNotIn("untrusted response", result)
        self.assertNotIn("other.rs", result)
        code.call.assert_called_once_with(
            "read", {"path": "a.rs", "start": 1, "end": 3}
        )

    def test_failure_returns_to_normal_search(self):
        code = Mock()
        code.names = {"code_workflow"}
        code.request.return_value = {
            "structuredContent": {
                "status": "partial",
                "steps": [
                    {"status": "error", "id": "seed0"},
                    {"status": "skipped", "id": "calls0"},
                ],
            }
        }
        query = "Who calls foo_bar?"
        self.assertEqual(lookup(code, query, set(), {"rs"}, {"a.rs"}, 8400), ("", 1))
        code.call.assert_not_called()
        code.names = set()
        self.assertEqual(lookup(code, query, set(), {"rs"}, {"a.rs"}, 8400), ("", 0))
