# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Bounded CLI failure categories. Never retain raw stderr or source excerpts."""

import re


def explain(log, stats, reason=None):
    spans = stats.get("spans", [])
    stage = "startup"
    if spans:
        stage = spans[-1]["kind"]
    if spans and spans[-1]["kind"] == "git_worktree":
        changes = [s["kind"] for s in spans if s["kind"] not in {"git", "git_worktree"}]
        stage = changes[-1] if "preview" in changes else "before_preview"
    if stats.get("timeline") and not spans:
        stage = "model"
    patterns = {
        "Cannot read committed history": "git_error",
        "Missing trusted": "executable_missing",
        "Could not start tiny-prod-code": "plugin_start",
        "connection failed": "transport_failed",
        "No such project path": "path_missing",
        "Benchmark model mismatch": "model_mismatch",
        "Local proxy unavailable": "proxy_connection",
        "Incomplete model response": "truncated_response",
        "Analyzer errors": "analyzer_error",
        "Proposal rejected": "proposal_rejected",
        "No edits proposed": "no_proposal",
        "Traceback (most recent call last)": "exception",
    }
    category = next((code for text, code in patterns.items() if text in log), None)
    error = re.search(
        r"^tiny: (OSError|TypeError|KeyError|TimeoutExpired|ValueError|FileNotFoundError|CalledProcessError|PermissionError|IndexError)\b",
        log,
        re.MULTILINE,
    )
    label = category or (error[1] if error else "unknown")
    return {
        "stop": reason[0] if reason else label,
        "error_stage": stage,
        "error_kind": label,
    }
