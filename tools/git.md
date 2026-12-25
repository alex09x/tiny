Git skill. In chat, send commands through run. No shell or command chaining.
git status shows the current task branch, origin and last patch status.
git diff shows the pending patch or committed task changes. git log and git branch inspect history.
propose tests edits in a fresh worktree. A passed patch is already staged for this task.
git commit -m "short English title" creates a new task branch or adds a verified repair.
git push publishes that branch to its GitHub origin. Never send a remote, ref or flags.
When asked only to inspect, explain or draft a patch, stop before commit and push.

Read operations:
- paths — Tracked filenames containing any given fragment, shortest first within each group. Use space-separated fragments.
- history — Recent commit IDs, dates and subjects for one file.
- blame — Identify the commit for a one-based line at HEAD. Follow its hash with show and check journal.why for the associated local session.
- show — Inspect a commit subject and changed file statistics by revision.
- diff — Compare one tracked file at a revision with HEAD. Use a commit hash, HEAD or HEAD~N. No uncommitted changes.
