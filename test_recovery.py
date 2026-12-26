# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""The official submission and a blind second attempt have different scores."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from benchmarks.verified.recovery import remaining, submit
from benchmarks.verified.review import completed, review


def sample(status, turns):
    return {
        "model": "a",
        "instance_id": "case",
        "status": status,
        "grade": {"missing_fixes": ["hidden-id"] if status == "fail" else []},
        "metrics": {
            "internal": "passed",
            "reproduction": "green",
            "stop": "verified",
            "exit": 0,
            "turns": turns,
            "seconds": turns * 3,
            "tokens": turns * 10,
        },
    }


class Recover(unittest.TestCase):
    def test_separate_patch_no_hidden_signal_and_cost_of_both(self):
        initial = sample("fail", 4)
        alternative = sample("pass", 7)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            patch = root / "000-case.diff"
            patch.write_bytes(b"first draft")
            job = Mock(side_effect=[initial, alternative])
            result = submit(
                ("case", "a", 0),
                12,
                "node",
                root,
                {"case": {"problem_statement": "bug to solve"}},
                None,
                job,
            )
            self.assertEqual(result["status"], "fail")
            self.assertEqual(completed(result), "pass")
            self.assertEqual(result["completed_on"], 2)
            self.assertEqual(job.call_count, 2)
            second = job.call_args.kwargs
            self.assertEqual(second["folder"], root / "followup")
            self.assertEqual(second["steps"], 7)
            prompt = second["details"]["case"]["problem_statement"]
            self.assertIn("first draft", prompt)
            self.assertNotIn("hidden-id", prompt)
            self.assertEqual(patch.read_bytes(), b"first draft")
            summary = review([result])["a"]
            self.assertEqual(summary["outcomes"], {"fail": 1})
            cost = summary["to_result"]
            self.assertEqual(cost["verified"], 1)
            self.assertEqual(cost["attempts"], 2)
            self.assertEqual(cost["tasks"], 1)
            self.assertEqual(cost["cost"]["tokens"]["per_verified"], 110)
            self.assertEqual(cost["cost"]["seconds"]["per_verified"], 33)

    def test_no_budget_network_failure_or_unchanged_baseline(self):
        self.assertEqual(remaining(sample("pass", 2), 12), 0)
        self.assertEqual(remaining(sample("fail", 10), 12), 0)
        r = sample("fail", 6)
        r["grade"]["network_error_seen"] = True
        self.assertEqual(remaining(r, 12), 0)
        r["grade"] = {"missing_fixes": [], "missing_regressions": ["already broken"]}
        self.assertEqual(remaining(r, 12), 0)
        self.assertEqual(
            remaining(
                {
                    "status": "no_patch",
                    "metrics": {
                        "error_kind": "proxy_connection",
                        "timeline": [{}, {}, {}],
                    },
                },
                12,
            ),
            8,
        )

    def test_replay_or_unconfirmed_cannot_count_as_completed(self):
        row = sample("fail", 3)
        job = Mock(return_value=row)
        submit(("case", "a", 0), 12, "node", Path("."), {}, Path("replay"), job)
        job.assert_called_once()
        self.assertNotIn("followup", row)
        other = sample("pass", 5)
        other["metrics"]["internal"] = "unverified"
        row["followup"] = other
        self.assertEqual(completed(row), "fail")
        self.assertIsNone(
            review([row])["a"]["to_result"]["cost"]["tokens"]["per_verified"]
        )
