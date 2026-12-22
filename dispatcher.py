# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Keep a stable provider tool list. Dispatch optional operations through their usual checks."""

import json
from pathlib import Path

from bridge import TinyError

OPTIONAL = ("journal", "kyb", "context")
INITIAL = ("code", "git", "tools")


def discovery(notes):
    text = (
        Path(__file__)
        .with_name("tools")
        .joinpath("dispatcher.md")
        .read_text(encoding="utf-8")
    )
    if notes:
        text += " Journal can stage a short local decision note."
    return {
        "type": "function",
        "function": {
            "name": "tools",
            "description": text.strip(),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["describe", "call"]},
                    "group": {"type": "string", "enum": list(OPTIONAL)},
                    "args": {"type": "object"},
                },
                "required": ["action", "group"],
                "additionalProperties": False,
            },
        },
    }


def resolve(call):
    """Normalize before deduplication. Preserve the original assistant packet for replay."""
    fn = call["function"]
    if fn.get("name") != "tools":
        return call
    try:
        args = json.loads(fn["arguments"])
        group = args["group"]
        if group not in OPTIONAL:
            return call
        if args["action"] == "describe" and set(args) == {"action", "group"}:
            return call
        if args["action"] != "call" or set(args) != {"action", "group", "args"}:
            return call
        inner = args["args"]
        if not isinstance(inner, dict) or not isinstance(inner.get("action"), str):
            return call
        return {
            **call,
            "function": {
                "name": group,
                "arguments": json.dumps(inner, ensure_ascii=False),
            },
        }
    except (ValueError, KeyError, TypeError):
        return call


def describe(call, schema, notes):
    try:
        args = json.loads(call["function"]["arguments"])
        if (
            set(args) == {"action", "group"}
            and args["action"] == "describe"
            and args["group"] in OPTIONAL
        ):
            return schema(args["group"], notes=notes)["function"]["description"]
    except (ValueError, KeyError, TypeError):
        pass
    raise TinyError(
        "Use describe(group) or call(group, args) for journal, kyb or context"
    )
