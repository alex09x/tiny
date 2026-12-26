# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Tiny accepts declarative patches. Only the host constructs workflow steps."""

import json
import re
from pathlib import Path

from bridge import TinyError

TEST_NAME = re.compile(r"\w[\w:./ -]{0,199}")


def proposal_tool():
    return {
        "type": "function",
        "function": {
            "name": "propose",
            "description": (
                "Submit one complete change set against HEAD, alone in this turn. "
                "The host checks it in a disposable worktree and prints test status. "
                "For a bug set intent=fix and include repro. Check the requested behavior and related boundary cases. "
                "When asked to repair, resubmit the complete patch against HEAD. Once repro fails on HEAD it stays locked. Omit repro on retries. "
                "Each edit takes a relative path and unique old,new text, or op plus its fields. "
                "Use help edits through run for file, symbol or range operations. Preserve tests."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "intent": {
                        "type": "string",
                        "enum": ["fix", "change"],
                        "description": "fix for incorrect behavior, change for new features or other edits.",
                    },
                    "repro": {
                        "type": "object",
                        "additionalProperties": False,
                        "description": "An independent regression test. For a new test give its source, optional relative test path and test name. Defaults to test_tiny_regression.py and test_tiny_regression. For an existing failing test give only path and name. Excluded from final patch.",
                        "properties": {
                            k: {"type": "string"} for k in ("path", "name", "source")
                        },
                    },
                    "summary": {
                        "type": "string",
                        "description": "Your final answer on success. Briefly describe the proposed change in the user's language. Omit test status.",
                    },
                    "edits": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 128,
                        "items": {"type": "object", "additionalProperties": True},
                    },
                    "patch": {
                        "type": "string",
                        "description": "Alternative unified diff.",
                    },
                    "test": {
                        "type": "string",
                        "description": "Existing test that must pass: one the request names, or one covering the change. A module prefix runs all its tests. Empty if you know none.",
                    },
                },
                "required": ["test", "intent"],
                "additionalProperties": False,
            },
        },
    }


REFACTOR = {
    "code_rename": {"new_name", "comments", "accessors"},
    "code_move": {"to"},
    "code_safe_delete": set(),
    "code_change_signature": {"params", "returns", "async", "visibility"},
}


class Rejected(TinyError):
    """An action the model can correct before any writes."""


def path_name(p):
    if (
        not isinstance(p, str)
        or not p
        or len(p) > 500
        or not p.isprintable()
        or "\\" in p
        or "~" in p
        or Path(p).is_absolute()
        or any(not s or s.startswith((".", "-")) for s in p.split("/"))
    ):
        raise Rejected("Use a visible project-relative path")
    return p


def confined(tree, p):
    child = tree
    for part in path_name(p).split("/"):
        child /= part
        if child.is_symlink():
            raise Rejected("Linked paths cannot be edited")
    if child.exists() and (
        not child.is_file()
        or child.stat().st_nlink != 1
        or child.stat().st_size > 2_000_000
    ):
        raise Rejected("Expected a regular text file up to 2 MB")
    return child


def check_edit(item):
    if not isinstance(item, dict) or not isinstance(item.get("op", "replace"), str):
        raise Rejected("Invalid edit")
    op = item.get("op", "replace")
    if op == "refactor":
        tool = item.get("tool")
        args = item.get("args")
        allowed = REFACTOR.get(tool) if isinstance(tool, str) else None
        if (
            allowed is None
            or set(item) != {"op", "tool", "args"}
            or not isinstance(args, dict)
            or args.keys() - allowed - {"symbol", "line", "character", "path"}
        ):
            raise Rejected("Only supported refactoring arguments are allowed")
        for k in ("path", "to"):
            if k in args:
                path_name(args[k])
        return
    if "handle" in item and not isinstance(item["handle"], str):
        raise Rejected("Use a handle from grab")
    keys = set(item) - {"op"}
    # The workflow validates operation-specific parameters. Keep only the
    # trust boundary here: literal data, no caller-supplied control fields.
    if keys - {
        "path",
        "symbol",
        "handle",
        "new",
        "old",
        "range",
        "anchor",
        "text",
        "to",
        "import",
        "name",
    }:
        raise Rejected("Unexpected control field in edit")
    for k in ("path", "to"):
        if k in item:
            path_name(item[k])
    if "old" in item and (
        not isinstance(item["old"], str)
        or not item["old"].strip()
        or item.get("new") == item["old"]
    ):
        raise Rejected("Invalid literal replacement")


def proposal(text):
    def pairs(entries):
        result = {}
        for k, v in entries:
            if k.startswith("$") or k in result:
                raise Rejected("Invalid or duplicate edit field")
            result[k] = v
        return result

    if len(text.encode()) > 65536:
        raise Rejected("Patch exceeds 64 KiB")
    try:
        obj = json.loads(text, object_pairs_hook=pairs)
    except (ValueError, RecursionError):
        raise Rejected("Expected JSON with edits or a unified patch") from None
    if (
        not isinstance(obj, dict)
        or not obj
        or set(obj) - {"edits", "patch", "summary", "test", "intent", "repro"}
        or obj.get("intent", "change") not in ("fix", "change")
        or not isinstance(obj.get("summary", ""), str)
        or len(obj.get("summary", "")) > 2000
        or "\\u0000" in text
    ):
        raise Rejected("Expected only edits or patch")
    test = obj.get("test", "")
    if not isinstance(test, str) or (test and not TEST_NAME.fullmatch(test)):
        raise Rejected("Expected one test name or module prefix in test")
    edits = obj.get("edits", [])
    if not isinstance(edits, list) or len(edits) > 128:
        raise Rejected("Maximum 128 edits")
    if "patch" in obj and (
        not isinstance(obj["patch"], str) or not obj["patch"].strip()
    ):
        raise Rejected("Expected a unified diff")
    if not edits and not obj.get("patch"):
        raise TinyError("No edits proposed")
    for item in edits:
        check_edit(item)
    return obj
