# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Wall time of a question. Parallel reads count once."""

import time


class Timings:
    def __init__(self):
        self.started = time.monotonic()
        self.prefetch = 0.0
        self.model = 0.0
        self.tools = 0.0
        self.turns = []

    def request(self, proxy, packet, final):
        then = time.monotonic()
        try:
            return proxy.complete(packet, final=final)
        finally:
            duration = time.monotonic() - then
            self.model += duration
            self.turns.append({"model_ms": round(duration * 1000), "tools_ms": 0})

    def update(self, start, stats):
        elapsed = time.monotonic() - start
        self.tools += elapsed
        self.turns[-1]["tools_ms"] = round(elapsed * 1000)
        if stats is not None:
            stats.update(self.export())

    def export(self):
        return {
            "prefetch_ms": round(self.prefetch * 1000),
            "model_ms": round(self.model * 1000),
            "tools_ms": round(self.tools * 1000),
            "turn_times": self.turns,
        }

    def display(self):
        return (
            f"Time · initial reads {self.prefetch:.2f}s · model {self.model:.2f}s · "
            f"tools {self.tools:.2f}s · total {time.monotonic() - self.started:.2f}s"
        )
