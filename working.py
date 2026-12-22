# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Within-question context. Retain the tool result envelope when trimming text."""

import json
import re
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


def focus(text, terms):
    if not terms or len(text) < 2400:
        return None
    path, _, rest = text.partition("\n")
    lines = rest.splitlines()
    if len(lines) < 48 or not all(row.partition(" ")[0].isdecimal() for row in lines):
        return None
    needle = re.compile(r"\b(?:" + "|".join(map(re.escape, terms)) + r")\b")
    hits = [i for i, row in enumerate(lines) if needle.search(row)]
    if not hits:
        return None
    keep = set()
    for i in hits:
        keep.update(range(max(0, i - 6), min(len(lines), i + 10)))
    if len(keep) * 4 > len(lines) * 3:
        return None
    output = [path, "Matches only. Use restore with the result ID for the full read."]
    last = -1
    for i in sorted(keep):
        if i != last + 1:
            output.append("…")
        output.append(lines[i])
        last = i
    if last + 1 < len(lines):
        output.append("…")
    return "\n".join(output)


class WorkingSet:
    def __init__(self, steps, extra=0, budget=48000, *, terms=()):
        self.terms = terms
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

    def size(self):
        return sum(len(e.message["content"]) for e in self.entries.values())

    def admit(self, entry, limit, *, focused=False):
        # Only explicit context operations may replace a previously sent result.
        available = self.budget - self.size()
        entry.replace(entry.original, "full")
        # Keep a short follow-up window useful after a broad lookup has
        # exhausted the soft budget. Never evict an earlier response for it.
        cap = limit or min(6000, max(2400 if focused else 480, available))
        if (
            self.terms
            and len(entry.message["content"]) > cap
            and not limit
            and not focused
            and entry.label.endswith("code.read")
        ):
            short = focus(entry.original, self.terms)
            if short and len(short) + 80 <= cap:
                entry.replace(short, "excerpt")
                self.trimmed += 1
                return
        if len(entry.message["content"]) > cap:
            entry.replace(entry.original, "excerpt")
            entry.message["content"] = (
                entry.message["content"][: cap - 12] + " [truncated]"
            )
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
            if action == "restore" or entry.state in ("excerpt", "dropped"):
                entry.replace(entry.original, "full")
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
                entry = Entry(label, message, data)
                focused = (
                    group == "code"
                    and args.get("action") in ("read", "definition", "location")
                    and type(args.get("start")) is int
                    and type(args.get("end")) is int
                    and 0 <= args["end"] - args["start"] < 24
                )
                self.admit(entry, call.get("_cap"), focused=focused)
                self.entries[rid] = entry
        except (TypeError, KeyError, ValueError, TinyError) as exc:
            why = str(exc) if isinstance(exc, TinyError) else "Invalid tool arguments"
            message["content"] = f"Cannot run tool: {why}"
            if key is not None and key[0] != "context":
                self.failures[key] = message["content"]
            emit(f"  ! {clean(why)}")
        return message
