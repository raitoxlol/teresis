"""Reconcile only the entries named in a committed Hermes memory event."""

from __future__ import annotations

import logging
import os
import stat
import tempfile
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .journal_memory import JournalConflict

log = logging.getLogger("teresis.hermes")
_FILES = {"memory": "MEMORY.md", "user": "USER.md"}


@contextmanager
def _source(home, target):
    """Hold the same lock as MemoryStore._mutate across the journal update."""
    directory = home / "memories"
    try:
        folder = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        # Older callback-only hosts have no local MemoryStore.
        yield None
        return
    try:
        import fcntl

        info = os.fstat(folder)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError("untrusted Hermes memory directory")

        @contextmanager
        def reader(name):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.getuid() or info.st_mode & 0o022):
                    raise PermissionError("untrusted Hermes memory file")
                yield stream

        name = _FILES[target]
        with reader(name + ".lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            with reader(name) as source:
                data = source.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ValueError("oversized Hermes memory file")
            text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            yield {entry.strip() for entry in text.split("\n§\n") if entry.strip()}
    finally:
        os.close(folder)


def _digest(text):
    return sha256(text.encode()).hexdigest() if text is not None else "-"


def _normalize(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").strip() if text is not None else None


def _pending(store):
    # Private journal directory. No text, tool arguments or session data on disk.
    return store.path.with_name(".mirror-" + _digest(store.path.name))


def _check_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("untrusted mirror directory")


def _original_id(marker):
    with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077
                or info.st_uid != os.getuid() or info.st_size > 10):
            raise PermissionError("untrusted mirror marker")
        return int(stream.read(10))


def _record(marker, record_id):
    marker.parent.mkdir(mode=0o700, exist_ok=True)
    _check_directory(marker.parent)
    if not marker.exists() and sum(1 for _ in marker.parent.iterdir()) >= 128:
        raise OSError("too many pending events")
    with tempfile.NamedTemporaryFile(dir=marker.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(str(record_id).encode("ascii"))
            out.flush()
            os.fsync(out.fileno())
            os.replace(tmp, marker)
        finally:
            tmp.unlink(missing_ok=True)


def _apply(store, target, old, new, marker, expected=None):
    """Pin the original ID across conflicts, including a retry after reopening."""
    prefix = "@hermes/" + target + "/"
    for _ in range(32):
        try:
            head, row = store.find_exact(prefix, old if old is not None else new)
            if old is None:
                if row is None:
                    store.replace(prefix + uuid4().hex, new, expected_id=0, expected_head=head,
                                  match=(prefix, new, 0))
                break
            if row is None or (expected is not None and row.id != expected):
                return
            expected = row.id
            if new is None:
                store.replace(row.key, None, expected_id=row.id)
            elif old != new:
                current, duplicate = store.find_exact(prefix, new)
                store.replace(row.key, None if duplicate else new, expected_id=row.id, expected_head=current,
                              match=(prefix, new, duplicate.id if duplicate else 0))
            break
        except JournalConflict:
            continue
    else:
        log.warning("Teresis memory mirror skipped after concurrent edits")
        _record(marker, expected or 0)
        return
    if os.path.lexists(marker.parent):
        _check_directory(marker.parent)
        marker.unlink(missing_ok=True)


def mirror(store, home, target, old, new, *, require_source):
    with _source(home, target) as entries:
        if entries is None and require_source:
            raise ValueError("missing built-in memory source")
        if entries is not None:
            old, new = _normalize(old), _normalize(new)
            # A batch commits before any callbacks. An intermediate replacement
            # may already be gone, or the previous text may have been re-added.
            if old in entries:
                old = None
            if new not in entries:
                new = None
            if old is None and new is None:
                return
            if old is not None and new is not None:
                _, original = store.find_exact("@hermes/" + target + "/", old)
                if original is None:
                    old = None
        marker = _pending(store) / f"{target}.{_digest(old)}.{_digest(new)}"
        expected = None
        if os.path.lexists(marker.parent):
            _check_directory(marker.parent)
            if entries is None and os.path.lexists(marker):
                expected = _original_id(marker)
        _apply(store, target, old, new, marker, expected)


def recover(store, home):
    """Only a writable profile with matching current Hermes state can recover."""
    folder = _pending(store)
    if not os.path.lexists(folder):
        return
    _check_directory(folder)
    for marker in folder.iterdir():
        fields = marker.name.split(".")
        if len(fields) != 3 or fields[0] not in _FILES:
            continue
        target, before, after = fields
        try:
            with _source(home, target) as entries:
                if entries is None:
                    continue
                expected = _original_id(marker)
                row = store.by_id(expected) if expected else None
                # The source may have changed again. Remove only the original
                # row if still obsolete, and add only a still-current value.
                old = None
                if (row and row.key.startswith("@hermes/" + target + "/")
                        and _digest(row.text) == before and row.text not in entries):
                    old = row.text
                new = next((text for text in entries if _digest(text) == after), None)
                if old is None and new is None:
                    marker.unlink(missing_ok=True)
                else:
                    _apply(store, target, old, new, marker, expected if old else None)
        except (OSError, RuntimeError, ValueError):
            log.warning("Teresis could not reconcile a pending memory update")
