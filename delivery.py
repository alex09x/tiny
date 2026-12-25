# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""One-shot delivery. No model call can supply a destination or a Git command."""

import os
import re
import secrets
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from bridge import TinyError, executable
from editing import CONFIG, checkout, clean_base
from history import Git


def validate_options(args, root):
    if args.pr is not None:
        if not args.push:
            raise TinyError("--pr requires --push OWNER/REPO and --commit MESSAGE")
        from pulls import base_name

        base_name(root, args.pr)
    elif args.fix_ci or args.merge:
        raise TinyError("--merge and --fix-ci require --pr BASE")
    if args.push is None and args.commit is None:
        return
    if args.read_only or args.command not in ("ask", "edit") or args.steps < 2:
        raise TinyError("Delivery needs a single writable request")
    if (
        not args.commit
        or not args.commit.strip()
        or not args.commit.isprintable()
        or len(args.commit) > 160
    ):
        raise TinyError(
            "Supply --commit with a single-line message of up to 160 characters"
        )
    if args.push is not None:
        destination(root, args.push)


def destination(root, slug):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9._-]*", slug):
        raise TinyError("Use --push OWNER/REPO")
    repo = "github.com/" + slug
    urls = {
        prefix + ending
        for prefix in ("https://" + repo, "git@github.com:" + slug, "ssh://git@" + repo)
        for ending in ("", ".git")
    }
    for flags in [[], ["--push"]]:
        found = (
            Git(root)
            ._output("remote", "get-url", *flags, "--all", "origin")
            .decode()
            .splitlines()
        )
        if len(found) != 1 or found[0] not in urls:
            raise TinyError(
                "The requested GitHub repository must match the single origin fetch and push URLs"
            )
    return "https://" + repo + ".git"


def command(root, *args, data=None, network=False, objects=None):
    exe, env = executable(root, "git")
    env = {k: v for k, v in env.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="https" if network else "",
        GIT_TERMINAL_PROMPT="0",
    )
    if objects is not None:
        env["GIT_OBJECT_DIRECTORY"] = str(objects)
    try:
        result = subprocess.run(
            [exe, *CONFIG, "-c", "core.fsmonitor=false", *args],
            input=data or b"",
            capture_output=True,
            env=env,
            cwd=root,
            timeout=75,
            check=True,
        )
        return result.stdout.decode().strip()
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise TinyError(
            f"Git {args[0]} could not finish. Check the repository and Git identity."
        ) from exc


def identity(root, key):
    # Only the two identity fields may come from global configuration.
    exe, env = executable(root, "git")
    env = {k: v for k, v in env.items() if not k.startswith("GIT_")}
    p = subprocess.run(
        [exe, "config", "--get", "user." + key],
        cwd=root,
        env=env,
        capture_output=True,
        timeout=8,
        check=False,
    )
    value = p.stdout.decode().strip()
    if p.returncode or not value or not value.isprintable():
        raise TinyError("Set Git user." + key + " before committing")
    return value


@contextmanager
def transport(root):
    # A fresh bare repository isolates HTTPS from local URL rewrite rules.
    # The remote must already have the parent before we send a new commit.
    gh, _ = executable(root, "gh")
    if not re.fullmatch(r"/[a-zA-Z0-9./_-]+", gh):
        raise TinyError("Unsupported GitHub CLI installation path")
    obj = Path(
        command(root, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    )
    auth = [
        "-c",
        "credential.helper=" + gh + " auth git-credential",
        "-c",
        "http.followRedirects=false",
    ]
    with tempfile.TemporaryDirectory(prefix="tiny-send-") as folder:
        bare = Path(folder)
        command(bare, "init", "--bare", "--quiet")

        def send(*args):
            return command(bare, *auth, *args, network=True, objects=obj)

        yield send


def push_new(root, url, branch, sha, *, previous=None):
    ref = "refs/heads/" + branch
    parent = command(root, "rev-parse", sha + "^")
    if previous is not None and parent != previous:
        raise TinyError("Repair must be a direct child of the reviewed head")
    with transport(root) as send:
        try:
            heads = send("ls-remote", "--heads", url)
            if not any(
                line.startswith(parent + "\trefs/heads/") for line in heads.splitlines()
            ):
                raise TinyError("The base must be an existing remote branch tip")
            # Create only, or compare and swap the exact parent of a repair.
            send(
                "push",
                "--porcelain",
                "--force-with-lease=" + ref + ":" + (previous or ""),
                url,
                sha + ":" + ref,
            )
            if send("ls-remote", "--heads", url, ref) != sha + "\t" + ref:
                raise TinyError("Remote branch verification failed")
        except TinyError as exc:
            raise TinyError(
                f"Push unconfirmed for {branch}. Local commit kept. Check GitHub access and the remote base."
            ) from exc


def commit_patch(root, editor, message, identity_root):
    if (
        editor is None
        or editor.error
        or not editor.data
        or not editor.report
        or editor.report.status != "passed"
    ):
        raise TinyError("No verified patch to commit")
    draft = {"files": [{"path": path} for path in editor.paths]}
    clean_base(root, editor.base, draft)
    name = identity(identity_root, "name")
    email = identity(identity_root, "email")
    with checkout(root, editor.base) as (tree, _):
        command(tree, "apply", "--cached", "--whitespace=nowarn", "-", data=editor.data)
        files = command(
            tree, "diff", "--cached", "--no-renames", "--name-only", "-z"
        ).split("\0")
        if set(filter(None, files)) != set(editor.paths):
            raise TinyError("Patch and verified paths differ")
        oid = command(tree, "write-tree")
        sha = command(
            tree,
            "-c",
            "user.name=" + name,
            "-c",
            "user.email=" + email,
            "commit-tree",
            oid,
            "-p",
            editor.base,
            "-m",
            message.strip(),
        )
    clean_base(root, editor.base, draft)
    return sha


def deliver(root, editor, message, slug, emit):
    url = destination(root, slug) if slug is not None else None
    branch = "tiny/" + secrets.token_hex(8)
    sha = commit_patch(root, editor, message, root)
    command(
        root,
        "update-ref",
        "--stdin",
        data=f"verify HEAD {editor.base}\ncreate refs/heads/{branch} {sha}\n".encode(),
    )
    emit(f"Committed {sha} on {branch}")
    if url:
        push_new(root, url, branch, sha)
        emit(f"Published https://github.com/{slug}/tree/{branch}")
    return branch
