# Tiny Bench v1

Run the quick suite from any directory.

```sh
tiny bench --suite smoke
tiny bench --suite v1 --json > baseline.json
tiny bench --suite v1 --compare baseline.json
```

The second command records a baseline. Use a new output name each time. A failed case still produces a report. A nonzero exit signals a failed case (1) or an infrastructure error (2). Progress goes to stderr. Tiny does not save conversations, journal notes, raw model replies or full build logs for these runs. The ordinary prod-code mirrors and temporary checkout checkpoints still apply.

| Suite | Tasks | Checks | Contents |
| --- | ---: | ---: | --- |
| smoke | 7 | 35 | A fixed subset of v1 covering edits, web, shell, dependencies and history |
| v1 | 25 | 164 | All local fixtures |
| bugs | 3 | 10 | Public prod-code regressions on pinned snapshots |

List questions without making requests. Case IDs are stable. Repeat a noisy case or compare pinned models with the same budget.

```sh
tiny bench --suite v1 --list
tiny bench --suite v1 --case Q04 --repeat 3
tiny bench --suite v1 --sample 10 --seed 20261224 --json
tiny bench --suite smoke --model claude-sonnet-5-6 --model claude-opus-5-6
```

Sampling sorts the available case IDs, then draws without replacement.
Every model and repeat gets the same IDs. The seed defaults to zero.
Keep the JSON contract with the run. It records the exact order so you can
check that both sides of a comparison used the same questions.

## Rotating SWE-bench Verified rounds

The optional Verified suite draws ten unused tasks by default. It picks
one per repository before taking a second, giving repositories with fewer
previous selections priority. Each pass gets a seeded shuffle. The last
round may be shorter. Once all 500 tasks have been used, sampling stops.

Install the benchmark dependencies in a separate environment. Keep the
dataset and the round history outside the checkout.

```sh
envdir="$HOME/.local/share/tiny/verified-env"
uv venv --python 3.12 "$envdir"
uv pip install --python "$envdir/bin/python" duckdb==2.0.1 swebench==5.0.2
mkdir -p "$HOME/.local/state/tiny/verified"
```

