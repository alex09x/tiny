# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Extract search clues without sending an entire question to the code index."""

import re

COMMON = {
    "file",
    "files",
    "source",
    "code",
    "current",
    "project",
    "implementation",
    "checkout",
    "question",
    "answer",
    "only",
    "read",
    "first",
    "second",
    "third",
    "what",
    "which",
    "why",
    "where",
    "when",
    "with",
    "from",
    "then",
    "each",
    "contains",
    "after",
    "before",
    "earlier",
    "previous",
    "would",
    "through",
    "directly",
    "flow",
    "does",
    "about",
    "following",
    "these",
    "given",
    "either",
    "name",
    "trace",
    "analyze",
    "verify",
    "including",
    "result",
    "integer",
    "response",
    "return",
    "order",
    "line",
    "path",
    "tool",
    "calls",
    "tests",
    "rules",
    "class",
    "field",
    "input",
    "output",
}
COMMON.update(
    {
        "requests",
        "request",
        "questions",
        "files",
        "turns",
        "results",
        "lookup",
        "lookups",
        "answers",
        "instructions",
        "words",
        "evidence",
        "model",
        "repository",
        "root",
        "implementation",
        "given",
        "provided",
        "data",
        "under",
        "example",
        "format",
        "response",
        "responses",
        "and",
        "the",
        "for",
        "not",
        "are",
        "use",
        "you",
        "can",
        "all",
        "this",
        "that",
        "from",
        "only",
        "give",
        "its",
        "json",
        "have",
        "two",
        "how",
        "one",
        "many",
        "markdown",
        "external",
        "services",
        "modify",
        "run",
        "most",
        "six",
    }
)

QUALIFIED = re.compile(r"\b([A-Z][a-zA-Z0-9_]+)(?:\.|::)([a-zA-Z_]\w*)\b")
FLAG = re.compile(r"(?<![\w.-])--[a-z][a-z0-9-]{2,40}\b")
NOUN = re.compile(
    r"\b([a-zA-Z]{3,24})\s+(rule|handler|watcher|filter|controller|policy|cache|path|"
    r"parser|queue|loader|guard|setting|limit|timeout|pipeline|client|command|router|adapter|"
    r"factory|context|protocol|format|schema|service|function|class|storage|state|option|"
    r"algorithm|manager|interface|transport|endpoint|worker|test|driver|check|middleware)\b",
    re.IGNORECASE,
)


def topics(question, hints):
    """Look for named functionality in a question without explicit filenames."""
    phrases = []
    for m in NOUN.finditer(question):
        if m[1].lower() in hints:
            phrases.append(m[0])
    # Mixed case, named options and dotted attributes are better anchors than generic words.
    named = [
        s
        for s in re.findall(r"(?<=[ \t(])[A-Z][a-z]{3,20}\b", question)
        if s.lower() in hints
        and s.lower()
        not in {
            "python",
            "javascript",
            "typescript",
            "rust",
            "java",
            "assume",
            "give",
            "return",
            "answer",
            "use",
            "inspect",
            "analyze",
            "trace",
        }
    ]
    dotted = re.findall(r"\b([a-z]{3,20})\.[a-z]{3,20}\b", question)
    return list(dict.fromkeys([*phrases, *dotted, *named]))[:6]


def literals(question):
    """Dotted command groups often appear as string keys in dispatch tables."""
    groups = re.findall(r"\b([a-z]{3,20})\.[a-z]{3,20}\b", question)
    return ['"' + group + '"' for group in dict.fromkeys(groups)][:3]


def declaration(hits, hints, question):
    """A qualified method reference outranks the enclosing class."""
    members = {m[2].lower() for m in QUALIFIED.finditer(question)}
    matches = [(hit.name.lower().split("::")[-1], hit.line) for hit in hits]
    selected = [(name, n) for name, n in matches if name in hints]
    return next(
        (n for name, n in selected if name in members),
        selected[0][1] if selected else None,
    )
