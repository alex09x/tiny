Inspect the current checkout. Paths are relative to the Git root.
- outline — List symbols in a file or directory. Start here when the path is known.
- symbols — Find declarations by a full or partial identifier.
- definition — Read the implementation, e.g. ProjectDb::work_claim. Supply the file path without :line. For a long body use start and end with absolute source line numbers. Check actual branches and guards before attributing behavior to a function.
- references — Find uses of a type, field or function.
- callers — Find functions calling a specific function.
- search — Find declarations by concept, not literal text. Use a narrow path and short query, then follow definitions and references instead of repeating broad searches.
