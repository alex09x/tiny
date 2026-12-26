# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""End-to-end decisions with a stub model, plus runner and scoring boundaries."""

import base64
import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent import ask
from benchmarks import commit, git
from benchmarks.runner import diagnostics
from benchmarks.verified.probe import classify
from benchmarks.verified.review import achieved, cost_to_result
from benchmarks.verified.worker import command
from edit_checks import Result
from edit_ops import Rejected
from editing import Proposals
from regression import Witness
from test_dialog import reply
from test_unified import edit

SOURCE = (
    "def test_tiny_regression():\n    from app import amount\n    assert amount == 3\n"
)


def proposed(n="2", repro=None):
    call = edit(n)
    arg = json.loads(call["function"]["arguments"])
    arg.update(intent="fix", test="test_amount")
    if repro is not None:
        arg["repro"] = {"source": repro}
    call["function"]["arguments"] = json.dumps(arg)
    return call


def check(rc, text):
    return classify(
        {"rc": rc, "log": base64.b64encode(gzip.compress(text.encode())).decode()}
    )


class ResultLoop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        git(root, "init", "-q")
        (root / "app.py").write_text("amount = 1\n")
        commit(root, "Fixture")
        self.root = root
        self.editor = Proposals(root)
        self.editor.require_intent = True

    def test_benchmark_fix_cannot_be_declared_a_feature(self):
        import os
        import subprocess
        from types import SimpleNamespace

        from benchmarks.runner import candidate
        from bridge import TinyError
        from conversation import turn

        for group, required in (("repair", True), ("prod-code", True), ("web", False)):
            with patch(
                "benchmarks.runner.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, b"patch", b""),
            ) as child:
                candidate(
                    {"group": group, "question": "Handle input"}, self.root, "mock", 6
                )
            env = child.call_args.kwargs["env"]
            args = SimpleNamespace(
                command="edit",
                test=None,
                read_only=False,
                steps=6,
                no_save=True,
                extra_steps=0,
                trace=False,
                live=False,
                tokens=False,
            )
            session = Mock(pairs=[])
            session.history.return_value = []
            with (
                patch.dict(os.environ, env, clear=True),
                patch(
                    "conversation.ask", side_effect=TinyError("intercept")
                ) as ask_model,
                self.assertRaisesRegex(TinyError, "intercept"),
            ):
                turn(args, self.root, {}, session, Mock(), "Handle input", Mock())
            editor = ask_model.call_args.kwargs["propose"]
            self.assertEqual(editor.proof.required, required)
            if required:
                with patch.object(editor, "evaluate") as run:
                    response = editor(
                        '{"test":"","intent":"change","patch":"diff"}', Mock()
                    )
                    self.assertIn("repro", response)
                    run.assert_not_called()

    def test_fix_needs_a_real_baseline_and_cannot_downgrade(self):
        editor = self.editor
        with patch.object(editor, "evaluate") as run:
            call = proposed()["function"]["arguments"]
            self.assertIn("repro", editor(call, Mock()))
            self.assertIn("repro", editor(call.replace('"fix"', '"change"'), Mock()))
            run.assert_not_called()
        proof = editor.proof
        proof.select("fix", {"source": SOURCE}, True)
        for other in [
            Result("passed", "already passes"),
            Result("unverified", "not collected"),
        ]:
            with (
                patch.object(Witness, "install", return_value=([], b"diff")),
                patch("benchmarks.verified.probe.run_probe", return_value=other),
                self.assertRaises(Rejected),
            ):
                proof.establish(Mock(), True, Mock())
            self.assertIsNone(proof.locked)
        with (
            patch.object(Witness, "install", return_value=([], b"diff")),
            patch(
                "benchmarks.verified.probe.run_probe",
                return_value=Result("failed", "AssertionError", True),
            ),
        ):
            proof.establish(Mock(), True, Mock())
        with self.assertRaises(Rejected):
            proof.select("fix", {"source": SOURCE.replace("== 3", "== 2")}, True)
        proof.select("fix", None, True)
        self.assertEqual(proof.locked, proof.current)

    def test_wrong_draft_and_premature_text_get_another_turn(self):
        editor = self.editor
        editor.benchmark_check = Mock(return_value=Result("passed", "45 passed"))
        events = []
        proxy = Mock()
        proxy.complete.side_effect = [
            reply(proposed(repro=SOURCE)),
            reply(proposed("2")),
            reply(answer="All done."),
            reply(proposed("3")),
            reply(answer="ACCEPT"),
        ]
        reports = [
            Result("failed", "assertion", True),
            Result("failed", "2 != 3", True),
            Result("passed", "ok"),
        ]
        write = {"changes": [], "touched": ["app.py"], "checkpoint": "1"}
        with (
            patch("editing.prepared"),
            patch("editing.clean_base"),
            patch("editing.apply", return_value=write),
            patch("editing.analysis") as analysis,
            patch("editing.diff", side_effect=[b"wrong", b"wrong", b"fixed", b"fixed"]),
            patch("editing.call"),
            patch.object(Witness, "install", return_value=([], b"test")),
            patch("benchmarks.verified.probe.run_probe", side_effect=reports) as probe,
        ):
            analysis.return_value.__enter__.return_value = Mock(return_value=True)
            result = ask(
                {},
                proxy,
                "Fix amount",
                7,
                events.append,
                propose=editor,
                patch_output=True,
            )
        self.assertEqual(result, "Adjust the amount.")
        self.assertEqual(
            [c.args[1] for c in probe.call_args_list],
            [b"test", b"wrongtest", b"fixedtest"],
        )
        self.assertEqual(editor.data, b"fixed")
        self.assertEqual(editor.stop, "verified")
        self.assertEqual(editor.proof.state, "green")
        self.assertEqual(proxy.complete.call_count, 5)
        self.assertIn("already tested", str(proxy.complete.call_args))
        self.assertIn("every requested behavior", str(proxy.complete.call_args))
        self.assertIn("reply only ACCEPT", str(proxy.complete.call_args))
        self.assertIn("2 != 3", str(proxy.complete.call_args))
        editor.benchmark_check.assert_called_once()
        self.assertEqual(editor.benchmark_check.call_args.args[2], b"fixed")
        self.assertEqual(git(self.root, "status", "--porcelain"), b"")

    def test_only_an_explicit_confirmation_reuses_the_offered_summary(self):
        editor = self.editor
        editor.summary = "Earlier summary."
        editor.stop = "verified"
        proof = editor.proof
        proof.state = "green"
        self.assertNotIn("ACCEPT", proof.review("ok", reuse=False))
        self.assertEqual(proof.final_text(editor, "ACCEPT"), "ACCEPT")
        proof.review("ok", reuse=True)
        for reply_text in (
            "Corrected explanation.",
            "ACCEPT with reservations.",
            "I found a missing case.",
        ):
            self.assertEqual(proof.final_text(editor, reply_text), reply_text)
        self.assertEqual(proof.final_text(editor, " ACCEPT\n"), editor.summary)
        editor.stop = "blocked"
        self.assertNotEqual(proof.final_text(editor, "ACCEPT"), editor.summary)
        editor.stop = "verified"
        proof.state = "red"
        self.assertNotEqual(proof.final_text(editor, "ACCEPT"), editor.summary)

    def test_duplicate_review_cannot_lose_a_verified_candidate(self):
        editor = self.editor

        def evaluate(*args):
            editor.report = Result("passed", "ok")
            editor.proof.state = "green"
            editor.data = b"checked"

        raw = proposed(repro=SOURCE)["function"]["arguments"]
        with patch.object(editor, "evaluate", side_effect=evaluate) as check:
            editor(raw, Mock())
            editor(raw, Mock())
        check.assert_called_once()
        self.assertEqual(editor.stop, "verified")
        self.assertEqual(editor.data, b"checked")

    def test_temporary_regression_is_not_an_existing_test_selector(self):
        editor = self.editor
        editor.proof.required = True
        editor.proof.locked = Witness(
            "tests/test_tiny_regression.py", "test_tiny_regression", SOURCE
        )
        code = Mock(root=self.root)
        write = {"changes": [], "touched": ["app.py"], "checkpoint": "1"}
        empty = Result(
            "unverified", "Package-wide tests require --test NAME", empty=True
        )
        with (
            patch("editing.prepared"),
            patch("editing.clean_base"),
            patch("editing.apply", return_value=write),
            patch("editing.analysis"),
            patch("editing.diff", return_value=b"patch"),
            patch("editing.call"),
            patch("editing.requested", return_value=None),
            patch("editing.verify", return_value=empty) as verify,
            patch.object(editor.proof, "check", return_value=None) as regression,
        ):
            for selector in ("test_tiny_regression", "tests/test_tiny_regression.py"):
                verify.reset_mock()
                editor.suggested = selector
                editor.evaluate(code, {}, Mock())
                verify.assert_called_once_with(code, [])
                self.assertEqual(editor.report.status, "unverified")
            self.assertEqual(regression.call_count, 2)
            editor.suggested = "test_existing"
            editor.evaluate(code, {}, Mock())
            verify.assert_called_with(code, [], "test_existing")
            editor.test_name = "test_tiny_regression"
            editor.evaluate(code, {}, Mock())
            verify.assert_called_with(code, [], "test_tiny_regression")

    def test_unverified_result_cannot_finish_or_repeat_forever(self):
        editor = self.editor
        editor.benchmark_check = Mock(
            return_value=Result("unverified", "no visible verdict")
        )
        raw = proposed(repro=SOURCE)["function"]["arguments"]
        write = {"changes": [], "touched": ["app.py"], "checkpoint": "1"}
        with (
            patch("editing.prepared"),
            patch("editing.clean_base"),
            patch("editing.apply", return_value=write),
            patch("editing.analysis"),
            patch("editing.diff", return_value=b"candidate"),
            patch("editing.call"),
            patch.object(Witness, "install", return_value=([], b"test")),
            patch(
                "benchmarks.verified.probe.run_probe",
                side_effect=[
                    Result("failed", "assertion", True),
                    Result("passed", "ok"),
                ],
            ),
        ):
            editor(raw, Mock())
            self.assertTrue(editor.open)
            self.assertEqual(editor.report.status, "unverified")
            editor(raw, Mock())
        self.assertTrue(editor.closed)
        self.assertEqual(editor.stop, "unchanged")
        self.assertNotIn("Adjust", editor.proof.incomplete(editor, "Adjust", False))

    def test_inconclusive_regression_cannot_skip_or_pass_project_checks(self):
        proof = self.editor.proof
        run = Mock(return_value=Result("passed", "ok"))
        msg = "  Project checks deferred · regression still fails"
        events = []
        unknown = Result("unverified", "runner missing", True)
        with patch.object(proof, "check", return_value=unknown):
            result = proof.verify_candidate(
                Mock(), b"patch", [], True, events.append, run
            )
        self.assertEqual(result.status, "unverified")
        self.assertTrue(result.retryable)
        run.assert_called_once()
        self.assertNotIn(msg, events)
        self.assertEqual(
            diagnostics(msg + "\n  Fix result · budget · red · 2 attempts")[
                "deferred_checks"
            ],
            1,
        )

    def test_no_hidden_input_and_no_arbitrary_runner(self):
        job = {"image": "swebench/sweb.eval.x86_64.demo-1:latest", "probe": True}
        args, script = command(job, b"patch")
        self.assertIn("--network=none", args)
        self.assertIn(b"python -m unittest", script)
        with self.assertRaises(ValueError):
            command({**job, "evaluation": "hidden command"}, b"")
        for spec in (
            {"path": "../x.py"},
            {"source": "pass"},
            {"source": SOURCE, "path": "setup.py"},
            {"source": SOURCE, "command": "sh"},
            {"source": "def test_tiny_regression(): pass"},
        ):
            with self.assertRaises(Rejected):
                Witness.parse(spec, True)
        with self.assertRaises(Rejected):
            Witness.parse({"path": "app.py", "source": SOURCE}, False)

    def test_runner_rejects_missing_test_skip_import_and_false_green(self):
        run = "Ran 1 test in 0.041s\n\n"
        title = "test_tiny_regression (test_tiny_regression._TinyProbe) ... "
        ok = title + "warning emitted\nok\n" + run + "OK\n"
        self.assertEqual(check(0, ok).status, "passed")
        failure = (
            "FAIL: test_tiny_regression (test_tiny_regression._TinyProbe)\nAssertionError: 3 != 2\n"
            + run
            + "FAILED (failures=1)\n"
        )
        self.assertEqual(check(1, failure).status, "failed")
        for rc, text in [
            (0, title + run + "OK (skipped=1)"),
            (1, "ImportError: bad\n" + run + "FAILED (errors=1)"),
            (0, "Ran 0 tests\nOK"),
            (0, failure),
            (1, ok),
        ]:
            self.assertEqual(check(rc, text).status, "unverified")

    def test_time_and_tokens_charge_unsuccessful_runs(self):
        log = (
            "  Tests · passed · 5 passed\n  Fix result · verified · green · 2 attempts"
        )
        good = {
            "status": "pass",
            "instance_id": "A",
            "metrics": {**diagnostics(log), "tokens": 120, "exit": 0, "seconds": 9},
        }
        bad = {
            "status": "fail",
            "instance_id": "B",
            "metrics": {"tokens": 30, "seconds": 4},
        }
        self.assertTrue(achieved(good))
        self.assertFalse(achieved({**good, "status": "fail"}))
        self.assertFalse(
            achieved({**good, "metrics": {**good["metrics"], "reproduction": "none"}})
        )
        report = cost_to_result([good, bad])
        self.assertEqual(report["verified"], 1)
        self.assertEqual(report["cost"]["tokens"]["per_verified"], 150)
        self.assertEqual(report["cost"]["seconds"]["per_verified"], 13)
        self.assertIsNone(report["cost"]["turns"]["per_verified"])
        self.assertIsNone(cost_to_result([bad])["cost"]["seconds"]["per_verified"])
