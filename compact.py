# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""A line protocol over existing Tiny operations. There is no shell evaluator."""

import json
import re
import shlex
from collections import Counter
from pathlib import Path

from batch import batch
from bridge import TinyError

LIMIT = 16
SIZE = 8192
REST = {
    "text": ("code", "text", "query"),
    "paths": ("git", "paths", "query"),
    "find": ("code", "search", "query"),
    "files": ("code", "files", "query"),
    "kyb": ("kyb", "context", "topic"),
    "search": ("journal", "search", "q"),
    "note": ("journal", "note", "text"),
    "checklist": ("context", "checklist", "text"),
    "extend": ("context", "extend", "reason"),
}
FIXED = {
    "read": ("code", "read", "path"),
    "grab": ("code", "read", "path"),
    "outline": ("code", "outline", "path"),
    "symbols": ("code", "symbols", "query path?"),
    "refs": ("code", "references", "symbol path?"),
    "callers": ("code", "callers", "symbol path?"),
    "callees": ("code", "callees", "symbol path?"),
    "impls": ("code", "implementations", "symbol path?"),
    "parents": ("code", "supertypes", "symbol path?"),
    "type": ("code", "type_at", "path line character"),
    "ast": ("code", "structural_search", "path pattern"),
    "slice": ("code", "slice", "symbol path?"),
    "flow": ("code", "slice", "symbol variable line path?"),
    "trace": ("code", "workflow", "symbol path? focus?"),
    "locate": ("code", "locate", "symbol path? focus?"),
    "def": ("code", "definition", "symbol path?"),
    "sig": ("code", "definition", "symbol path?"),
    "at": ("code", "location", "path line character"),
    "history": ("git", "history", "path"),
    "blame": ("git", "blame", "path line"),
    "show": ("git", "show", "revision"),
    "diff": ("git", "diff", "revision path"),
    "recent": ("journal", "recent", ""),
    "why": ("journal", "why", "path line"),
    "digest": ("journal", "digest", "session"),
    "events": ("journal", "show", "session start? end?"),
    "list": ("context", "list", ""),
    "pin": ("context", "pin", "id"),
    "drop": ("context", "drop", "id"),
    "restore": ("context", "restore", "id"),
}
HELP = {
    "git": "In chat, use git status, git diff, git log, git branch, git commit -m 'title', git push.",
    "gh": "In chat, use gh repo view, gh pr create, gh pr view, gh pr checks --watch, gh run view --log-failed, gh pr merge.",
    "edits": (
        'propose example: {"edits":[{"path":"a.py","old":"a","new":"b"}]}. '
        "All edits use one snapshot. Use op insert_before/after(anchor,text), append/prepend(text), "
        "delete(old), create_file(text), move_file(to), delete_file, replace_range(range,text), "
        "delete_range(range). Range uses start_line/end_line, 1-based inclusive. "
        "Symbol edits use symbol,text with op replace_body, set_doc, add_field, add_method. "
        "add_import/remove_import take import. For renames use op refactor, tool code_rename, "
        "args {path,symbol,new_name}. grab PATH START:END gives a handle for replace(handle,text)."
    ),
    "code": (
        "def NAME [FILE] for exact definitions, sig for signatures. "
        "refs, callers, callees, impls, parents and slice take NAME [FILE]. "
        "slice includes direct dependencies. locate NAME [FILE [PHRASE]] returns source, likely tests and text matches. trace adds callers and callees. "
        "flow NAME VARIABLE LINE [FILE] for backward data flow. "
        "type FILE LINE COLUMN. ast PATH 'PATTERN' uses structural syntax matching."
    ),
    "journal": "recent; search TEXT; why PATH LINE; digest SESSION; events SESSION [START END]. Only the user sees local excerpts.",
    "kyb": "kyb [ENGLISH TOPIC] reads documented facts and lessons scoped to this checkout.",
    "context": "list; pin ID; drop ID; restore ID; summarize ID TEXT; checklist TEXT; extend REASON (only with reserve). IDs look like r1.",
}


def schema(notes=False):
    description = (
        Path(__file__).with_name("tools").joinpath("run-fast.md").read_text().strip()
    )
    if notes:
        description += "\nUse note TEXT only for a verified local decision with source evidence. No secrets."
    return {
        "type": "function",
        "function": {
            "name": "run",
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "commands": {
                        "type": "string",
                        "description": f"Up to {LIMIT} Tiny commands, newline separated.",
                    }
                },
                "required": ["commands"],
                "additionalProperties": False,
            },
        },
    }


