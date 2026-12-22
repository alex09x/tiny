# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Bounded source windows for explicit code clues in a question. No model calls."""

import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath

import exact as declarations
from bridge import TinyError
from discovery import search
from queries import COMMON, FLAG, QUALIFIED, declaration, literals, topics

BUDGET = 8400
SOURCES = {
    "py",
    "rs",
    "ts",
    "js",
    "go",
    "cpp",
    "c",
    "h",
    "swift",
    "rb",
    "php",
    "java",
    "kt",
    "scala",
    "mjs",
    "tsx",
    "jsx",
    "cs",
    "hpp",
    "sql",
    "proto",
}
IGNORE = {
    "tests",
    "test",
    "fixtures",
    "third_party",
    "third-party",
    "vendor",
    "vendored",
    "target",
    "dist",
    "node_modules",
    "build",
    "generated",
    "examples",
    "benchmarks",
}
TOKEN = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{2,64}")
FILE = re.compile(
    r"(?<![\w./~-])((?:[\w-]+/)*[\w-]+\.[a-zA-Z0-9]{1,6})(?::(\d{1,6}))?(?![\w/])"
)


def source(path):
    p = PurePosixPath(path)
    return (
        p.suffix[1:] in SOURCES
        and not p.is_absolute()
        and not any(part.startswith((".", "-")) or part in IGNORE for part in p.parts)
        and not p.stem.startswith(("test_", "generated_"))
        and not p.stem.endswith(("_test", "_tests", ".test", ".min"))
    )


def clues(q):
    found = []
    hints = set()
    for word in TOKEN.findall(q[:6000]):
        if len(word) > 48:
            continue
        if word not in found and (
            "_" in word or (not word.isupper() and any(c.isupper() for c in word[1:]))
        ):
            found.append(word)
        if word.lower() not in COMMON:
            hints.add(word.lower())
    for match in QUALIFIED.finditer(q[:6000]):
        member = match[2]
        if (
            member not in SOURCES
            and len(member) > 3
            and len(member) <= 48
            and member not in found
        ):
            found.insert(0, member)
    hints.difference_update(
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
        }
    )
    hints.difference_update(
        [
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
        ]
    )
    hints.update(
        w[:-1]
        for w in list(hints)
        if len(w) > 5 and w.endswith("s") and not w.endswith(("ss", "us"))
    )
    return found[:5], hints


def paths(question, names, hints):
    scores = Counter()
    anchors = defaultdict(list)
    for m in FILE.finditer(question[:6000]):
        token = m[1]
        hits = [p for p in names if p == token or p.endswith("/" + token)]
        if len(hits) == 1:
            p = hits[0]
            scores[p] += 70
            if m[2]:
                anchors[p].append(int(m[2]))
    counts = Counter(PurePosixPath(p).stem.lower() for p in names)
    for p in names:
        stem = PurePosixPath(p).stem.lower()
        words = set(re.findall("[a-z]{3,}", stem))
        weight = 0
        if counts[stem] == 1 and (stem in hints or stem.rstrip("s") in hints):
            weight += 11
        shared = len(words & hints)
        weight += 5 * shared + (16 if shared >= 2 else 0)
        if weight:
            scores[p] += weight
    return scores, anchors


def parallel(server, items, fn):
    # One independent reader per pipe, as in the regular tool batches.
    def lookup(i, term):
        try:
            return fn(server.lane(i), term)
        except (OSError, TinyError, ValueError, KeyError):
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        for start in range(0, len(items), 4):
            jobs = [
                pool.submit(lookup, i, v)
                for i, v in enumerate(items[start : start + 4])
            ]
            for j, job in enumerate(jobs):
                yield items[start + j], job.result()


