# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Only an analyzer error that HEAD lacks rejects a patch."""

import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from benchmarks import git
from bridge import TinyError
from edit_analysis import analysis
from edit_checks import Result
from edit_ops import Rejected
from editing import Proposals

HEAD = "import absent\nvalue = 1\n"


def analyzer(method, params, timeout):
    """Every import is unresolved, as in a checkout without installed packages."""
    reports = [
        {
            "file": edit["path"],
            "items": [
                {
                    "severity": "error" if line.startswith("import") else "warning",
                    "code": "unresolved",
                    "message": line,
                    "line": n,
                }
                for n, line in enumerate(edit["new_text"].splitlines(), 1)
            ],
        }
        for edit in params["arguments"]["edits"]
    ]
    return packet(json.dumps({"accepted": False, "reports": reports}))


def packet(text):
    return {"content": [{"type": "text", "text": text}]}


class Analysis(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        git(self.root, "init", "-q")
        self.write("app.py", HEAD)
        git(self.root, "add", ".")
        user = ("-c", "user.name=QA", "-c", "user.email=qa@example.invalid")
        git(self.root, *user, "commit", "-qm", "sample")
        self.code = Mock(root=self.root)
        self.code.request.side_effect = analyzer
        self.code.lane.return_value = self.code

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)

    def check(self, path="app.py", effect="modify", **fields):
        with analysis(
            self.code, [{"path": path, "effect": effect, **fields}]
        ) as analyzed:
            return analyzed()

    def test_errors_of_head_do_not_reject_a_patch(self):
        self.write("app.py", "# Moves every line\n" + HEAD + "other = 2\n")
        self.assertTrue(self.check())
        self.write("lib/app.py", HEAD)
        self.assertTrue(self.check(effect="move", to="lib/app.py"))
        self.assertTrue(self.check(effect="delete"))

    def test_new_errors_reject_a_patch(self):
        for text, place in (
            (HEAD + "import other\n", "app.py:3: import other"),
            (HEAD + "import absent\n", "app.py:3: import absent"),
        ):
            self.write("app.py", text)
            with self.assertRaisesRegex(Rejected, place):
                self.check()
        self.write("new.py", HEAD)
        with self.assertRaisesRegex(Rejected, "new.py:1: import absent"):
            self.check("new.py", "create")

    def test_missing_verdict_is_reported(self):
        skipped = {"severity": "error", "code": "prod-code-validation-incomplete"}
        report = {"file": "app.py", "items": [skipped]}
        for answer in (
            TinyError("code MCP timeout"),
            [packet("the analyzer is not installed")],
            [packet(json.dumps({"reports": [report]}))],
        ):
            self.code.request.side_effect = answer
            self.assertFalse(self.check())

    def propose(self, answers):
        """Run the checks of a proposal with these analyzer answers."""

        @contextmanager
        def scripted(code, changes):
            yield Mock(side_effect=answers)

        editor = Proposals(self.root)
        written = {"changes": [], "touched": ["app.py"]}
        with (
            patch("editing.prepared"),
            patch("editing.clean_base"),
            patch("editing.apply", return_value=written),
            patch("editing.diff", return_value=b"patch"),
            patch("editing.analysis", scripted),
            patch(
                "editing.verify_patch", return_value=Result("passed", "one test")
            ) as tests,
        ):
            editor.base = "HEAD"
            reply = editor('{"patch": "diff"}', Mock())
        return editor, reply, tests

    def test_tests_do_not_wait_for_a_slow_analyzer(self):
        editor, reply, tests = self.propose([False, False])
        tests.assert_called_once()
        self.assertIn("passed · one test · no analyzer verdict", reply)
        self.assertEqual(editor.data, b"patch")
        editor, reply, tests = self.propose([Rejected("new error")])
        tests.assert_not_called()
        self.assertIn("Correct the full proposal", reply)
        editor, reply, tests = self.propose([False, Rejected("late error")])
        tests.assert_called_once()
        self.assertIn("late error", reply)
        self.assertIsNone(editor.data)