def dispatcher(invoke, notes):
    def dispatch(clients, call, log):
        if call["function"].get("name") == "tools":
            return guide(call, notes)
        return invoke(clients, call, log)

    return dispatch


def guide(call, notes):
    key = json.loads(call["function"]["arguments"])["group"]
    tail = (
        " Use note TEXT to stage one verified local project decision."
        if key == "journal" and notes
        else ""
    )
    return HELP[key] + tail


def parse(line):
    words = shlex.split(line, comments=False)
    if not words:
        raise TinyError("Empty command")
    cap = None
    if re.fullmatch(r"@[0-9]+", words[0]):
        cap = int(words.pop(0)[1:])
    if not words:
        raise TinyError("Missing command")
    name = words.pop(0)
    if words and re.fullmatch(r"@[0-9]+", words[-1]):
        if cap is not None:
            raise TinyError("Use only one result cap")
        cap = int(words.pop()[1:])
    if cap is not None and not 120 <= cap <= 6000:
        raise TinyError("Result cap must be 120–6000")
    args = {}
    if name == "help":
        if len(words) != 1 or words[0] not in HELP:
            raise TinyError("Use help code, help journal, help kyb or help context")
        return "tools", {"action": "describe", "group": words[0]}, cap
    if name == "summarize" and len(words) > 1:
        return (
            "context",
            {"action": name, "id": words[0], "text": " ".join(words[1:])},
            cap,
        )
    if name in REST:
        group, action, key = REST[name]
        # Use the same deduplication key as a direct symbol lookup.
        if name == "text" and len(words) == 1 and words[0].isidentifier():
            action = "symbols"
        if not words and name != "kyb":
            raise TinyError("Missing search or text argument")
        if words:
            args[key] = " ".join(words)
    elif name in FIXED:
        group, action, spec = FIXED[name]
        if (
            name in ("def", "at", "read", "grab")
            and words
            and re.fullmatch(r"\d+:\d+", words[-1])
        ):
            args["start"], args["end"] = map(int, words.pop().split(":"))
        fields = spec.split()
        if not sum(not f.endswith("?") for f in fields) <= len(words) <= len(fields):
            raise TinyError(f"Expected {name} {spec}")
        for key, value in zip(fields, words):
            key = key.rstrip("?")
            args[key] = (
                int(value) if key in ("line", "character", "start", "end") else value
            )
        if name == "sig":
            args["detail"] = "signature"
        if name == "grab":
            args["detail"] = "handle"
    else:
        raise TinyError("Unknown Tiny command. Use only the documented names.")
    return group, {"action": action, **args}, cap


def lines(call):
    try:
        fn = call["function"]
        args = json.loads(fn["arguments"])
        if fn["name"] == "run" and isinstance(args, dict) and set(args) == {"commands"}:
            raw = args["commands"]
            if isinstance(raw, str) and len(raw) <= SIZE:
                block = [line.strip() for line in raw.splitlines() if line.strip()]
                if block:
                    return block
    except (TypeError, KeyError, ValueError):
        pass
    raise TinyError("Use run with one commands string of at most 8192 characters.")


class Bundle:
    """Keep references to each result so a later drop or summary reaches the wire."""

    def __init__(self):
        self.parts = []

    def render(self):
        rendered = []
        for index, (part, cap) in enumerate(self.parts, 1):
            text = part["content"]
            if cap and len(text) > cap:
                text = text[: cap - 12] + " [truncated]"
            rendered.append(f"{index}. {text}")
        return "\n".join(rendered)


