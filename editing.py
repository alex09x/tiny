# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Run each editing request inside an isolated detached worktree."""

import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from bridge import Server, TinyError, clean
from edit_checks import Result, relative, touched_tests, verify
from edit_flow import apply, call, diff, prepared
from edit_ops import Rejected, confined, proposal
from history import Git
from sessions import directory

CONFIG = ("-c", f"core.hooksPath={os.devnull}", "-c", "submodule.recurse=false")


@contextmanager
def checkout(root, base=None):
    repo = Git(root)
    base = (
        base or repo._output("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    )
    with tempfile.TemporaryDirectory(prefix="tiny-edit-") as tmp:
        tree = Path(tmp).resolve() / "tree"
        if tree.is_relative_to(root):
            raise TinyError("The temporary worktree must be outside the project")
        try:
            repo._output(
                *CONFIG, "worktree", "add", "--quiet", "--detach", str(tree), base
            )
            if (
                not (tree / ".git").is_file()
                or tree.is_symlink()
                or Path(
                    Git(tree)._output("rev-parse", "--show-toplevel").decode().strip()
                ).resolve()
                != tree
            ):
                raise TinyError("Cannot confirm isolated checkout")
            yield tree, base
        finally:
            if (tree / ".git").is_file():
                try:
                    repo._output(*CONFIG, "worktree", "remove", "--force", str(tree))
                except TinyError as e:
                    raise TinyError(
                        f"Unable to unregister temporary worktree {tree}"
                    ) from e


def clean_base(root, base, draft):
    """Refuse to propose against a different version than the user is reading."""
    git = Git(root)
    if git._output("rev-parse", "HEAD").decode().strip() != base:
        raise Rejected("HEAD changed. Start a new question.")
    names = {x["path"] for x in draft["files"]}
    names.update(x["to"] for x in draft["files"] if x.get("to"))
    for name in sorted(names):
        confined(root, name)
    if git._output(
        *CONFIG,
        "status",
        "--porcelain",
        "-z",
        "--ignored",
        "--untracked-files=all",
        "--",
        *sorted(names),
    ):
        raise Rejected(
            "Touched path has local changes or already exists. Refusing a patch against HEAD: "
            + ", ".join(sorted(names))
        )


def verify_patch(root, base, code, changes, test_name, emit):
    tests = touched_tests(code.root, changes)
    if tests:
        return Result("unverified", "Existing test changed: " + ", ".join(tests))
    report = verify(code, changes, test_name)
    if not report.retryable:
        return report
    emit("  Comparing failed checks with unchanged HEAD")
    with checkout(root, base) as (tree, _):
        control = Server(tree, "code")
        try:
            return relative(report, verify(control, changes, test_name))
        finally:
            control.close()


class Proposals:
    """A turn-scoped tool. Each call describes a complete patch against the same HEAD."""

    def __init__(self, root, *, test_name=None):
        self.root = root
        self.handles = {}
        self.summary = ""
        self.test_name = test_name
        self.base = None
        self.data = None
        self.report = None
        self.paths = []
        self.seen = set()
        self.error = None
        self.closed = False

    def __call__(self, text, emit):
        if self.closed:
            return "No further change accepted. Report the last host result."
        try:
            plan = proposal(text)
            description = plan.pop("summary", "")
            key = json.dumps(plan, sort_keys=True)
            if key in self.seen:
                self.closed = True
                return (
                    "Unchanged proposal skipped. Stop and report the previous result."
                )
            self.seen.add(key)
            if self.base is None:
                self.base = (
                    Git(self.root)
                    ._output("rev-parse", "--verify", "HEAD^{commit}")
                    .decode()
                    .strip()
                )
            with checkout(self.root, self.base) as (tree, _):
                code = Server(tree, "code")
                try:
                    self.evaluate(code, plan, emit)
                finally:
                    code.close()
        except (TinyError, OSError, ValueError, KeyError, TypeError) as exc:
            self.error = (
                clean(str(exc))[:700]
                if isinstance(exc, TinyError)
                else type(exc).__name__
            )
            emit(f"  Proposal rejected · {self.error}")
            if not isinstance(exc, Rejected):
                self.closed = True
            return (
                "Rejected. "
                + self.error
                + (" Stop." if self.closed else " Correct the full proposal.")
            )
        self.error = None
        self.summary = clean(description).strip()
        self.closed = not self.report.retryable
        return self.status() + (
            "\nCorrect the full proposal against HEAD."
            if not self.closed
            else "\nStop editing and summarize."
        )

    def evaluate(self, code, plan, emit):
        draft = prepared(code, plan, handles=self.handles)
        clean_base(self.root, self.base, draft)
        written = apply(code, draft)
        changes = written["changes"]
        paths = written["touched"]
        report = verify_patch(self.root, self.base, code, changes, self.test_name, emit)
        data = diff(code.root, written)
        clean_base(self.root, self.base, draft)
        self.paths, self.report, self.data = paths, report, data
        if report.retryable:
            emit("  Repair requested · " + report.detail)
            call(code, "rollback", {"checkpoint": written["checkpoint"]})

    def status(self):
        return (
            f"Patch against {self.base[:12]} · "
            + ", ".join(self.paths)
            + f"\n  Tests · {self.report.status} · {self.report.detail}"
        )

    def output(self, emit, *, save, pipe):
        if self.data is None:
            return ""
        status = self.status()
        if save:
            path = save_patch(self.root, self.base, self.data)
            emit("Saved patch " + path)
        if pipe or not save:
            if sys.stdout.isatty():
                print(clean(self.data.decode("utf-8")), end="")
            else:
                sys.stdout.buffer.write(self.data)
                sys.stdout.buffer.flush()
        emit(status + "\n  Original checkout unchanged.")
        return f"\n[Tiny: {self.report.status}, proposed only, HEAD {self.base[:12]}: {', '.join(self.paths)}]"


def save_patch(root, base, diff):
    folder = directory(root) / "patches"
    if folder.resolve().is_relative_to(root):
        raise TinyError("Patch storage must be outside the project")
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.parent.is_symlink():
        raise TinyError("Refusing a linked patch directory")
    with tempfile.NamedTemporaryFile(
        dir=folder, prefix=base[:12] + "-", suffix=".patch", delete=False
    ) as f:
        f.write(diff)
    return f.name
