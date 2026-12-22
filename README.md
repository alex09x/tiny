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
tiny tools
tiny tools journal
tiny kyb context --topic review
tiny code outline src
tiny code definition main --path src/main.py
tiny journal recent
tiny journal search 'retry delay'
tiny journal why src/main.py 42
tiny models
tiny ask 'Where is a retry scheduled? Cite the relevant code.'
```

Paths are relative to the project root, even from subdirectories. To choose another
checkout explicitly, use `tiny --repo /path/to/project doctor`. Tiny reads the existing
journal. It does not install hooks, import conversations, or save a new chat history.
A new project can have an empty journal.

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
  By default, Sonnet 5.5 can switch once to GPT-6 Luna on HTTP 429 or 503.
  Pin a subscription model with `--model pi/...` or `TINY_MODEL` to disable switching.

## Scope

Tiny exposes only the operations listed by `tiny tools`.
No model-controlled shell, command execution, edits, tests or workspace override.
This is a tool allowlist, not a sandbox for the installed MCP servers.
Each question has six model turns by default. Set `--steps` between 1 and 12.
Answers go to stdout. Progress and local journal excerpts go to stderr.

Run the focused tests with `prod-code exec --no-pull -- python3 -B -m unittest -v test_tiny`.
