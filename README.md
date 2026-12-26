# Tiny

Tiny answers questions, fixes bugs and follows GitHub pull requests through CI. Start a chat with
`tiny` or use `tiny "request"`. The model can read with `run` and suggest a
change with `propose`. Tiny uses prod-code for code navigation, edits and tests,
Git for history, KYB Journal for local sessions and KYB for project knowledge.
Each command starts in the nearest Git checkout and closes its servers when it exits.

## Try it

Use Python 3.10 or newer on macOS or Linux. Put a symlink to `tiny` on your
PATH. Install `prod-code`, the native plugin below and `kyb`. Run `tiny doctor`
from a trusted Git checkout. Model requests use a local CLIProxyAPI endpoint
on port 8317. See [What leaves the machine](#what-leaves-the-machine) before
sending source code.

```sh
tiny doctor
tiny
tiny --continue
tiny sessions
tiny --resume SESSION_ID
tiny tools
tiny tools propose
tiny "Why does amount in cart.py add the price and count?"
tiny -c "Now fix it."
tiny --read-only "Explain the latest patch."
tiny tools journal
tiny kyb context --topic review
tiny code outline src
tiny code files main.py
tiny git paths 'settings config'
tiny code read agent.py --start 100 --end 125
tiny code text 'HTTP responses'
tiny code definition main --path src/main.py
tiny code definition main --path src/main.py --detail signature
tiny journal recent
tiny journal search 'retry delay'
tiny journal why src/main.py 42
tiny git blame src/main.py 42
tiny git history src/main.py
tiny git show HEAD
tiny git diff HEAD~1 src/main.py
tiny ask --live 'Trace a decision from Git history to the current code.'
tiny models
tiny ask --trace 'Where is a retry scheduled? Cite the relevant code.'
tiny ask --tokens 'Which tool selects the review model?'
tiny ask --trace 'Trace how a model request times out.'
tiny ask --tokens 'How does WorkingSet.handle in working.py handle duplicate lookups?'
tiny ask --continue 'What happens if the model is unavailable?'
tiny ask --no-save --steps 6 --extra-steps 3 'Trace how a candidate reaches review.'
```

Paths are relative to the project root, even from subdirectories. To choose another
checkout explicitly, use `tiny --repo /path/to/project doctor`. Tiny reads the existing
journal. It never installs hooks or backfills earlier conversations.
A new project can have an empty journal.

## Install the native plugin

From the Tiny repository on macOS or Linux, with the current stable Rust toolchain:

```sh
cargo install --locked --path native
```

Keep `tiny-prod-code` and `prod-code` on PATH outside the project you want
to edit. Tiny starts the plugin directly and reads its capabilities. The
plugin takes its default worker from `prod-code status --json`. It uses the
workers listed by `prod-code cluster --json` when a file needs a different
language engine. An explicit single-worker pin stays in force. If the list
is unavailable or inconsistent, the plugin stays on the default worker.
The plugin calls the Rust library in `prod-code-mcp` directly. Its revision
is pinned in `native/Cargo.toml`. Rebuild the plugin to update the engine.
The KYB Journal still uses MCP.

Independent reads report completed steps on stderr. A waiting notice means
the plugin is connected. It does not measure a remote compiler's progress.
Tiny limits silence on the local pipe to one minute. A lost reply to an
edit is never retried automatically.

## Draft a patch

In chat you can ask "Why does this fail?" and follow up with "Now fix it."
Tiny creates a detached worktree only on a proposal. A successful proposal
can include its own short answer and finish without another model request.
For scripts, `tiny edit 'Fix the off-by-one error in src/pages.py'` writes the
diff to stdout and sends the answer to stderr.

Use prod-code 0.7.1 or later. All local projects allow automatic checks by
default. Tests and build scripts can run on the configured build node.
Use `--read-only` when exploring unfamiliar projects. It removes the proposal
tool, rejects attempted edits and disables journal writes. Tiny reads local
files and refuses patches touching paths with uncommitted changes.

The model can read source and Git history. It proposes edits or a unified diff.
Only Tiny chooses the workflow steps. The model has no shell and cannot
select a command, a different workspace or a verification policy.

For a bug fix, the model supplies a regression test with the proposed edit.
It can name an existing failing test or write a temporary one. Tiny runs
the example on HEAD first. If it already passes, Tiny asks for a better
example. Once it fails, the same test must pass on the patch. Tiny also
checks the affected tests and gives the model a chance to review the
result against the request. A revision has to pass the checks again.

Tiny leaves temporary test files out of the patch. They run as project
code on the build node, so use this only with trusted projects. In
ordinary chat the model classifies a proposal as a fix or a feature.
SWE-bench Verified always requires a regression test.

When a test runner is missing, Tiny looks for the same test plan on a
healthy worker in the permitted cluster. A pinned worker stays pinned.
Tiny never switches workers to repeat a command that may have started.

1. prod-code previews all edits against one snapshot. Multiple changes to one
   file, insertions, ranges, imports, declaration edits, refactorings and file
   creation, moves and deletion are supported. The command
   `grab FILE START:END` in a model's read batch returns a handle for a later
   replacement. Handles expire when the file changes.
2. Tiny checks paths and fingerprints. prod-code applies the prepared edits
   in the temporary tree and records a checkpoint. Tiny checks the resulting
   content. Tests can start immediately. Tiny looks for a ready analyzer
   result before testing and waits up to five seconds afterwards. It skips
   Rust analysis in temporary trees because indexing a fresh tree competes
   with compilation. Rust tests still run. An analyzer error rejects the
   proposal unless the file has the same error at HEAD. Such errors are common
   in a new checkout, where no packages are installed. The status says if the
   analyzers gave no verdict before the tests ended.
3. Tiny calls `plan_checks` and `verify_changed` for affected tests. If your
   request mentions a test by name, that test runs first and has to pass. An
   explicit package directory must contain a changed file. If only a whole
   package or project could run, Tiny needs the name of a test. When your
   request has none, pass it, e.g.
   `tiny edit --test check_amount 'Fix the discount calculation'`. Otherwise the
   proposal can name one. The status says if the name came from the request or
   the model. It applies to every selected project. If the changed packages have
   no such test, Tiny looks for it in the packages that use them. Whole-project
   runs stay off. The plugin allows up to nine minutes per test command
   and ten minutes per verification workflow. When the selected gateway
   reports version 0.8.0 or later, Tiny also asks it to stop a test command
   after a minute without progress. Output, CPU time and disk activity
   count. A connection notice
   alone doesn't reset the timer. The worker checks periodically, so a stop
   can take a few extra seconds. Older gateways keep the command limit.
   Read-only workflows can take up to one minute per independent step.
4. Changes to existing tests detected by filename or inline test markers receive
   `unverified`. This heuristic cannot recognize every test. When a Rust file
   keeps its test module in another file, Tiny protects that file and the `mod`
   declaration, and the code below the declaration can change. A named test
   has to pass. For any other failing test, Tiny compares the same selection
   against a fresh checkout of HEAD. A known failure or inconclusive comparison
   receives `unverified`. A fix with incomplete checks stays open for a
   more specific test. New failures can trigger a corrected proposal in the
   same conversation, with the original reads and diagnostics. Each proposal
   describes the entire patch against HEAD. If the locked regression still
   fails, Tiny skips the first duplicate and returns the failure so the model
   can try a different approach. A second duplicate stops the repair loop.

The host reports paths and test status on stderr. For a single request that
produces a patch, exit 0 means the selected checks passed, 2 means incomplete
verification, and 1 indicates failure. Review the diff before applying it.
The terminal bell sounds when a patch is ready on an interactive terminal.

Tiny saves patches under `~/.local/state/tiny/<checkout>/patches/`. With
`--no-save` the patch goes to stdout instead. prod-code keeps its own
checkpoints. Tiny removes its worktrees after completion, errors and handled
interrupts, and has prod-code drop their copies on the build nodes. The
original branch stays unchanged. The conversation remembers the answer, paths
and status. Later requests start from the checkout and do not automatically
stack saved patches.

## From a question to a pull request

Try "Why does pagination drop the last page?" followed by "Fix it."
In a GitHub checkout the model can commit the verified fix on a new branch,
push it, open a PR and watch CI. It can read a failed job's log and try up
to two repairs on that branch. Say "leave the PR open" or "just draft a
patch" to limit the task. For an enforced read-only session use `--read-only`.

The model chooses commands from the [Git](tools/git.md) and [GitHub](tools/gh.md)
skills. Tiny checks each command and runs Git and the GitHub CLI without a shell.
The first push needs your permission in the terminal. Choose `once` for this
request, `always` for this checkout, origin and base branch, or `no` to stop
locally. This permission covers merging. Without a terminal Tiny needs a saved
grant. The remote base must still match the local starting commit.

To merge, Tiny checks the PR and CI, then fast-forwards the remote base to the
verified commit. A protected branch may reject the push. Your local branch
stays where it was. Each new request starts a new task.

### Optional commands for scripts

For a fixed commit message use `--commit`. Add `--push OWNER/REPO` to publish
the branch to GitHub.

```sh
tiny --commit "Count the partial page" "Fix page_count in pages.py."
tiny --commit "Fix rounding" --push OWNER/REPO "Round partial pages up."
```

Each example starts a new request. Tiny commits only when the selected tests
pass and the base and touched paths still match. It creates a fresh
`tiny/<id>` branch and leaves your current branch, files and index in place.

Use `--push` only when you want the resulting patch sent automatically.
It requires an authenticated GitHub CLI, matching fetch and push URLs for
`origin`, and a base commit at the tip of a remote branch. Tiny checks the
published commit ID. If delivery fails, the local branch remains.

To inspect a checkout or publish a local Tiny branch later:

```sh
tiny git status
tiny git log
tiny git branches
tiny git fetch OWNER/REPO main
tiny git push OWNER/REPO tiny/0123456789abcdef
```

`fetch` updates a remote tracking ref by fast-forward. It leaves local
branches and files alone. `push` creates a remote branch and refuses to
overwrite an existing one.

## GitHub pull requests

Use the branch printed by `--push` and the base you want to target.
After reviewing the diff and the checks on GitHub, copy the full head SHA
from `pr status` into the merge command. Replace the example branch, PR
number and commit ID below with your own.

```sh
tiny pr create OWNER/REPO tiny/0123456789abcdef --base main --title "Fix rounding"
tiny pr status OWNER/REPO 42
tiny pr diff OWNER/REPO 42
tiny pr wait OWNER/REPO 42 --timeout 600
tiny pr logs OWNER/REPO 42
tiny pr merge OWNER/REPO 42 --base main --head FULL_COMMIT_SHA
```

These commands use the GitHub CLI. They run outside the model loop.
Tiny checks that both branches belong to the same repository, the local
Tiny branch matches the head you reviewed, and its parent is still the
current base. GitHub must report a clean merge. Public repositories use a
fast-forward. The manual merge command for private repositories submits
the reviewed head SHA to GitHub.

Pending or unsuccessful checks block merging. If your project has no CI,
you can explicitly pass `--allow-no-checks`. It only applies when GitHub
reports no checks. The local and remote PR branches remain available after
the merge. The diff command needs both commits in your local repository.

### Follow a change through CI

For a trusted project, you can authorize a single request to open a PR,
fix a failed GitHub Actions job and merge once all reported checks pass.

```sh
tiny --commit "Fix pagination" --push OWNER/REPO --pr main --fix-ci 1 --merge \
  "Correct the page count in pages.py."
```

Omit `--merge` to review the result yourself. Without `--fix-ci`, a failure
stops the run. With neither flag, Tiny returns the PR link immediately.
To resume a failed PR, use the current SHA from `pr status`:

```sh
tiny pr fix OWNER/REPO 42 --head FULL_COMMIT_SHA --base main --attempts 1
```

Repair sends short filtered excerpts from up to three failed Actions jobs
to the model. The filter cannot detect every secret. Use this only for logs
you can share with your provider. `pr logs` displays the excerpts locally.

Tiny checks the repair in a temporary worktree and pushes a direct child
of the expected commit to the same branch. It only publishes changes to
existing production files in the first commit. The branch must be local
and checked out nowhere. A changed head or base, missing test evidence,
or a repeated failure stops delivery. You can authorize up to three
repairs. The default wait budget is 900 seconds. An in-flight model or
test request can run longer. No automatic merge can skip checks.

The public repository runs the Git and PR tests in GitHub Actions on pushes
to main and on pull requests. They use temporary repositories and simulated
API responses, so they need no model account or GitHub write access.

## Conversations

Run `tiny` for an interactive conversation. Type `/new` to start over or `/quit`
to exit. Each `tiny ask` starts a separate session by default. Use `--continue`
for the latest one in this checkout or `--resume ID` for a specific one.

Tiny saves completed questions and answers in owner-only JSON files beneath
`~/.local/state/tiny/`, grouped by checkout path and Git marker identity.
These files are separate from KYB Journal. No raw tool history is saved. The
next question includes up to eight recent pairs and 24,000 characters.
The model can quote code or knowledge in an answer. Use `--no-save` to keep
a conversation in memory only. Local session files persist until removed.

## Local KYB Journal

Choose a mode with `--journal` or `TINY_JOURNAL`. Tiny writes only through the
local journal client after a completed answer. It never writes to shared KYB.

- `note` (default) lets the model stage one short project decision. A later
  note in the same question replaces the staged text. No note means no entry.
- `answer` records the question and final answer, without separate tool logs.
- `off` disables journal recording. `--no-save` disables both journal and
  conversation storage. All benchmark runs use this behavior.

Use `tiny journal recent` and `tiny journal digest tiny-SESSION_ID` to inspect
entries. Treat notes as unverified, model-written evidence. A note or answer
can contain sensitive project information. Use `--no-save` for sensitive work.

## Initial code lookup

`tiny` starts a conversation. `tiny ask '...'` asks one question.
Use a checkout approved for your model provider. Tiny can include selected
source in the first request. This also applies to benchmarks and resumed chats.

Tiny looks for names in your request. One read-only `code_workflow` batch
asks prod-code for up to four tracked files or identifiers such as `Job::build`.
When you name both a file and a symbol, Tiny asks for the definition first.
For a name alone, Tiny skips speculative reads when the declaration index
finds no unique match. The model can still ask for a lookup explicitly.
Explicit paths can include test files. The first message includes up to
8,400 characters of numbered excerpts.
The same path works for a shell script, an HTML template or a source module.
Hidden, linked and excluded paths stay out of automatic context. A missing
result leaves normal lookups available. No journal or shared KYB data is
loaded automatically. With one allowed turn Tiny skips lookup and tools.

The model chooses the next reads from the supplied evidence. It can combine
`trace`, `slice`, `flow`, search and file reads in one `run` call. Tiny does not
classify questions by language, infer related imports or build a second
dependency graph. Replace the example symbols below with names from your project.

```sh
tiny ask 'Who calls Proxy.turn and what does it depend on?'
tiny ask 'Compare Git.read and Git.tracked.'
tiny ask 'Trace the data flow of delay in Job::delay_ms at line 130.'
tiny run 'flow Job::delay_ms delay 130'
```

Use `tiny run` to select a specific read without a model.

In a conversation `symbols` uses ranked index matches. For exhaustive review,
use the standard analyzer-backed command `tiny code symbols NAME` and inspect
the references. Tiny requests low reasoning effort for the default Sonnet 5.6
route and for pinned `claude-opus-5-6` and `claude-haiku-5-5` routes. The
gateway controls how this setting maps to each model.

Use `--trace` or `--tokens` to see wall time split between initial lookups,
the model round trips (including proxy and network), and subsequent tool
batches. Concurrent tool times overlap. The summary counts a batch only once.
`tiny bench --json` reports these phases in milliseconds, individual
turn times, and initial read counts separately from model-requested lookups.

## Batched reads

Run `tiny tools` to inspect the prompt and schemas for `run` and `propose`.
Run `tiny run 'help code'` for additional navigation commands. Try
`tiny run 'slice WorkingSet.handle' 'callees WorkingSet.handle'` inside Tiny.
For a local fix, Tiny can use `locate NAME [FILE [PHRASE]]` to get the
source, test plan and matching lines in one request. It skips the call
graph, which can take a while to build on a fresh checkout.

Ask "Who calls this function, what does it call, and which tests cover it?"
Tiny can use `trace NAME [FILE [PHRASE]]` to investigate in one model turn.
For example, in Tiny itself try `tiny run 'trace verify_patch editing.py'`.
When a bug involves an event or a setting, a literal phrase after the file
narrows the text matches. For example, `trace Reader.open src/io.py "read-error"`
looks for uses of that event alongside the method.

Tiny builds a read-only prod-code workflow. It retrieves source, direct
callers and callees, a test plan and possible test locations. It labels
text matches separately. A test plan describes what could run. The lookup
does not run tests. If the analyzer is still indexing, Tiny can read a
nearby excerpt at one matching location and marks incomplete results.
An ambiguous name may need a file or a qualified name. The model cannot
supply workflow steps.

The model sends one string with newline-separated Tiny commands. For
example, from the Tiny checkout you can try the same parser without a
model, key, session or journal write:

```sh
tiny run 'symbols Proxy' 'sig ask agent.py' 'outline working.py @500' 'callers invoke' 'sig ask agent.py'
tiny run 'paths agent dispatch' 'read working.py 35:65' 'read agent.py 100:130 @1800'
```

The parser only maps documented commands to existing operations. Quoting
keeps spaces together. There are no shell substitutions, pipes or arbitrary
executables. Independent reads run in groups of up to four, with at most 16
lines per model turn and 8,192 characters per packet. Bad lines are reported
alongside successful siblings. Each packet gets one tool response, with
numbered, individually managed results. `@N` limits a result to 120–6,000
characters. `restore r1` brings back the stored result within the original
source tool's own limits. A cap works at either end of a line, e.g.
`@800 read agent.py 35:65`. When a read exceeds its budget, Tiny can return
numbered passages around identifiers in the question. It marks these as
excerpts. Use `restore r1` with the corresponding result ID for the original.
Near the soft context limit, Tiny shortens
new excerpts before insertion to preserve earlier cached messages. Explicit
context edits can still invalidate the prefix.

Use `tiny run 'help journal' 'help kyb' 'help context'` for more operations.
The same project boundaries and privacy rules apply. The direct CLI cannot
stage a journal note. Model-written notes still require note mode.

Benchmark fields separate `turns` (model requests), `tools` (tool calls),
`operations` (valid requests inside the packets, including repeats), and
`lookups` (reads sent to the existing tool adapters, including failed reads).
`operation_counts`, `reused` and `rejected` provide more detail. Input estimates
for the whole packet are attributed to `run`. A smaller number of packets
does not guarantee fewer reads, tokens or cache writes.

## How Tiny chooses a source

The model can request more evidence during `ask`. The active system prompt
and tool guide are `prompt-fast.md` and `tools/run-fast.md` in Tiny's own
installation. The command parser and short help texts live in `compact.py`.
The allowlist in `bridge.py` checks operation arguments.
An inspected project cannot supply its own guides or enable additional tools.

The model can request `help code`, `help journal`, `help kyb` or `help context`
without changing the tool schema. To inspect a full guide, run `tiny tools code`,
`tiny tools journal`, `tiny tools kyb` or `tiny tools context`.

Use code for current behavior, journal for the history of a change and KYB
for documented decisions. Direct CLI queries select the source explicitly.

## What leaves the machine

- `doctor`, `tools`, `code`, `git`, `journal` and `kyb` do not call a generative model. The normal prod-code
  mirror and LAN build-node configuration still apply to code queries.
- A repair can include a previous proposal and a short excerpt of failing
  test or analyzer diagnostics.
- Chat, `ask` and `edit` send questions, selected source and Git excerpts and
  requested project KYB entries through the local CLIProxyAPI
  endpoint at `127.0.0.1:8317/v1`. The proxy can forward them to a hosted model.
  Keep secrets out of questions and only use projects approved for that provider.
  By default, source excerpts may be sent even when the model does not ask
  for them. `--no-save` only controls persistence. It does not disable network calls.
- The KYB client receives the Git root and an optional topic. Tiny requires an
  isolated response for that workspace. It selects project-tagged facts and
  project lessons, discarding global lessons and the combined text. KYB uses
  the checkout directory name as its workspace label. Use distinct names.
- Journal output goes to the local terminal, capped at 6,000 characters per call.
  The model receives only a lookup status and, for complete JSON lists, the count.
  A model cannot explain private history it has never seen. Keep terminal logs private.
- `models` and `ask` use `TINY_API_KEY` or, on macOS, the existing
  `CLIProxyAPI-Client` keychain item. The model cannot choose an endpoint.
  Tiny uses Chat Completions through the proxy. By default `claude-sonnet-5-6`
  can switch once to `pi/gpt-6-luna` on HTTP 429 or 503. Pin a model from
  `tiny models` with `--model` or `TINY_MODEL` to disable switching. A proxy
  model name alone does not identify the upstream account or billing source.

## Scope

Tiny restricts each tool group to its declared operations.
The model can request declarative edits and patches. The host chooses the
verification plan. The installed native plugin and KYB clients remain trusted.
Chat with a GitHub origin allows 14 turns per question by default. Other
requests get six. Set `--steps` between 1 and 14 to override the default.
The last turn disables calls with `tool_choice=none` while retaining the earlier
schemas for cache reuse. A one-turn question sends no schemas. With just one turn
there is no lookup. If a proposal fails on the last turn with tools, Tiny adds
one turn for its correction. `--extra-steps N` lets the model claim up to six additional
turns once. The default reserve is zero. Use `--trace` to see arguments, remaining
turns, recent input tokens, cumulative usage, cache hits and elapsed time.
Token counts come from the proxy and are not an invoice. Per-turn status
shows the current input size, the nominal window when known (1M for
`claude-sonnet-5-6`), cache share and estimated prefix reuse. The proxy or
account may impose other limits.

- Cache share is cache reads divided by all input. A question with many
  repeated requests can have a high share and still use more total tokens.
- Prefix reuse estimates how much of the previous input was read from cache.
  Tiny caps each estimate at the previous input size and treats a change of
  model as zero reuse. The first turn has no previous input. For a summary,
  add the matched counts and divide by the sum of the previous input sizes
  across valid pairs within questions. Missing values show as a dash.
- The provider does not identify which request supplied each cached token.
  Tiny also compares local fingerprints of the model, schemas and previous
  messages. A changed prefix and a cache miss are distinct events.
- Peak input is the largest single prompt. Peak context includes the output
  from that same turn when computing each turn's size. Total traffic adds all
  turns, including resends.

Use `--tokens` for a question-level breakdown or `--trace` for the breakdown
and the actual sequence of calls. Input already includes cache reads and writes.
Reasoning, when reported, is part of output. A question mark means a counter
was unavailable. The proxy supplies totals, not per-field counts. Tiny estimates
the input share of each source from its relative UTF-8 size on each turn, including
resends, and rounds the shares to match that turn's measured input.
This adds no requests and does not read the local journal for accounting.

During a question, Tiny reuses identical tool results. The model can list,
pin, drop, summarize or restore them using `context`. Tiny shortens
incoming results near the 48,000-character soft budget. Previously sent
messages stay unchanged until an explicit context operation. A new result
keeps up to 480 characters if the budget is exhausted. A targeted window
of at most 24 lines keeps up to 2,400 characters. An explicit `@N` takes
precedence within the source preview limit. These excerpts and restored
results may exceed the soft budget. Original results
remain in process memory until the current question ends. A large function
can be read in slices with `tiny code definition SYMBOL --path FILE --start 80 --end 120`.
Use `--detail signature` for just the declaration from the numbered response.
This is a local, best-effort excerpt of up to 16 lines and 1,200 characters.
Use `--detail full` (default) or a line range to verify behavior.
Answers go to stdout. Progress, traces and local journal excerpts go to stderr.

For unknown code, use `paths` to filter tracked filenames by one or more
fragments. Use `read PATH START:END` for a numbered excerpt through
prod-code's existing `code_source` tool (1–100 by default, maximum 160
lines). Specify the path from the project root or a unique filename suffix.
Tiny lists candidates if the suffix is ambiguous. The range keeps original
line numbers and omits blank lines. Hidden, untracked and linked files
are excluded. Use `text PHRASE` for literal message or configuration
fragments through the fixed-string search in prod-code. A single identifier
goes to symbol lookup, and repeated lookups use the same cache key.

