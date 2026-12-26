# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Round selection, result accounting and isolation without live model calls."""

import base64
import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmarks import commit, git
from benchmarks.failure import explain
from benchmarks.runner import diagnostics
from benchmarks.verified.checks import (
    VerifiedProxy,
)
from benchmarks.verified.checks import (
    choose as select_files,
)
from benchmarks.verified.checks import (
    verdict as visible_verdict,
)
from benchmarks.verified.history import summarize
from benchmarks.verified.rounds import choose, history, reserve, save
from benchmarks.verified.suite import measure, verdict
from benchmarks.verified.worker import command, manage
from bridge import TinyError


def catalog():
    return [
        {"repo": f"org/r{i}", "instance_id": f"r{i}-{j}"}
        for i in range(12)
        for j in range(4)
    ]


def ids(rows):
    return {r["instance_id"] for r in rows}


class RoundTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)

    def test_distinct_repos_first_and_balanced(self):
        pool = catalog()
        first = choose(pool, set(), 10, 23)
        self.assertEqual(len({x["repo"] for x in first}), 10)
        self.assertEqual(first, choose(pool[::-1], set(), 10, 23))
        second = choose(pool, ids(first), 10, 23)
        self.assertFalse(ids(first) & ids(second))
        self.assertEqual(len({x["repo"] for x in first + second}), 12)

    def test_round_is_shared_and_preview_never_consumes_it(self):
        items = catalog()
        first = reserve(items, state=self.root, preview=True)
        self.assertFalse(history(self.root))
        self.assertEqual(first, reserve(items, state=self.root))
        replay = reserve(items, state=self.root, round_id=first["round"])
        self.assertEqual(first, replay)
        self.assertEqual(history(self.root), ids(first["tasks"]))
        next_round = reserve(items, state=self.root)
        self.assertFalse(ids(first["tasks"]) & ids(next_round["tasks"]))
        with self.assertRaises(TinyError):
            reserve(items, state=self.root, round_id="../unsafe")
        with self.assertRaises(TinyError):
            reserve([], state=self.root, round_id=first["round"])

    def test_exhaustion_never_wraps(self):
        pool = catalog()[:12]
        first = reserve(pool, state=self.root)
        second = reserve(pool, state=self.root)
        self.assertEqual(len(second["tasks"]), 2)
        self.assertEqual(ids(first["tasks"] + second["tasks"]), ids(pool))
        with self.assertRaises(TinyError):
            reserve(pool, state=self.root)
        with self.assertRaises(TinyError):
            choose(pool + pool, set(), 2, 1)

    def test_history_counts_completed_tasks_once(self):
        batch = reserve(catalog(), state=self.root)
        seen = batch["tasks"][0]["instance_id"]
        path = self.root / "rounds" / batch["round"] / "runs" / "trial" / "run.json"
        save(
            path,
            {
                "round": batch["round"],
                "started": "now",
                "results": [
                    {"instance_id": seen, "status": "pass"},
                    {"instance_id": seen, "status": "pass"},
                    {
                        "instance_id": batch["tasks"][1]["instance_id"],
                        "status": "error",
                    },
                ],
            },
        )
        info = summarize(catalog(), self.root)
        self.assertEqual(
            (info["reserved"], info["evaluated"], info["ever_solved"]), (10, 1, 1)
        )


