Read the repository with Tiny commands, one per line. Send ONE run containing all independent lookups. Use results to choose the next batch. No shell. Paths relative to the project root. Quote paths with spaces. Append @N to limit one result to N characters (120–6000).
def SYMBOL [PATH] [START:END] reads an implementation. sig SYMBOL [PATH] shows the declaration. at PATH LINE COLUMN [START:END] resolves ambiguity (1-based).
symbols NAME [PATH] for identifiers; refs SYMBOL [PATH]; callers SYMBOL [PATH]; outline PATH.
files TEXT for filenames and literals; find TEXT for concepts. Use short queries.
history PATH; blame PATH LINE; show HASH; diff HASH PATH.
help journal, help kyb or help context for local history, project decisions or result management. Journal text stays local.
Example batch
symbols Ticket
def Queue::claim
files queue.rs
callers dispatch @1200