The model selects individual operations. Up to four independent reads run
concurrently. Results return in request order. Identical failures are reused
within a question. `code.files` requests file matches from prod-code's existing
search. Tiny removes search ranking diagnostics and retains locations and source
excerpts. For ambiguous names use `code.location` with one-based
line and character. `context.checklist` tracks open questions in the active
turn loop. `--live` shows progress and arguments and is automatic on a terminal.

## Benchmarks

`tiny bench --suite verified` runs a fresh selection of ten SWE-bench
Verified tasks and saves the results. `--history` reports distinct task
coverage. See the [setup and replay instructions](benchmarks/README.md#rotating-swe-bench-verified-rounds).

For the frozen [Tiny Bench v1](benchmarks/README.md) suite, run
`tiny bench --suite smoke` for seven tasks or `tiny bench --suite v1 --json > baseline.json`
for all 25 local cases. Run `tiny bench --suite v1 --compare baseline.json`
after a change. Three pinned prod-code regressions are available separately
with `tiny --repo /path/to/prod-code bench --suite bugs`. The runner can export
the same inputs for another harness and replay its patches without a model call.

Run `python3 -B -m benchmarks.intent` from Tiny to test six English conversations
through the default chat. This uses the real model and temporary repositories.
It checks unwanted and missing patches, checkout isolation and test status.

### Checkout-specific questions

Tiny includes five questions about its own source. For another checkout,
put a local JSON file in `~/.local/share/tiny/benchmarks/<folder-name>.json`
using the format of `benchmarks/tiny.json`. The English questions check focused
code and history lookups. Each case requires both a value and its source path.
They do not measure general coding quality. Keep the target revision fixed
when comparing runs. Each case gets fresh context and a pinned model.

```sh
tiny bench --list
tiny bench --case model --case pairs
tiny bench --model claude-sonnet-5-6 --model claude-opus-5-6
tiny bench --steps 4 --json
```

Only `--list` avoids model calls. Each model runs every selected case.
JSON output includes answers, time, turns, requested tools and measured usage.
`usage_steps` lists per-turn counters. The fields `cache_share` and
`prefix_reuse` are fractions, with null for unavailable estimates.
`prefix_unchanged` compares the locally sent prefix. `tool_chars` counts
result characters on each request, including repeats. `new_tool_chars`
counts the results appended since the previous request. Neither includes
the meter. `input_estimate` gives the approximate
input breakdown and `tool_requests` counts requests by operation. The cache
fraction uses input tokens as its denominator. Run focused tests with
`prod-code exec --no-pull -- python3 -B -m unittest -v test_usage`.
