# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Collect a complete proxy answer before handing any tool arguments to Tiny."""

import http.client
import json
import sys
import time

from bridge import TinyError

LIMIT = 2_000_000


class Busy(TinyError):
    pass


class Interrupted(OSError):
    pass


def _part(chunk, calls):
    index = chunk["index"]
    if type(index) is not int or not 0 <= index < 64:
        raise ValueError("Invalid tool index")
    entry = calls.setdefault(
        index, {"type": "function", "function": {"name": "", "arguments": []}}
    )
    if chunk.get("id"):
        if entry.get("id", chunk["id"]) != chunk["id"]:
            raise ValueError("Tool ID changed")
        entry["id"] = chunk["id"]
    fn = chunk.get("function") or {}
    if fn.get("name"):
        entry["function"]["name"] += fn["name"]
    if fn.get("arguments"):
        entry["function"]["arguments"].append(fn["arguments"])


def collect(response):
    calls = {}
    usage = {}
    content = []
    finished = model = None
    size = 0
    last = time.monotonic()
    while True:
        line = response.readline(LIMIT + 1)
        if not line:
            raise Interrupted("Stream closed")
        size += len(line)
        if size > LIMIT:
            raise TinyError("Model stream too large")
        if time.monotonic() - last > 90:
            raise Interrupted("No model progress")
        if not line.startswith(b"data:"):
            continue
        part = line[5:].strip()
        if part == b"[DONE]":
            break
        data = json.loads(part)
        if data.get("error"):
            raise Interrupted("Proxy stream interrupted")
        if data.get("model"):
            if model and data["model"] != model:
                raise TinyError("Model changed during reply")
            model = data["model"]
        if data.get("usage"):
            usage = data["usage"]
        for choice in data.get("choices", []):
            if choice.get("index", 0) != 0:
                raise TinyError("Unexpected extra model choice")
            delta = choice.get("delta") or {}
            if delta.get("content"):
                content.append(delta["content"])
            for tool in delta.get("tool_calls") or []:
                _part(tool, calls)
            if choice.get("finish_reason"):
                finished = choice["finish_reason"]
            if any(delta.values()) or finished:
                last = time.monotonic()
    if not finished:
        raise Interrupted("Missing finish reason")
    message = {"role": "assistant", "content": "".join(content) or None}
    if calls and finished == "tool_calls":
        identifiers = set()
        ordered = []
        for index in range(len(calls)):
            entry = calls[index]
            fn = entry["function"]
            fn["arguments"] = "".join(fn["arguments"])
            if (
                not entry.get("id")
                or entry["id"] in identifiers
                or not fn["name"]
                or not isinstance(json.loads(fn["arguments"]), dict)
            ):
                raise ValueError("Incomplete tool")
            identifiers.add(entry["id"])
            ordered.append(entry)
        message["tool_calls"] = ordered
    elif calls or finished == "tool_calls":
        raise TinyError("Incomplete model response: " + finished)
    return {
        "choices": [{"message": message, "finish_reason": finished}],
        "usage": usage,
        "model": model,
    }


def request(key, path, body):
    streaming = bool(body and body.get("stream"))
    for attempt in range(2):
        conn = http.client.HTTPConnection("127.0.0.1", 8317, timeout=90)
        try:
            conn.request(
                "GET" if body is None else "POST",
                "/v1/" + path,
                body=None if body is None else json.dumps(body).encode(),
                headers={
                    "Authorization": "Bearer " + key,
                    "Content-Type": "application/json",
                },
            )
            response = conn.getresponse()
            if response.status in (429, 503):
                raise Busy(f"Local proxy returned HTTP {response.status}")
            if response.status != 200:
                raise TinyError(f"Local proxy returned HTTP {response.status}")
            if (
                streaming
                and "text/event-stream"
                in (response.getheader("Content-Type") or "").lower()
            ):
                return collect(response)
            return json.loads(response.read(LIMIT))
        except (http.client.HTTPException, OSError):
            if not streaming or attempt:
                raise TinyError("Local proxy unavailable or interrupted") from None
            print("  Model retry · no complete reply", file=sys.stderr, flush=True)
        except (ValueError, TypeError, AttributeError, KeyError):
            raise TinyError("Invalid model response") from None
        finally:
            conn.close()
