# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""One recoverable MCP stdio connection. Never replay an uncertain write."""

import contextlib
import json
import os
import select
import subprocess
import time

from timing import operation, trace_time


class TinyError(Exception):
    pass


class Transport:
    def __init__(self, root, group):
        self.root = root
        self.group = group
        self.process = None
        self.pending = b""
        self.counter = 0
        self.names = set()

    def connect(self, exe, args, env):
        try:
            self.process = subprocess.Popen(
                [exe, *args],
                cwd=self.root,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
            self.request(
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "tiny", "version": "0.1"},
                },
            )
            self.write({"method": "notifications/initialized", "params": {}})
            self.names = {t["name"] for t in self.request("tools/list", {})["tools"]}

        except BaseException as exc:
            self.disconnect()
            if isinstance(exc, (OSError, ValueError, KeyError, TypeError)):
                raise TinyError(f"Could not start {self.group} MCP") from exc
            raise

    def request(self, method, params, timeout=45):
        start = time.monotonic()
        try:
            return self._request(method, params, timeout)
        except BaseException as exc:
            self.disconnect()
            if isinstance(exc, (OSError, ValueError, KeyError, TypeError)):
                raise TinyError(f"{self.group} MCP connection failed") from exc
            raise
        finally:
            if os.environ.get("TINY_BENCH_TIMINGS") == "1":
                trace_time(operation(method, params), start)

    def write(self, packet):
        data = json.dumps({"jsonrpc": "2.0", **packet}).encode() + b"\n"
        while data:
            n = self.process.stdin.write(data)
            if not n:
                raise TinyError("MCP pipe closed")
            data = data[n:]

    def _request(self, method, params, timeout):
        self.counter += 1
        self.write({"method": method, "id": self.counter, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            while b"\n" not in self.pending:
                wait = deadline - time.monotonic()
                if (
                    wait <= 0
                    or not select.select([self.process.stdout], [], [], wait)[0]
                ):
                    raise TinyError(f"{self.group} MCP timeout")
                data = os.read(self.process.stdout.fileno(), 65536)
                if not data or len(self.pending) + len(data) > 4_000_000:
                    raise TinyError("Closed MCP pipe or oversized reply")
                self.pending += data
            line, self.pending = self.pending.split(b"\n", 1)
            msg = json.loads(line)
            if "method" in msg or msg.get("id") != self.counter:
                continue
            if "error" in msg:
                raise TinyError(f"{self.group} MCP request failed")
            return msg["result"]

    def disconnect(self):
        p, self.process = self.process, None
        self.names = set()
        self.pending = b""
        if p is not None:
            with contextlib.suppress(OSError):
                p.stdin.close()
            try:
                p.wait(timeout=1)
            except subprocess.TimeoutExpired:
                p.terminate()
                try:
                    p.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            finally:
                p.stdout.close()
