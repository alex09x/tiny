Inspect the current checkout. Paths are relative to the Git root.
Choose separate calls. Start with an identifier or concept. From the results take the path and qualified name to definition, then trace callers and references to check each boundary. Batch independent reads together. For ambiguous names pick the exact file, line and column from the candidates. Do not repeat a failed query unchanged.
- location — Resolve a specific declaration or use by path, line and character (one-based). Optional start and end narrow the returned body.
- read — Read numbered source lines from one tracked file by path or unique filename. Default lines 1–100, at most 160 at once. Use a range for larger files.
- outline — List symbols in a file or directory. Start here when the path is known.
- symbols — Find declarations by a full or partial identifier.
- definition — Read an implementation, e.g. ProjectDb::work_claim. Use a file path without :line. Choose detail=signature for a declaration only, or full (default) with optional absolute start and end lines. Use full or a range to confirm behavior.
- references — Find uses of a type, field or function.
- callers — Find functions calling a specific function.
- callees — List outgoing calls and their locations.
- slice — Read a definition and its dependencies. Pair variable and line for backward data flow.
- workflow — Read a symbol, its calls, possible tests and matching lines together. Supply a file to narrow the lookup and an optional literal focus phrase. No tests run. Verify text matches before treating them as calls.
- implementations — List concrete implementations.
- supertypes — Follow the type hierarchy upward.
- type_at — Resolve a type at a path, line and column.
- structural_search — Match a syntax pattern within a project path.
- files — Find filenames, paths or literal phrases. Use the filename alone if known. Check file constants via outline then definition.
- text — Match an exact configuration value, error message or SQL fragment. A single identifier selects symbol lookup.
- search — Find declarations by concept. Use a narrow path and short query, then follow definitions and references instead of repeating broad searches.
