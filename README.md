# Tiny

Tiny is a read-only experiment for exploring a Git project. One CLI talks to two local
MCP servers. `prod-code mcp` looks up code and `kyb journal mcp` reads local history.
Each command starts in the nearest Git checkout and closes its servers when it exits.

## Try it

Put a symlink to the executable `tiny` on your PATH. Use Python 3.10 or newer on
macOS or Linux. Both MCP commands must already be installed. Use a trusted checkout.

```sh
tiny doctor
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

## What leaves the machine

- `doctor`, `code` and `journal` do not call a generative model. The normal prod-code
  mirror and LAN build-node configuration still apply to code queries.
- `ask` sends your question and selected source snippets through the local CLIProxyAPI
  endpoint at `127.0.0.1:8317/v1`. The proxy can forward them to a hosted model.
  Keep secrets out of questions and only use projects approved for that provider.
- Journal output goes to the local terminal, capped at 6,000 characters per call.
  The model receives only a lookup status and, for complete JSON lists, the count.
  A model cannot explain private history it has never seen. Keep terminal logs private.
- `models` and `ask` use `TINY_API_KEY` or, on macOS, the existing
  `CLIProxyAPI-Client` keychain item. The model cannot choose an endpoint.
  By default, Sonnet 5.5 can switch once to GPT-6 Luna on HTTP 429 or 503.
  Pin a subscription model with `--model pi/...` or `TINY_MODEL` to disable switching.

## Scope

Tiny exposes only the operations listed by `tiny code --help` and `tiny journal --help`.
No model-controlled shell, command execution, edits, tests or workspace override.
This is a tool allowlist, not a sandbox for the installed MCP servers.
Each question has six model turns by default. Set `--steps` between 1 and 12.
Answers go to stdout. Progress and local journal excerpts go to stderr.

Run the focused tests with `prod-code exec --no-pull -- python3 -B -m unittest -v test_tiny`.
