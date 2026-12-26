# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Execute independent reads concurrently, applying state changes in transcript order."""

import json
import time
from concurrent.futures import ThreadPoolExecutor

from bridge import Server, TinyError, clean


def request(call):
    fn = call["function"]
    # Canonical keys must match WorkingSet.handle.
    args = json.loads(fn["arguments"])
    if not isinstance(args, dict) or not isinstance(fn["name"], str):
        raise TinyError("Malformed call")
    return (fn["name"], json.dumps(args, sort_keys=True, ensure_ascii=False)), args


def read(invoke, servers, call):
    log = []
    start = time.monotonic()
    try:
        data = invoke(servers, call, log.append)
    except (OSError, ValueError, KeyError) as exc:
        raise TinyError(
            "Tool unavailable. Check tool arguments or try another source."
        ) from exc
    return data, log, time.monotonic() - start


def batch(work, servers, calls, turn, emit, trace, invoke, writer):
    lanes = {}
    jobs = {}
    entries = []
    replies = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for call in calls:
            try:
                key, args = request(call)
            except (TinyError, ValueError, KeyError, TypeError):
                entries.append((call, None, None))
                continue
            entries.append((call, key, args))
            group = key[0]
            if group == "context" or (
                group == "journal" and args.get("action") == "note"
            ):
                continue
            if key in jobs or key in work.seen or key in work.failures:
                continue
            clients = servers.copy()
            if isinstance(servers.get(group), Server):
                n = lanes.get(group, 0)
                clients[group] = servers[group].lane(n)
                lanes[group] = n + 1
            jobs[key] = pool.submit(read, invoke, clients, call)
            if group in ("code", "git", "journal", "kyb"):
                work.lookups += 1
        for call, key, args in entries:

            def result(k=key, a=args):
                if k is None:
                    raise TinyError("Malformed call")
                if k[0] == "journal" and a.get("action") == "note":
                    if writer is None:
                        raise TinyError("Journal recording disabled")
                    return writer.stage(a)
                data, lines, duration = jobs[k].result()
                for line in lines:
                    emit(line)
                if trace:
                    emit(f"  ✓ {clean(k[0])} · {duration:.2f}s · {len(data)} chars")
                return data

            replies.append(work.handle(call, result, turn, emit, trace))
    # Close on the submitting thread. A caller can zip or discard these
    # results without deferring executor shutdown to a worker's GC pass.
    return replies
