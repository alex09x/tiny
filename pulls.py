# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Explicit GitHub operations for a Tiny branch. Never exposed to the model."""

import json
import re
import subprocess
from urllib.parse import quote

from bridge import TinyError, clean, executable
from delivery import command, destination

SHA = re.compile(r"[0-9a-f]{40}")


def configure(commands):
    parser = commands.add_parser(
        "pr", help="open, inspect or merge a GitHub pull request"
    )
    modes = parser.add_subparsers(dest="action", required=True)
    for name in ("create", "status", "merge"):
        p = modes.add_parser(name)
        p.add_argument("repository", metavar="OWNER/REPO")
        if name == "create":
            p.add_argument("branch", metavar="tiny/ID")
            p.add_argument("--title", required=True)
        else:
            p.add_argument("number", type=int)
        if name != "status":
            p.add_argument("--base", required=True)
        if name == "merge":
            p.add_argument(
                "--head", required=True, help="full commit ID shown by pr status"
            )
            p.add_argument(
                "--allow-no-checks",
                action="store_true",
                help="allow a repository with no reported checks",
            )


def api(root, slug, route, method="GET", body=None):
    gh, env = executable(root, "gh")
    cmd = [
        gh,
        "api",
        "--hostname",
        "github.com",
        "--method",
        method,
        "repos/" + slug + "/" + route,
    ]
    env.update(GH_PROMPT_DISABLED="1", GH_PAGER="cat")
    if body is not None:
        cmd.extend(["--input", "-"])
    try:
        res = subprocess.run(
            cmd,
            cwd=root,
            env=env,
            input=json.dumps(body).encode() if body is not None else b"",
            capture_output=True,
            timeout=45,
            check=True,
        )
        value = json.loads(res.stdout)
        if not isinstance(value, dict):
            raise TypeError("Expected a GitHub response object")
        return value
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        raise TinyError(
            f"GitHub {method} did not confirm {route}. Check the PR on GitHub before retrying."
        ) from exc


def local_pair(root, branch):
    if not re.fullmatch(r"tiny/[0-9a-f]{16}", branch):
        raise TinyError("Use a branch printed by Tiny after --commit")
    ids = command(
        root, "rev-list", "--parents", "-1", "refs/heads/" + branch, "--"
    ).split()
    if len(ids) != 2 or not all(SHA.fullmatch(x) for x in ids):
        raise TinyError("Expected a single-parent commit on a local Tiny branch")
    return tuple(ids)


def base_name(root, name):
    if not name or name.startswith("-") or not name.isprintable():
        raise TinyError("Invalid base branch")
    command(root, "check-ref-format", "refs/heads/" + name)


def create(root, slug, branch, base, title):
    destination(root, slug)
    base_name(root, base)
    head, parent = local_pair(root, branch)
    if not title.strip() or not title.isprintable() or len(title) > 160:
        raise TinyError("Choose a one-line PR title up to 160 characters")
    for ref, expected in ((branch, head), (base, parent)):
        row = api(root, slug, "git/ref/heads/" + quote(ref, safe="/"))
        if row["object"]["sha"] != expected:
            raise TinyError(
                "The remote head or base has moved. Review the new changes first."
            )
    pr = api(
        root,
        slug,
        "pulls",
        "POST",
        {"head": branch, "base": base, "title": title.strip()},
    )
    if pr["head"]["sha"] != head or pr["base"]["sha"] != parent:
        raise TinyError("The PR opened while a branch changed. Inspect it on GitHub.")
    return f"https://github.com/{slug}/pull/{pr['number']}\nHead {head}"


def inspect_pr(root, slug, number):
    destination(root, slug)
    if number <= 0:
        raise TinyError("Use a positive PR number")
    pr = api(root, slug, f"pulls/{number}")
    head = pr["head"]["sha"]
    if not SHA.fullmatch(head):
        raise TinyError("Invalid PR head")
    states = []
    for path, key in [("check-runs", "check_runs"), ("status", "statuses")]:
        result = api(root, slug, f"commits/{head}/{path}?per_page=100")
        items = result[key]
        if result["total_count"] != len(items):
            raise TinyError("Incomplete check list. Review all checks on GitHub.")
        for item in items:
            if key == "statuses":
                state = item.get("state")
            else:
                state = (
                    item.get("conclusion")
                    if item.get("status") == "completed"
                    else "pending"
                )
            states.append(state or "unknown")
    return pr, states


def status(root, slug, number):
    pr, states = inspect_pr(root, slug, number)
    state = "merged" if pr.get("merged") else pr["state"]
    counts = (
        ", ".join(f"{states.count(s)} {s}" for s in sorted(set(states)))
        or "none reported"
    )
    last = f"Merge status · {pr.get('mergeable_state', 'unknown')}"
    if pr.get("merged"):
        last = f"Merge commit · {pr.get('merge_commit_sha') or 'unavailable'}"
    return clean(
        f"https://github.com/{slug}/pull/{number} · {state}\n"
        f"{pr['head']['ref']} → {pr['base']['ref']}\nHead {pr['head']['sha']}\n"
        f"Checks · {counts}\n{last}"
    )


def merge(root, slug, number, expected, base, allow_missing):
    if not SHA.fullmatch(expected):
        raise TinyError("Pass the full PR commit ID from pr status with --head")
    base_name(root, base)
    pr, states = inspect_pr(root, slug, number)
    if pr["state"] != "open" or pr.get("draft") is not False or pr.get("merged"):
        raise TinyError("PR is closed, merged or a draft")
    for side in ("head", "base"):
        if (pr[side].get("repo") or {}).get(
            "full_name", ""
        ).casefold() != slug.casefold():
            raise TinyError("Both branches must belong to the requested repository")
    if pr["head"]["sha"] != expected or pr["base"]["ref"] != base:
        raise TinyError("PR head or target changed. Review it again.")
    if local_pair(root, pr["head"]["ref"]) != (expected, pr["base"]["sha"]):
        raise TinyError("The local branch or remote base has changed")
    if not states and not allow_missing:
        raise TinyError(
            "No checks reported. Use --allow-no-checks only if none are expected."
        )
    if any(state != "success" for state in states):
        raise TinyError("Not all checks succeeded")
    if pr.get("mergeable") is not True or pr.get("mergeable_state") != "clean":
        raise TinyError(
            "GitHub has not confirmed a clean merge. Check reviews and conflicts."
        )
    result = api(
        root,
        slug,
        f"pulls/{number}/merge",
        "PUT",
        {"sha": expected, "merge_method": "merge"},
    )
    if not result.get("merged") or not SHA.fullmatch(result.get("sha") or ""):
        raise TinyError("GitHub did not confirm the merge")
    return f"Merged {slug}#{number} into {base} at {result['sha']}"


def dispatch(root, args):
    slug = args.repository
    if args.action == "status":
        return status(root, slug, args.number)
    if args.read_only:
        raise TinyError("PR writes are disabled in read-only mode")
    if args.action == "create":
        return create(root, slug, args.branch, args.base, args.title)
    if args.action == "merge":
        return merge(
            root, slug, args.number, args.head, args.base, args.allow_no_checks
        )
    raise TinyError("Unknown PR command")
