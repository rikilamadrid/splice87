"""Shared primitives: errors, time, hashing, private files, redaction."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import splice_home

UTC = timezone.utc
SECRET = re.compile(r"(ya29\.[\w.-]+|1//[\w.-]+|EAA\w+|IG[A-Z]{2}\w{20,}|GOCSPX-[\w-]+|Bearer\s+\S+"
                    r"|(?:access_token|refresh_token|client_secret|code)=[^&\s]+)")


class Stop(Exception):
    """A refusal or a diagnosis. Its text never carries a credential and may be shown to the founder."""


class Remote(Stop):
    """The platform answered with an HTTP error."""

    def __init__(self, host, status):
        self.status = status
        meaning = {400: "parameter or permission refused", 401: "authorization must be renewed",
                   403: "access or quota refused", 404: "not found", 429: "temporary rate limit"}
        super().__init__(f"{host}: HTTP {status}, " + meaning.get(status, "check before retrying"))


class Unreachable(Stop):
    """No usable answer. The platform may or may not have acted."""


class Busy(Stop):
    """Another run holds this brand's lock."""


class Gone(Stop):
    """The confirmed account no longer has this post."""


class Withheld(Stop):
    """A person's decision, or a rule, that arrived while a post was being prepared. Not a platform failure."""


class Duplicate(Stop):
    """The account already holds this post."""


def home():
    """Private data of every brand. Never inside the skill or a repository."""
    return splice_home.data_home() / "distribution"


def now():
    return datetime.now().astimezone()


def iso(value=None):
    return (value or now()).isoformat(timespec="seconds")


def instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise Stop("A recorded time has no time zone")
    return dt


def pack(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(pack(value).encode()).hexdigest()


def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def private_dir(path):
    path = Path(path)
    if path.is_symlink():
        raise Stop(f"Symbolic link refused: {path.name}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def atomic(path, content):
    """Write a private file completely or not at all."""
    path = Path(path)
    if path.is_symlink():
        raise Stop(f"Symbolic link refused: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def save(path, data):
    atomic(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def clean(value):
    return SECRET.sub("[redacted]", str(value))[:240]


def compact(text):
    return " ".join((text or "").split()).casefold()
