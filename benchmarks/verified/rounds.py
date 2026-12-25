# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/
# Project: https://github.com/alex09x/tiny

"""Versioned, checkout-independent history. Reserve IDs before the first model request."""

import fcntl
import json
import os
import random
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from bridge import TinyError

DATASET = "SWE-bench/SWE-bench_Verified"
REV = "78f471bf655a3137b2e8a75af1501690ec009ec3"
DIGEST = "030cfd7f2a704c4c0226e7f104c725a3b41230b1d3517f9c915ad7ea5be3fa25"
STATE = Path.home() / ".local/state/tiny/verified"


def save(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    Path(f.name).replace(path)


def read(path):
    return json.loads(path.read_text())


def choose(catalog, seen, size, seed):
    by_id = {r["instance_id"]: r for r in catalog}
    if len(catalog) != len(by_id) or not set(seen) <= by_id.keys():
        raise TinyError("Dataset and selection history do not agree")
    counts = Counter(by_id[k]["repo"] for k in set(seen))
    pool = defaultdict(list)
    for k in sorted(by_id.keys() - set(seen)):
        pool[by_id[k]["repo"]].append(k)
    if size < 1 or not pool:
        raise TinyError("No unused tasks or invalid sample size")
    rng = random.Random(seed)
    batch = []
    # One per repository while possible. After the small repositories run
    # out, start another pass over those with remaining tasks.
    while pool and len(batch) < size:
        repos = sorted(pool)
        rng.shuffle(repos)
        repos.sort(key=counts.__getitem__)
        for repo in repos:
            pick = rng.choice(pool[repo])
            batch.append(by_id[pick])
            pool[repo].remove(pick)
            if not pool[repo]:
                del pool[repo]
            counts[repo] += 1
            if len(batch) == size:
                break
    return batch


def history(state=STATE):
    seen = set()
    for path in sorted(state.glob("rounds/*/manifest.json")):
        record = read(path)
        if record["revision"] != REV:
            raise TinyError("History uses a different dataset revision")
        seen.update(t["instance_id"] for t in record["tasks"])
    return seen


def reserve(catalog, size=10, seed=None, *, state=STATE, round_id=None, preview=False):
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "selection.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if round_id:
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", round_id):
                raise TinyError("Invalid round ID")
            file = state / "rounds" / round_id / "manifest.json"
            if not file.exists():
                raise TinyError("No such round")
            saved = read(file)
            index = {r["instance_id"]: r for r in catalog}
            if saved["revision"] != REV or any(
                index.get(t["instance_id"]) != t for t in saved["tasks"]
            ):
                raise TinyError("Frozen inputs changed")
            return saved
        seen = history(state)
        seq = 1
        while (state / "rounds" / f"{seq:04d}").exists():
            seq += 1
        seed = seq if seed is None else seed
        tasks = choose(catalog, seen, size, seed)
        record = {
            "dataset": DATASET,
            "revision": REV,
            "round": f"{seq:04d}",
            "seed": seed,
            "previous": len(seen),
            "tasks": tasks,
        }
        if not preview:
            save(state / "rounds" / record["round"] / "manifest.json", record)
        return record
