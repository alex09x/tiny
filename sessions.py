# Tiny — experimental code and journal harness
# Copyright (c) Alexander Panasenko
# Contact: alex@prod.codes
# Author: https://prod.codes/about/

"""Private, checkout-specific conversations. Only finished Q/A pairs go to disk."""

import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
from pathlib import Path

from bridge import TinyError

ID = re.compile(r"[0-9a-f]{12}")
HISTORY_CHARS = 24000
MAX_PAIRS = 8


def directory(root):
    marker = (root / ".git").stat()
    identity = f"{root.resolve()}\0{marker.st_dev}:{marker.st_ino}"
    name = hashlib.sha256(os.fsencode(identity)).hexdigest()
    return Path.home() / ".local" / "state" / "tiny" / name


def private(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise TinyError("Refusing insecure session file")
    return st


def listing(root):
    folder = directory(root)
    if not folder.exists():
        return []
    if folder.is_symlink():
        raise TinyError("Refusing a linked session directory")
    rows = [
        (private(p).st_mtime_ns, p.stem)
        for p in folder.glob("*.json")
        if ID.fullmatch(p.stem)
    ]
    return sorted(rows, reverse=True)


class Session:
    def __init__(self, root, *, resume=None, latest=False, save=True):
        self.folder = directory(root)
        if latest:
            rows = listing(root)
            if not rows:
                raise TinyError(
                    "No session in this checkout yet. Start with tiny or tiny ask."
                )
            resume = rows[0][1]
        if resume is not None and not ID.fullmatch(resume):
            raise TinyError("Expected the ID shown by tiny sessions")
        self.id = resume or secrets.token_hex(6)
        self.path = self.folder / (self.id + ".json")
        self.save = save
        self.pairs = []
        self.version = None
        if resume:
            if self.folder.is_symlink() or not self.path.exists():
                raise TinyError("No such session in this checkout")
            self.version = private(self.path).st_ino
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(rows, list) or any(
                not isinstance(pair, list)
                or len(pair) != 2
                or any(not isinstance(item, str) for item in pair)
                for pair in rows
            ):
                raise TinyError("Invalid Tiny session")
            self.pairs = rows

    def history(self):
        kept = []
        remaining = HISTORY_CHARS
        for question, answer in reversed(self.pairs[-MAX_PAIRS:]):
            if len(question) + len(answer) > remaining:
                if kept:
                    break
                question = question[: remaining // 2]
                answer = answer[: remaining - len(question)]
            remaining -= len(question) + len(answer)
            kept.append((question, answer))
        return [
            {"role": role, "content": text}
            for pair in reversed(kept)
            for role, text in zip(("user", "assistant"), pair)
        ]

    def append(self, question, answer):
        rows = self.pairs + [[question, answer]]
        if self.save:
            self.write(rows)
        self.pairs = rows

    def write(self, rows):
        import fcntl

        self.folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.folder.is_symlink():
            raise TinyError("Refusing a linked session directory")
        fd = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            current = private(self.path).st_ino if self.path.exists() else None
            if current != self.version:
                raise TinyError("Session was updated elsewhere. Resume it to continue.")
            with tempfile.NamedTemporaryFile(
                dir=self.folder, mode="w", encoding="utf-8", delete=False
            ) as f:
                tmp = Path(f.name)
                try:
                    json.dump(rows, f, ensure_ascii=False)
                    f.flush()
                    os.fsync(f.fileno())
                    os.replace(tmp, self.path)
                    self.version = private(self.path).st_ino
                finally:
                    tmp.unlink(missing_ok=True)
        finally:
            os.close(fd)
