# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""One local process per lane. Never replay an uncertain write."""

import contextlib
import json
import os
import select
import subprocess
import time

import native_plugin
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
        self.idle_checks = False
        self.unsupported = set()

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
            if self.group == "code":
                native_plugin.initialize(self)
                return
            self.request(
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "tiny", "version": "0.1"},
                },
            )
            self.write({"method": "notifications/initialized", "params": {}})
            tools = self.request("tools/list", {})["tools"]
            self.names = {t["name"] for t in tools}

        except BaseException as exc:
            self.disconnect()
            if isinstance(exc, (OSError, ValueError, KeyError, TypeError)):
                if self.group == "code":
                    raise TinyError(
                        "Could not start tiny-prod-code. Check the plugin version and prod-code status."
                    ) from exc
                raise TinyError(f"Could not start {self.group} MCP") from exc
            raise

    def request(self, method, params, timeout=45):
        start = time.monotonic()
        result = None
        try:
            result = self._request(method, params, timeout)
            return result
        except BaseException as exc:
            self.disconnect()
            if isinstance(exc, (OSError, ValueError, KeyError, TypeError)):
                raise TinyError(
                    f"{self.group} connection failed. Check the last operation before retrying."
                ) from exc
            raise
        finally:
            if os.environ.get("TINY_BENCH_TIMINGS") == "1":
                name = operation(method, params)
                args = params.get("arguments", {})
                via = "workflow" if params.get("name") == "code_workflow" else "direct"
                if name == "code_grep":
                    via = "literal" if args.get("fixed_strings") else "references"
                trace_time(
                    name,
                    start,
                    via=via,
                    ok=isinstance(result, dict) and not result.get("isError", False),
                )

    def write(self, packet):
        data = json.dumps({"jsonrpc": "2.0", **packet}).encode() + b"\n"
        while data:
            n = self.process.stdin.write(data)
            if not n:
                raise TinyError("MCP pipe closed")
            data = data[n:]

    def _request(self, method, params, timeout):
        if self.group == "code":
            if method != "invoke":
                raise TinyError("Unsupported native request")
            return native_plugin.invoke(self, params)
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
        self.idle_checks = False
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
