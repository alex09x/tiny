# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Conversation, patch and failure boundaries with a scripted model."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent import ask
from benchmarks import git
from benchmarks.runner import candidate
from bridge import Server, TinyError
from conversation import converse
from edit_checks import Result, relative
from edit_flow import digest, rebind
from edit_ops import Rejected
from editing import Proposals, clean_base, verify_patch
from prefetch import requests
from test_dialog import reply, run_call


def edit(replacement="2"):
    args = {
        "summary": "Adjust the amount.",
        "edits": [{"path": "app.py", "old": "1", "new": replacement}],
    }
    return {
        "id": "edit" + replacement,
        "type": "function",
        "function": {"name": "propose", "arguments": json.dumps(args)},
    }


class Unified(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        git(self.root, "init", "-q")
        self.file = self.root / "app.py"
        self.file.write_text("amount = 1\n")
        git(self.root, "add", ".")
        git(
            self.root,
            "-c",
            "user.name=QA",
            "-c",
            "user.email=qa@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "sample",
        )
        self.proxy = Mock()
        self.editor = Proposals(self.root)
        self.code = Mock(root=self.root)
        self.code.call.return_value = "source evidence"

    def question(self, *responses, read_only=False, steps=5):
        self.proxy.complete.side_effect = responses
        return ask(
            {"code": self.code},
            self.proxy,
            "question",
            steps,
            Mock(),
            propose=None if read_only else self.editor,
        )

    def test_repair_keeps_reads_and_draft_and_skips_redundant_summary(self):
        roots = []

        def evaluate(code, plan, emit):
            roots.append(code.root)
            self.assertNotEqual(code.root, self.root)
            path = code.root / "app.py"
            self.assertEqual(path.read_text(), "amount = 1\n")
            path.write_text(plan["edits"][0]["new"])
            self.editor.data = path.read_bytes()
            self.editor.paths = ["app.py"]
            self.editor.report = (
                Result("failed", "off by one", True)
                if len(roots) == 1
                else Result("passed", "one test")
            )

        self.editor.evaluate = evaluate
        result = self.question(
            reply(run_call("outline ."), answer="Checking the source"),
            reply(edit()),
            reply(edit("3")),
        )
        self.assertEqual(result, "Adjust the amount.")
        self.assertEqual(self.proxy.complete.call_count, 3)
        request = str(self.proxy.complete.call_args.args[0])
        for word in ("source evidence", "Checking the source", "edit2", "off by one"):
            self.assertIn(word, request)
        self.assertEqual(self.editor.data, b"3")
        self.assertFalse(any(r.exists() for r in roots))
        self.assertEqual(git(self.root, "status", "--porcelain"), b"")
        self.assertEqual(
            git(self.root, "worktree", "list", "--porcelain").count(b"worktree "), 1
        )

    def test_failure_on_the_last_tool_turn_gets_one_correction(self):
        def evaluate(code, plan, emit):
            self.editor.data = plan["edits"][0]["new"].encode()
            self.editor.report = Result("failed", "off by one", True)

        self.editor.evaluate = evaluate
        summary = reply(answer="Still off by one.")
        result = self.question(reply(edit()), reply(edit("3")), summary, steps=2)
        self.assertEqual(result, "Still off by one.")
        self.assertEqual(self.editor.data, b"3")
        self.assertEqual(self.proxy.complete.call_count, 3)

    def test_question_and_read_only(self):
        with patch("editing.checkout") as checkout:
            self.assertEqual(self.question(reply(answer="Which file?")), "Which file?")
            self.assertIsNone(self.editor.data)
            with self.assertRaisesRegex(TinyError, "disabled"):
                self.question(reply(edit()), read_only=True)
            self.assertEqual(
                [t["function"]["name"] for t in self.proxy.catalog], ["run"]
            )
            checkout.assert_not_called()

    def test_clipped_response(self):
        packet = reply(edit())
        packet["choices"][0]["finish_reason"] = "length"
        with self.assertRaisesRegex(TinyError, "Incomplete"):
            self.question(packet)
        self.assertIsNone(self.editor.base)

    def test_dirty_touched_file(self):
        base = git(self.root, "rev-parse", "HEAD").decode().strip()
        self.file.write_text("amount = 22")
        with self.assertRaisesRegex(Rejected, "local changes"):
            clean_base(self.root, base, {"files": [{"path": "app.py"}]})

    def test_existing_test_cannot_validate_itself(self):
        with patch("editing.verify") as run:
            for op in ("modify", "delete", "move"):
                change = {"path": "tests/test_app.py", "effect": op}
                report = verify_patch(
                    self.root, None, self.code, [change], None, Mock()
                )
                self.assertEqual(report.status, "unverified")
                self.assertIn(change["path"], report.detail)
            run.assert_not_called()

    def test_baseline_and_new_failures(self):
        def fail(*names):
            return Result(
                "failed",
                "failure",
                True,
                frozenset(("app", "python", n) for n in names),
                frozenset(["app"]),
            )

        old = fail("old")
        report = relative(old, old)
        self.assertFalse(report.retryable)
        self.assertEqual(report.status, "unverified")
        changed = relative(fail("old", "new"), old)
        self.assertTrue(changed.retryable)
        self.assertIn("new", changed.detail)

    def test_rebind_checks_file_and_range(self):
        target = {"path": "app.py", "range": {"start_line": 1, "end_line": 1}}
        handles = {"h": (target, digest(self.file), "amount = 1")}
        item = {"handle": "h", "text": "amount = 3"}
        with patch(
            "edit_flow.call",
            return_value={"path": "app.py", "text": "amount = 1", "handle": "fresh"},
        ):
            self.assertEqual(rebind(self.code, item, handles)["handle"], "fresh")
            self.file.write_text("amount = 2")
            with self.assertRaises(Rejected):
                rebind(self.code, item, handles)

    def test_proxy_failure_does_not_end_chat(self):
        args = SimpleNamespace(
            command=None,
            model=None,
            read_only=False,
            no_save=True,
            latest=False,
            resume=None,
            steps=4,
            extra_steps=0,
            trace=False,
            live=False,
            tokens=False,
            test=None,
        )
        with (
            patch("conversation.Proxy"),
            patch("builtins.input", side_effect=["first", "bad", "third", "/exit"]),
            patch(
                "conversation.ask", side_effect=["one", TinyError("offline"), "three"]
            ) as model,
            patch("builtins.print"),
        ):
            converse(args, self.root, {"code": self.code})
        self.assertEqual(model.call_count, 3)
        self.assertEqual(model.call_args.args[2], "third")
        self.assertEqual(
            [m["content"] for m in model.call_args.kwargs["history"]], ["first", "one"]
        )

    def test_failed_handshake_twice(self):
        server = Server(self.root, "code")
        with patch(
            "bridge.executable", return_value=(shutil.which("false"), {})
        ) as launch:
            for _ in range(2):
                with self.assertRaises(TinyError):
                    server.start()
                self.assertIsNone(server.process)
                self.assertFalse(server.names)
            self.assertEqual(launch.call_count, 4)

    def test_named_symbol_and_test(self):
        tracked = {"bridge.py", "tests/test_app.py"}
        self.assertEqual(
            requests("What does Server.call in bridge.py do?", tracked)[0],
            {"path": "bridge.py", "symbol": "Server.call"},
        )
        self.assertEqual(
            requests("Why does tests/test_app.py fail?", tracked)[0]["path"],
            "tests/test_app.py",
        )

    def test_benchmark_records_rejection(self):
        for key in (
            "preview:",
            "Expected JSON with edits",
            "Incomplete model response",
        ):
            with patch(
                "benchmarks.runner.subprocess.run",
                return_value=Mock(stdout=b"", stderr=key.encode(), returncode=2),
            ):
                _, stats = candidate({"question": "fix"}, self.root, "stub", 3)
            self.assertEqual(stats["stop"], key)
