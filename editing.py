# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Run each editing request inside an isolated detached worktree."""

import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path

from bridge import Server, TinyError, clean, executable
from edit_analysis import analysis
from edit_checks import (
    Result,
    awaited,
    relative,
    requested,
    touched_tests,
    verify,
)
from edit_flow import apply, call, diff, prepared
from edit_ops import Rejected, confined, proposal
from history import Git
from regression import Proof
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


@contextmanager
def isolated(root, base):
    """The code server of a disposable checkout. No copy stays, here or on a node."""
    code = None
    try:
        with checkout(root, base) as (tree, _):
            code = Server(tree, "code", exclude=root)
            try:
                yield code
            finally:
                code.close()
    finally:
        # The nodes hold no copy for a server that sent no request.
        if code and code.counter:
            hand_back(root, tree)


def hand_back(root, tree):
    """Free the node copy of a removed checkout. One Rust build in it takes gigabytes."""
    with suppress(TinyError, OSError):
        exe, env = executable(root, "prod-code")
        # Nobody waits for this. A lost copy only stays until the node needs the space.
        subprocess.Popen(
            [exe, "drop", "--path", str(tree), "--wait", "60"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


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


def run_named(code, changes, name, source, emit):
    emit(f"  Running the tests named {name}")
    report = verify(code, changes, name)
    return replace(report, detail=f"{report.detail}\nOnly {name}, {source}")


def verify_patch(
    root,
    base,
    code,
    changes,
    test_name,
    emit,
    question="",
    suggested=None,
    *,
    index=None,
):
    tests = touched_tests(code.root, changes)
    if tests:
        return Result("unverified", "Existing test changed: " + ", ".join(tests))
    if test_name:
        return verify(code, changes, test_name)
    # A test that the request names has to pass, even if it already fails on HEAD.
    # Narrow checks can pass without it, so it runs first.
    name = requested(code, question, index=index)
    named = name and run_named(code, changes, name, "named in the request", emit)
    if named and named.status == "failed":
        return named
    report = verify(code, changes)
    if report.empty:
        if not named and suggested:
            named = run_named(code, changes, suggested, "chosen by the model", emit)
        return named or report
    if report.retryable and not awaited(report, f"{question} {suggested}"):
        emit("  Comparing failed checks with unchanged HEAD")
        with isolated(root, base) as control:
            control.unsupported = code.unsupported
            report = relative(report, verify(control, changes))
    if not named:
        return report
    # The weaker result decides, so its detail comes first.
    if report.status == "passed":
        named, report = report, named
    return replace(report, detail=f"{report.detail}\n{named.detail}")


class Proposals:
    """A turn-scoped tool. Each call describes a complete patch against the same HEAD."""

    def __init__(self, root, *, test_name=None, question="", index=None):
        self.root = root
        self.index = index
        self.benchmark_check = None
        self.proof = Proof()
        self.require_intent = False
        self.stop = None
        self.attempts = 0
        self.unsupported = index.unsupported if isinstance(index, Server) else set()
        self.handles = {}
        self.summary = ""
        self.test_name = test_name
        self.question = question
        self.suggested = None
        self.base = None
        self.data = None
        self.report = None
        self.paths = []
        self.seen = set()
        self.error = None
        self.closed = False

    @property
    def open(self):
        """Whether a rejected or failed proposal waits for its correction."""
        return (
            not self.closed
            and self.stop != "verified"
            and bool(self.error or self.report)
        )

    def __call__(self, text, emit):
        if getattr(self, "skills", None) and self.skills.needs_repair:
            try:
                self.skills.begin_repair()
            except TinyError as exc:
                return "No change. " + str(exc)
        if self.closed:
            return "No further change accepted. Report the last host result."
        try:
            plan = proposal(text)
            description = plan.pop("summary", "")
            intent = plan.pop("intent", None)
            missing = self.require_intent and not intent
            if missing and not (self.proof.required or self.benchmark_check):
                raise Rejected(
                    "Choose intent=fix with repro for a bug, or intent=change for a feature."
                )
            self.proof.select(
                intent, plan.pop("repro", None), bool(self.benchmark_check)
            )
            self.attempts += 1
            key = json.dumps(plan, sort_keys=True) + repr(self.proof.current)
            if self.stop == "verified" and key in self.seen:
                self.closed = True
                return (
                    self.status()
                    + "\nRepeated revision skipped. Keep the last verified patch."
                )
            if self.stop == "verified":
                self.report = self.data = None
            self.stop = None
            if key in self.seen:
                if guidance := self.proof.redirect_repeat(self.report):
                    emit("  Repeated fix · skipped without running checks")
                    return guidance
                self.closed = True
                self.stop = "unchanged"
                return (
                    "Unchanged proposal skipped. Stop and report the previous result."
                )
            self.seen.add(key)
            self.suggested = plan.pop("test", None)
            if self.base is None:
                self.base = (
                    Git(self.root)
                    ._output("rev-parse", "--verify", "HEAD^{commit}")
                    .decode()
                    .strip()
                )
            with isolated(self.root, self.base) as code:
                code.unsupported = self.unsupported
                self.evaluate(code, plan, emit)
        except (TinyError, OSError, ValueError, KeyError, TypeError) as exc:
            if self.stop == "verified":
                return "Revision rejected. Previous verified patch retained."
            self.error = (
                clean(str(exc))[:700]
                if isinstance(exc, TinyError)
                else type(exc).__name__
            )
            emit(f"  Proposal rejected · {self.error}")
            if not isinstance(exc, Rejected):
                self.closed = True
                self.stop = "blocked"
            return (
                "Rejected. "
                + self.error
                + (" Stop." if self.closed else " Correct the full proposal.")
            )
        self.error = None
        self.summary = clean(description).strip()
        self.closed = not self.report.retryable
        if self.closed:
            self.stop = "verified" if self.report.status == "passed" else "blocked"
        skills = getattr(self, "skills", None)
        if self.proof.required and self.stop == "verified":
            self.closed = False
            return self.proof.review(
                self.status(), bool(self.summary and not (skills and skills.slug))
            )
        if skills and skills.slug and self.report.status == "passed":
            return (
                self.status()
                + "\nReady. Use git and gh via run according to the user's request."
            )
        return self.status() + (
            "\nRead the failure and correct the full proposal against HEAD. If verification is unavailable, give a concrete related test in test. Never change a locked regression."
            if not self.closed
            else "\nStop editing and summarize."
        )

    def evaluate(self, code, plan, emit):
        draft = prepared(code, plan, handles=self.handles)
        clean_base(self.root, self.base, draft)
        if self.proof.required and self.proof.locked is None:
            with isolated(self.root, self.base) as control:
                control.unsupported = code.unsupported
                self.proof.establish(control, bool(self.benchmark_check), emit)
        written = apply(code, draft)
        changes, paths = written["changes"], written["touched"]
        data = diff(code.root, written)
        if self.proof.required:
            report = self.proof.verify_candidate(
                code,
                data,
                paths,
                bool(self.benchmark_check),
                emit,
                lambda: self.project_checks(code, changes, data, emit),
            )
        else:
            report = self.project_checks(code, changes, data, emit)
        if diff(code.root, written) != data:
            raise Rejected("Patch changed during checks")
        clean_base(self.root, self.base, draft)
        self.paths, self.report, self.data = paths, report, data
        if report.retryable:
            emit("  Repair requested · " + report.detail)
            call(code, "rollback", {"checkpoint": written["checkpoint"]})

    def project_checks(self, code, changes, data, emit):
        suggested = self.proof.project_selector(self.suggested)
        with analysis(code, changes) as analyzed:
            analyzed(wait=False)
            if self.benchmark_check:
                if touched_tests(code.root, changes):
                    report = Result("unverified", "Existing test changed")
                else:
                    selector = self.test_name or suggested
                    report = self.benchmark_check(code, changes, data, selector)
            else:
                report = verify_patch(
                    self.root,
                    self.base,
                    code,
                    changes,
                    self.test_name,
                    emit,
                    self.question,
                    suggested,
                    index=self.index,
                )
            if not analyzed():
                report = replace(
                    report, detail=report.detail + " · no analyzer verdict"
                )
        return report

    def status(self):
        return (
            f"Patch against {self.base[:12]} · "
            + ", ".join(self.paths)
            + f"\n  Tests · {self.report.status} · {self.report.detail}"
        )

    def output(self, emit, *, save, pipe):
        if self.proof.required:
            outcome = self.stop or ("incomplete" if self.error else "budget")
            emit(
                f"  Fix result · {outcome} · {self.proof.state} · {self.attempts} attempts"
            )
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
        skills = getattr(self, "skills", None)
        if skills and skills.head and skills.needs_repair:
            return f"\n[Tiny: checks {self.report.status}, commit {skills.head} on {skills.branch}]"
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
