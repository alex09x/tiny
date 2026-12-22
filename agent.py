# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Single-question loop. No shell, persistent history, or model-selected endpoint."""

import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import cache_report
import compact as grouped
import dispatcher
import prefetch
from batch import batch
from bridge import TOOLS, Server, TinyError, clean, preview
from timing import Timings
from usage import Usage
from working import ACTIONS, WorkingSet

HOME = Path(__file__).resolve().parent
GUIDES = {
    "git": "git.md",
    "code": "prod-code.md",
    "journal": "kyb-journal.md",
    "kyb": "kyb.md",
    "context": "context.md",
}
DEFAULT_MODEL = "claude-sonnet-5-6"
LOCAL_CLAUDE = {DEFAULT_MODEL, "claude-opus-5-6", "claude-haiku-5-5"}


def supported(model):
    return model in LOCAL_CLAUDE or model.startswith("pi/")


def system_prompt(compact=False, fast=False):
    if fast:
        text = (HOME / "prompt-fast.md").read_text(encoding="utf-8").strip()
        return text.replace("{{limit}}", str(grouped.LIMIT))
    hint = (
        f"Batch up to {grouped.LIMIT} independent lookups into one run per turn."
        if compact
        else "Batch up to four independent lookups per turn."
    )
    return (
        (HOME / ("prompt-compact.md" if compact else "prompt.md"))
        .read_text(encoding="utf-8")
        .strip()
        .replace("{{batch}}", hint)
    )


def schema(group, *, notes=False, fast=False):
    if group == "run":
        return grouped.schema(notes, fast=fast)
    if group == "tools":
        return dispatcher.discovery(notes)
    actions = ACTIONS if group == "context" else TOOLS[group]
    description = (HOME / "tools" / GUIDES[group]).read_text(encoding="utf-8").strip()
    if notes and group == "journal":
        actions = {**actions, "note": ("text", "")}
        description += (
            "\n"
            + (HOME / "tools" / "journal-note.md").read_text(encoding="utf-8").strip()
        )
    fields = {}
    for action, (required, optional) in actions.items():
        spec = " ".join([*required.split(), *(f"[{k}]" for k in optional.split())])
        marker = f"- {action} —"
        if description.count(marker) != 1:
            raise TinyError(f"Expected one description for {group}.{action}")
        description = description.replace(marker, f"- {action}({spec}) —")
        for name in (required + " " + optional).split():
            fields[name] = {
                "type": "integer"
                if name in ("line", "start", "end", "character")
                else "string"
            }
    if "detail" in fields:
        fields["detail"]["enum"] = ["signature", "full"]
    return {
        "type": "function",
        "function": {
            "name": group,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(actions)},
                    **fields,
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    }