class Checks(unittest.TestCase):
    def test_only_remove_the_exact_image_pulled_for_a_task(self):
        image = "swebench/sweb.eval.x86_64.demo-1:latest"
        ident = "sha256:" + "a" * 64
        existing = {"Id": ident, "RepoTags": [image]}
        job = {"action": "prepare", "image": image}
        with (
            patch(
                "benchmarks.verified.worker.inspect", return_value=existing
            ) as inspect,
            patch("benchmarks.verified.worker.subprocess.run") as run,
        ):
            self.assertFalse(manage(job)["owned"])
            release = {**job, "action": "release", "image_id": ident}
            for current in (
                None,
                {**existing, "RepoTags": [image, "extra"]},
                {**existing, "Id": "changed"},
            ):
                inspect.return_value = current
                self.assertFalse(manage(release)["removed"])
            run.assert_not_called()
            inspect.side_effect = [None, existing, existing]
            self.assertTrue(manage(job)["owned"])
            run.return_value.returncode = 0
            self.assertTrue(manage(release)["removed"])
            self.assertEqual(
                run.call_args.args[0], ["docker", "image", "rm", "--no-prune", ident]
            )

    def test_baseline_reuse_never_skips_a_patch_or_changes_the_verdict(self):
        from benchmarks.verified.checks import check_files
        from benchmarks.verified.worker import check_visible

        config = {
            "node": "worker",
            "snapshot": "base",
            "image": "swebench/sweb.eval.x86_64.demo-1:latest",
        }
        image = "sha256:" + "f" * 64
        cache = {}
        runs = []

        def check(job, patch, node):
            return check_visible(job, patch)

        def run(job, patch, *, image_id):
            runs.append((patch, image_id))
            return {"rc": 1, "log": "placeholder"}

        with (
            patch("benchmarks.verified.checks.execute", side_effect=check),
            patch(
                "benchmarks.verified.worker.inspect", return_value={"Id": image}
            ) as inspect,
            patch("benchmarks.verified.worker.run", side_effect=run),
        ):
            a = check_files(config, ["test_a.py"], b"first", cache)
            b = check_files(config, ["test_a.py"], b"second", cache)
            self.assertEqual(a["baseline"], b["baseline"])
            self.assertEqual(
                runs, [(b"first", image), (b"", image), (b"second", image)]
            )
            check_files(config, ["test_b.py"], b"second", cache)
            check_files(
                {**config, "snapshot": "other"}, ["test_a.py"], b"second", cache
            )
            inspect.return_value = {"Id": "sha256:" + "1" * 64}
            check_files(config, ["test_a.py"], b"second", cache)
            self.assertEqual(len(runs), 9)
            self.assertEqual(runs[-1], (b"", inspect.return_value["Id"]))

    def test_only_known_baseline_is_reused(self):
        from benchmarks.verified.checks import check_files

        config = {"node": "node", "snapshot": "base", "image": "image"}
        result = {"rc": 1, "reuse_baseline": True, "image_id": "unexpected"}
        with (
            patch("benchmarks.verified.checks.execute", return_value=result),
            self.assertRaisesRegex(TinyError, "Mismatched baseline"),
        ):
            check_files(config, ["test_x.py"], b"fix", {})
        cache = {}
        with patch(
            "benchmarks.verified.checks.execute",
            return_value={
                "rc": 1,
                "baseline": {"rc": 4, "log": "error"},
                "image_id": "id",
            },
        ):
            check_files(config, ["test_x.py"], b"fix", cache)
        self.assertFalse(cache)

    def test_medium_and_model_pin_for_verified_only(self):
        with (
            patch("agent.credential", return_value="fake"),
            patch("agent.Proxy.request", return_value={"model": "chosen"}) as rpc,
        ):
            proxy = VerifiedProxy("chosen")
            proxy.request(
                "chat/completions", {"model": "chosen", "reasoning_effort": "low"}
            )
            self.assertEqual(rpc.call_args.args[1]["reasoning_effort"], "medium")
            rpc.return_value = {"model": "other"}
            with self.assertRaises(TinyError):
                proxy.request("chat/completions", {"model": "chosen"})

    def test_no_hidden_script_in_visible_run(self):
        data = {
            "image": "swebench/sweb.eval.x86_64.demo-1:latest",
            "files": ["tests/test_x.py"],
            "evaluation": "hidden123",
        }
        args, script = command(data, b"foo\nEOF\n")
        self.assertIn("--network=none", args)
        self.assertNotIn(b"hidden123", script)
        self.assertNotIn(b"foo", script)
        self.assertEqual(args[-1], "tests/test_x.py")
        for bad in ["../a.py", "--help", "/tmp/a.py", "a.py;id", "nested/../../foo.py"]:
            with self.assertRaises(ValueError):
                command({**data, "files": [bad]}, b"")
        with self.assertRaises(ValueError):
            command({"image": "untrusted", "evaluation": "x"}, b"")

    def test_selection_respects_base_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            git(root, "init", "-q")
            (root / "test_sum.py").write_text("def test_add(): pass")
            (root / "test_hidden.py").symlink_to("test_sum.py")
            (root / "test_more.py").write_text("def test_value(): pass")
            commit(root, "Seed")
            (root / "test_new.py").write_text("def test_add(): pass")
            self.assertEqual(
                select_files(root, [{"path": "sum.py"}], {}, None), ["test_sum.py"]
            )
            self.assertEqual(select_files(root, [], {}, "test_add"), ["test_sum.py"])
            plan = {
                "checks": [
                    {
                        "tests": [
                            "test_more.py",
                            "test_new.py",
                            "test_hidden.py",
                            "../outside",
                        ]
                    }
                ]
            }
            self.assertEqual(select_files(root, [], plan, None), ["test_more.py"])

    def test_only_real_passes_and_new_failures(self):
        def packet(rc, text):
            return {
                "rc": rc,
                "log": base64.b64encode(gzip.compress(text.encode())).decode(),
            }

        ok = packet(0, "4 passed in 1.4s")
        bad = packet(1, "FAILED test_sum.py::test_add - AssertionError\n")
        self.assertEqual(visible_verdict(ok, ["test_sum.py"]).status, "passed")
        self.assertEqual(
            visible_verdict(packet(0, "0 passed"), []).status, "unverified"
        )
        self.assertEqual(
            visible_verdict({**bad, "baseline": bad}, []).status, "unverified"
        )
        self.assertTrue(visible_verdict({**bad, "baseline": ok}, []).retryable)
        self.assertEqual(visible_verdict(packet(5, "nothing"), []).status, "unverified")

    def test_strict_grading_keeps_preexisting_red(self):
        base = {"missing_fixes": ["bug"], "missing_regressions": ["offline"]}
        fixed = {"missing_fixes": [], "missing_regressions": ["offline"]}
        self.assertEqual(verdict(base, fixed), "fail")
        self.assertEqual(
            verdict(base, {"missing_fixes": [], "missing_regressions": []}), "pass"
        )
        self.assertEqual(verdict(fixed, fixed), "invalid_base")

    def test_unexpected_cli_failure_is_bounded(self):
        row = explain(
            "tiny: Proposal rejected: Could not start tiny-prod-code /private/path",
            {"spans": [{"kind": "git_worktree"}]},
        )
        self.assertEqual(row["error_kind"], "plugin_start")
        self.assertEqual(row["error_stage"], "before_preview")
        self.assertNotIn("private", json.dumps(row))

    def test_truncated_id_hint_does_not_change_strict_score(self):
        task = {"FAIL_TO_PASS": ["bug"], "PASS_TO_PASS": ["t[foo"]}
        results = {"bug": "PASSED", "t[foo bar]": "PASSED"}
        outcome = measure(task, results)
        self.assertEqual(outcome["possible_truncations"], {"t[foo": "t[foo bar]"})
        self.assertEqual(outcome["missing_regressions"], ["t[foo"])
        results["t[foo other]"] = "FAILED"
        self.assertFalse(measure(task, results)["possible_truncations"])
        self.assertFalse(
            measure(task, {"t[foo": "FAILED", "t[foo bar]": "PASSED"})[
                "possible_truncations"
            ]
        )

    def test_visible_counts_without_filename(self):
        row = diagnostics(
            "  Visible checks · 2 test files\n  Tests · passed · visible tests private.py (25 passed)\n"
        )
        self.assertEqual(
            (row["visible_checks"], row["visible_files"], row["visible_passed"]),
            (1, 2, 25),
        )
        self.assertNotIn("private", json.dumps(row))
