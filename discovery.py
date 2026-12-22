# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Low-latency search over prod-code's declaration and file index."""

import re
from dataclasses import dataclass

from bridge import TinyError, clean, preview


def manual_slice(data):
    args = dict(data, depth=1, max_bytes=3200)
    if "variable" in args or "line" in args:
        if "line" not in args or not args.get("variable", "").isidentifier():
            raise TinyError("Provide both a variable and target line")
        args.update(
            dataflow=True, target_var=args.pop("variable"), target_line=args.pop("line")
        )
    return args


@dataclass(frozen=True)
class Match:
    path: str
    line: int
    name: str
    excerpt: str

    def describes(self, query):
        name = self.name.replace("::", ".").casefold()
        return name == query or name.endswith("." + query)


LOCATION = re.compile(
    r"^\s*\d+\.\s+(?:\[[^\]]+\]\s+(.+?)\s{2,})?(.+?):(\d+)(?:\s{2,}.*)?\s*$"
)


def parse_hits(text):
    lines = text.splitlines()
    for i, line in enumerate(lines):
        match = LOCATION.match(line)
        if not match:
            continue
        name, path, n = match.groups()
        snippet = (
            lines[i + 1].strip()
            if i + 1 < len(lines) and lines[i + 1].startswith("    ")
            else ""
        )
        yield Match(path, int(n), name or "", snippet[:190])


def search(client, term, files=False, path=None):
    client.start()
    if "code_search" not in client.names:
        raise TinyError("Search index unavailable")
    params = {"query": term, "limit": 32, "files": files}
    if path:
        params["path"] = path
    res = client.request("tools/call", {"name": "code_search", "arguments": params})
    if res.get("isError"):
        raise TinyError("Index search failed")
    return list(
        parse_hits(
            "\n".join(item["text"] for item in res["content"] if item["type"] == "text")
        )
    )


def symbols(client, args):
    query = args["query"]
    key = query.replace("::", ".").casefold()
    results = search(client, query, path=args.get("path"))
    matches = [m for m in results if m.describes(key)]
    if not matches:
        matches = [m for m in results if key in m.name.casefold()]
    if not matches:
        matches = [
            m
            for m in search(client, query, True, args.get("path"))
            if key in m.excerpt.casefold() or key in m.path.casefold()
        ]
    if not matches:
        return "No close hit in the ranked index. Try paths or outline."
    return preview(
        "\n".join(f"{m.path}:{m.line} {m.name} {clean(m.excerpt)}" for m in matches[:6])
    )
