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

from bridge import TOOLS, TinyError, clean, preview

HOME = Path(__file__).resolve().parent
GUIDES = {"code": "prod-code.md", "journal": "kyb-journal.md", "kyb": "kyb.md"}


def system_prompt():
    return (HOME / "prompt.md").read_text(encoding="utf-8").strip()


def schema(group):
    actions = TOOLS[group]
    description = (HOME / "tools" / GUIDES[group]).read_text(encoding="utf-8").strip()
    fields = {}
    for action, (required, optional) in actions.items():
        spec = " ".join([*required.split(), *(f"[{k}]" for k in optional.split())])
        marker = f"- {action} —"
        if description.count(marker) != 1:
            raise TinyError(f"Expected one description for {group}.{action}")
        description = description.replace(marker, f"- {action}({spec}) —")
        for name in (required + " " + optional).split():
            fields[name] = {
                "type": "integer" if name in ("line", "start", "end") else "string"
            }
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
        self.model = model or "pi/claude-sonnet-5-5"
        self.fallback = None if model else "pi/gpt-6-luna"
        self.key = credential()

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

    def complete(self, messages):
        try:
            return self.turn(messages)
        except Busy:
            if not self.fallback:
                raise
            self.model, self.fallback = self.fallback, None
            return self.turn(messages)

    def turn(self, messages):
        return self.request(
            "chat/completions",
            {
                "model": self.model,
                "messages": messages,
                "tools": [schema(k) for k in TOOLS],
                "stream": False,
            },
        )


def invoke(servers, call, emit):
    fn = call["function"]
    group = fn["name"]
    if group not in TOOLS:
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


def ask(servers, proxy, question, steps, emit):
    messages = [
        {"role": "system", "content": system_prompt()},
        {"role": "user", "content": question},
    ]
    start = time.monotonic()
    tokens = 0
    for turn in range(1, steps + 1):
        result = proxy.complete(messages)
        message = result["choices"][0]["message"]
        usage = result.get("usage") or {}
        tokens += usage.get("total_tokens") or 0
        emit(
            f"· {proxy.model}  {turn}/{steps}  {tokens or '?'} tokens  {time.monotonic() - start:.1f}s"
        )
        calls = message.get("tool_calls") or []
        if not calls:
            answer = message.get("content")
            if not isinstance(answer, str) or not answer.strip():
                raise TinyError("Empty model reply")
            return clean(answer)
        if len(calls) > 4 or turn == steps:
            break
        messages.append({"role": "assistant", "content": None, "tool_calls": calls})
        for call in calls:
            try:
                data = invoke(servers, call, emit)
            except TinyError as error:
                data = f"Cannot run tool: {error}"
            messages.append(
                {"role": "tool", "tool_call_id": call["id"], "content": data}
            )
    raise TinyError("Tool or turn limit reached")
