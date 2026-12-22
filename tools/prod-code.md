Inspect the current checkout. Paths are relative to the Git root.
Choose separate calls. Start with an identifier or concept. From the results take the path and qualified name to definition, then trace callers and references to check each boundary. Batch independent reads together. For ambiguous names pick the exact file, line and column from the candidates. Do not repeat a failed query unchanged.
- location — Resolve a specific declaration or use by path, line and character (one-based). Optional start and end narrow the returned body.
- outline — List symbols in a file or directory. Start here when the path is known.
- symbols — Find declarations by a full or partial identifier.
- definition — Read the implementation, e.g. ProjectDb::work_claim. Supply the file path without :line. For a long body use start and end with absolute source line numbers. Check actual branches and guards before attributing behavior to a function.
- references — Find uses of a type, field or function.
- callers — Find functions calling a specific function.
- search — Find declarations by concept, not literal text. Use a narrow path and short query, then follow definitions and references instead of repeating broad searches.
