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
import exact
from bridge import TinyError, tool_input
from compact import parse
from discovery import Match
from test_dialog import reply
from working import Entry, WorkingSet


def response(text):
    return {"content": [{"type": "text", "text": text}]}


class ExactTest(unittest.TestCase):
    def test_one_cli_protocol_and_model_specific_reads(self):
        parser = runpy.run_path(str(Path(__file__).with_name("tiny")))["parser"]()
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
                ["worker_limit"] if "opus" in model else [],
            )
            self.assertEqual([t["function"]["name"] for t in proxy.catalog], ["run"])
            self.assertTrue(agent.supported(model))

    def setUp(self):
        self.code = Mock(names={"code_structural_search"})
        self.code.names = {"code_structural_search"}
        self.files = {"src/a.rs", "src/b.rs", "src/c.rs"}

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
            self.assertNotIn("steps", params)
            self.assertNotIn("apply", params)
        self.assertEqual(params["include"], ["body", "callers"])
        for field in ("apply", "steps", "verify", "workspace"):
            with self.assertRaises(TinyError):
                tool_input(Path.cwd(), "code", "workflow", {"symbol": "W", field: "x"})
        with self.assertRaises(TinyError):
            tool_input(
                Path.cwd(), "code", "structural_search", {"path": "../", "pattern": "x"}
            )

    def test_search_returns_checked_source_and_bounded_uses(self):
        declarations = (
            "  • src/a.rs:22:3  const LIMIT\n  • .private/a.rs:4:5  const LIMIT"
        )
        refs = "\n".join(f"  • src/b.rs:{i}:1  LIMIT" for i in range(20, 40))
        self.code.request.side_effect = [response(declarations), response(refs)]
        self.code.call.side_effect = [
            "src/a.rs\n20 // limit\n22 pub const LIMIT: usize = 5;\n23 unrelated",
            "src/b.rs\n20 while n < LIMIT {",
            "src/b.rs\n21 if n >= LIMIT {",
        ]
        text, n = exact.excerpts(self.code, ["LIMIT"], self.files, set(), 8400)
        self.assertIn("const LIMIT: usize = 5", text)
        self.assertIn("n < LIMIT", text)
        self.assertNotIn("unrelated", text)
        self.assertNotIn(".private", text)
        self.assertEqual(n, 5)

    def test_ambiguous_constant_preserves_requested_scopes(self):
        self.code.request.return_value = response(
            "  • src/a.rs:6:3  const COUNT\n  • src/b.rs:8:3  const COUNT"
        )
        self.assertEqual(
            exact.locations(self.code, "COUNT", self.files, {"b"}), [("src/b.rs", 8)]
        )
        self.assertEqual(len(exact.locations(self.code, "COUNT", self.files, set())), 2)

    def test_wrong_index_line_and_old_server_fall_back(self):
        self.code.request.return_value = response("  • src/a.rs:6:3  const COUNT")
        self.code.call.return_value = (
            "src/a.rs\n6 const OTHER: i32 = 1;\n7 const COUNT: i32 = 3;"
        )
        self.assertEqual(
            exact.excerpts(self.code, ["COUNT"], self.files, set(), 8400)[0], ""
        )
        self.code.names = set()
        self.assertEqual(
            exact.excerpts(self.code, ["COUNT"], self.files, set(), 8400)[0], ""
        )

    def test_exact_qualified_name_uses_source_and_skips_other_types(self):
        hits = [
            Match("src/a.rs", 4, "Other::go", ""),
            Match("src/b.rs", 7, "Job::go", ""),
        ]
        self.code.call.return_value = (
            "src/b.rs\n7 fn go() {\n8     act();\n9 }\n10 fn outside()"
        )
        with patch("exact.search", return_value=hits):
            text, _ = exact.excerpts(self.code, ["Job::go"], self.files, set(), 8400)
        self.assertIn("act();", text)
        self.assertNotIn("outside", text)
        self.assertNotIn("src/a.rs", text)

    def test_imports_are_explicit_bounded_and_never_executed(self):
        src = "app/a.py\n1 from .policy import *\n2 from secret import token"
        self.code.call.return_value = "app/policy.py\n1 LIMIT = 7"
        usable = {"app/a.py", "app/policy.py"}
        self.assertEqual(
            exact.imports(self.code, "read app/a.py", "app/a.py", src, usable), ([], 0)
        )
        parts, n = exact.imports(self.code, "check imports", "app/a.py", src, usable)
        self.assertEqual(n, 1)
        self.assertIn("LIMIT = 7", parts[0])
        self.assertEqual(self.code.call.call_args.args[1]["path"], "app/policy.py")

    def test_wide_read_preserves_original_for_restore_and_respects_caps(self):
        body = "src/a.rs\n" + "\n".join(
            f"{i} let x = active_job();"
            if i == 80
            else f"{i} // a line outside the focus"
            for i in range(1, 110)
        )
        work = WorkingSet(4, terms=["active_job"])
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
        self.assertIsNone(exact.focus(body, ["no_such_identifier"]))
        self.assertIsNone(exact.focus("x.py\n2 active_job()", ["active_job"]))
