# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Keep cache accounting separate from a question's cumulative traffic."""

import hashlib
import json

WINDOWS = {"claude-sonnet-5-6": 1_000_000}


def progress(emit, model, turn, work, elapsed, steps, tokens, calls):
    n = min(16, round(16 * work.size() / work.budget))
    bar = "█" * n + "░" * (16 - n)
    emit(
        f"╭─ {model} · step {turn}/{work.steps} · {elapsed:.1f}s\n"
        f"│ {context_line(steps)}\n"
        f"│ total {tokens:,} · tools {calls} · reused {work.hits} · new input {count(steps[-1]['input_excluding_cache_reads'])}\n"
        f"╰ results {bar} {work.size():,}/{work.budget:,} chars"
    )
    if work.checklist:
        emit("  " + work.checklist)


def ratio(value, denominator):
    return value / denominator if denominator and value is not None else None


def percent(value):
    return "—" if value is None else f"{value:.2%}"


def count(value):
    return "?" if value is None else f"{value:,}"


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    ).digest()


class Prefix:
    """Only retain local fingerprints. Provider cache counters do not identify the source request."""

    def __init__(self):
        self.previous = None

    def observe(self, packet, catalog, model, step):
        current = step["input"]
        cached = step["cached"]
        base = reused = delta = stable = None
        model = model if isinstance(model, str) else None
        prior_size = 0
        if self.previous:
            old_model, old_count, prior_size, old_hash = self.previous
            stable = (
                len(packet) >= prior_size
                and digest([model, catalog, packet[:prior_size]]) == old_hash
            )
            if current is not None and old_count is not None:
                delta = current - old_count
                if old_count > 0 and cached is not None and 0 <= cached <= current:
                    base = old_count
                    # A cache hit may also include material added on this turn.
                    reused = min(cached, base) if model == old_model else 0
        self.previous = model, current, len(packet), digest([model, catalog, packet])
        lengths = [
            (i, len((m.get("content") or "").rsplit("\n\n[Tiny turn ", 1)[0]))
            for i, m in enumerate(packet)
            if m["role"] == "tool"
        ]
        return {
            "cache_share": ratio(cached, current),
            "prefix_reuse": ratio(reused, base),
            "prefix_base": base,
            "prefix_reused": reused,
            "prefix_unchanged": stable,
            "input_delta": delta,
            "input_excluding_cache_reads": current - cached
            if current is not None and cached is not None
            else None,
            "context_window": WINDOWS.get(model),
            "tool_chars": sum(n for _, n in lengths),
            "new_tool_chars": sum(n for i, n in lengths if i >= prior_size),
        }


def summary(steps):
    def total(key):
        values = [s.get(key) for s in steps]
        return sum(values) if values and None not in values else None

    # Each first turn has no previous request, even when several questions are combined.
    pairs = [s for s in steps if s.get("prefix_base") is not None]
    base = sum(s["prefix_base"] for s in pairs)
    reused = sum(s["prefix_reused"] for s in pairs)
    inputs = [s["input"] for s in steps if s.get("input") is not None]
    return {
        "cache_share": ratio(total("cached"), total("input")),
        "prefix_reuse": ratio(reused, base),
        "prefix_reused": reused,
        "prefix_base": base,
        "prefix_pairs": len(pairs),
        "prefix_changes": sum(s.get("prefix_unchanged") is False for s in steps),
        "peak_input": max(inputs, default=None),
        "peak_context": max(
            (
                s["input"] + s["output"]
                for s in steps
                if s.get("input") is not None and s.get("output") is not None
            ),
            default=None,
        ),
        "tool_chars": total("tool_chars"),
        "new_tool_chars": total("new_tool_chars"),
    }


def context_line(steps):
    last = steps[-1]
    window = last["context_window"]
    used = count(last["input"])
    if window:
        used += f" / {count(window)} ({percent(ratio(last['input'], window))})"
    changed = " · prefix changed" if last["prefix_unchanged"] is False else ""
    return (
        f"Input context {used} · cache share {percent(last['cache_share'])} · "
        f"prefix reuse ≈ {percent(last['prefix_reuse'])}{changed}"
    )


def totals_line(data):
    return (
        f"Cache share {percent(data['cache_share'])} · prefix reuse ≈ {percent(data['prefix_reuse'])}"
        f" · peak input {count(data['peak_input'])} · peak incl. output {count(data['peak_context'])}"
    )