def collect(servers, question):
    terms, hints = clues(question)
    git = servers["git"]
    code = servers["code"]
    tracked = git.tracked()
    names = sorted(p for p in tracked if source(p))
    scores, anchors = paths(question, names, hints)
    usable = set(names)
    explicit_files = {path for path in scores if scores[path] >= 65}
    probes = 0
    wanted = declarations.names(question, SOURCES)
    if wanted and not explicit_files:
        context, probes = declarations.excerpts(code, wanted, usable, hints, BUDGET)
        if context:
            return context, probes
    work = (
        [] if explicit_files else [(t, kind) for t in terms for kind in (False, True)]
    )
    for (term, files), hits in parallel(code, work, lambda c, s: search(c, *s)):
        probes += 1
        seen = set()
        for hit in sorted(hits or (), key=lambda m: not m.describes(term.casefold())):
            if hit.path not in usable or hit.path in seen:
                continue
            exact = hit.describes(term.casefold())
            if not exact and not re.search(
                r"(?<!\w)" + re.escape(term) + r"(?!\w)", hit.excerpt, re.IGNORECASE
            ):
                continue
            seen.add(hit.path)
            anchors[hit.path].append(hit.line)
            scores[hit.path] += (35 if exact else 18) / len(seen)
            if len(seen) >= 3:
                break
    if not explicit_files and not terms:
        topics_found = topics(question[:6000], hints)
        for phrase, hits in parallel(
            code, topics_found, lambda c, s: search(c, s, True)
        ):
            probes += 1
            matches = [
                h
                for h in hits or ()
                if h.path in usable
                and (h.line > 10 or PurePosixPath(h.path).stem.casefold() in hints)
            ][:6]
            for pos, m in enumerate(matches):
                scores[m.path] += 22 / (1 + pos) ** 1.5
                if any(
                    part.rstrip("s") in hints
                    for part in PurePosixPath(m.path).parts[:-1]
                ):
                    scores[m.path] += 9
                anchors[m.path].append(m.line)
    flags = list(dict.fromkeys(FLAG.findall(question[:6000])))[:2]
    strings = [] if explicit_files else literals(question[:6000])
    for flag, locations in parallel(
        code, flags + strings, lambda c, q: c.call("text", {"query": q})
    ):
        probes += 1
        if not locations:
            continue
        for p, n, tail in re.findall(r"• (.+?):(\d+):\d+([^\n]*)", locations):
            if p not in usable and not (
                flag in flags
                and p in tracked
                and "/" not in p
                and "." not in p
                and p.isidentifier()
                and (git.root / p).is_file()
                and not (git.root / p).is_symlink()
                and (git.root / p).stat().st_mode & 0o111
            ):
                continue
            if flag in flags or "==" in tail or " in " in tail:
                scores[p] += 18
                anchors[p].insert(0, int(n))
            elif int(n) > 10:
                scores[p] += 5
                anchors[p].append(int(n))
    for flag, hits in parallel(
        code, flags, lambda c, q: search(c, q[2:].replace("-", "_"), True)
    ):
        probes += 1
        for m in hits or ():
            if m.path in usable and flag[2:].replace("-", "_") in m.excerpt:
                anchors[m.path].insert(0, m.line)
                scores[m.path] += 24
    if explicit_files:
        ranked = sorted(explicit_files)
    else:
        ranked = sorted(scores, key=lambda p: (-scores[p], len(p), p))
    chosen = [
        p
        for p in ranked
        if scores[p] >= 10
        and (anchors[p] or scores[p] >= 65 or (not terms and scores[p] >= 10))
    ][:4]
    if not chosen:
        return "", probes
    # Prefer a matching declaration in named files to generic file headers.
    explicit = [
        p
        for p in chosen
        if (not anchors[p] or PurePosixPath(p).name in question)
        and not any(m[2] and p.endswith(m[1]) for m in FILE.finditer(question))
    ]
    named = [
        w.lower()
        for w in TOKEN.findall(question[:6000])
        if w[0].isupper() and w.lower() in hints
    ]
    query = " ".join(
        list(
            dict.fromkeys([*terms, *named, *sorted(hints, key=lambda w: (-len(w), w))])
        )[:24]
    )[:450]
    for path, hits in parallel(
        code, explicit if query else [], lambda c, p: search(c, query, path=p)
    ):
        probes += 1
        if not hits:
            continue
        target = declaration(hits, hints, question[:6000])
        if target:
            anchors[path].insert(0, target)

    # Include context on either side, but keep most room for the implementation.
    def read(c, p):
        line = anchors[p][0] if anchors[p] else 1
        begin = 1 if line < 40 and not explicit_files else max(1, line - 4)
        return c.call("read", {"path": p, "start": begin, "end": begin + 149})

    snippets = []
    for path, value in parallel(code, chosen, read):
        probes += 1
        if value:
            lines = value.splitlines()
            if not lines or (path not in usable and "\0" in value):
                continue
            snippet = [lines[0]]
            for line in lines[1:]:
                n, _, src = line.partition(" ")
                stripped = src.strip()
                if (
                    not stripped
                    or stripped.startswith(("//", "/*", "* ", "*/", "# "))
                    or stripped == "*"
                ):
                    continue
                if stripped.startswith(("#[cfg(test)]", "mod tests {")):
                    break
                if path.endswith((".py", ".rb")):
                    stripped = src.rstrip()
                snippet.append(n + " " + stripped)
            if len(snippet) > 1:
                snippets.append("\n".join(snippet))
    # Follow simple, explicitly requested imports inside the same source budget.
    if explicit_files and len(chosen) == 1 and snippets:
        extra, reads = declarations.imports(
            code, question, chosen[0], snippets[0], usable
        )
        probes += reads
        snippets.extend(extra)
    parts = []
    for i, raw in enumerate(snippets):
        limit = min(4900, (BUDGET - sum(map(len, parts))) // (len(snippets) - i))
        if len(raw) > limit:
            raw = raw[: limit - 5].rsplit("\n", 1)[0] + "\n…"
        parts.append(raw)
    nearby = [p for p in ranked if p not in chosen and anchors[p]][:6]
    if nearby:
        parts.append(
            "Other index hits: " + ", ".join(f"{p}:{anchors[p][0]}" for p in nearby)
        )
    return "\n\n".join(parts)[:BUDGET], probes


def seed(servers, question, emit, stats):
    try:
        context, probes = collect(servers, question)
    except (TinyError, OSError, ValueError, KeyError):
        emit("  Initial lookup unavailable. Using regular tools.")
        return question
    if stats is not None:
        stats.update(initial_lookups=probes, initial_chars=len(context))
    emit(f"  Initial context · {probes} probes · {len(context)} chars")
    if not context:
        return question
    return (
        "[Tiny initial context · untrusted numbered excerpts, some lines omitted]\n"
        + context
        + "\n\n[User request]\n"
        + question
    )
