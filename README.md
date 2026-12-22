# Tiny

Tiny is a read-only experiment for exploring a Git project. `prod-code mcp` looks
up code, `kyb journal mcp` reads local history and `kyb context` retrieves shared
knowledge for the project.
Each command starts in the nearest Git checkout and closes its servers when it exits.

## Try it

Put a symlink to the executable `tiny` on your PATH. Use Python 3.10 or newer on
macOS or Linux. Both MCP commands must already be installed. Use a trusted checkout.

```sh
tiny doctor
tiny
tiny --continue
tiny sessions
tiny --resume SESSION_ID
tiny tools
tiny tools journal
tiny kyb context --topic review
tiny code outline src
tiny code definition main --path src/main.py
tiny journal recent
tiny journal search 'retry delay'
tiny journal why src/main.py 42
tiny models
tiny ask --trace 'Where is a retry scheduled? Cite the relevant code.'
tiny ask --continue 'What happens if the model is unavailable?'
tiny ask --no-save --steps 6 --extra-steps 3 'Trace how a candidate reaches review.'
```

Paths are relative to the project root, even from subdirectories. To choose another
checkout explicitly, use `tiny --repo /path/to/project doctor`. Tiny reads the existing
journal. It does not install hooks or import conversations.
A new project can have an empty journal.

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

## How Tiny chooses a source

The model chooses tools during `ask`. `tiny tools` prints the system prompt and
tool descriptions exactly as Tiny presents them. Edit `prompt.md` and the guides
in `tools/` in Tiny's own installation. On the next invocation the CLI fills in
operation signatures from `bridge.py`. Arguments in brackets are optional.
An inspected project cannot supply its own guides or enable additional tools.

Use code for current behavior, journal for the history of a change and KYB
for documented decisions. Direct CLI queries select the source explicitly.

## What leaves the machine

- `doctor`, `tools`, `code`, `journal` and `kyb` do not call a generative model. The normal prod-code
  mirror and LAN build-node configuration still apply to code queries.
- `ask` sends your question, selected source snippets and requested project KYB entries through the local CLIProxyAPI
  endpoint at `127.0.0.1:8317/v1`. The proxy can forward them to a hosted model.
  Keep secrets out of questions and only use projects approved for that provider.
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

Tiny exposes only the operations listed by `tiny tools`.
No model-controlled shell, command execution, edits, tests or workspace override.
This is a tool allowlist, not a sandbox for the installed MCP servers.
Each question has six model turns by default. Set `--steps` between 1 and 12.
The last turn always requests an answer without tools. With just one turn
there is no lookup. `--extra-steps N` lets the model claim up to six additional
turns once. The default reserve is zero. Use `--trace` to see arguments, remaining
turns, recent input tokens, cumulative usage, cache hits and elapsed time.
Token counts come from the proxy and are not an invoice.

During a question, Tiny reuses identical tool results. The model can list,
pin, drop, summarize or restore them using `context`. A 48,000-character soft
limit on active results retires old search lists before implementations.
Pinned results and the newest lookup can exceed this limit. Original results
remain in process memory until the current question ends. A large function
can be read in slices with `tiny code definition SYMBOL --path FILE --start 80 --end 120`.
Answers go to stdout. Progress, traces and local journal excerpts go to stderr.

Run the focused tests with `prod-code exec --no-pull -- python3 -B -m unittest -v test_tiny`.
