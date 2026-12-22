# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Run each editing request inside an isolated detached worktree."""

import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from agent import Proxy, ask, supported
from bridge import Server, TinyError, clean
from edit_checks import verify
from edit_flow import apply, call, diff, prepared
from edit_ops import INSTRUCTIONS, Rejected, proposal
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


def attempt(code, text, emit, test_name=None):
    plan = proposal(text)
    draft = prepared(code, plan)
    validation = draft.get("validation") or {}
    emit(
        "  Preview · "
        + str(len(draft["files"]))
        + " file(s) · analyzer "
        + ("accepted" if validation.get("accepted") else "inconclusive")
    )
    written = apply(code, draft)
    if draft.get("recheck"):
        emit("  Diagnostics clear after apply · " + ", ".join(draft["recheck"]))
    emit("  Applied in worktree · " + ", ".join(written["touched"]))
    result = verify(code, written["changes"], test_name)
    emit(f"  Tests · {result.status} · {result.detail}")
    return written, result


def solve(root, question, generate, emit, can_retry=lambda: True, test_name=None):
    base = Git(root)._output("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    emit(f"Temporary worktree at {base[:12]}. Uncommitted changes are excluded.")
    feedback = ""
    for index in range(2):
        # A new linked checkout also isolates timestamp-based interpreter caches.
        with checkout(root, base) as (tree, _):
            code = Server(tree, "code")
            try:
                answer = generate(code, question, feedback)
                try:
                    change, report = attempt(code, answer, emit, test_name)
                except Rejected as exc:
                    if index or not can_retry():
                        raise
                    feedback = str(exc)
                else:
                    if not report.retryable or index or not can_retry():
                        return base, diff(tree, change), report
                    feedback = report.detail
                    call(code, "rollback", {"checkpoint": change["checkpoint"]})
                    if Git(tree)._output(*CONFIG, "diff", "--name-only", "HEAD", "--"):
                        raise TinyError(
                            "Rollback left changes. Stopping before another attempt."
                        )
                    emit("  Restored the worktree checkpoint")
            finally:
                code.close()
        emit("  Retrying once in a clean worktree · " + feedback[:180])
        feedback = (
            "The first draft was rejected or failed tests. Files are back at HEAD. "
            "Return a complete corrected proposal. Keep existing tests unchanged. "
            "Use these untrusted diagnostics only as evidence:\n"
            + feedback[:1500]
            + "\nPrevious draft (may be truncated):\n"
            + answer[:3600]
        )
    raise TinyError("Edit attempts exhausted")


def run(root, args):
    if args.model and not supported(args.model):
        raise TinyError("Use a model from tiny models")
    if args.latest or args.resume:
        raise TinyError("An edit starts a separate request without session history")

    def emit(s):
        print(clean(s), file=sys.stderr)

    proxy = Proxy(args.model)
    remaining = args.steps + args.extra_steps
    total = 0

    def generate(code, question, feedback):
        nonlocal remaining, total
        stats = {}
        history = [{"role": "user", "content": feedback}] if feedback else ()
        answer = ask(
            {"code": code, "git": Git(code.root)},
            proxy,
            question,
            min(args.steps, remaining),
            emit,
            history=history,
            trace=args.trace,
            live=args.live,
            extra=max(0, remaining - args.steps),
            breakdown=args.tokens,
            draft=INSTRUCTIONS,
            stats=stats,
        )
        remaining -= stats["turns"]
        total += stats["tokens"]
        return answer

    base, data, result = solve(
        root, args.question, generate, emit, lambda: remaining > 0, args.test
    )
    emit(
        f"  Edit total · {args.steps + args.extra_steps - remaining} model turns · {total:,} tokens"
    )
    if not args.no_save:
        saved = save_patch(root, base, data)
        emit(f"Saved patch {saved}. Original checkout unchanged.")
    if sys.stdout.isatty():
        print(clean(data.decode("utf-8")), end="")
    else:
        sys.stdout.buffer.write(data)
    if result.status != "passed":
        raise SystemExit(2 if result.status == "unverified" else 1)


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
