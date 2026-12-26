"""Owner-only memory operations shared by native Studio and Hermes."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from uuid import uuid4

from . import provenance, secrets, threats


class JournalConflict(Exception):
    """An editor read an older version or tried to create a duplicate key."""


def _private(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077
            or info.st_uid != os.getuid()):
        raise PermissionError("use an owner-only journal and index without links")


def _key(key: str):
    if (not isinstance(key, str) or not key.strip() or "\0" in key or len(key) > 4000
            or len(key.encode()) > 4096 or secrets.contains_secret(key) or threats.first_threat(key, full=True)):
        raise ValueError("invalid or unsafe memory key")


def _text(text: str):
    if (not isinstance(text, str) or not text.strip() or "\0" in text or len(text) > 4000
            or secrets.contains_secret(text) or not provenance.injectable("fact", text, {}, None, full=True)[0]):
        raise ValueError("use safe, nonempty memory text up to 4000 characters")


def _checked(record):
    # Other journal writers can bypass the high-level fact checks.
    if record is not None and record.id:
        _key(record.key)
        _text(record.text)
    return record


class JournalMemory:
    """One trusted owner, one .agent file, main branch only."""

    native_journal = True

    def __init__(self, path):
        try:
            from .agent_store import AgentStore
        except ImportError as exc:
            raise ImportError("opening a .agent journal requires a Teresis build with native support") from exc

        self.path = Path(path).expanduser().absolute()
        if self.path.suffix != ".agent":
            raise ValueError("use a separate .agent journal")
        _private(self.path)
        _private(Path(str(self.path) + "-index"))
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._store = AgentStore(self.path)

    def close(self):
        self._store.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def browse(self, *, limit=50, offset=0):
        records, total = self._store.browse(limit=limit, offset=offset)
        return [_checked(r) for r in records], total

    def recall(self, query, *, k=5):
        if (not isinstance(query, str) or not query.strip() or len(query) > 2048
                or type(k) is not int or not 1 <= k <= 100):
            raise ValueError("use a search up to 2048 characters and 1 to 100 results")
        return [_checked(r) for r in self._store.search(query, k=k)]

    def get(self, key):
        _key(key)
        return _checked(self._store.get(key))

    def by_id(self, record_id):
        return _checked(self._store.by_id(record_id))

    def history(self, key, *, limit=50):
        _key(key)
        return [_checked(r) for r in self._store.history(key, limit=limit)]

    def replace(self, key, text, *, expected_id):
        _key(key)
        if key.startswith("@relation/") or (not expected_id and key.startswith("@import/")):
            raise ValueError("reserved journal key")
        if text is not None:
            _text(text)
        if expected_id:
            current = self._store.by_id(expected_id)
            if current is None or current.key != key:
                raise JournalConflict("memory changed, refresh before saving")
            if current.inputs:
                raise ValueError("manage derived records with their sources")
        elif text is None:
            raise ValueError("forget requires a current record ID")
        try:
            # The engine rechecks the ID under the journal writer lock.
            return self._store.replace(key, text, expected_id=expected_id)
        except ValueError as exc:
            if str(exc) == "record changed, reload before saving":
                raise JournalConflict(str(exc)) from None
            raise

    def remember(self, content, *, key=""):
        if key == "":
            key = "note/" + uuid4().hex
        mid = self.replace(key, content, expected_id=0)
        record = self.by_id(mid)
        if record is None:
            raise JournalConflict("memory changed after saving, refresh to see the latest version")
        return record
