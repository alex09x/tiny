# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""A small, closed set of read operations over two local MCP servers."""

import json
import os
import select
import shutil
import subprocess
import time
from pathlib import Path

SERVERS = {"code": ("prod-code", "mcp"), "journal": ("kyb", "journal", "mcp")}
# Required arguments, optional arguments. Never forward a model-supplied tool name.
TOOLS = {
    "git": {
        "paths": ("query", ""),
        "history": ("path", ""),
        "blame": ("path line", ""),
        "show": ("revision", ""),
        "diff": ("revision path", ""),
    },
    "kyb": {"context": ("", "topic")},
    "code": {
        "outline": ("path", ""),
        "symbols": ("query", "path"),
        "definition": ("symbol", "path detail start end"),
        "location": ("path line character", "detail start end"),
        "references": ("symbol", "path"),
        "callers": ("symbol", "path"),
        "callees": ("symbol", "path"),
        "implementations": ("symbol", "path"),
        "supertypes": ("symbol", "path"),
        "type_at": ("path line character", ""),
        "structural_search": ("path pattern", ""),
        "slice": ("symbol", "path variable line"),
        "workflow": ("symbol", ""),
        "search": ("query", "path"),
        "files": ("query", "path"),
        "text": ("query", "path"),
        "read": ("path", "start end"),
    },
    "journal": {
        "recent": ("", ""),
        "search": ("q", ""),
        "why": ("path line", ""),
        "digest": ("session", ""),
        "show": ("session", "start end"),
    },
}


class TinyError(Exception):
    pass


def clean(text):
    return "".join(c for c in text if c.isprintable() or c in "\n\t")


def preview(text):
    return clean(text[:6000]) + ("\n[truncated]" if len(text) > 6000 else "")


def signature(text):
    """Keep the declaration lines from the numbered prod-code response."""
    import re

    output = []
    start = None
    depth = 0
    for raw in text.splitlines():
        if "Definition:" in raw and (loc := re.search(r":(\d+):\d+\s*$", raw)):
            start = int(loc[1])
            output.append(raw)
            continue
        index, sep, code = raw.partition("|")
        if not sep or not index.strip().isdecimal() or (start and int(index) < start):
            continue
        # Function parameters can span several source lines.
        depth += code.count("(") - code.count(")")
        if depth <= 0:
            code = code.partition("{")[0].rstrip()
            if "): " in code:
                code = code.partition("): ")[0] + "):"
        output.append(index + "|" + code)
        if depth <= 0 or len(output) >= 16:
            break
    if not output:
        raise TinyError("No numbered declaration. Try full detail or outline.")
    return preview("\n".join(output)[:1200])


