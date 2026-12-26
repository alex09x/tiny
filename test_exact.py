# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Check automatic lookups without running a provider or starting an MCP server."""

import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import agent
from bridge import TinyError, tool_input
from compact import parse
from test_dialog import reply
from working import Entry, WorkingSet, focus


class ExactTest(unittest.TestCase):
    def test_doctor_checks_native_operations_behind_shortcuts(self):
        entry = runpy.run_path(str(Path(__file__).with_name("tiny")))
        server = Mock()
        server.names = {
            "code_" + name
            for name in ["definition", "references", "callers", "callees", "implementations", "supertypes", "symbols", "outline", "type_at", "structural_search", "slice", "source", "search", "grep", "workflow", "validate_edits"]
        }
        entry["check_operations"]("code", server)
        server.names.remove("code_workflow")
        with self.assertRaisesRegex(TinyError, "code_workflow"):
            entry["check_operations"]("code", server)

    def test_one_cli_protocol_and_shared_read_policy(self):
        entry = runpy.run_path(str(Path(__file__).with_name("tiny")))
        parser = entry["parser"]()
        request = entry["arguments"](["-c", "Now fix it"])
        self.assertEqual((request.command, request.question), ("ask", "Now fix it"))
        self.assertTrue(request.latest)
        self.assertEqual(entry["arguments"](["doctor"]).command, "doctor")
        for argv in ([], ["ask", "where"], ["bench", "--json"], ["tools"]):
            args = parser.parse_args(argv)
            self.assertNotIn("fast", vars(args))
            self.assertNotIn("compact", vars(args))
        for model in ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"):
            proxy = Mock(model=model)
            proxy.complete.return_value = reply(answer="checked")
            with patch("agent.WorkingSet", wraps=WorkingSet) as work:
                agent.ask({}, proxy, "Check worker_limit", 3, lambda _: None)
            self.assertEqual(
                work.call_args.kwargs["terms"],
                ["worker_limit"],
            )
            self.assertEqual([t["function"]["name"] for t in proxy.catalog], ["run"])
            self.assertTrue(agent.supported(model))

    def test_flow_has_typed_arguments_only(self):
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

    def test_commands_are_read_only(self):
        for text, op in [
            ("callees Queue::finish", "code_callees"),
            ("impls Handler", "code_implementations"),
            ("parents Handler", "code_supertypes"),
            ("slice Handler::run", "code_slice"),
            ("type agent.py 1 2", "code_type_at"),
            ("ast agent.py 'import $MOD'", "code_structural_search"),
            ("trace Worker::run", "code_workflow"),
        ]:
            group, args, _ = parse(text)
            action = args.pop("action")
            name, params = tool_input(Path.cwd(), group, action, args)
            self.assertEqual(name, op)
            if op != "code_workflow":
                self.assertNotIn("steps", params)
            self.assertNotIn("apply", params)
        self.assertEqual(
            {s["tool"] for s in params["steps"]},
            {
                "read",
                "plan_checks",
                "code_search",
                "code_grep",
                "code_callers",
                "code_callees",
            },
        )
        for field in ("apply", "steps", "verify", "workspace"):
            with self.assertRaises(TinyError):
                tool_input(Path.cwd(), "code", "workflow", {"symbol": "W", field: "x"})
        with self.assertRaises(TinyError):
            tool_input(
                Path.cwd(), "code", "structural_search", {"path": "../", "pattern": "x"}
            )

    def test_wide_read_preserves_original_for_restore_and_respects_caps(self):
        body = "src/a.rs\n" + "\n".join(
            f"{i} let x = active_job();"
            if i == 80
            else f"{i} // a line outside the focus"
            for i in range(1, 110)
        )
        roomy = WorkingSet(4, terms=["active_job"])
        full = Entry("r1 turn 1 code.read", {}, body)
        roomy.admit(full, None)
        self.assertEqual(full.state, "full")
        work = WorkingSet(4, budget=1800, terms=["active_job"])
        entry = Entry("r1 turn 1 code.read", {}, body)
        work.admit(entry, None)
        work.entries["r1"] = entry
        self.assertEqual(entry.state, "excerpt")
        self.assertIn("80 let x", entry.message["content"])
        self.assertNotIn("\n1 // a line", entry.message["content"])
        self.assertLess(len(entry.message["content"]), len(body))
        work.control({"action": "restore", "id": "r1"})
        self.assertIn(body, entry.message["content"])
        explicit = Entry("r2 turn 2 code.read", {}, body)
        work.admit(explicit, 4600)
        self.assertIn(body, explicit.message["content"])
        self.assertIsNone(focus(body, ["no_such_identifier"]))
        self.assertIsNone(focus("x.py\n2 active_job()", ["active_job"]))
