# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Project-scoped reads via the installed KYB client."""

import json
import subprocess

from bridge import TinyError, clean, executable, tool_input


def scoped_context(root, response):
    """A scoped KYB response may also include global lessons and combined text."""
    workspace = root.name
    if (
        not isinstance(response, dict)
        or response.get("isolated") is not True
        or response.get("workspace") != workspace
    ):
        raise TinyError("KYB could not verify the current project")
    result = {"workspace": workspace}
    marker = "workspace:" + workspace
    for group in ("facts", "lessons"):
        records = []
        for row in response.get(group) or []:
            if not isinstance(row, dict):
                continue
            reasons = row.get("matched_reasons")
            if not isinstance(reasons, list) or marker not in reasons:
                continue
            if group == "lessons" and row.get("scope") != workspace:
                continue
            fields = {
                field: clean(row[field])[:300]
                for field in ("key", "title", "snippet", "verification", "updated_at")
                if isinstance(row.get(field), str)
            }
            if fields.get("key"):
                fields["topic_match"] = "topic" in reasons
                records.append(fields)
        result[group] = records[:5]
    return json.dumps(result, ensure_ascii=False, indent=2)


class Knowledge:
    def __init__(self, root):
        self.root = root

    def check(self):
        executable(self.root, "kyb")

    def call(self, action, args):
        _, params = tool_input(self.root, "kyb", action, args)
        topic = params.get("topic", "").strip()
        if topic.startswith("-") or len(topic) > 160:
            raise TinyError("Use a short KYB topic without flags")
        exe, env = executable(self.root, "kyb")
        argv = [
            exe,
            "context",
            "--workspace",
            str(self.root),
            "--json",
            "--limit",
            "5",
            "--max-chars",
            "4200",
        ]
        if topic:
            argv.extend(["--topic", topic])
        try:
            reply = subprocess.run(
                argv,
                cwd=self.root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=15,
            )
            return scoped_context(self.root, json.loads(reply.stdout))
        except (OSError, subprocess.SubprocessError, ValueError):
            raise TinyError("Project KYB context unavailable") from None

    def close(self):
        pass
