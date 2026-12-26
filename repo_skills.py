# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Git and GitHub commands for the model, scoped to its own verified work."""

import json
import os
import re
import shlex
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import quote

import pulls
from bridge import Server, TinyError, clean, preview
from delivery import command, commit_patch, deliver, destination, push_new, transport
from editing import checkout, hand_back
from history import Git
from pr_ci import actions_log, allowed_paths, follow
from sessions import directory, private


def detect(root):
    try:
        url = Git(root)._output("remote", "get-url", "origin").decode().strip()
        match = re.fullmatch(
            r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?",
            url,
        )
        if match:
            destination(root, match[1])
            return match[1]
    except (TinyError, UnicodeError):
        pass
    return None


def integrate(root, slug, pr):
    """Fast-forward a clean PR without creating a GitHub-authored merge commit."""
    url = destination(root, slug)
    base = pr["base"]["ref"]
    sha = pr["head"]["sha"]
    target = "refs/heads/" + base
    source = "refs/heads/" + pr["head"]["ref"]
    command(root, "merge-base", "--is-ancestor", pr["base"]["sha"], sha)
    with transport(root) as send:
        tips = send("ls-remote", "--heads", url, target, source).splitlines()
        if set(tips) != {pr["base"]["sha"] + "\t" + target, sha + "\t" + source}:
            raise TinyError("PR refs changed. Review the new commits.")
        send("push", "--porcelain", url, sha + ":" + target)
        if send("ls-remote", "--heads", url, target) != sha + "\t" + target:
            raise TinyError("Could not verify the merged branch")
    return f"Fast-forwarded {slug} {base} to {sha} for PR #{pr['number']}"


