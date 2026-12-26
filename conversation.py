# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""The CLI uses one conversation path. Only the host grants access to checks."""

import os
import sys

from agent import Proxy, ask, supported
from bridge import TinyError, clean
from editing import Proposals
from history import Git, JournalWriter
from sessions import Session


def converse(args, root, servers):
    interactive = args.command is None
    pipe = args.command == "edit"
    if args.model is not None and not supported(args.model):
        raise TinyError("Use a model from tiny models")
    if pipe and args.read_only:
        raise TinyError("Cannot use edit with --read-only")
    if sum((args.latest, args.resume is not None, args.no_save)) > 1:
        raise TinyError("Choose only one of --continue, --resume and --no-save")
    session = Session(
        root, resume=args.resume, latest=args.latest, save=not args.no_save
    )
    if pipe and args.no_save and os.getenv("TINY_VERIFIED_CASE"):
        from benchmarks.verified.checks import VerifiedProxy

        proxy = VerifiedProxy(args.model)
    else:
        proxy = Proxy(args.model)

    def emit(s):
        print(clean(s), file=sys.stderr)

    def label():
        emit(
            f"Session {session.id if session.save else 'temporary'} · {len(session.pairs)} prior answers · {proxy.model}"
        )

    label()
    while True:
        if not interactive:
            question = args.question
        else:
            try:
                question = input("tiny › " if sys.stdin.isatty() else "").strip()
            except EOFError:
                return
            except KeyboardInterrupt:
                emit("Cancelled")
                continue
            if question in ("/quit", "/exit"):
                return
            if question == "/new":
                session = Session(root, save=not args.no_save)
                label()
                continue
            if not question:
                continue
        try:
            turn(args, root, servers, session, proxy, question, emit)
        except (TinyError, KeyboardInterrupt, OSError, ValueError) as exc:
            if not interactive:
                raise
            for server in servers.values():
                server.close()
            emit(
                "  ! "
                + (str(exc) if isinstance(exc, TinyError) else type(exc).__name__)
            )
        if not interactive:
            return


def turn(args, root, servers, session, proxy, question, emit):
    pipe = args.command == "edit"
    writable = not args.read_only and args.steps > 1
    if pipe and not writable:
        raise TinyError("Edits need at least two turns")
    editor = None
    if writable:
        editor = Proposals(
            root, test_name=args.test, question=question, index=servers.get("code")
        )
        editor.require_intent = True
        if pipe and args.no_save and os.getenv("TINY_BENCH_FIX") == "1":
            editor.proof.required = True
        if pipe and args.no_save and os.getenv("TINY_VERIFIED_CASE"):
            from functools import partial

            from benchmarks.verified.checks import visible

            editor.benchmark_check = partial(visible, required=[], baselines={})
            editor.proof.required = True
    skills = None
    if (
        editor
        and not pipe
        and not getattr(args, "commit", None)
        and isinstance(servers.get("git"), Git)
    ):
        from repo_skills import Skills

        servers = dict(servers)
        skills = Skills(root, servers, editor, emit)
    writer = JournalWriter(
        root, "off" if args.no_save or args.read_only or pipe else args.journal
    )
    history = session.history()
    if len(history) < 2 * len(session.pairs):
        emit(f"  Using the most recent {len(history) // 2} conversation pairs")
    try:
        answer = ask(
            servers,
            proxy,
            question,
            14
            if skills
            and skills.slug
            and args.steps == 6
            and not getattr(args, "explicit_steps", False)
            else args.steps,
            emit,
            history=history,
            extra=args.extra_steps,
            trace=args.trace,
            writer=writer,
            live=args.live or sys.stderr.isatty(),
            breakdown=args.tokens,
            propose=editor,
            patch_output=pipe,
        )
    finally:
        if skills:
            skills.close()
        note = editor.output(emit, save=not args.no_save, pipe=pipe) if editor else ""
        if skills and skills.receipts:
            note += "\n" + "\n".join(skills.receipts)
        if (note or pipe) and sys.stderr.isatty() and sys.stdout.isatty():
            print("\a", end="", file=sys.stderr, flush=True)
    if pipe:
        emit(answer)
    else:
        print(answer, flush=True)
    session.append(question, answer + note)
    try:
        if writer.commit(session.id, question, answer):
            emit(f"  KYB Journal · tiny-{session.id} · {writer.mode}")
    except TinyError as exc:
        emit(f"  ! {exc}")
    if args.command and editor and not note and editor.error:
        raise TinyError("Proposal rejected: " + editor.error)
    if pipe and not note:
        raise TinyError("No edits proposed")
    if args.command and editor and editor.report and editor.report.status != "passed":
        raise SystemExit(2 if editor.report.status == "unverified" else 1)
    if getattr(args, "commit", None) is not None:
        from delivery import deliver

        branch = deliver(root, editor, args.commit, args.push, emit)
        if args.pr:
            from pr_ci import after_push

            after_push(root, branch, args, emit)
