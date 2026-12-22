# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Fixed, read-only Git history operations and local KYB Journal capture."""

import json
import os
import re
import subprocess
import time

from bridge import TinyError, executable, preview, tool_input
from timing import trace_time


class Git:
    def __init__(self, root):
        self.root = root

    def check(self):
        executable(self.root, "git")

    def read(self, *args):
        return preview(self._output(*args).decode(errors="replace").strip())

    def _output(self, *args):
        exe, env = executable(self.root, "git")
        env = {k: v for k, v in env.items() if not k.startswith("GIT_")}
        env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_OPTIONAL_LOCKS="0",
            GIT_NO_LAZY_FETCH="1",
            GIT_NO_REPLACE_OBJECTS="1",
            GIT_ALLOW_PROTOCOL="",
            GIT_TERMINAL_PROMPT="0",
        )
        start = time.monotonic()
        try:
            p = subprocess.run(
                [
                    exe,
                    "--no-pager",
                    "--literal-pathspecs",
                    "-c",
                    "core.fsmonitor=false",
                    "-c",
                    "log.showSignature=false",
                    *args,
                ],
                cwd=self.root,
                env=env,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                check=True,
                timeout=10,
            )
            return p.stdout
        except (OSError, subprocess.SubprocessError):
            raise TinyError(
                "Cannot read committed history here. Check path, revision and line."
            ) from None
        finally:
            trace_time("git_worktree" if "worktree" in args else "git", start)

    def tracked(self):
        names = (
            self._output("ls-files", "--cached", "-z", "--")
            .decode(errors="replace")
            .split("\0")
        )
        return [
            p
            for p in names
            if p
            and p.isprintable()
            and not any(part.startswith((".", "-")) for part in p.split("/"))
        ]

    def resolve_file(self, name):
        names = self.tracked()
        if name in names:
            return name
        matches = [p for p in names if p.endswith("/" + name)]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise TinyError("Ambiguous file. Choose one: " + ", ".join(matches[:6]))
        raise TinyError("Not a tracked file. Try paths with a filename fragment.")

    def revision(self, value):
        if not re.fullmatch(r"(?:[a-fA-F0-9]{7,64}|HEAD(?:~[0-9]{1,4})?)", value):
            raise TinyError("Use a commit hash, HEAD or HEAD~N")
        commit = self.read("rev-parse", "--verify", value + "^{commit}")
        self.read("merge-base", "--is-ancestor", commit, "HEAD")
        return commit

    def call(self, action, args):
        _, p = tool_input(self.root, "git", action, args)
        if action == "paths":
            terms = p["query"].lower().split()
            names = [s for s in self.tracked() if any(t in s.lower() for t in terms)]
            names.sort(
                key=lambda s: (
                    not any(t in s.rsplit("/", 1)[-1].lower() for t in terms),
                    len(s),
                    s,
                )
            )
            return preview("\n".join(names[:32]) or "No matching tracked file")
        path = p.get("path")
        if action == "history":
            return self.read(
                "log", "-n", "12", "--format=%h %cs %s", "HEAD", "--", path
            )
        if action == "blame":
            return self.read(
                "blame",
                "-s",
                "--abbrev=12",
                "-L",
                f"{p['line']},+1",
                "HEAD",
                "--",
                path,
            )
        rev = self.revision(p["revision"])
        opts = [
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--no-renames",
            "--ignore-submodules=all",
        ]
        if action == "show":
            return self.read("show", "--format=%H %cs %s", "--stat", *opts, rev, "--")
        return self.read("diff", *opts, rev, "HEAD", "--", path)

    def close(self):
        pass


class JournalWriter:
    """Stage a note for one question; a failed turn never writes the note."""

    def __init__(self, root, mode):
        if mode not in ("note", "answer", "off"):
            raise TinyError("Choose a valid journal mode: note, answer or off")
        self.root = root
        self.mode = mode
        self.note = None

    def stage(self, args):
        if self.mode != "note" or set(args) != {"action", "text"}:
            raise TinyError("Journal notes are disabled or invalid")
        text = args["text"]
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 700:
            raise TinyError("Use a note of 1 to 700 characters")
        self.note = text.strip()
        return "Staged one local project note. It will be recorded after the answer."

    def commit(self, ident, question, answer):
        if self.mode == "off" or (self.mode == "note" and not self.note):
            return False
        if self.mode == "note":
            question = "Tiny project note"
            answer = self.note
        at = int(time.time())
        events = [
            {
                "agent": "tiny",
                "type": kind,
                "session": "tiny-" + ident,
                "at": at,
                "data": {kind: value},
            }
            for kind, value in [("prompt", question), ("reply", answer)]
        ]
        exe, env = executable(self.root, "kyb")
        try:
            subprocess.run(
                [exe, "journal", "import"],
                cwd=self.root,
                env=env,
                check=True,
                timeout=20,
                input="".join(
                    json.dumps(row, ensure_ascii=False) + "\n" for row in events
                ).encode(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            raise TinyError(
                "Check the local journal. The write was not confirmed."
            ) from None
        return True
