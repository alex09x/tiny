# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Run only the model's independent example in the offline task container."""

import json
import os
import re
import subprocess

from benchmarks import git
from bridge import TinyError, clean
from edit_checks import Result

from .checks import execute, visible_text


def classify(receipt):
    text = visible_text(receipt)
    tail = text.strip().splitlines()
    if not re.search(r"^Ran 1 test in ", text, re.MULTILINE):
        return Result(
            "unverified",
            "Regression runner did not complete one test. "
            + clean(" ".join(tail[-3:]))[-280:],
        )
    if (
        receipt["rc"] == 0
        and tail[-1] == "OK"
        and re.search(r"^test_tiny_regression \([^\n]*_TinyProbe", text, re.MULTILINE)
    ):
        return Result("passed", "Regression passed")
    if (
        receipt["rc"] == 1
        and tail[-1] == "FAILED (failures=1)"
        and re.search(r"^FAIL: test_tiny_regression \(", text, re.MULTILINE)
    ):
        reason = re.findall(r"^AssertionError.*$", text, re.MULTILINE)
        if reason:
            return Result("failed", clean(reason[-1])[:350], True)
    # Import failures, collection errors and skips prove nothing about the bug.
    lines = [line for line in tail if re.match(r"^\w+(?:Exception|Error):", line)]
    return Result(
        "unverified", clean(lines[-1] if lines else " ".join(tail[-3:]))[:350]
    )


def run_probe(code, patch):
    config = json.loads(os.environ["TINY_VERIFIED_CASE"])
    if git(code.root, "rev-parse", "HEAD").decode().strip() != config["snapshot"]:
        raise TinyError("Wrong reproduction snapshot")
    try:
        result = execute(
            {"image": config["image"], "probe": True}, patch, config["node"]
        )
        return classify(result)
    except (OSError, TinyError, subprocess.SubprocessError, ValueError):
        return Result("unverified", "Isolated reproduction worker failed")
