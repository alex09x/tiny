One Tiny command per line. No shell. Quote paths with spaces. Optional @N caps a result to 120–6000 characters.
read PATH [START:END] reads numbered lines (default 1:100, max 160). Unique filenames and suffixes work. Group related declarations in one read. Use targeted windows up to 24 lines for missing evidence, especially after truncation.
paths FRAGMENT ... lists tracked paths matching any fragment. text PHRASE finds exact SQL fragments, conditions and error messages; a single identifier uses symbols. files TEXT ranks files, find TEXT ranks declarations. Pick one search per clue.
def SYMBOL [PATH] [START:END] for a known implementation; sig for its signature. symbols NAME, refs SYMBOL, callers SYMBOL take optional PATH. outline PATH lists symbols. at PATH LINE COLUMN resolves a location (1-based).
history PATH; blame PATH LINE; show HASH; diff HASH PATH.
help journal, help kyb, help context for local history, project decisions or managing results.
Example batch
paths queue task
def Queue::claim
read policy.ts 20:65