def tool_input(root, group, action, args):
    if not isinstance(group, str) or not isinstance(action, str):
        raise TinyError("Invalid tool name")
    spec = TOOLS.get(group, {}).get(action)
    if spec is None or not isinstance(args, dict):
        raise TinyError("Unknown tool or invalid arguments")
    required, allowed = (set(fields.split()) for fields in spec)
    if not required <= args.keys() <= (required | allowed):
        raise TinyError("Check required and optional arguments")
    data = dict(args)
    for k, v in data.items():
        if k in ("line", "start", "end", "character"):
            if type(v) is not int or not 1 <= v <= 10_000_000:
                raise TinyError("Expected a positive integer")
        elif (
            not isinstance(v, str)
            or not v.strip()
            or len(v) > 500
            or not v.isprintable()
        ):
            raise TinyError("Expected a short, single-line string")
    if "start" in data and "end" in data and data["end"] < data["start"]:
        raise TinyError("End precedes start")
    if "path" in data:
        path = Path(data["path"])
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in data["path"]
            or "~" in data["path"]
        ):
            raise TinyError("Expected a project-relative path")
        if group == "code" and action == "read":
            from history import Git

            path = Path(Git(root).resolve_file(str(path)))
        current = root
        for part in path.parts:
            current = current / part
            if part.startswith((".", "-")) or current.is_symlink():
                raise TinyError("Cannot inspect hidden paths, flags or links")
        if not current.exists():
            raise TinyError("No such project path")
        if group == "code" and action == "read" and not current.is_file():
            raise TinyError("Choose one tracked source file")
        if group == "git" and not current.is_file():
            raise TinyError("Choose one tracked file")
        data["path"] = str(path)
    if "session" in data and (
        data["session"].startswith((".", "-"))
        or any(c in data["session"] for c in "/\\\0")
    ):
        raise TinyError("Expected a session ID")
    if group == "journal" and action in ("search", "recent"):
        data["limit"] = 5
    if group == "code" and action in ("symbols", "search", "references"):
        data["limit"] = 5 if action == "search" else 10
    if action == "outline":
        data.update(max_items=60, max_bytes=6000)
    if group == "code" and action == "location":
        return "code_definition", data
    if group == "code" and action == "files":
        return "code_search", dict(data, files=True, limit=5)
    if group == "code" and action == "workflow":
        # No caller-supplied steps, previews, verification, or writes.
        data.update(include=["body", "callers"], max_bytes=4096, timeout_ms=3500)
    if group == "code" and action == "slice":
        from discovery import manual_slice

        return "code_slice", manual_slice(data)
    if group == "code" and action in ("callers", "callees"):
        data.update(depth=1, budget_secs=3)
    if group == "code" and action == "text":
        query = data.pop("query")
        if query.isidentifier():
            return "code_symbols", dict(data, query=query, limit=10)
        return "code_grep", dict(data, pattern=query, fixed_strings=True, max_results=8)
    if group == "code" and action == "read":
        start = data.get("start", 1)
        end = data.get("end", start + 99)
        if not 1 <= end - start + 1 <= 160:
            raise TinyError(
                f"Request 1–160 consecutive lines, e.g. {start}:{start + 159}"
            )
        middle = (start + end) // 2
        return "code_source", {
            "path": data["path"],
            "line": middle,
            "context": end - middle,
        }
    return f"{group}_{action}", data


def executable(root, command):
    paths = os.pathsep.join(
        p
        for p in os.get_exec_path()
        if os.path.isabs(p) and not Path(p).resolve().is_relative_to(root)
    )
    exe = shutil.which(command, path=paths)
    if not exe or Path(exe).resolve().is_relative_to(root):
        raise TinyError(f"Missing trusted {command} on PATH")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TINY_")}
    env["PATH"] = paths
    return exe, env