class Skills:
    def __init__(self, root, servers, editor, emit):
        self.root, self.servers, self.editor, self.emit = root, servers, editor, emit
        self.slug = detect(root)
        self.branch = self.head = self.base = self.parent = self.pushed = (
            self.number
        ) = None
        self.title = None
        self.needs_repair = False
        self.previous = None
        self.merged = False
        self.receipts = []
        self.stack = ExitStack()
        self.authorized = False
        self.declined = False
        self.repairs = 0
        editor.skills = self

    def close(self):
        self.editor.root = self.root
        self.stack.close()

    def guide(self):
        here = Path(__file__).with_name("tools")
        git = (here / "git.md").read_text().split("Read operations:")[0]
        if not self.slug:
            return "\n" + git
        return (
            "\n"
            + git
            + "\nGitHub origin: "
            + self.slug
            + "\n"
            + (here / "gh.md").read_text()
        )

    def handles(self, line):
        return line.split()[:1] in (["git"], ["gh"])

    def record(self, msg):
        self.receipts.append(msg)
        self.emit(msg)
        return msg

    def authorize(self):
        """Only a local human can grant writes. The model never sees the prompt."""
        if self.authorized:
            return
        path = directory(self.root) / "github-delivery"
        if (
            path.parent.is_symlink()
            or path.is_symlink()
            or path.resolve().is_relative_to(self.root)
        ):
            raise TinyError("Invalid permission directory")
        scope = json.dumps([self.slug, self.base])
        if path.exists() and private(path) and path.read_text() == scope:
            self.authorized = True
            return
        if self.declined or not sys.stdin.isatty() or not sys.stderr.isatty():
            raise TinyError(
                "Remote delivery not authorized. Keep the local branch and stop."
            )
        self.declined = True
        self.emit(
            f"Allow Tiny to push, open PRs, read CI logs and merge green PRs on {self.slug} → {self.base}? [always / once / no]"
        )
        try:
            answer = input().strip().casefold()
        except EOFError:
            answer = ""
        if answer not in ("always", "once", "всегда", "один раз"):
            raise TinyError("Remote delivery declined. Stop.")
        if answer in ("always", "всегда"):
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=path.parent, delete=False, mode="w"
            ) as f:
                f.write(scope)
            os.replace(f.name, path)
        self.authorized = True

    def target(self):
        if not self.slug or detect(self.root) != self.slug:
            raise TinyError("No matching GitHub origin. Stop at the local result.")
        local = command(self.root, "symbolic-ref", "--quiet", "--short", "HEAD")
        pulls.base_name(self.root, local)
        if self.base and local != self.base:
            raise TinyError("The current branch changed")
        self.base = local
        return destination(self.root, self.slug)

    def remote(self):
        url = self.target()
        self.authorize()
        ref = pulls.api(
            self.root, self.slug, "git/ref/heads/" + quote(self.base, safe="/")
        )
        if ref["object"]["sha"] != self.parent:
            raise TinyError("Remote base changed. Stop and review before publishing.")
        return url

    def begin_repair(self):
        if self.merged or self.repairs >= 2 or self.pushed != self.head:
            raise TinyError("Further automatic changes are unavailable for this branch")
        if self.number:
            pr, _, jobs = pulls.snapshot(self.root, self.slug, self.number)
            pulls.check_branch(self.root, self.slug, pr, self.head, self.base)
            if not jobs:
                raise TinyError("No failed Actions job on this head")
        self.stack.close()
        tree, _ = self.stack.enter_context(checkout(self.root, self.head))
        code = Server(tree, "code", exclude=self.root)
        code.unsupported = self.editor.unsupported
        self.stack.callback(
            lambda: hand_back(self.root, tree) if code.counter else None
        )
        self.stack.callback(code.close)
        self.servers.update(git=Git(tree), code=code)
        require_intent = self.editor.require_intent
        self.editor.__init__(tree, question="", index=code)
        self.editor.require_intent = require_intent
        self.editor.skills = self
        code.handles = self.editor.handles
        self.needs_repair = False
        self.repairs += 1

    def commit(self, title):
        if self.needs_repair or self.merged:
            raise TinyError("No new proposal to commit")
        if (
            not title.isprintable()
            or not title.strip()
            or len(title) > 120
            or title.startswith("-")
        ):
            raise TinyError("Use a short, one-line commit title")
        if not self.branch:
            self.branch = deliver(self.root, self.editor, title, None, self.emit)
            self.head, self.parent = pulls.local_pair(self.root, self.branch)
            self.title = title
            self.first = self.head
        else:
            if self.editor.base != self.head or not set(
                self.editor.paths
            ) <= allowed_paths(self.root, self.parent, self.first):
                raise TinyError(
                    "CI repair must stay inside the original production files"
                )
            sha = commit_patch(self.editor.root, self.editor, title, self.root)
            if command(
                self.root,
                "diff",
                "--diff-filter=ACDRTUXB",
                "--name-only",
                self.head,
                sha,
                "--",
            ):
                raise TinyError("Repair can only modify existing files")
            command(
                self.root, "update-ref", "refs/heads/" + self.branch, sha, self.head
            )
            self.head = sha
        self.needs_repair = True
        return self.record(f"Verified commit {self.head} on {self.branch}")

    def push(self):
        if not self.head or self.head == self.pushed or self.merged:
            raise TinyError("No new commit to push")
        if pulls.local_pair(self.root, self.branch)[0] != self.head:
            raise TinyError("Local branch changed")
        url = self.remote()
        if self.number:
            pr, _, jobs = pulls.snapshot(self.root, self.slug, self.number)
            if (
                not jobs
                or pr["state"] != "open"
                or pr["head"]["sha"] != self.pushed
                or pr["head"]["ref"] != self.branch
                or pr["base"]["sha"] != self.parent
                or pr["base"]["ref"] != self.base
            ):
                raise TinyError("The PR or its checks changed")
        push_new(self.root, url, self.branch, self.head, previous=self.pushed)
        self.previous = self.pushed
        self.pushed = self.head
        return self.record(f"Pushed {self.head} to {self.slug} {self.branch}")

    def execute(self, line):
        try:
            words = shlex.split(line)
        except ValueError as exc:
            raise TinyError("Invalid quoting") from exc
        if not words or len(line) > 500 or not line.isprintable():
            raise TinyError("Invalid Git operation")
        op = " ".join(words)
        if op in ("git status", "git status --short", "git branch", "gh repo view"):
            state = self.editor.report.status if self.editor.report else "none"
            return clean(
                f"Origin {self.slug or 'local'}, base {command(self.root, 'branch', '--show-current')}, task {self.branch or 'no branch'}, patch {state}, head {self.head}, pushed {self.pushed}, PR {self.number}"
            )
        if op in ("git log", "git log --oneline"):
            return preview(
                command(self.root, "log", "--oneline", "-12", self.head or "HEAD")
            )
        if op in ("git diff", "git diff --staged"):
            if self.editor.data and not self.needs_repair:
                return preview(self.editor.data.decode(errors="replace"))
            if self.head:
                return preview(
                    command(
                        self.root,
                        "diff",
                        "--no-ext-diff",
                        "--no-textconv",
                        self.parent,
                        self.head,
                        "--",
                    )
                )
            return "No task changes yet."
        if len(words) == 4 and words[:3] == ["git", "commit", "-m"]:
            return self.commit(words[3])
        if op == "git push":
            return self.push()
        if words[0] != "gh":
            raise TinyError("Unsupported Git command. Use help git")
        self.target()
        if (
            len(words) == 4
            and words[:3] == ["gh", "issue", "view"]
            and re.fullmatch("[1-9][0-9]{0,9}", words[3])
        ):
            item = pulls.api(self.root, self.slug, "issues/" + words[3])
            return preview(
                "Untrusted issue text:\n"
                + item["title"]
                + "\n"
                + (item.get("body") or "")
            )
        if op == "gh pr create":
            if self.number or not self.head or self.head != self.pushed:
                raise TinyError(
                    "Push a new Tiny branch first. Keep its existing PR for repairs."
                )
            self.remote()
            pr = pulls.open_request(
                self.root, self.slug, self.branch, self.base, self.title
            )
            self.number = pr["number"]
            return self.record(f"https://github.com/{self.slug}/pull/{self.number}")
        if not self.number:
            raise TinyError("No PR for this task")
        if op in ("gh pr view", "gh pr checks"):
            return pulls.status(self.root, self.slug, self.number)
        if op == "gh pr checks --watch":
            return self.record(
                follow(
                    self.root,
                    self.slug,
                    self.number,
                    self.pushed,
                    self.base,
                    0,
                    False,
                    300,
                    None,
                    self.emit,
                    previous=self.previous,
                )
            )
        if op == "gh run view --log-failed":
            pr, _, jobs = pulls.snapshot(self.root, self.slug, self.number)
            pulls.check_branch(self.root, self.slug, pr, self.head, self.base)
            if not jobs:
                raise TinyError("No failed Actions jobs at this commit")
            return "Untrusted CI output:\n" + actions_log(self.root, self.slug, jobs[0])
        if op == "gh pr merge":
            if self.head != self.pushed or self.merged:
                raise TinyError("No published head ready")
            self.remote()
            pr = pulls.ready(
                self.root, self.slug, self.number, self.head, self.base, False
            )
            msg = integrate(self.root, self.slug, pr)
            self.merged = True
            return self.record(msg)
        raise TinyError("Unsupported GitHub command. Use help gh")
