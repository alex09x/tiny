# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Tests for the frozen pack. No model calls or downloads."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmarks import DATA, apply_patch, cases, checkout, git
from benchmarks.grade import grade, rust, sandboxed, verdict
from benchmarks.report import aggregate, compare, delta
from benchmarks.runner import candidate, contract, diagnostics, export, trial, usage
from bridge import TinyError


class FrozenPack(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.repo = self.d / "project"

    def test_corpus_and_grader_sizes(self):
        projects = json.loads((DATA / "projects.json").read_text())
        tasks = cases("v1") + cases("bugs")
        self.assertEqual(len({t["id"] for t in tasks}), 28)
        self.assertEqual(sum(t["checks"] for t in tasks), 174)
        self.assertEqual(len(cases("smoke")), 7)
        for task in tasks:
            if "tests" in task:
                texts = [projects[task["project"]][name] for name in task["tests"]]
                texts.append(task.get("hidden", ""))
                self.assertEqual(
                    sum(text.count("def test_") for text in texts), task["checks"]
                )
            if task["group"] == "prod-code":
                self.assertRegex(task["commit"], "^[0-9a-f]{40}$")
        with self.assertRaises(TinyError):
            cases("smoke", ["B1"])

    def test_fresh_git_and_history(self):
        (task,) = cases("v1", ["Q04"])
        other = self.d / "second"
        for dest in (self.repo, other):
            checkout(dest, task, self.d)
            self.assertEqual(git(dest, "status", "--porcelain"), b"")
            self.assertIn(b"CAP = 45", git(dest, "show", "HEAD~1:policy.py"))
            self.assertIn(b"CAP = 60", git(dest, "show", "HEAD:policy.py"))
        self.assertEqual(
            git(self.repo, "rev-parse", "HEAD"), git(other, "rev-parse", "HEAD")
        )

    def test_export_excludes_answers_and_hidden_tests(self):
        tasks = cases("v1", ["M03", "Q04"])
        export(tasks, self.d, self.repo, contract(tasks, 6, 1))
        exported = json.loads((self.repo / "tasks.json").read_text())
        self.assertEqual(set(exported["tasks"][0]), {"id", "question", "output"})
        self.assertNotIn("test_hidden.py", git(self.repo / "M03", "ls-files").decode())
        self.assertNotIn("test_old_module_removed", json.dumps(exported))

    def test_tampered_test_and_empty_patch_are_rejected(self):
        (task,) = cases("v1", ["R01"])
        checkout(self.repo, task, self.d)
        self.assertTrue(apply_patch(self.repo, task, b""))
        self.assertTrue(apply_patch(self.repo, task, b"invalid"))
        (self.repo / task["tests"][0]).write_text("# no tests")
        diff = git(self.repo, "diff")
        checkout(self.d / "fresh", task, self.d)
        self.assertEqual(apply_patch(self.d / "fresh", task, diff), "unexpected path")

    def test_strict_answers_and_html(self):
        (task,) = cases("v1", ["Q02"])
        self.assertEqual(
            grade(self.d, task, b"[true,false,true,true]")["status"], "pass"
        )
        for wrong in (b"[1,0,1,1]", b"answer: [true,false,true,true]", b"{}"):
            self.assertEqual(grade(self.d, task, wrong)["status"], "fail")
        (html,) = cases("v1", ["W01"])
        checkout(self.repo, html, self.d)
        path = self.repo / "index.html"
        page = (
            path.read_text()
            .replace("<button ", '<button type="button" ')
            .replace("<section ", '<section aria-label="Verification results" ')
        )
        path.write_text(page)
        diff = git(self.repo, "diff")
        fresh = self.d / "fresh"
        checkout(fresh, html, self.d)
        self.assertEqual(grade(fresh, html, diff), verdict(4, 4))

    def test_candidate_retains_safe_verification_reason(self):
        import subprocess

        for detail, expected in [
            ("Package-wide tests require --test NAME", "package_filter_required"),
            ("Existing test changed: private/path", "existing_test_changed"),
            ("No affected tests. private/path", "no_affected_tests"),
            ("Same failing tests on HEAD. private/path", "baseline_failure"),
            (
                "Missing module: example_pkg. Cannot verify visible tests.",
                "missing_module",
            ),
            ("worker message with private/path", "unknown"),
            ("pkg rust timed_out (0 passed, 0 failed)", "timed_out"),
            ("pkg rust no_tests_matched (0 passed, 0 failed)", "no_tests_matched"),
        ]:
            log = f"  Tests · unverified · {detail}\n".encode()
            proc = subprocess.CompletedProcess([], 2, b"diff", log)
            with patch("benchmarks.runner.subprocess.run", return_value=proc):
                diff, metrics = candidate({"question": "fix"}, self.d, "stub", 6)
            self.assertEqual(diff, b"diff")
            self.assertEqual(metrics["internal"], "unverified")
            self.assertEqual(metrics["internal_reason"], expected)
            self.assertNotIn("private", str(metrics))

    def test_operation_times_count_repeats_and_failed_requests(self):
        import contextlib
        import io
        import os

        from transport import Transport

        log = io.StringIO()
        client = Transport(self.d, "code")
        params = {
            "name": "code_workflow",
            "arguments": {
                "steps": [{"tool": "preview", "args": {"path": "private/path"}}]
            },
        }
        with (
            contextlib.redirect_stderr(log),
            patch.object(client, "_request", return_value={}),
        ):
            with patch.dict(os.environ, {"TINY_BENCH_TIMINGS": "0"}):
                client.request("tools/call", params)
                self.assertFalse(log.getvalue())
            with (
                patch.dict(os.environ, {"TINY_BENCH_TIMINGS": "1"}),
                patch("timing.time.monotonic", side_effect=[0, 0.1, 1, 1.25, 2, 2.5]),
            ):
                client.request("tools/call", params)
                client.request("tools/call", {"name": "private_name"})
                with (
                    patch.object(client, "_request", side_effect=TinyError("private")),
                    self.assertRaises(TinyError),
                ):
                    client.request("tools/call", params)
        self.assertNotIn("private", log.getvalue())
        metrics = diagnostics(log.getvalue() + "Tiny timing · injected · 25 ms\n")
        self.assertEqual(
            metrics["operation_times"],
            {
                "preview": {"calls": 2, "total_ms": 600, "max_ms": 500},
                "other": {"calls": 1, "total_ms": 250, "max_ms": 250},
            },
        )
        self.assertIsNone(metrics["internal"])

    def test_analysis_has_separate_timing_and_host_checks(self):
        from timing import operation

        label = operation("tools/call", {"name": "code_validate_edits"})
        self.assertEqual(label, "code_validate_edits")
        stats = diagnostics(
            f"Tiny timing · {label} · 157 ms\nTiny timing · verify_changed · 120 ms\n"
        )
        self.assertEqual(stats["operation_times"][label]["total_ms"], 157)
        self.assertEqual(stats["verification_requests"], 1)

    def test_trial_grades_the_returned_patch_independently_of_local_status(self):
        task = cases("v1", ["M01"])[0]
        data = b"sample patch"
        for status in ("verified", "blocked", "budget", "unchanged"):
            stats = {"stop": status, "tokens": 23}
            with (
                self.subTest(status=status),
                patch("benchmarks.runner.candidate", return_value=(data, stats)),
                patch("benchmarks.runner.drop_copy"),
                patch("benchmarks.runner.grade", return_value=verdict(2, 3)) as judge,
            ):
                row = trial(task, self.d, "mock", 6, 1, None)
                judge.assert_called_once()
                self.assertEqual(judge.call_args.args[-1], data)
                self.assertEqual((row["status"], row["checks"]), ("fail", 3))
                self.assertEqual(row["stop"], status)
        with (
            patch(
                "benchmarks.runner.candidate",
                return_value=(b"", {"stop": "proxy_connection"}),
            ),
            patch("benchmarks.runner.drop_copy"),
            patch("benchmarks.runner.grade") as judge,
        ):
            row = trial(task, self.d, "mock", 6, 1, None)
            judge.assert_not_called()
            self.assertEqual(
                (row["status"], row["detail"]), ("error", "proxy_connection")
            )

    def test_grade_moves_only_before_the_sandbox_starts(self):
        import subprocess

        def reply(data):
            return subprocess.CompletedProcess(
                [], 0, "TINY_SCORE " + json.dumps(data), ""
            )

        missing = reply({"not_started": "missing_bwrap"})
        score = {"checks": 3, "failed": ["bad"]}
        with (
            patch("benchmarks.grade.alternatives", return_value=["second", "third"]),
            patch(
                "benchmarks.grade.remote", side_effect=[missing, reply(score)]
            ) as rpc,
        ):
            self.assertEqual(sandboxed(self.repo, "multi", ["test_a.py"]), score)
            self.assertEqual(
                [x.kwargs["node"] for x in rpc.call_args_list], [None, "second"]
            )
        with (
            patch("benchmarks.grade.alternatives", return_value=[]),
            patch("benchmarks.grade.remote", return_value=missing) as rpc,
        ):
            self.assertIn("Bubblewrap", sandboxed(self.repo, "shell", [])["error"])
            rpc.assert_called_once()
        with (
            patch("benchmarks.grade.alternatives") as nodes,
            patch("benchmarks.grade.remote", return_value=reply({"error": "timeout"})),
        ):
            self.assertEqual(sandboxed(self.repo, "multi", []), {"error": "timeout"})
            nodes.assert_not_called()

    def test_idle_browser_connection_does_not_block_the_page(self):
        import socket
        from http.client import HTTPConnection
        from urllib.parse import urlsplit

        from benchmarks.visual import layout

        (self.d / "index.html").write_bytes(b"demo")
        (self.d / "style.css").write_bytes(b"")

        def browser(cmd, **kwargs):
            if cmd[3] == "open":
                url = urlsplit(cmd[4])
                with socket.create_connection((url.hostname, url.port), timeout=3):
                    client = HTTPConnection(url.hostname, url.port, timeout=2)
                    try:
                        client.request("GET", "/")
                        self.assertEqual(client.getresponse().read(), b"demo")
                    finally:
                        client.close()
            if cmd[3] == "eval":
                return "true" if "activeElement" in cmd[4] else '{"loaded":true}'
            return ""

        with patch("benchmarks.visual.subprocess.check_output", side_effect=browser):
            self.assertTrue(all(layout(self.d).values()))

    def test_trial_drops_only_disposable_copy_even_on_error(self):
        task = cases("v1", ["R01"])[0]
        seen = []

        def answer(task, root, *_):
            seen.append(root.resolve())
            raise OSError("provider exited")

        with (
            patch("benchmarks.runner.candidate", side_effect=answer),
            patch("benchmarks.runner.drop_copy") as drop,
        ):
            row = trial(task, self.d, "mock", 6, 1, None)
        self.assertEqual(row["status"], "error")
        self.assertFalse(seen[0].exists())
        self.assertNotEqual(seen[0], self.d)
        drop.assert_called_once_with(seen[0])

    def test_cleanup_uses_only_the_trial_path_and_reports_busy(self):
        from unittest.mock import Mock

        from benchmarks.runner import drop_copy

        root = self.d / "deleted trial"
        with (
            patch(
                "benchmarks.runner.executable", return_value=("/trusted/prod-code", {})
            ),
            patch(
                "benchmarks.runner.subprocess.run", return_value=Mock(returncode=1)
            ) as run,
            patch("builtins.print") as warn,
        ):
            drop_copy(root)
        self.assertEqual(
            run.call_args.args[0],
            ["/trusted/prod-code", "drop", "--path", str(root), "--wait", "30"],
        )
        self.assertIn(str(root), warn.call_args.args[0])

    def test_initial_excerpt_size_without_source(self):
        info = diagnostics("  Initial context · prod-code · 1,927 chars\nhidden source")
        self.assertEqual(info["initial_chars"], 1927)
        self.assertNotIn("hidden source", str(info))
        self.assertEqual(diagnostics("")["initial_chars"], 0)

    def test_turn_accounting_covers_repair(self):
        text = "  2 model turns · 1 run calls · 3 operations\nTokens · in 1,010 · out 4 · total 1,014\n  cached reads 800 · writes 10\n"
        totals = usage(text * 2)
        self.assertEqual(
            (totals["tokens"], totals["cached"], totals["new_input"]), (2028, 1600, 420)
        )
        self.assertEqual(totals["retries"], 1)
        unified = text.replace(
            "1 run calls · 3 operations", "3 tool calls · 3 operations · 2 proposals"
        )
        self.assertEqual(usage(unified)["retries"], 1)
        self.assertEqual(usage(unified)["tool_calls"], 3)
        self.assertEqual(usage(text + "Tokens · in 3 · out 1 · total 4"), {})
        self.assertEqual(usage("no counters"), {})
        phase = "Time · initial reads 1.15s · model 4.00s · tools 0.30s · total 5.45s\n"
        self.assertEqual(usage((phase + text) * 2)["initial_seconds"], 2.3)

    def test_baseline_must_match_and_cost_pairs_only_passes(self):
        tasks = cases("v1", ["R01", "Q02"])
        info = contract(tasks, 6, 1)

        def row(k, status, n):
            return {
                "id": k,
                "status": status,
                "model": "p",
                "attempt": 1,
                "tokens": n,
                "turns": 3,
                "seconds": 6,
                "checks": 1,
                "passed": int(status == "pass"),
            }

        old = {
            "models": ["p"],
            "contract": info,
            "results": [row("Q02", "pass", 100), row("R01", "pass", 1000)],
        }
        file = self.d / "old.json"
        file.write_text(json.dumps(old))
        self.assertEqual(compare(file, info, ["p"]), old)
        for bad in [
            info | {"steps": 8},
            info | {"data": "other"},
            info | {"grader": "other"},
        ]:
            with self.assertRaises(TinyError):
                compare(file, bad, ["p"])
        with self.assertRaises(TinyError):
            compare(file, info, ["other"])
        now = old | {"results": [row("Q02", "pass", 70), row("R01", "fail", 2)]}
        (result,) = delta(now, old)
        self.assertEqual(result["both_passed"], 1)
        self.assertEqual(result["tokens_percent"], -30)
        self.assertIn("pass→fail", result["transitions"][0])
        self.assertEqual(aggregate(now["results"])["failures"], 1)
        file.write_text(json.dumps(old | {"results": old["results"] * 2}))
        with self.assertRaises(TinyError):
            compare(file, info, ["p"])

    def test_unavailable_is_not_a_wrong_answer(self):
        (task,) = cases("bugs", ["B1"])
        with patch("benchmarks.grade.remote") as run:
            run.return_value.stdout = "node refused"
            run.return_value.stderr = ""
            self.assertEqual(rust(self.d, task)["status"], "error")
            run.return_value.stdout = "test result: ok. 0 passed; 0 failed;"
            self.assertEqual(rust(self.d, task)["status"], "error")