def credential():
    key = os.environ.get("TINY_API_KEY")
    if key:
        return key
    if sys.platform == "darwin":
        result = subprocess.run(
            [
                "/usr/bin/security",
                "find-generic-password",
                "-s",
                "CLIProxyAPI-Client",
                "-w",
            ],
            capture_output=True,
            timeout=15,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.decode().strip()
    raise TinyError("Set TINY_API_KEY for the local proxy")


class Busy(TinyError):
    pass


class Proxy:
    def __init__(self, model=None):
        self.model = model or DEFAULT_MODEL
        self.fallback = None if model else "pi/gpt-6-luna"
        self.key = credential()
        self.notes = False
        self.catalog = None
        self.fast = False

    def request(self, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", 8317, timeout=90)
        try:
            conn.request(
                "GET" if body is None else "POST",
                "/v1/" + path,
                body=None if body is None else json.dumps(body).encode(),
                headers={
                    "Authorization": "Bearer " + self.key,
                    "Content-Type": "application/json",
                },
            )
            response = conn.getresponse()
            if response.status in (429, 503):
                raise Busy(f"Local proxy returned HTTP {response.status}")
            if response.status != 200:
                raise TinyError(f"Local proxy returned HTTP {response.status}")
            return json.loads(response.read(2_000_000))
        except (http.client.HTTPException, OSError, ValueError):
            raise TinyError("Local proxy unavailable or invalid response") from None
        finally:
            conn.close()

    def complete(self, messages, *, final=False):
        try:
            return self.turn(messages, final=final)
        except Busy:
            if not self.fallback:
                raise
            self.model, self.fallback = self.fallback, None
            return self.turn(messages, final=final)

    def turn(self, messages, *, final=False):
        body = {"model": self.model, "messages": messages, "stream": False}
        if self.fast and self.model in LOCAL_CLAUDE:
            body["reasoning_effort"] = "low"
        # A single answer-only call has no prefix to preserve.
        if not final or any(m["role"] == "tool" for m in messages):
            body["tools"] = self.catalog or [
                schema(k, notes=self.notes) for k in dispatcher.INITIAL
            ]
            if final:
                body["tool_choice"] = "none"
        return self.request("chat/completions", body)


def invoke(servers, call, emit):
    fn = call["function"]
    group = fn["name"]
    if group not in TOOLS or group not in servers:
        raise TinyError("Unknown operation")
    try:
        args = json.loads(fn["arguments"])
    except (TypeError, ValueError):
        raise TinyError("Expected a JSON object") from None
    if not isinstance(args, dict) or not isinstance(args.get("action"), str):
        raise TinyError("Missing action")
    action = args.pop("action")
    if action not in TOOLS[group]:
        raise TinyError("Unknown action")
    emit(f"  {group}.{action}")
    data = servers[group].call(action, args)
    if group == "journal":
        emit(preview(data))
        try:
            rows = json.loads(data)
        except ValueError:
            rows = None
        if isinstance(rows, list):
            return (
                f"Local journal records shown to user: {len(rows)}. Text stays local."
            )
        if action == "why" and isinstance(rows, dict):
            if rows.get("session"):
                return "A local session is linked to this line. Details shown only in the terminal."
            return "No local session linked to this line. Do not infer intent."
        return "Local journal lookup completed. Output visible to user only."
    return data.replace(str(servers[group].root), ".")


def ask(
    servers,
    proxy,
    question,
    steps,
    emit,
    *,
    history=(),
    extra=0,
    trace=False,
    writer=None,
    stats=None,
    live=False,
    breakdown=False,
    compact=False,
    fast=True,
    draft=None,
):
    clock = Timings()
    # Sonnet needed more follow-up reads with excerpts. Keep its full windows.
    terms = []
    if fast and steps > 1 and proxy.model == "claude-opus-5-6":
        terms = prefetch.clues(question)[0]
    compact = compact or fast
    if isinstance(servers.get("code"), Server):
        servers["code"].quick = fast
    if fast and steps > 1:
        question = prefetch.seed(servers, question, emit, stats)
        clock.prefetch = time.monotonic() - clock.started
    messages = [
        {"role": "system", "content": draft or system_prompt(compact, fast)},
        *history,
        {"role": "user", "content": question},
    ]
    work = WorkingSet(steps, extra, terms=terms)
    accounting = Usage(len(history))
    proxy.notes = writer is not None and writer.mode == "note"
    proxy.fast = fast
    runs = grouped.Runs() if compact else None
    proxy.catalog = [
        schema(k, notes=proxy.notes, fast=fast)
        for k in (("run",) if runs else dispatcher.INITIAL)
    ]

    def dispatch(clients, call, log):
        if call["function"].get("name") == "tools":
            if runs:
                return grouped.guide(call, proxy.notes)
            guide = dispatcher.describe(call, schema, proxy.notes)
            log("  tools.describe")
            return guide
        return invoke(clients, call, log)

    start = clock.started
    tokens = cached = last_input = turn = 0
    calls_seen = 0
    while turn < work.steps:
        turn += 1
        final = turn == work.steps
        meter = (
            f"[Tiny turn {turn}/{work.steps}, {work.steps - turn} remaining, "
            f"{0 if final else work.extra} extra available. Last input {last_input} tokens, "
            f"{tokens} total, {cached} cached. {work.size()} result chars, "
            f"{work.hits} duplicates, {work.trimmed} excerpts, {time.monotonic() - start:.1f}s.]"
        )
        if work.checklist:
            meter += "\nCurrent checklist: " + work.checklist
        if final:
            meter += (
                " Final edit JSON only."
                if draft
                else " Final answer now. No tools. Summarize verified evidence and state what is missing."
            )
        elif turn == work.steps - 1:
            meter += " Last chance for tools. Prefer answering now."
        # Keep the prefix stable across turns for provider caching. Session
        # storage only sees the original question and the final answer.
        last = messages[-1]
        messages[-1]["content"] = last["content"] + "\n\n" + meter
        packet = runs.packet(messages) if runs else [dict(m) for m in messages]
        result = clock.request(proxy, packet, final)
        message = result["choices"][0]["message"]
        usage = result.get("usage") or {}
        last_input = usage.get("prompt_tokens") or 0
        cached += (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        tokens += usage.get("total_tokens") or 0
        calls = message.get("tool_calls") or []
        catalog = [] if final and turn == 1 else proxy.catalog
        model = clean(str(result.get("model") or proxy.model))
        accounting.record(packet, catalog, usage, calls, model=model)
        if stats is not None:
            stats.update(
                tokens=tokens,
                cached=cached,
                turns=turn,
                input=stats.get("input", 0) + last_input,
                **accounting.export(),
                **clock.export(),
            )
            stats["operations"] = sum(runs.operations.values()) if runs else calls_seen
            stats["lookups"] = work.lookups
            stats["reused"] = work.hits
            if runs:
                stats["operation_counts"] = dict(runs.operations)
                stats["rejected"] = runs.errors
        current = accounting.steps[-1]
        summary = cache_report.summary(accounting.steps)
        if live:

            def bar(fraction):
                n = min(16, round(16 * fraction))
                return "█" * n + "░" * (16 - n)

            emit(
                f"╭─ {model} · step {turn}/{work.steps} · {time.monotonic() - start:.1f}s\n"
                f"│ {cache_report.context_line(accounting.steps)}\n"
                f"│ total {tokens:,} · tools {calls_seen} · reused {work.hits} · new input {cache_report.count(current['input_excluding_cache_reads'])}\n"
                f"╰ results {bar(work.size() / work.budget)} {work.size():,}/{work.budget:,} chars"
            )
            if work.checklist:
                emit("  " + work.checklist)
        else:
            emit(
                f"· {model}  {turn}/{work.steps}  total {tokens or '?'}  {time.monotonic() - start:.1f}s  "
                f"{cache_report.context_line(accounting.steps)}"
            )
        if trace:
            emit(f"  {meter} tools={'off' if final else 'on'}")
        if not calls:
            if live or trace or breakdown or fast:
                emit(clock.display())
            if not (breakdown or trace):
                emit(cache_report.totals_line(summary))
            if runs:
                emit(
                    f"  {turn} model turns · {calls_seen} run calls · {sum(runs.operations.values())} operations · {work.lookups} lookups · {work.hits} reused · {runs.errors} rejected"
                )
            if breakdown or trace:
                emit(accounting.display())
            answer = message.get("content")
            if not isinstance(answer, str) or not answer.strip():
                raise TinyError("Empty model reply")
            return clean(answer)
        if final:
            raise TinyError(
                "The model returned tool calls despite the final answer request"
            )
        if len(calls) > 4:
            emit("  ! Only the first four tool calls will run")
            calls = calls[:4]
        messages.append({"role": "assistant", "content": None, "tool_calls": calls})
        calls_seen += len(calls)
        if stats is not None:
            stats["tools"] = calls_seen
        tool_start = time.monotonic()
        if runs:
            runs.execute(
                messages,
                work,
                servers,
                calls,
                turn,
                emit,
                trace or live,
                dispatch,
                writer,
            )
            clock.update(tool_start, stats)
            continue
        resolved = [dispatcher.resolve(c) for c in calls]
        messages.extend(
            batch(work, servers, resolved, turn, emit, trace or live, dispatch, writer)
        )
        clock.update(tool_start, stats)
    raise TinyError("Invalid turn budget")