Put the test split of [SWE-bench Verified](https://huggingface.co/datasets/SWE-bench/SWE-bench_Verified/tree/78f471bf655a3137b2e8a75af1501690ec009ec3)
in that state directory as `Verified.parquet`, or use `--dataset PATH`.
Tiny checks its SHA-256 against the digest in `verified/rounds.py` before
using any evaluation script. Allow access to GitHub for source archives
and a Linux x86-64 prod-code worker with Docker and room for the images.
Set the worker name in the state directory's `worker` file or pass
`--worker NAME`. Each new image can take several gigabytes. Tiny keeps
pre-existing images. After a task it tries to remove only the image it pulled,
by ID, if that tag still names the same image and there are no other tags.

```sh
tiny bench --suite verified --history
tiny bench --suite verified --list
tiny bench --suite verified --worker NAME
tiny bench --suite verified --round 0001 --worker NAME
```

`--list` previews the next selection without reserving it. A live run or
export saves a manifest before the first request, under
`~/.local/state/tiny/verified/rounds/ROUND/`. Every model and repeat in that
run sees the same snapshots and prompts. Each run gets its own timestamped
directory with patches, per-attempt metrics and grading results. Open
`review.json` to see which tasks passed visible tests but missed the bug,
which introduced failures, and which could not be graded. It lists the
slowest operation per model and how many attempts reported each metric.
For each strict pass, check whether the original tests also passed, failed
or gave no verdict. A benchmark can replace a test that the patch breaks.
Concurrent operations overlap, so their durations do not add up to elapsed time.
An interrupted
run keeps its selection. Use `--round` to revisit it. For other harnesses,
use `--export NEW_DIR` to prepare the workspaces and return one
`INSTANCE_ID.diff` per task with `--round ROUND --replay DIR`.

By default Tiny uses Opus 5.6 Medium, twelve turns and two concurrent
attempts. During a proposal, the benchmark uses the native test plan and
test names from the checkout to select up to three visible Python test files.
It runs them inside the task's container with networking disabled. When
visible tests fail, the same selection runs on the unmodified checkout.
The model has no access to the hidden test patch or the reference fix.

Each fix includes a small Python example. Tiny runs it in an offline
container against the unchanged code and requires an assertion failure.
An import error, a skipped test or a passing example sends the proposal
back. The model can then correct the example. After the first reproduced
failure Tiny locks the test, runs it on each revision and leaves it out
of the submitted diff. The external grader sees only the final patch.

`status` records the external score. A live attempt earns `achieved: true`
only when Tiny also saw the regression turn green, the original checks
passed and the CLI finished successfully. A live round exits nonzero if
any task falls short. Replay keeps the external score alone.

In `review.json`, `to_result.cost` divides the whole model's work in
the round by the number of confirmed solutions. It charges failed work
too. A missing measurement or zero confirmed solutions leaves the ratio
empty. Seconds measure the harness, including its checks. Image setup
and independent grading are outside that timer. Concurrent tasks overlap.

If the proxy drops a stream, Tiny discards its partial tool calls and
retries the model request once. The time includes the retry. When token
usage is incomplete, `total` includes the turns that reported it,
`complete` is false and `per_verified` stays empty.

The first submission keeps its score and patch. If it misses a bug check,
introduces a failure or loses its model connection before proposing a patch,
Tiny can spend the remaining turns on one more submission. It needs at least
three turns left. The new session sees the problem and, when small enough,
the previous draft. It never sees grader output, hidden test names or the
reference solution. It writes its own example and starts on the original
checkout. Network errors during grading and pre-existing control failures
alone do not trigger another submission.

The `followup/` directory holds the alternative patch and score.
`completed_on` is 1 or 2 for a confirmed result, otherwise null. Use
the first score for single-submission comparisons. The cost per confirmed
result includes both submissions. Replay grades only the supplied patch.

After the answer, a separate container runs the benchmark evaluation on the
base and another runs it on the candidate. A strict pass requires every
`FAIL_TO_PASS` and `PASS_TO_PASS` test. The report records baseline failures,
possible truncated parameter IDs and newly failing tests separately.
Missing tools, network restrictions and unmatched IDs can affect the score.
Use identical rounds for a speed comparison. New rounds measure coverage
and performance on fresh tasks.

## What gets measured

The runner exercises the installed checkout's actual `tiny edit` and `tiny ask` commands with a fresh Git checkout for every attempt. Each trial pins one local proxy route, with six turns for v1 or eight for bugs. A repair shares the same turn budget. The runner rotates model order between tasks and repetitions. Set `--steps` explicitly to study another budget. Use the same prod-code node, proxy configuration and load when comparing latency. Cache hits and model outputs can vary.

The JSON includes the suite and grader fingerprints, Git revisions, prod-code version, per-case verdicts, input, cached input, new input, output, tools, turns and timing. The timer starts at CLI launch and includes Tiny's own checks. Independent grading has its own timer. Token totals include cached reads and are not a bill. Missing metrics stay unknown. `passed_every_time` counts tasks passing every repetition.

`--compare` rejects different case sets, fixture or grader hashes, model lists and turn or repeat budgets. It reports pass/fail transitions and percentage changes on paired successes only. A negative time or token change is a reduction. Inspect failures and errors first. The suite is a regression set, not evidence of performance on unseen tasks.

For live candidates, `operation_times` groups Git and plugin calls by operation. Each group records `calls`, `total_ms` and `max_ms`. Requests can run concurrently and include the initial lookup, so use the phase timers for wall time. The counters contain no filenames, tool arguments or replies. If Tiny could not confirm a patch, `internal_reason` gives a category such as `package_filter_required`, `no_affected_tests` or `unknown`. The independent grader still evaluates the patch.

Each live result records `verification_requests` (calls to prod-code's affected-test runner) and `extra_turns` beyond the configured budget. Tiny may grant one repair turn after a failed proposal. The historical bug prompts instruct the model to avoid running tests. Tiny can still run project tests automatically on the host, including filters proposed by the model. Include these checks and the actual turn count when comparing against another harness. The independent grader runs separately.

The runner asks prod-code to remove the temporary checkout's node copies after every trial, including failed attempts. This cleanup is outside the measured time. If cleanup cannot be confirmed, stderr shows the exact checkout to retry.

### Reading a live run

In the JSON results, `timeline` records each model request's start and end
in milliseconds from the start of the question, input (`inp`), cached input
(`cache`), output (`out`) and total tokens. A missing count means the provider
did not report it. `tools_ms` measures elapsed time for that turn's tool batch.
The independent grader runs outside the question timer.

`spans` lists individual operations by start and end, including calls that
overlap. Step zero covers the initial lookup. The `via` field identifies
workflow calls and distinguishes literal searches from the fallback for
unavailable references. `analyzer_wait` measures how long Tiny blocked while
`code_validate_edits` ran. Adding these durations would count time twice.
The transport's `ok` flag describes the RPC, not whether a test passed.

For native workflows that report progress, `workflow_steps` gives each
operation's `duration_ms` as measured by the plugin. Use `group` to separate
concurrent calls and `ordinal` for the order within one call. `received_ms`
records when Tiny saw the update. These times are already part of the
workflow total. An absent entry means no timing was reported.

## Fixtures and isolation

- R01–R12 require a single return-expression repair. Tests exercise 91 boundary conditions.
- M01–M06 modify multiple files. The 50 checks include 34 hidden checks. They exercise timeouts, normalization, module migration, flag round trips, a state machine and pagination.
- Q01–Q04 cover ambiguous filenames, tracing, missing information and two commits of Git history. Answers must parse as the requested JSON with the correct types.
- S01 checks an executable shell script and its argument handling. W01 checks HTML semantics and preserved text. W02 measures layout at 920 and 320 pixels and checks keyboard focus. It does not judge visual taste.

Only the visible fixture is sent to the harness. Source changes must stay in the allowed files. Hidden tests arrive after the candidate patch. The checker grades the patch independently even if Tiny's internal tests were skipped. Python and shell checks need a Linux prod-code worker with Python 3, Bubblewrap and user namespaces. They run without network access in the checker. If a node lacks these tools, select a compatible worker with the usual `PROD_CODE_PIN_NODE` setting. Tiny's own checks use the project's tools, including pytest when detected. For W02 install `agent-browser` and its browser locally. A fresh browser session serves the fixture over loopback with scripting and external resources disabled.

### Historical bugs

Tiny requires a reproducer for every historical bug and each repair
fixture. The model cannot skip this check by calling the change a feature.
The independent score still records how the returned patch performed,
even when Tiny could not verify it locally.

```sh
tiny --repo /path/to/prod-code bench --suite bugs --json > bugs.json
```

Use a full local clone of [prod-code](https://github.com/alex09x/prod-code). Git exports the pinned commit into a temporary repository without later history. Your checkout and index stay untouched. This suite needs a compatible Rust toolchain, Mitts and Python with `tarfile.data_filter`. The verifier runs only the named Rust library tests with `--locked`.

- [#2348](https://github.com/alex09x/prod-code/issues/2348) uses the pre-fix tree plus the exact dependency-only lockfile patch needed to reproduce the regression. Five existing tests use the `issue_1813` filter.
- [#2370](https://github.com/alex09x/prod-code/issues/2370) has three held-out checks for Bun path filtering and failure parsing.
- [#1855](https://github.com/alex09x/prod-code/issues/1855) covers only Cargo package name quoting with two held-out tests.

## Other harnesses

```sh
tiny bench --suite v1 --export ./inputs
tiny bench --suite v1 --replay ./answers --json > scores.json
```

Export writes a new directory with `tasks.json` and a separate Git repository for each case. Give each harness only its own copy and the corresponding question. Save answers as `Q01.answer`, etc. Save edits as Git-compatible unified diffs such as `M02.diff` against the exported HEAD, including new files. Replay takes the same `--case` selection. It needs no model key and reports quality without inventing token or timing data. Use only trusted submissions: builds and tests can run code on the build node.

The JSON files in `v1/` are frozen together with their checksum. To change an input, expected result, grading policy or allowed scope, publish a new version and take a new baseline. Keep the previous results.
