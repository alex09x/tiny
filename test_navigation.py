# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from bridge import Server, TinyError, tool_input
from compact import parse
from history import Git
from working import WorkingSet


class SourceReads(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git = Git(self.root)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        for name in (
            "lib/entry.rs",
            "app/entry.rs",
            "app/policy.ts",
            "doc/read me.md",
            ".hidden/a.rs",
            "app/.env",
        ):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("sample\n")
        (self.root / "alias.rs").symlink_to("app/entry.rs")
        subprocess.run(["git", "add", "-f", "."], cwd=self.root, check=True)
        (self.root / "unsaved.rs").touch()
        self.server = Server(self.root, "code")
        self.server.start = Mock()
        self.server.names = {"code_source"}
        self.server.request = Mock(
            return_value={
                "content": [
                    {
                        "type": "text",
                        "text": "8 | before\n 9 | start\n>10 | a | b\n 11 | end\n 12 | after\n 13 | outside",
                    }
                ]
            }
        )

    def test_exact_window_reuses_source_tool(self):
        text = self.server.call("read", {"path": "policy.ts", "start": 9, "end": 12})
        self.assertEqual(text, "app/policy.ts\n9  start\n10  a | b\n11  end\n12  after")
        self.server.request.assert_called_once_with(
            "tools/call",
            {
                "name": "code_source",
                "arguments": {"path": "app/policy.ts", "line": 10, "context": 2},
            },
        )
        self.assertEqual(
            self.server.call("read", {"path": "lib/entry.rs", "start": 10, "end": 10}),
            "lib/entry.rs\n10  a | b",
        )

    def test_reads_reject_ambiguous_untracked_or_unsafe_targets(self):
        with self.assertRaisesRegex(TinyError, "app/entry.rs.*lib/entry.rs"):
            self.server.call("read", {"path": "entry.rs"})
        for path in (
            "../secret",
            ".hidden/a.rs",
            "app/.env",
            "unsaved.rs",
            "alias.rs",
            str(self.root / "lib/entry.rs"),
            "file:///tmp/sample",
            "--help",
            ".",
            "app",
        ):
            with self.subTest(path=path), self.assertRaises(TinyError):
                self.server.call("read", {"path": path})
        self.server.start.assert_not_called()

    def test_no_arbitrary_range_or_other_workspace(self):
        for args in (
            {"start": 7, "end": 6},
            {"start": 0},
            {"start": True},
            {"start": 3, "end": 163},
            {"workspace": "other"},
            {"line": 4},
        ):
            with self.subTest(args=args), self.assertRaises(TinyError):
                self.server.call("read", {"path": "policy.ts", **args})
        self.server.request.assert_not_called()
        with self.assertRaises(TinyError):
            self.server.call("read", {"path": "policy.ts", "start": 15, "end": 17})
        self.assertEqual(
            tool_input(self.root, "code", "read", {"path": "policy.ts"})[1]["line"], 50
        )

    def test_paths_multiple_terms_and_spaces(self):
        names = self.git.call("paths", {"query": "POLICY read"})
        self.assertCountEqual(names.splitlines(), ["app/policy.ts", "doc/read me.md"])
        self.assertNotIn(".hidden", self.git.call("paths", {"query": "rs"}))
        self.assertEqual(
            parse('read "doc/read me.md" 9:12 @300'),
            (
                "code",
                {"action": "read", "path": "doc/read me.md", "start": 9, "end": 12},
                300,
            ),
        )
        self.assertEqual(
            parse("@6000 read policy.ts 1:6"), parse("read policy.ts 1:6 @6000")
        )
        for line in (
            "@500",
            "@500 read policy.ts @700",
            "@9999 read policy.ts",
            "read policy.ts 1:3 ; echo",
        ):
            with self.subTest(line=line), self.assertRaises(TinyError):
                parse(line)

    def test_literal_and_symbol_lookups_are_separate_and_bounded(self):
        name, args = tool_input(
            self.root, "code", "text", {"query": "x <= 2.*", "path": "app"}
        )
        self.assertEqual(name, "code_grep")
        self.assertEqual(
            args,
            {
                "fixed_strings": True,
                "pattern": "x <= 2.*",
                "path": "app",
                "max_results": 8,
            },
        )
        for key in ("workspace", "include", "exclude", "fixed_strings", "max_results"):
            with self.assertRaises(TinyError):
                tool_input(self.root, "code", "text", {"query": "x=1", key: "other"})
        self.assertEqual(parse("text Lookup"), parse("symbols Lookup"))
        self.assertEqual(
            tool_input(self.root, "code", "text", {"query": "Lookup"}),
            tool_input(self.root, "code", "symbols", {"query": "Lookup"}),
        )

    def test_small_follow_up_stays_useful_after_soft_budget(self):
        w = WorkingSet(4, budget=480)

        def read(start, end, cap=None):
            fields = {"action": "read", "start": start, "end": end, "path": "entry.rs"}
            call = {
                "id": "test",
                "function": {"name": "code", "arguments": json.dumps(fields)},
                "_cap": cap,
            }
            return w.handle(call, lambda: "x" * 950 + "decision", 1, lambda _: None)

        first = read(1, 100)
        saved = first["content"]
        self.assertIn("[truncated]", saved)
        self.assertIn("decision", read(250, 259)["content"])
        self.assertNotIn("decision", read(251, 259, 200)["content"])
        self.assertIn("decision", read(130, 225, 1300)["content"])
        self.assertEqual(first["content"], saved)
