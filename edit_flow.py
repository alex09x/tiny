# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""The only write boundary in Tiny. The model cannot supply a workflow plan."""

import hashlib
import re

from bridge import TinyError, tool_input
from edit_ops import Rejected, confined
from history import Git


def call(code, action, args, *, seconds=24):
    code.start()
    if "code_workflow" not in code.names:
        raise TinyError("tiny edit requires prod-code 0.7.1 or later")
    request = {
        "structured": True,
        "max_bytes": 65536,
        "timeout_ms": seconds * 1000,
        "steps": [{"id": "tiny", "tool": action, "args": args}],
    }
    if action in {"apply", "rollback", "verify_changed"}:
        request["apply"] = True
    reply = code.request(
        "tools/call",
        {"name": "code_workflow", "arguments": request},
        timeout=max(45, seconds + 5),
    )
    result = reply.get("structuredContent") or {}
    steps = result.get("steps") or []
    if result.get("truncated") or len(steps) != 1:
        raise TinyError(
            f"Incomplete {action} response. Check the installed prod-code version."
        )
    step = steps[0]
    value = step.get("value")
    if action == "verify_changed" and isinstance(value, dict) and value.get("results"):
        return value
    if (
        result.get("status") != "complete"
        or step.get("status") != "ok"
        or not isinstance(value, dict)
    ):
        err = Rejected if action == "preview" else TinyError
        raise err(f"{action}: " + str(step.get("error", "no confirmed result"))[:450])
    return value


def grab(code, args):
    params = {k: v for k, v in args.items() if k != "detail"}
    path = tool_input(code.root, "code", "read", params)[1]["path"]
    if "start" not in params or "end" not in params:
        raise TinyError("Use grab FILE START:END")
    target = {
        "path": path,
        "range": {"start_line": params["start"], "end_line": params["end"]},
    }
    snapshot = digest(confined(code.root, path))
    data = call(code, "read", target)
    if (
        data.get("path") != path
        or not data.get("handle")
        or len(data.get("text", "")) > 4800
    ):
        raise TinyError("No complete handle. Choose a smaller range")
    code.handles[data["handle"]] = (target, snapshot, data["text"])
    return f"Handle {data['handle']}\n{data['text']}"


def rebind(code, edit, handles):
    if "handle" not in edit:
        return edit
    saved = handles.get(edit["handle"])
    if saved is None:
        raise Rejected("Use grab again in this question")
    target, snapshot, text = saved
    path = target["path"]
    if digest(confined(code.root, path)) != snapshot:
        raise Rejected("The file differs from the range read. Check local changes.")
    fresh = call(code, "read", target)
    if (
        fresh.get("path") != path
        or fresh.get("text") != text
        or not fresh.get("handle")
    ):
        raise Rejected("The selected range changed. Use grab again.")
    return {**edit, "handle": fresh["handle"]}


def prepared(code, plan, *, handles=None):
    root = code.root
    if not (root / ".git").is_file() or root.is_symlink():
        raise TinyError("Missing isolated worktree")
    for edit in plan.get("edits", []):
        fields = edit.get("args", edit)
        for k in ("path", "to"):
            if k in fields:
                confined(root, fields[k])
    if "edits" in plan:
        plan = {
            **plan,
            "edits": [rebind(code, e, handles or {}) for e in plan["edits"]],
        }
    draft = call(code, "preview", {**plan, "validate": True})
    if not draft.get("files") or not draft.get("changes"):
        raise Rejected("The preview produced no changes")
    validation = draft.get("validation") or {}
    if validation.get("accepted") is False:
        errors = [
            (r.get("file"), i)
            for r in validation.get("reports", [])
            for i in r.get("items", [])
            if i.get("severity") == "error"
        ]
        # New files may be invisible to an analyzer's overlay (#2381).
        # Require a clean on-disk check of every affected error location.
        changes = draft["changes"]
        added = any(c["effect"] in {"create", "move"} for c in changes)
        paths = {c.get("to", c["path"]) for c in changes}
        if (
            added
            and errors
            and len(errors) == validation.get("analyzer_errors")
            and all(path in paths for path, _ in errors)
        ):
            draft["recheck"] = sorted({p for p, _ in errors})
        else:
            details = "; ".join(
                f"{p}:{i.get('line')}: {i.get('message')}" for p, i in errors
            )
            raise Rejected("Analyzer errors: " + details[:1200])
    return draft


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def apply(code, draft):
    root = code.root
    if not (root / ".git").is_file() or root.is_symlink():
        raise TinyError("Missing isolated worktree")
    tracked = set(Git(root).tracked())
    expected = {}
    for item in draft["files"]:
        path = item["path"]
        target = confined(root, path)
        mode = item.get("effect", "modify")
        if mode not in {"create", "delete", "modify", "move"} or path in expected:
            raise Rejected("Unexpected or duplicate preview path")
        if mode != "create" and (
            path not in tracked
            or not target.is_file()
            or digest(target) != item.get("base_sha256")
        ):
            raise TinyError(f"Source changed since preview: {path}")
        if mode in {"move", "create"}:
            new = item["to"] if mode == "move" else path
            if new in expected or confined(root, new).exists() or new in tracked:
                raise Rejected(f"Destination already exists: {new}")
            if mode == "move":
                expected[path] = None
        else:
            new = path
        if mode == "modify" and "result_sha256" not in item:
            # A single literal replacement still uses prod-code's legacy format.
            before = target.read_bytes()
            if not item.get("old") or before.count(item["old"].encode()) != 1:
                raise Rejected("Literal replacement is not unique")
            after = before.replace(item["old"].encode(), item["new"].encode(), 1)
            expected[new] = hashlib.sha256(after).hexdigest()
        else:
            expected[new] = None if mode == "delete" else item["result_sha256"]
    written = call(code, "apply", {"files": draft["files"]})
    if (
        set(written.get("touched", [])) != set(expected)
        or not written.get("checkpoint")
        or written.get("changes") != draft["changes"]
    ):
        raise TinyError("Could not confirm every applied file")
    written["_expected"] = expected
    confirm(root, written)
    for name in draft.get("recheck", []):
        reply = code.request(
            "tools/call", {"name": "code_diagnostics", "arguments": {"path": name}}
        )
        text = "\n".join(
            item["text"]
            for item in reply.get("content", [])
            if item.get("type") == "text"
        )
        if reply.get("isError") or not re.search(r"^.+: 0 error\(s\)", text):
            raise Rejected(f"Diagnostics after apply in {name}: {text[:320]}")
    return written


def confirm(root, written):
    for name, sha in written["_expected"].items():
        file = confined(root, name)
        if file.exists() if sha is None else not file.is_file() or digest(file) != sha:
            raise TinyError(f"Unexpected content after apply: {name}")


def diff(tree, written):
    confirm(tree, written)
    # Intent-to-add includes new files in Git's diff, only on the detached index.
    git = Git(tree)
    names = sorted(written["touched"])
    tracked = set(git.tracked())
    created = [n for n in names if n not in tracked and (tree / n).exists()]
    opts = ("-c", "core.hooksPath=/dev/null", "-c", "submodule.recurse=false")
    if created:
        git._output(*opts, "add", "--intent-to-add", "--force", "--", *created)
    flags = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames")
    changes = git._output(*opts, *flags, "--name-only", "-z", "HEAD", "--")
    if set(changes.decode().rstrip("\0").split("\0")) != set(names):
        raise TinyError("Unexpected diff paths. Discarding the worktree.")
    return git._output(
        *opts, *flags, "--binary", "--src-prefix=a/", "--dst-prefix=b/", "HEAD", "--"
    )