class Server:
    def __init__(self, root, group):
        self.quick = False
        self.root = root
        self.group = group
        self.process = None
        self.pending = b""
        self.counter = 0
        self.peers = {}

    def lane(self, index):
        # Each synchronous JSON-RPC pipe has one reader.
        if index == 0:
            return self
        if index not in self.peers:
            self.peers[index] = type(self)(self.root, self.group)
        self.peers[index].quick = self.quick
        return self.peers[index]

    def start(self):
        if self.process:
            return
        command, *args = SERVERS[self.group]
        exe, env = executable(self.root, command)
        self.process = subprocess.Popen(
            [exe, *args],
            cwd=self.root,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "tiny", "version": "0.1"},
            },
        )
        self.write({"method": "notifications/initialized", "params": {}})
        self.names = {t["name"] for t in self.request("tools/list", {})["tools"]}

    def write(self, packet):
        data = json.dumps({"jsonrpc": "2.0", **packet}).encode() + b"\n"
        while data:
            n = self.process.stdin.write(data)
            if not n:
                raise TinyError("MCP pipe closed")
            data = data[n:]

    def request(self, method, params, timeout=45):
        self.counter += 1
        self.write({"method": method, "id": self.counter, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            while b"\n" not in self.pending:
                wait = deadline - time.monotonic()
                if (
                    wait <= 0
                    or not select.select([self.process.stdout], [], [], wait)[0]
                ):
                    raise TinyError(f"{self.group} MCP timeout")
                data = os.read(self.process.stdout.fileno(), 65536)
                if not data or len(self.pending) + len(data) > 4_000_000:
                    raise TinyError("Closed MCP pipe or oversized reply")
                self.pending += data
            line, self.pending = self.pending.split(b"\n", 1)
            msg = json.loads(line)
            if "method" in msg or msg.get("id") != self.counter:
                continue
            if "error" in msg:
                raise TinyError(f"{self.group} MCP request failed")
            return msg["result"]

    def call(self, action, args):
        if self.group == "code" and action == "read" and args.get("detail") == "handle":
            from edit_flow import grab

            return grab(self, args)
        name, params = tool_input(self.root, self.group, action, args)
        if self.quick and name in ("code_references", "code_definition"):
            params["budget_ms"] = 1600
        if name == "code_symbols" and self.quick:
            from discovery import symbols

            return symbols(self, params)
        if name == "code_source":
            return self.read_lines(params, args)
        detail = params.pop("detail", "full")
        if detail not in ("signature", "full") or (
            detail == "signature" and ("start" in params or "end" in params)
        ):
            raise TinyError(
                "Choose signature alone or full with an optional line range"
            )
        bounds = None
        if name == "code_definition" and ("start" in params or "end" in params):
            bounds = (params.pop("start", 1), params.pop("end", 10_000_000))
        self.start()
        if name not in self.names:
            raise TinyError(f"MCP server does not offer {name}")
        result = self.request("tools/call", {"name": name, "arguments": params})
        text = "\n".join(x["text"] for x in result["content"] if x["type"] == "text")
        if self.group == "code":
            text = text.replace(self.root.as_uri() + "/", "")
        if name == "code_search" and not result.get("isError"):
            import re

            # Keep source excerpts and locations. Drop internal rank diagnostics.
            text = "\n".join(
                re.sub(
                    r"^(\s*\d+\.\s+.+?:\d+)\s{2,}(?:declaration|name or path|full text or path|path|file name|query context) #\d+.*$",
                    r"\1",
                    line,
                )
                for line in text.splitlines()
                if not line.lstrip().startswith("attribution [score ")
            )
        if self.group == "code" and "is ambiguous (" in text[:250].lower():
            return (
                preview(text[:1600])
                + "\nUse code.location(path line character) from one candidate."
            )
        if result.get("isError"):
            raise TinyError(
                f"{name} failed. Check the identifier and file before retrying."
            )
        if detail == "signature":
            return signature(text)
        if bounds:
            selected = []
            for line in text.splitlines():
                number, sep, _ = line.partition("|")
                if (
                    sep
                    and number.strip().isdecimal()
                    and bounds[0] <= int(number) <= bounds[1]
                ):
                    selected.append(line)
            if not selected:
                raise TinyError("No lines in that range of the returned definition")
            text = "\n".join(selected)
        # Count local matches before shortening a long JSON response for display.
        return text if self.group == "journal" else preview(text)

    def read_lines(self, params, args):
        start = args.get("start", 1)
        end = args.get("end", start + 99)
        self.start()
        if "code_source" not in self.names:
            raise TinyError("This prod-code version lacks code_source")
        result = self.request(
            "tools/call", {"name": "code_source", "arguments": params}
        )
        if result.get("isError"):
            raise TinyError(
                "Source range unavailable. Check the path and line numbers."
            )
        lines = []
        for item in result["content"]:
            if item["type"] != "text":
                continue
            for line in item["text"].splitlines():
                num, sep, code = line.partition("|")
                num = num.strip().lstrip(">").strip()
                if (
                    sep
                    and num.isdecimal()
                    and start <= int(num) <= end
                    and code.strip()
                ):
                    lines.append(num + " " + code.rstrip())
        if not lines:
            raise TinyError("No source in that range. Check the path and line numbers.")
        return preview(params["path"] + "\n" + "\n".join(lines))

    def close(self):
        for peer in self.peers.values():
            peer.close()
        self.peers.clear()
        p = self.process
        if p:
            p.stdin.close()
            try:
                p.wait(timeout=1)
            except subprocess.TimeoutExpired:
                p.terminate()
                try:
                    p.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            p.stdout.close()
            self.process = None
            self.pending = b""
