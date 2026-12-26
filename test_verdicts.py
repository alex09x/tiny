# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Check actual visible-suite formats, without exposing grading output to a model."""

import base64
import gzip
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from benchmarks import commit, git
from benchmarks.verified.checks import choose, verdict
from benchmarks.verified.review import review
from benchmarks.verified.suite import grade
from benchmarks.verified.suite import verdict as external_verdict
from bridge import TinyError


def result(rc, text):
    return {"rc": rc, "log": base64.b64encode(gzip.compress(text.encode())).decode()}


class Feedback(unittest.TestCase):
    def test_crashed_base_keeps_candidate_score_without_inventing_a_baseline(self):
        parser = SimpleNamespace(
            PARSER_REGISTRY={
                "suite": lambda text, _: (
                    {"test_one": "PASSED"} if "collected" in text else {}
                )
            }
        )
        task = {
            "image": "test",
            "eval_script": "",
            "log_parser": "suite",
            "FAIL_TO_PASS": ["test_one"],
            "PASS_TO_PASS": [],
        }

        def receipt(body):
            return dict(
                result(
                    0,
                    "Applied patch\n>>>>> Start Test Output\n"
                    + body
                    + "\n>>>>> End Test Output",
                ),
                sha="hash",
            )

        crash = receipt("TypeError: a failure before test discovery")
        with (
            patch.dict(sys.modules, {"swebench.harness.log_parsers": parser}),
            patch(
                "benchmarks.verified.suite.execute",
                side_effect=[crash, receipt("collected"), crash],
            ),
        ):
            baseline = grade(task, b"", "node")
            candidate = grade(task, b"patch", "node")
            self.assertTrue(baseline["no_test_report"])
            self.assertFalse(candidate["missing_fixes"])
            self.assertEqual(external_verdict(baseline, candidate), "invalid_base")
            with self.assertRaisesRegex(TinyError, "No tests found"):
                grade(task, b"broken", "node")

    def test_unavailable_module_in_grader_names_the_stage(self):
        parser = SimpleNamespace(PARSER_REGISTRY={"suite": lambda *_: {}})
        task = {
            "image": "test",
            "eval_script": "",
            "log_parser": "suite",
            "FAIL_TO_PASS": ["test_one"],
            "PASS_TO_PASS": [],
        }
        receipt = result(
            4,
            "Applied patch\n>>>>> Start Test Output\nModuleNotFoundError: No module named 'example_pkg'\n>>>>> End Test Output",
        )
        with (
            patch.dict(sys.modules, {"swebench.harness.log_parsers": parser}),
            patch("benchmarks.verified.suite.execute", return_value=receipt),
        ):
            for diff, stage in [(b"", "Baseline"), (b"edit", "Candidate")]:
                with self.assertRaisesRegex(
                    TinyError, stage + " grade missing module: example_pkg"
                ):
                    grade(task, diff, "worker")

    def test_review_does_not_hide_ungraded_runs_or_conflate_models(self):
        rows = [
            {"model": "a", "status": "error", "instance_id": "broken"},
            {
                "model": "a",
                "status": "fail",
                "instance_id": "miss",
                "metrics": {
                    "tokens": 200,
                    "internal": "passed",
                    "spans": [
                        {"kind": "read", "step": 1, "start_ms": 100, "end_ms": 5600}
                    ],
                    "workflow_steps": [
                        {"kind": "code_search", "step": 1, "duration_ms": 3900}
                    ],
                },
                "grade": {"missing_fixes": ["one"]},
            },
            {
                "model": "b",
                "status": "pass",
                "instance_id": "ok",
                "metrics": {"tokens": 50},
            },
        ]
        report = review(rows)
        self.assertEqual(report["a"]["visible_passed_but_bug_tests_failed"], ["miss"])
        self.assertEqual(report["a"]["inconclusive_or_no_patch"], ["broken"])
        self.assertEqual(report["a"]["longest_operation"]["duration_ms"], 5500)
        self.assertEqual(report["a"]["longest_workflow_step"]["duration_ms"], 3900)
        self.assertIsNone(report["b"]["longest_workflow_step"])
        self.assertEqual(report["a"]["tokens"]["reported"], 1)
        self.assertEqual(report["b"]["tokens"]["sum"], 50)
        self.assertIsNone(report["b"]["initial_seconds"]["sum"])
        self.assertFalse(report["b"]["visible_passed_but_bug_tests_failed"])

    def test_visible_failure_survives_a_strict_pass(self):
        rows = [
            {
                "model": "tiny",
                "instance_id": str(i),
                "status": "pass",
                "metrics": {"internal": status},
            }
            for i, status in enumerate(["failed", "unverified", "passed", None])
        ]
        summary = review(rows)["tiny"]
        self.assertEqual(summary["outcomes"], {"pass": 4})
        self.assertEqual(summary["strict_pass_with_visible_failures"], ["0"])
        self.assertEqual(summary["strict_pass_without_visible_verdict"], ["1", "3"])
        self.assertEqual(summary["strict_and_visible_passed"], ["2"])

    def test_filename_or_node_id_beats_coincidental_substrings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            git(root, "init", "-q")
            for filename in ("test_a.py", "test_b.py", "test_c.py"):
                (root / filename).write_text(
                    "# test_Eq\nimport sympy\ndef test_Equality(): pass"
                )
            (root / "test_z.py").write_text(
                "class TestSet:\n    def test_Eq(self): pass"
            )
            commit(root, "Visible tests")
            plan = {"checks": [{"tests": ["test_c.py"]}]}
            for target in [
                "test_z.py",
                "test_z.py::TestSet::test_Eq[1]",
                "TestSet.test_Eq",
                "test_Eq",
                "TestSet",
            ]:
                self.assertEqual(
                    choose(root, [], plan, target), ["test_z.py", "test_c.py"]
                )
            self.assertEqual(choose(root, [], plan, "test_missing.py"), ["test_c.py"])

    def test_sympy_failure_has_actionable_test_name(self):
        before = result(0, "test_Eq ok\n== tests finished: 156 passed ==")
        bad = result(
            1,
            "test_Eq F\n________ sympy/sets/tests/test_sets.py:test_Eq ________\nTraceback:\nprivate output\n== tests finished: 155 passed, 1 failed ==",
        )
        report = verdict({**bad, "baseline": before}, ["sympy/sets/tests/test_sets.py"])
        self.assertEqual(report.status, "failed")
        self.assertIn("test_Eq", report.detail)
        self.assertTrue(report.retryable)
        self.assertNotIn("private", report.detail)
        self.assertFalse(verdict({**bad, "baseline": bad}, []).retryable)
        self.assertFalse(
            verdict({**bad, "baseline": result(1, "test_Eq F\n")}, []).retryable
        )

    def test_unavailable_dependency_and_regression_are_distinct(self):
        missing = result(4, "E ModuleNotFoundError: No module named 'example_pkg'\n")
        same = verdict({**missing, "baseline": missing}, [])
        self.assertEqual(same.status, "unverified")
        self.assertIn("example_pkg", same.detail)
        self.assertFalse(same.retryable)
        new = verdict({**missing, "baseline": result(0, "10 passed")}, [])
        self.assertTrue(new.retryable)
        self.assertEqual(new.status, "failed")

    def test_colored_visible_summary_and_failures(self):
        passed = result(0, "\x1b[32m\x1b[1m732 passed\x1b[0m\x1b[32m in 0.94s\x1b[0m\n")
        bad = result(
            1,
            "\x1b[31mFAILED\x1b[0m tests/a.py::\x1b[1mtest_bug\x1b[0m - AssertionError\n",
        )
        ok = verdict(passed, ["tests/a.py"])
        self.assertEqual(ok.status, "passed")
        self.assertIn("732 passed", ok.detail)
        fail = verdict({**bad, "baseline": passed}, ["tests/a.py"])
        self.assertTrue(fail.retryable)
        self.assertIn("tests/a.py::test_bug", fail.detail)
        self.assertNotIn("\x1b", fail.detail)
        old = verdict(
            {**bad, "baseline": result(1, "FAILED tests/a.py::test_bug\n")}, []
        )
        self.assertFalse(old.retryable)
        self.assertIn("Same failing tests", old.detail)
        self.assertEqual(
            verdict(result(0, "\x1b[32m0 passed\x1b[0m"), []).status, "unverified"
        )

    def test_new_failure_next_to_old_one(self):
        before = result(1, "test_same F\n")
        now = result(1, "test_same F\ntest_new E\n")
        report = verdict({**now, "baseline": before}, [])
        self.assertEqual(report.status, "failed")
        self.assertNotIn("test_same", report.detail)
        self.assertIn("test_new", report.detail)