class Runs:
    def __init__(self):
        self.groups = {}
        self.operations = Counter()
        self.errors = 0
        self.extended = False

    def packet(self, messages):
        packet = [dict(m) for m in messages]
        for index, bundle in self.groups.items():
            packet[index]["content"] = bundle.render() + packet[index]["content"]
        return packet

    def execute(
        self,
        messages,
        work,
        servers,
        calls,
        turn,
        emit,
        trace,
        invoke,
        writer,
        *,
        propose=None,
    ):
        remaining = LIMIT
        for call in calls:
            if call["function"]["name"] == "propose":
                if propose is None:
                    raise TinyError("Patch proposals are disabled for this request")
                if len(calls) != 1:
                    result = "No patch prepared. Send propose by itself after reading the other results."
                    self.errors += 1
                else:
                    self.operations["propose"] += 1
                    result = propose(call["function"]["arguments"], emit)
                    if propose.open and turn == work.steps - 1 and not self.extended:
                        # The next turn has no tools, so allow one for the correction.
                        self.extended = True
                        work.steps += 1
                messages.append(
                    {"role": "tool", "tool_call_id": call["id"], "content": result}
                )
                continue
            group = Bundle()
            self.groups[len(messages)] = group
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": ""})
            try:
                block = lines(call)
                if len(block) > remaining:
                    raise TinyError(
                        f"Up to {LIMIT} commands per turn. Split the batch."
                    )
            except TinyError as e:
                self.errors += 1
                group.parts.append(({"content": str(e)}, None))
                continue
            remaining -= len(block)
            skills = getattr(propose, "skills", None)
            if skills and any(skills.handles(line) for line in block):
                for line in block:
                    try:
                        if not skills.handles(line):
                            raise TinyError(
                                "Keep git and gh separate from regular reads"
                            )
                        emit("  " + " ".join(line.split()[:2]))
                        result = skills.execute(line)
                        self.operations[line.split()[0]] += 1
                        work.seen.clear()
                        group.parts.append(({"content": result}, None))
                    except (TinyError, ValueError) as exc:
                        self.errors += 1
                        reason = (
                            str(exc)
                            if isinstance(exc, TinyError)
                            else "Invalid arguments"
                        )
                        emit("  ! " + reason)
                        group.parts.append(({"content": reason}, None))
                        break
                continue
            emit(f"  run · {len(block)} commands")
            prepared = []
            for i, line in enumerate(block):
                try:
                    kind, args, cap = parse(line)
                    if (
                        kind == "journal"
                        and args["action"] == "note"
                        and (writer is None or writer.mode != "note")
                    ):
                        raise TinyError("Journal notes are disabled")
                    self.operations[kind + "." + args["action"]] += 1
                    item = {
                        "id": str(i),
                        "_cap": cap,
                        "type": "function",
                        "function": {
                            "name": kind,
                            "arguments": json.dumps(args, ensure_ascii=False),
                        },
                    }
                    prepared.append(item)
                    group.parts.append((None, cap))
                except (TinyError, ValueError) as err:
                    self.errors += 1
                    why = (
                        str(err)
                        if isinstance(err, TinyError)
                        else "Invalid quotes or number"
                    )
                    group.parts.append(({"content": why}, None))
            for offset in range(0, len(prepared), 4):
                chunk = prepared[offset : offset + 4]
                replies = batch(work, servers, chunk, turn, emit, trace, invoke, writer)
                for item, reply in zip(chunk, replies):
                    i = int(item["id"])
                    if item["function"]["name"] == "context":
                        control = json.loads(item["function"]["arguments"])
                        if (
                            control["action"] in ("restore", "pin")
                            and control["id"] in work.entries
                        ):
                            original = work.entries[control["id"]].message
                            for bundle in self.groups.values():
                                for index, (part, cap) in enumerate(bundle.parts):
                                    if part is original:
                                        bundle.parts[index] = (part, None)
                    group.parts[i] = (reply, group.parts[i][1])
        if trace:
            emit(
                f"  run · {sum(self.operations.values())} operations · {self.errors} rejected"
            )


def direct(servers, commands, invoke):
    import sys

    from working import WorkingSet

    def dispatch(clients, call, log):
        if call["function"]["name"] == "tools":
            return guide(call, False)
        return invoke(clients, call, log)

    call = {
        "id": "direct",
        "function": {
            "name": "run",
            "arguments": json.dumps({"commands": "\n".join(commands)}),
        },
    }
    messages = []
    group = Runs()
    work = WorkingSet(1)
    group.execute(
        messages,
        work,
        servers,
        [call],
        1,
        lambda s: print(s, file=sys.stderr),
        False,
        dispatch,
        None,
    )
    rendered = group.packet(messages)[0]["content"]
    if group.errors or work.failures:
        raise TinyError(rendered)
    return rendered
