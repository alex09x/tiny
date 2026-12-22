# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Provider totals, plus a local estimate of which parts occupied the input."""

import json
from collections import Counter

import cache_report
from bridge import TOOLS
from dispatcher import OPTIONAL, resolve
from working import ACTIONS


def encoded(value):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(value.encode("utf-8"))


def category(call):
    # Never use model-supplied text or identifiers as report labels.
    try:
        fn = resolve(call)["function"]
        group = fn["name"]
        if group == "run":
            return "run"
        args = json.loads(fn["arguments"])
        action = args["action"]
        if group == "tools" and action == "describe" and args["group"] in OPTIONAL:
            return "describe." + args["group"]
        valid = ACTIONS if group == "context" else TOOLS.get(group, {})
        if action in valid or (group == "journal" and action == "note"):
            return group + "." + action
    except (KeyError, ValueError, TypeError):
        pass
    return "other"


def estimate(packet, catalog, prior, prompt_tokens):
    """Allocate observed input by relative UTF-8 size. Count repeats on each request."""
    sizes = Counter()
    if catalog:
        sizes["tool definitions"] = encoded(catalog)
    ids = {}
    for i, msg in enumerate(packet):
        role = msg["role"]
        body = msg.get("content") or ""
        if i == 0:
            label = "system prompt"
        elif i <= prior:
            label = "previous Q/A"
        elif role == "user":
            label = "question"
        elif role == "assistant":
            for call in msg.get("tool_calls", []):
                ids[call["id"]] = category(call)
            sizes["call history"] += encoded(msg)
            continue
        else:
            label = ids.get(msg.get("tool_call_id"), "other")
        content, sep, meter = body.rpartition("\n\n[Tiny turn ")
        if sep:
            sizes["meter"] += encoded(sep + meter)
            body = content
        if (
            label == "question"
            and body.startswith("[Tiny initial context · ")
            and "\n\n[User request]\n" in body
        ):
            excerpts, marker, body = body.partition("\n\n[User request]\n")
            sizes["initial context"] += encoded(excerpts + marker)
        sizes[label] += encoded(body)
    total = sum(sizes.values())
    if not total or not prompt_tokens:
        return {}
    scaled = {k: (n * prompt_tokens) // total for k, n in sizes.items()}
    for k in sorted(
        sizes, key=lambda k: sizes[k] * prompt_tokens % total, reverse=True
    )[: prompt_tokens - sum(scaled.values())]:
        scaled[k] += 1
    return scaled


class Usage:
    def __init__(self, history_length):
        self.prior = history_length
        self.prefix = cache_report.Prefix()
        self.steps = []
        self.parts = Counter()
        self.calls = Counter()

    def record(self, packet, catalog, usage, calls, *, model=None):
        tokens = usage.get("prompt_tokens") or 0
        details = usage.get("prompt_tokens_details") or {}
        for call in calls:
            self.calls[category(call)] += 1
        self.parts.update(estimate(packet, catalog, self.prior, tokens))
        output = usage.get("completion_tokens")
        if (
            output is None
            and usage.get("total_tokens") is not None
            and usage.get("prompt_tokens") is not None
        ):
            output = max(usage["total_tokens"] - tokens, 0)
        self.steps.append(
            {
                "input": usage.get("prompt_tokens"),
                "cached": details.get("cached_tokens"),
                "cache_write": details.get(
                    "cache_write_tokens", details.get("cached_creation_tokens")
                ),
                "output": output,
                "reasoning": (usage.get("completion_tokens_details") or {}).get(
                    "reasoning_tokens"
                ),
                "total": usage.get("total_tokens"),
                "tool_turn": bool(calls),
            }
        )
        step = self.steps[-1]
        step.update(self.prefix.observe(packet, catalog, model, step))

    def export(self):
        def total(name):
            values = [v[name] for v in self.steps]
            return sum(values) if all(v is not None for v in values) else None

        cached = total("cached")
        inputs = total("input")
        return {
            "output": total("output"),
            "cache_write": total("cache_write"),
            "reasoning": total("reasoning"),
            "input_excluding_cache_reads": None
            if cached is None or inputs is None
            else inputs - cached,
            "input_estimate": dict(self.parts.most_common())
            if inputs is not None
            else {},
            "tool_requests": dict(self.calls),
            "usage_steps": self.steps,
            **cache_report.summary(self.steps),
        }

    def display(self):
        def count(key):
            values = [s[key] for s in self.steps]
            return f"{sum(values):,}" if all(v is not None for v in values) else "?"

        lines = [
            f"Tokens · in {count('input')} · out {count('output')} · total {count('total')}",
            f"  cached reads {count('cached')} · writes {count('cache_write')} · reasoning {count('reasoning')}",
            cache_report.totals_line(cache_report.summary(self.steps)),
        ]
        if self.steps:
            data = cache_report.summary(self.steps)
            lines.append(
                f"  results · {data['new_tool_chars']:,} new chars · {data['tool_chars']:,} sent incl. repeats · {data['prefix_changes']} prefix changes"
            )
        if self.parts and count("input") != "?":
            lines.append("Estimated input by UTF-8 share, including repeated context")
            for name, value in self.parts.most_common():
                suffix = f" · {self.calls[name]} calls" if self.calls[name] else ""
                lines.append(f"  {name:<26} ~{value:>7,}{suffix}")
        return "\n".join(lines)
