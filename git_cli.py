# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Host-only Git operations. The model's read catalog stays separate."""

from bridge import TinyError, clean
from delivery import command, destination, push_new, transport
from history import Git
from pulls import SHA, base_name, local_pair


def configure(sub):
    sub.add_parser("status", help="show the branch and working tree status")
    sub.add_parser("branches", help="list local and remote tracking branches")
    sub.add_parser("log", help="show the last 20 commits")
    for name, help_text in [
        (
            "fetch",
            "update one origin tracking ref without switching the local checkout",
        ),
        ("push", "publish a local tiny/ branch that does not yet exist on GitHub"),
    ]:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("repository", metavar="OWNER/REPO")
        p.add_argument("branch")


def fetch(root, url, branch):
    base_name(root, branch)
    ref = "refs/heads/" + branch
    target = "refs/remotes/origin/" + branch
    if branch == "HEAD" or command(root, "for-each-ref", "--format=%(symref)", target):
        raise TinyError("Choose a named remote branch")
    old = command(root, "for-each-ref", "--format=%(objectname)", target)
    if old and not SHA.fullmatch(old):
        raise TinyError("Ambiguous tracking ref")
    with transport(root) as send:
        line = send("ls-remote", "--heads", url, ref)
        oid, _, name = line.partition("\t")
        if name != ref or not SHA.fullmatch(oid):
            raise TinyError("Remote branch not found")
        send(
            "fetch",
            "--no-tags",
            "--no-recurse-submodules",
            "--no-write-fetch-head",
            url,
            ref,
        )
        if send("ls-remote", "--heads", url, ref) != line:
            raise TinyError("Branch changed during fetch. Retry.")
    command(root, "cat-file", "-e", oid + "^{commit}")
    if old:
        command(root, "merge-base", "--is-ancestor", old, oid)
    command(root, "update-ref", "--no-deref", target, oid, old or "0" * 40)
    return f"Fetched {target} at {oid}"


def dispatch(root, args):
    reads = {
        "status": [
            "--no-optional-locks",
            "status",
            "--short",
            "--branch",
            "--ignore-submodules=all",
        ],
        "branches": ["branch", "-avv", "--no-color"],
        "log": ["log", "-20", "--oneline", "--no-color"],
    }
    if args.action in reads:
        return clean(
            Git(root)._output(*reads[args.action]).decode(errors="replace").rstrip()
        )
    if args.read_only:
        raise TinyError("Git writes are disabled in read-only mode")
    url = destination(root, args.repository)
    if args.action == "fetch":
        return fetch(root, url, args.branch)
    if args.action == "push":
        head, _ = local_pair(root, args.branch)
        push_new(root, url, args.branch, head)
        return f"Published {args.branch} at {head}"
    raise TinyError("Unknown Git action")
