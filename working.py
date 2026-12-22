# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Within-question context. Retain the tool result envelope when trimming text."""

import json
from dataclasses import dataclass

from bridge import TinyError, clean

ACTIONS = {
    "checklist": ("text", ""),
    "list": ("", ""),
    "drop": ("id", ""),
    "summarize": ("id text", ""),
    "pin": ("id", ""),
    "restore": ("id", ""),
    "extend": ("reason", ""),
}


@dataclass
class Entry:
    label: str
    message: dict
    original: str
    pinned: bool = False
    state: str = "full"

    def replace(self, text, state):
        self.state = state
        self.message["content"] = f"[{self.label} · {state}]\n{text}"


class WorkingSet:
    def __init__(self, steps, extra=0, budget=48000):
        self.steps = steps
        self.extra = extra
        self.budget = budget
        self.entries = {}
        self.seen = {}
        self.hits = 0
        self.lookups = 0
        self.failures = {}
        self.checklist = ""
        self.trimmed = 0
        self.keep_prefix = False

    def size(self):
        return sum(len(e.message["content"]) for e in self.entries.values())

    def trim(self, keep):
        if self.keep_prefix:
            return

        # Retire discovery lists before the definitions they led to.
        def priority(item):
            name = item[1].label.split()[-1]
            if name in {
                "code.search",
                "code.files",
                "code.symbols",
                "code.outline",
                "kyb.context",
            }:
                return 0
            return 2 if name == "code.definition" else 1

        for rid, entry in sorted(self.entries.items(), key=priority):
            if self.size() <= self.budget:
                break
            if (
                rid != keep
                and not entry.pinned
                and entry.state == "full"
                and len(entry.original) > 300
            ):
                entry.replace(entry.original[:140] + "… [context.restore]", "evicted")
                self.trimmed += 1

    def control(self, args):
        action = args.get("action")
        if not isinstance(action, str) or action not in ACTIONS:
            raise TinyError("Unknown context operation")
        if set(args) != {"action", *ACTIONS[action][0].split()}:
            raise TinyError("Invalid context fields")
        if action == "list":
            return (
                "\n".join(
                    f"{e.label} {e.state} {len(e.message['content'])} chars"
                    + (" pinned" if e.pinned else "")
                    for e in self.entries.values()
                )
                or "No results yet"
            )
        if action == "checklist":
            text = args["text"]
            if not isinstance(text, str) or len(text) > 600:
                raise TinyError("A checklist is at most 600 characters")
            self.checklist = clean(text).strip()
            return "Checklist updated for this question."
        if action == "extend":
            if not isinstance(args["reason"], str) or not args["reason"].strip():
                raise TinyError("Provide a reason")
            if not self.extra:
                return "No extra turns available. Answer with existing evidence."
            self.steps += self.extra
            self.extra = 0
            return f"Granted. Total turn limit is {self.steps}."
        rid = args["id"]
        if not isinstance(rid, str) or rid not in self.entries:
            raise TinyError("Unknown result ID. Use context.list.")
        entry = self.entries[rid]
        if action == "drop":
            entry.pinned = False
            entry.replace("Use context.restore if needed.", "dropped")
        elif action == "summarize":
            text = args["text"]
            if not isinstance(text, str) or not 0 < len(text.strip()) <= 800:
                raise TinyError("Provide a summary of 1–800 characters")
            entry.replace(clean(text), "model summary")
        else:
            if action == "pin":
                entry.pinned = True
            if action == "restore" or entry.state in ("evicted", "dropped"):
                entry.replace(entry.original, "full")
        self.trim(rid)
        return f"{rid} {entry.state}" + (" pinned" if entry.pinned else "")

    def handle(self, call, run, turn, emit, trace=False):
        message = {"role": "tool", "tool_call_id": call["id"]}
        key = None
        try:
            fn = call["function"]
            args = json.loads(fn["arguments"])
            group = fn["name"]
            if not isinstance(args, dict) or not isinstance(group, str):
                raise TinyError("Expected a tool name and object arguments")
            key = (group, json.dumps(args, sort_keys=True, ensure_ascii=False))
            if trace:
                emit(clean(f"  → {group} {key[1]}")[:350])
            if group == "context":
                message["content"] = self.control(args)
                emit(f"  context.{args['action']} · {message['content'][:120]}")
            elif key in self.failures:
                self.hits += 1
                message["content"] = (
                    self.failures[key]
                    + " Same query skipped. Refine the query or choose another tool."
                )
                emit(f"  ↳ {group} · previous failure reused")
            elif key in self.seen:
                entry = self.entries[self.seen[key]]
                self.hits += 1
                message["content"] = (
                    f"Already seen: {entry.label} ({entry.state}). Use context.restore if omitted."
                )
                emit(f"  ↳ {entry.label} · reused")
            else:
                data = run()
                rid = f"r{len(self.entries) + 1}"
                label = f"{rid} turn {turn} {group}.{args['action']}"
                self.seen[key] = rid
                self.entries[rid] = entry = Entry(label, message, data)
                entry.replace(data, "full")
                if self.keep_prefix:
                    # Shrink the newest result instead of invalidating the cache
                    # for every previously sent message. Restore stays explicit.
                    available = self.budget - self.size() + len(message["content"])
                    limit = min(call.get("_cap") or 6000, max(480, available))
                    if len(message["content"]) > limit:
                        entry.replace(data, "excerpt")
                        message["content"] = (
                            message["content"][: limit - 12] + " [truncated]"
                        )
                        self.trimmed += 1
                self.trim(rid)
        except (TypeError, KeyError, ValueError, TinyError) as exc:
            why = str(exc) if isinstance(exc, TinyError) else "Invalid tool arguments"
            message["content"] = f"Cannot run tool: {why}"
            if key is not None and key[0] != "context":
                self.failures[key] = message["content"]
            emit(f"  ! {clean(why)}")
        return message
