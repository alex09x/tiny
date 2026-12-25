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
    for name in ("create", "status", "merge", "wait", "logs", "fix", "diff"):
        p = modes.add_parser(name)
        p.add_argument("repository", metavar="OWNER/REPO")
        if name == "create":
            p.add_argument("branch", metavar="tiny/ID")
            p.add_argument("--title", required=True)
        else:
            p.add_argument("number", type=int)
        if name in ("create", "merge", "fix"):
            p.add_argument("--base", required=True)
        if name in ("merge", "fix"):
            p.add_argument(
                "--head", required=True, help="full commit ID shown by pr status"
            )
        if name in ("wait", "fix"):
            p.add_argument(
                "--timeout", type=int, default=900, help="CI wait budget in seconds"
            )
        if name == "fix":
            p.add_argument("--attempts", type=int, choices=range(1, 4), default=1)
            p.add_argument(
                "--merge",
                dest="merge_repair",
                action="store_true",
                help="merge only after CI succeeds",
            )
        if name == "merge":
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


def open_request(root, slug, branch, base, title):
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
    return pr


def create(root, slug, branch, base, title):
    pr = open_request(root, slug, branch, base, title)
    return f"https://github.com/{slug}/pull/{pr['number']}\nHead {pr['head']['sha']}"


def snapshot(root, slug, number):
    destination(root, slug)
    if number <= 0:
        raise TinyError("Use a positive PR number")
    pr = api(root, slug, f"pulls/{number}")
    head = pr["head"]["sha"]
    if not SHA.fullmatch(head):
        raise TinyError("Invalid PR head")
    states = []
    failed = []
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
            if (
                key == "check_runs"
                and state == "failure"
                and (item.get("app") or {}).get("slug") == "github-actions"
                and item.get("head_sha") == head
            ):
                failed.append(item)
    return pr, states, failed


def inspect_pr(root, slug, number):
    pr, states, _ = snapshot(root, slug, number)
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


def check_branch(root, slug, pr, expected, base):
    if not SHA.fullmatch(expected):
        raise TinyError("Pass the full PR commit ID from pr status with --head")
    base_name(root, base)
    if pr["state"] != "open" or pr.get("draft") is not False or pr.get("merged"):
        raise TinyError("PR is closed, merged or a draft")
    for side in ("head", "base"):
        if (pr[side].get("repo") or {}).get(
            "full_name", ""
        ).casefold() != slug.casefold():
            raise TinyError("Both branches must belong to the requested repository")
    if pr["head"]["sha"] != expected or pr["base"]["ref"] != base:
        raise TinyError("PR head or target changed. Review it again.")
    tip, parent = local_pair(root, pr["head"]["ref"])
    count = pr.get("commits", 1)
    if type(count) is not int or count < 1 or count > 100:
        raise TinyError("Expected a short linear Tiny branch")
    if count > 1:
        parent = command(root, "rev-parse", expected + "~" + str(count))
        if command(root, "rev-list", "--merges", parent + ".." + expected):
            raise TinyError("Merge commits on the Tiny branch require manual review")
    if (tip, parent) != (expected, pr["base"]["sha"]):
        raise TinyError("The local branch or remote base has changed")


def ready(root, slug, number, expected, base, allow_missing):
    pr, states = inspect_pr(root, slug, number)
    check_branch(root, slug, pr, expected, base)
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
    return pr


def merge(root, slug, number, expected, base, allow_missing):
    pr = ready(root, slug, number, expected, base, allow_missing)
    if pr["base"]["repo"].get("private") is False:
        from repo_skills import integrate

        return integrate(root, slug, pr)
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
    if args.action == "diff":
        pr, _ = inspect_pr(root, slug, args.number)
        base, head = pr["base"]["sha"], pr["head"]["sha"]
        if not SHA.fullmatch(base) or not SHA.fullmatch(head):
            raise TinyError("Invalid PR revision")
        return clean(
            command(
                root,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                base + "..." + head,
                "--",
            )
        )
    if args.action in ("logs", "wait", "fix"):
        from pr_ci import dispatch_ci

        return dispatch_ci(root, args)
    if args.read_only:
        raise TinyError("PR writes are disabled in read-only mode")
    if args.action == "create":
        return create(root, slug, args.branch, args.base, args.title)
    if args.action == "merge":
        return merge(
            root, slug, args.number, args.head, args.base, args.allow_no_checks
        )
    raise TinyError("Unknown PR command")
