"""Obsidian vault round trip: `teresis vault export DIR` and `teresis vault import DIR`.

One Markdown note per active memory, at ``DIR/<scope>/<slug>-<id8>.md``, with frontmatter
(``teresis_id``, ``scope``, ``kind``, ``key``, ``origin``, ``created``, ``updated``,
``revision``, ``checksum``) and the memory text as the body.

Safety rules, all enforced here:

* Nothing is written outside DIR: scope paths are sanitised, symlinked folders and notes are
  skipped, and every target is checked against the resolved DIR before writing.
* Notes with ``teresis: ignore`` in their frontmatter are never read into memory, rewritten or
  deleted. Export never overwrites a file that belongs to someone else.
* Change detection is by checksum: ``checksum`` is the body as exported, ``revision`` is the
  memory's revision at export. A note is matched by ``teresis_id``, not by path, so renaming
  or moving a note changes nothing.
* Import changes the database only. It never writes to the vault. A note edited in the vault
  while its memory also changed in the database is a conflict: nothing at all is applied and
  the command exits 2. ``--dry-run`` only prints the plan.
* A note missing from the vault is a delete only with ``--accept-deletes`` (a soft delete,
  recoverable), and only for memories the last export wrote (``.teresis-vault.json``). It is no
  delete while a ``.teresis-bak`` / ``.teresis-del`` copy of the note is still in the vault.
* No existing note is moved or removed unless a probe shows it can be hard-linked (so it can be put
  back without overwriting anything). Without hard links, export leaves such notes as they are.
* Export redacts credential-shaped text, and an export with no changes rewrites nothing.
* Written files and the folders they were installed in are fsynced before export returns; a sync
  failure ends the export with an error.

Core module, zero dependencies.
"""

from __future__ import annotations

import datetime as _dt
import errno
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Callable

from .clients import Grants
from . import lessons as _lessons
from . import provenance as _prov
from . import secrets as _secrets
from . import threats as _threats
from . import strength as _strength
from .citation import citation
from .store import _WRITE_PROVENANCE, Memory, MemoryStore, RevisionConflict

MANIFEST = ".teresis-vault.json"
SKIP_KINDS = ("episode", _prov.CANDIDATE_KIND)
MAX_NOTE_CHARS = 4000  # same cap as one MCP memory: a note is one statement, not a document
_SAFE_PART = re.compile(r"[^A-Za-z0-9._ -]+")
_FM_LINE = re.compile(r"^([A-Za-z0-9_]+):\s*(.*)$")
# A note moved aside by a replace or a removal that did not finish; group 1 is the note's file name.
_LEFTOVER = re.compile(r"^\.(.+)\.[0-9a-f]{12}\.teresis-(?:bak|del)$", re.DOTALL)


# --------------------------------------------------------------------------- notes
def checksum(body: str) -> str:
    text = body.replace("\r\n", "\n").strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _unquote(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] == '"':
        try:
            out = json.loads(val)
            return out if isinstance(out, str) else val
        except json.JSONDecodeError:
            return val[1:-1]
    if len(val) >= 2 and val[0] == val[-1] == "'":
        return val[1:-1].replace("''", "'")
    return val


def _split(text: str) -> tuple[str, str, bool]:
    """``(raw frontmatter lines, body, has_frontmatter)`` for a note's text."""
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return "", text, False
    end = text.find("\n---\n", 4)
    if end < 0:
        if text.rstrip().endswith("\n---") and text.find("\n---", 4) == len(text.rstrip()) - 4:
            end = len(text.rstrip()) - 4
        else:
            return "", text, False
    return text[4:end], text[end + 5:], True


_MANAGED_KEYS = frozenset({"teresis_id", "scope", "kind", "key", "origin", "agent", "tags", "created",
                           "updated", "revision", "checksum", "citation", "teresis_lesson", "review_only"})
_TOP_KEY = re.compile(r"^([^\s#\-][^:]*?):(?:\s|$)(.*)$")


def user_frontmatter(text: str) -> list[str]:
    """The user-owned frontmatter lines of a managed note: every top-level property Teresis does not
    write (``aliases``, ``cssclasses``, custom fields), with their indented list/map lines, and every
    ``#`` comment line (Teresis writes none), kept verbatim.
    ``tags`` is Teresis's only when it is the inline ``[..]`` form it renders; a block-list ``tags`` is the user's."""
    head, _, has = _split(text)
    if not has:
        return []
    out: list[str] = []
    mine = False
    for line in head.split("\n"):
        if line.lstrip().startswith("#"):
            out.append(line)
            continue
        m = _TOP_KEY.match(line)
        if m:
            key = m.group(1).strip().strip("\"'")
            mine = key not in _MANAGED_KEYS or (key == "tags" and not m.group(2).lstrip().startswith("["))
        if mine:
            out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return out


def parse(text: str) -> tuple[dict[str, str], str, bool]:
    """``(frontmatter, body, has_frontmatter)`` for a note's text."""
    head, body, has = _split(text)
    if not has:
        return {}, body, False
    fm: dict[str, str] = {}
    for line in head.splitlines():
        m = _FM_LINE.match(line)
        if m:
            fm[m.group(1)] = _unquote(m.group(2))
    return fm, body, True


def _iso(ts: float | None) -> str:
    return _dt.datetime.fromtimestamp(ts or 0, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _q(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _lesson_text(lesson: dict[str, Any]) -> str:
    return json.dumps(lesson, ensure_ascii=False) if lesson else ""


def _vault_checksum(content: str, lesson: dict[str, Any], *, slot: tuple[str, str | None] | None = None) -> str:
    if not lesson and slot is None:
        return checksum(content)
    return checksum(json.dumps([content, lesson, *slot] if slot is not None else [content, lesson], sort_keys=True))


def _note_body(m: Memory) -> str:
    return _lessons.summary(m.content, m.kind, m.meta)


def render(m: Memory, body: str, created: float, user_fm: list[str] | None = None) -> str:
    lines = ["---", f"teresis_id: {m.id}", f"scope: {_q(m.scope)}", f"kind: {_q(m.kind)}"]
    if lesson := _lessons.fields(m.kind, m.meta):
        lines.append(f"teresis_lesson: {_q(_lesson_text(lesson))}")
    if m.key:
        lines.append(f"key: {_q(m.key)}")
    lines.append(f"origin: {_prov.effective_origin(m.meta, m.source, m.kind)}")
    if _prov.requires_review(m.meta, m.source):
        lines.append("review_only: true")
    lines.append(f"citation: {_q(citation(m))}")
    if m.agent:
        lines.append(f"agent: {_q(m.agent)}")
    user_tags = any(_TOP_KEY.match(x) and x.startswith("tags:") for x in user_fm or ())
    if m.tags and not user_tags:
        lines.append("tags: [" + ", ".join(_q(t) for t in m.tags) + "]")
    lines += [f"created: {_iso(created)}", f"updated: {_iso(m.created_at)}",
              f"revision: {m.revision}", f"checksum: {checksum(body)}", *(user_fm or ()), "---", body.strip(), ""]
    return "\n".join(lines)


def slug(text: str, n: int = 48) -> str:
    words = re.findall(r"[a-z0-9]+", text.casefold())
    out = "-".join(words)[:n].strip("-")
    return out or "memory"


def scope_dir(scope: str) -> list[str]:
    """Folder parts for a scope, with traversal and odd characters removed."""
    parts = []
    for raw in (scope or "global").replace("\\", "/").split("/"):
        part = _SAFE_PART.sub("-", raw).strip(" .-")
        if part and part not in (".", ".."):
            parts.append(part[:80])
    return parts or ["global"]


def scope_of(rel: Path) -> str:
    parts = [p for p in rel.parent.parts if p not in ("", ".")]
    return "/".join(parts) or "global"


class Note:
    __slots__ = ("path", "rel", "fm", "body", "has_fm", "text")

    def __init__(self, path: Path, rel: Path, text: str):
        self.path, self.rel, self.text = path, rel, text
        self.fm, self.body, self.has_fm = parse(text)

    @property
    def ignored(self) -> bool:
        return str(self.fm.get("teresis", "")).strip().casefold() == "ignore"

    @property
    def mem_id(self) -> str | None:
        return (self.fm.get("teresis_id") or "").strip() or None

    @property
    def edited(self) -> bool:
        """The body differs from what export wrote (no checksum: treated as edited)."""
        want = self.fm.get("checksum")
        return not want or checksum(self.body) != want


def _root(vault: str | os.PathLike) -> Path:
    root = Path(vault).expanduser()
    if root.is_symlink():
        raise ValueError(f"vault {root} is a symlink; pass the real folder")
    return root.resolve()


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root)
        return True
    except ValueError:
        return False


def _exists(path: Path) -> bool:
    """True when anything is at ``path`` (a file, a symlink, a folder) or when we cannot tell."""
    try:
        os.lstat(path)
        return True
    except FileNotFoundError:
        return False
    except OSError:  # permission denied, a file where a folder should be: not provably absent
        return True


def _under(rel: str, folders: list[str]) -> bool:
    return any(f in ("", ".") or rel == f or rel.startswith(f.rstrip("/") + "/") for f in folders)


def scan(root: Path, unreadable: list[str] | None = None, bad_dirs: list[str] | None = None,
         leftovers: list[tuple[str, str | None, str]] | None = None) -> list[Note]:
    """Every Markdown note under ``root``, skipping hidden folders and anything symlinked.

    The walk is anchored to directory descriptors opened with O_NOFOLLOW, so a folder swapped for
    a symlink mid-scan can never lead outside ``root``. Notes that cannot be read as UTF-8 are
    skipped and their paths added to ``unreadable``; folders that cannot be listed are added to
    ``bad_dirs``. Moved-aside copies of notes are added to ``leftovers`` as
    ``(note path, teresis_id or None, copy path)``."""
    notes: list[Note] = []
    try:
        rfd = os.open(root, _DIR_FLAGS)
    except OSError:
        return notes

    def bad(rel: Path) -> None:
        if bad_dirs is not None and rel.parts:
            bad_dirs.append(rel.as_posix())

    def walk(dfd: int, rel_dir: Path) -> None:
        try:
            names = sorted(os.listdir(dfd))
        except OSError:
            bad(rel_dir)
            return
        subdirs: list[str] = []
        for name in names:
            try:
                st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode):
                if not name.startswith("."):
                    subdirs.append(name)
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if leftovers is not None and (aside := _LEFTOVER.match(name)):
                try:
                    fm = parse(_read_regular(name, dfd)[0].decode("utf-8"))[0]
                except (OSError, UnicodeDecodeError, Refused):
                    fm = {}
                leftovers.append(((rel_dir / aside.group(1)).as_posix(),
                                  (fm.get("teresis_id") or "").strip() or None, (rel_dir / name).as_posix()))
            if not name.endswith(".md") or name.startswith("."):
                continue
            rel = rel_dir / name
            try:
                data, _ = _read_regular(name, dfd)
                text = data.decode("utf-8")
            except (OSError, UnicodeDecodeError, Refused):
                if unreadable is not None:
                    unreadable.append(rel.as_posix())
                continue
            notes.append(Note(root / rel, rel, text))
        for name in subdirs:
            try:
                sfd = os.open(name, _DIR_FLAGS, dir_fd=dfd)
            except OSError:
                bad(rel_dir / name)
                continue
            try:
                walk(sfd, rel_dir / name)
            finally:
                os.close(sfd)

    try:
        walk(rfd, Path())
    finally:
        os.close(rfd)
    return notes


def _safe_rel(value: Any) -> bool:
    if not isinstance(value, str) or not value or value.startswith(("/", "\\")) or "\x00" in value:
        return False
    return ".." not in value.replace("\\", "/").split("/")


def _load_manifest(root: Path) -> tuple[dict[str, Any], bool, str | None]:
    """``(manifest, owned, raw_text)``: one strict parse for reading and for the overwrite decision.

    Missing manifest: empty and owned. Anything that is not a well-formed Teresis manifest: empty and
    not owned, so export leaves it alone and plan trusts nothing in it."""
    empty: dict[str, Any] = {"version": 1, "notes": {}}
    try:
        rfd = os.open(root, _DIR_FLAGS)
    except OSError:
        return empty, True, None
    try:
        try:
            raw, _ = _read_regular(MANIFEST, rfd)
        except FileNotFoundError:
            return empty, True, None
        except (OSError, Refused):
            return empty, False, None
    finally:
        os.close(rfd)
    try:
        text = raw.decode("utf-8")
        data = json.loads(text)
    except (UnicodeDecodeError, ValueError):
        return empty, False, None
    if not (isinstance(data, dict) and set(data) <= {"version", "notes"} and data.get("version") == 1
            and isinstance(data.get("notes"), dict)):
        return empty, False, None
    for k, v in data["notes"].items():
        if not (isinstance(k, str) and k and isinstance(v, dict)):
            return empty, False, None
        if not _safe_rel(v.get("path")):
            return empty, False, None
        for f in ("key", "scope"):
            if f in v and v[f] is not None and not isinstance(v[f], str):
                return empty, False, None
    return {"version": 1, "notes": dict(data["notes"])}, True, text


def _parse_manifest(root: Path) -> tuple[dict[str, Any], bool]:
    manifest, owned, _ = _load_manifest(root)
    return manifest, owned


class Refused(ValueError):
    """A vault write that would be unsafe (outside DIR, through a symlink, over a foreign file)."""


class SyncFailed(OSError, RuntimeError):
    """A written file or its folder could not be flushed to disk: the write may not survive a crash.
    A ``RuntimeError`` too, so the CLI reports it as an error instead of a traceback."""


_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
# What fsync on a folder raises where the platform or filesystem has no such operation.
_NO_DIR_FSYNC = frozenset(getattr(errno, name) for name in ("EINVAL", "ENOTSUP", "EOPNOTSUPP", "ENOSYS", "EROFS")
                          if hasattr(errno, name))


def _fsync_dir(dfd: int, path: Path) -> None:
    try:
        os.fsync(dfd)
    except OSError as exc:
        if exc.errno not in _NO_DIR_FSYNC:
            raise SyncFailed(exc.errno, f"could not sync folder {path}: {exc.strerror}") from None


def _fd_inside_root(root: Path, dfd: int) -> bool:
    """False when the folder behind ``dfd`` is no longer under ``root`` (moved away after it was opened).
    Without ``/proc/self/fd`` this cannot be told, and the answer is True."""
    if not os.path.isdir("/proc/self/fd"):
        return True
    try:
        Path(os.path.realpath(f"/proc/self/fd/{dfd}")).relative_to(root)
        return True
    except ValueError:
        return False


def _open_dir(root: Path, parts: tuple[str, ...] | list[str], *, create: bool) -> int:
    """A descriptor for ``root/parts``, walked one component at a time and never through a symlink.

    Every later operation goes through this descriptor, which stays pinned to the real folder
    even when its path is swapped for a symlink afterwards."""
    cur = os.open(root, _DIR_FLAGS)
    try:
        for part in parts:
            try:
                nxt = os.open(part, _DIR_FLAGS, dir_fd=cur)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, dir_fd=cur)
                except FileExistsError:
                    pass
                _fsync_dir(cur, Path(root, *parts))
                nxt = os.open(part, _DIR_FLAGS, dir_fd=cur)
            os.close(cur)
            cur = nxt
        return cur
    except SyncFailed:
        os.close(cur)
        raise
    except OSError as exc:
        os.close(cur)
        if isinstance(exc, FileNotFoundError):
            raise
        raise Refused(f"refusing to write through a symlink or non-folder: {Path(root, *parts)}") from None


def _read_regular(name: str, dir_fd: int) -> tuple[bytes, tuple[int, int]]:
    """``(content, (dev, ino))`` of the plain file ``name`` in ``dir_fd``; never follows a symlink."""
    fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise Refused(f"not a plain file: {name}")
        return fh.read(), (st.st_dev, st.st_ino)


def _ident(name: str, dir_fd: int) -> tuple[int, int] | None:
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return None
    return (st.st_dev, st.st_ino) if stat.S_ISREG(st.st_mode) else None


def _write_if_changed(root: Path, path: Path, text: str, expected_text: str | None = None) -> bool:
    """Atomically write ``text`` to ``path`` (inside ``root``) unless it already holds it.

    ``expected_text`` is the exact text the caller scanned: ``None`` means the note is new and nothing
    may be there. All work happens relative to a descriptor of the target folder opened component by
    component with O_NOFOLLOW, so a folder swapped for a symlink mid-write cannot redirect it. The
    temporary file is O_EXCL|O_NOFOLLOW. A new note is linked into place (never over anything); an
    existing one is replaced only while it is still the same plain file holding the same text."""
    rel = path.relative_to(root)
    name = rel.name
    try:
        dfd = _open_dir(root, rel.parent.parts, create=expected_text is None)
    except SyncFailed:
        raise
    except OSError as exc:
        raise Refused(f"cannot open the folder for {path}: {exc}") from None
    tmp = ""
    try:
        old_id = None
        old_data = b""
        try:
            old_data, old_id = _read_regular(name, dfd)
        except FileNotFoundError:
            pass
        except (OSError, Refused) as exc:
            raise Refused(f"refusing to replace a file it cannot read: {path} ({exc})") from None
        if expected_text is None:
            if old_id is not None:
                raise Refused(f"refusing to replace a file that appeared at {path}")
        else:
            if old_id is None:
                raise Refused(f"the note disappeared before it could be rewritten: {path}")
            try:
                current = old_data.decode("utf-8")
            except UnicodeDecodeError:
                raise Refused(f"refusing to replace a file it cannot read: {path}") from None
            if current == text:
                return False
            if current != expected_text:
                raise Refused(f"refusing to replace a note that changed since it was read: {path}")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        for _ in range(16):
            tmp = f".{name}.{os.urandom(6).hex()}.teresis-tmp"
            try:
                fd = os.open(tmp, flags, 0o666, dir_fd=dfd)
                break
            except FileExistsError:
                continue
        else:
            tmp = ""
            raise Refused(f"could not create a temporary file next to {path}")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            try:
                fh.flush()
                os.fsync(fh.fileno())
            except OSError as exc:
                raise SyncFailed(exc.errno, f"could not sync {path}: {exc.strerror}") from None
        if not _fd_inside_root(root, dfd):
            raise Refused(f"the folder was moved out of the vault while writing: {path}")
        if old_id is None:
            try:
                os.link(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
            except FileExistsError:
                raise Refused(f"refusing to replace a file that appeared at {path}") from None
            except OSError as exc:  # no atomic no-replace install here: refuse rather than overwrite unchecked
                raise Refused(f"cannot safely create {path} without hard links: {exc}") from None
        else:
            # Before anything moves: both the install (tmp) and putting the note back (name) need a link.
            _require_hard_links(dfd, (tmp, name), path)
            try:
                now, now_id = _read_regular(name, dfd)
            except (OSError, Refused):
                now, now_id = b"", None
            if now_id != old_id or now != old_data:
                raise Refused(f"refusing to replace a file that changed while writing: {path}")
            bak = f".{name}.{os.urandom(6).hex()}.teresis-bak"
            os.rename(name, bak, src_dir_fd=dfd, dst_dir_fd=dfd)
            try:
                moved, moved_id = _read_regular(bak, dfd)
            except (OSError, Refused):
                moved, moved_id = b"", None
            if moved_id == old_id and moved == old_data:
                try:
                    os.link(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
                except FileExistsError:  # a save recreated the note: it wins, and the old copy stays too
                    _fsync_dir(dfd, path.parent)
                    raise Refused(f"refusing to replace a file that appeared at {path}; "
                                  f"previous copy kept at {path.parent / bak}") from None
                except OSError as exc:
                    # No atomic no-replace install here. Restore only with another no-replace link: a
                    # rename could land on top of a save made since the original was moved aside.
                    try:
                        os.link(bak, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
                    except OSError:
                        _fsync_dir(dfd, path.parent)
                        raise Refused(f"cannot safely replace {path} without hard links; "
                                      f"original kept at {path.parent / bak} ({exc})") from None
                    _unlink_quiet(bak, dfd)
                    _fsync_dir(dfd, path.parent)
                    raise Refused(f"cannot safely replace {path} without hard links: {exc}") from None
                _unlink_quiet(bak, dfd)
            else:
                try:  # a save landed just before the move: put it back, never overwrite anything new
                    os.link(bak, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
                    _unlink_quiet(bak, dfd)
                    _fsync_dir(dfd, path.parent)
                except OSError:
                    pass
                raise Refused(f"refusing to replace a file that changed while writing: {path}")
        _unlink_quiet(tmp, dfd)
        tmp = ""
        _fsync_dir(dfd, path.parent)
        return True
    finally:
        if tmp:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
        os.close(dfd)


def _unlink_quiet(name: str, dir_fd: int) -> None:
    try:
        os.unlink(name, dir_fd=dir_fd)
    except OSError:
        pass


def _require_hard_links(dfd: int, names: tuple[str, ...], path: Path) -> None:
    """Raise ``Refused`` unless each of ``names`` in ``dfd`` can be hard-linked right now.

    Called before an existing note is moved: it can only be put back without overwriting by linking
    it, which filesystems such as vfat and exFAT cannot do (nor may we link some other users' files).
    Only a throwaway probe link is created; nothing is moved or changed."""
    for name in names:
        probe = f".teresis-probe-{os.urandom(8).hex()}"  # short: a long note name must still fit
        try:
            os.link(name, probe, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            raise Refused(f"the note disappeared before it could be changed: {path}") from None
        except OSError as exc:
            raise Refused(f"cannot safely change {path} without hard links; nothing was moved ({exc})") from None
        _unlink_quiet(probe, dfd)


def _remove_note(root: Path, note: Note) -> bool:
    """Delete one unedited managed note, only if it is still the plain file that was scanned. Where
    it cannot be hard-linked (so not put back), it is left alone and False is returned.

    Every folder on the way is opened without following symlinks and all later operations (both rename
    operands included) are anchored to that descriptor. The note is moved aside by name inside its real
    folder, re-checked there, and only then unlinked; if something else took its place in the meantime it is put back untouched."""
    name = note.rel.name
    try:
        dfd = _open_dir(root, note.rel.parent.parts, create=False)
    except OSError:
        return False
    aside = ""
    try:
        data, ident = _read_regular(name, dfd)
        if data.decode("utf-8") != note.text:
            return False
        aside = f".{name}.{os.urandom(6).hex()}.teresis-del"
        if not _fd_inside_root(root, dfd):
            raise Refused(f"the folder was moved out of the vault: {note.path}")
        _require_hard_links(dfd, (name,), note.path)
        os.rename(name, aside, src_dir_fd=dfd, dst_dir_fd=dfd)
        try:
            moved, moved_id = _read_regular(aside, dfd)
        except (OSError, Refused):
            moved, moved_id = b"", None
        if moved_id == ident and moved == data:
            os.unlink(aside, dir_fd=dfd)
            aside = ""
            return True
        try:  # not what we checked: restore it without overwriting anything new
            os.link(aside, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
            os.unlink(aside, dir_fd=dfd)
            aside = ""
        except OSError:
            aside = ""  # something new sits at the name; the moved file stays beside it, not deleted
        return False
    except (OSError, UnicodeDecodeError, Refused):
        return False
    finally:
        os.close(dfd)


def _active(store: MemoryStore, scope: str | None) -> list[Memory]:
    active, params = store._active_sql("m")
    sql = f"SELECT * FROM memories m WHERE {active} AND m.kind NOT IN ({','.join('?' * len(SKIP_KINDS))})"
    params = [*params, *SKIP_KINDS]
    if scope:
        s = scope.strip("/") or "global"
        sql += " AND (m.scope=? OR substr(m.scope, 1, ?)=?)"
        params += [s, len(s) + 1, s + "/"]
    return [Memory.from_row(r) for r in store._q(sql + " ORDER BY m.created_at, m.id", params)]


def _fm_vs(n: Note, key: str | None, scope: str | None) -> bool:
    """The note's frontmatter ``key`` or ``scope`` differs from the given baseline."""
    fm_key = (n.fm.get("key") or "").strip() or None
    fm_scope = (n.fm.get("scope") or "").strip().strip("/") or None
    return fm_key != key or (fm_scope is not None and fm_scope != scope)


def _fm_edit_entry(n: Note, entry: dict[str, Any] | None, m: Memory | None) -> bool:
    """Compare to the last export, using the prior memory for fields absent from the manifest."""
    entry = entry or {}
    if "lesson_checksum" in entry:
        if checksum(n.fm.get("teresis_lesson", "")) != entry["lesson_checksum"]:
            return True
    elif m is not None and _fm_lesson_edit(n, m):
        return True
    if "key" in entry or "scope" in entry:
        if m is not None:
            key = entry["key"] if "key" in entry else _red(m.key)
            scope = entry["scope"] if "scope" in entry else _red(m.scope)
        else:
            key, scope = entry.get("key"), entry.get("scope")
            if "scope" not in entry:
                scope = (n.fm.get("scope") or "").strip().strip("/") or None
        return _fm_vs(n, key, scope)
    return m is not None and _fm_vs(n, _red(m.key), _red(m.scope))


def _fm_lesson_edit(n: Note, m: Memory) -> bool:
    lesson = _secrets.redact_fields(meta=_lessons.fields(m.kind, m.meta))[2]
    try:
        note_lesson = _lessons.normalize(m.kind, json.loads(n.fm["teresis_lesson"])) if "teresis_lesson" in n.fm else {}
    except ValueError:
        return True
    return note_lesson != lesson


def _fm_edit(n: Note, m: Memory | None) -> bool:
    """Check the managed frontmatter against the memory's current values."""
    return m is not None and (_fm_vs(n, _red(m.key), _red(m.scope)) or _fm_lesson_edit(n, m))


def _in_scope(scope: str | None, restrict: str | None) -> bool:
    if not restrict:
        return True
    r = restrict.strip("/") or "global"
    s = (scope or "global").strip("/") or "global"
    return s == r or s.startswith(r + "/")


def _head(store: MemoryStore, memory_id: str, allowed: Callable[[str], bool] | None = None) -> Memory | None:
    """The current version a (possibly superseded) id leads to, or None when it is gone."""
    seen: set[str] = set()
    cur = store.get(memory_id)
    while cur is not None and cur.superseded_by and cur.id not in seen:
        if allowed is not None and not allowed(cur.scope):
            return None
        seen.add(cur.id)
        cur = store.get(cur.superseded_by)
    if cur is None or cur.retired:
        return None
    if allowed is not None and not allowed(cur.scope):
        return None
    return cur


def _forgotten(store: MemoryStore, memory_id: str, allowed: Callable[[str], bool] | None = None) -> bool:
    """The id was forgotten in this database: hard-deleted (tombstone) or soft-deleted."""
    m = store.get(memory_id)
    if m is None:
        return store.is_tombstoned(memory_id, allowed=allowed)
    seen: set[str] = set()
    while m is not None and m.superseded_by and m.id not in seen:
        if allowed is not None and not allowed(m.scope):
            return False
        seen.add(m.id)
        nxt = store.get(m.superseded_by)
        if nxt is None:
            return store.is_tombstoned(m.superseded_by, allowed=allowed)
        m = nxt
    return m is not None and m.deleted_at is not None and (allowed is None or allowed(m.scope))


def _first_created(store: MemoryStore, m: Memory, allowed: Callable[[str], bool] | None = None) -> float:
    chain = store.history(m.id, allowed=allowed)
    return chain[0].created_at if chain else m.created_at


def _red(value: str | None) -> str | None:
    return None if value is None else _secrets.redact_secrets(value)[0]


def _redacted(m: Memory) -> tuple[Memory, bool]:
    """A copy of ``m`` whose text, slot, scope, tags and author carry no credential-shaped text."""
    body = _red(m.content) or ""
    key, scope = _red(m.key), _red(m.scope) or "global"
    tags = [_red(t) or "" for t in m.tags]
    meta = dict(m.meta or {})
    if lesson := _lessons.fields(m.kind, meta):
        meta["lesson"] = _secrets.redact_fields(meta=lesson)[2]
    if meta.get("agent"):
        meta["agent"] = _red(str(meta["agent"]))
    changed = (body, key, scope, tags, meta) != (m.content, m.key, m.scope, m.tags, m.meta)
    out = Memory(**{**m.__dict__, "content": body, "key": key, "scope": scope, "tags": tags, "meta": meta})
    return out, changed


def _claimed_checksum(body: str, lesson: dict[str, Any], slot: tuple[str, str | None] | None) -> str:
    if slot is not None:
        slot = (_red(slot[0].strip("/")) or "global", _red(slot[1]))
    return _vault_checksum(_red(body) or "", _secrets.redact_fields(meta=lesson)[2], slot=slot)


def _restored_edit(note: Note, m: Memory) -> bool:
    """Compare a restored file to the imported and current versions, even without a manifest."""
    try:
        lesson = _lessons.normalize(note.fm.get("kind"), json.loads(note.fm.get("teresis_lesson", "{}")))
    except ValueError:
        return True
    incoming = _claimed_checksum(note.body.strip(), lesson, (note.fm.get("scope") or m.scope,
                                 (note.fm.get("key") or "").strip() or None))
    current = _claimed_checksum(_note_body(m), _lessons.fields(m.kind, m.meta), (m.scope, m.key))
    return incoming not in (current, m.meta.get("vault_checksum"))


# --------------------------------------------------------------------------- export
def export(store: MemoryStore, vault: str | os.PathLike, *, scope: str | None = None,
           allowed: Callable[[str], bool] | None = None) -> dict[str, Any]:
    if allowed is not None:
        if scope is None or not allowed(scope):
            raise PermissionError("vault export needs a scope covered by this client's read grants")
        can_read = allowed
        allowed = lambda s: _in_scope(s, scope) and can_read(s)
    root = _root(vault)
    root.mkdir(parents=True, exist_ok=True)
    unreadable: list[str] = []
    bad_dirs: list[str] = []
    notes = scan(root, unreadable, bad_dirs)
    by_id: dict[str, Note] = {}
    duplicate_ids: set[str] = set()
    ignored_ids: set[str] = set()
    for n in notes:
        if n.mem_id and n.ignored:
            ignored_ids.add(n.mem_id)
        elif n.mem_id:
            if n.mem_id in by_id:
                duplicate_ids.add(n.mem_id)
            by_id.setdefault(n.mem_id, n)
    # A note for an older version is carried forward to the current one, in place.
    carried: dict[str, Note] = {}
    for mid, n in by_id.items():
        head = _head(store, mid, allowed)
        if head is not None and head.id != mid and head.id not in by_id:
            carried.setdefault(head.id, n)
    claims: dict[str, Note] = {n.rel.as_posix(): n for n in notes if not n.has_fm or
                               (not n.mem_id and not n.ignored)}
    manifest, owned, manifest_text = _load_manifest(root)
    report: dict[str, Any] = {"vault": str(root), "written": [], "unchanged": 0, "skipped": [], "redacted": 0,
                              "removed": [], "kept_edited": []}
    used: set[str] = set()
    for m in _active(store, scope):
        if allowed is not None and not allowed(m.scope):
            continue
        shown, changed = _redacted(m)
        if changed:
            report["redacted"] += 1
        body = _note_body(shown)
        note = by_id.get(m.id)
        carried_from = None
        restored_claim = False
        if note is None and m.id in carried:
            cn = carried[m.id]
            old = store.get(cn.mem_id) if cn.mem_id else None
            cscope = (old.scope if old is not None else
                      (manifest["notes"].get(cn.mem_id) or {}).get("scope") or scope_of(cn.rel))
            if _in_scope(cscope, scope):
                note, carried_from = cn, old
        if note is None and (m.meta or {}).get("vault_root") == str(root):
            foreign_id = m.meta.get("vault_note_id")
            restored = by_id.get(foreign_id)
            if restored is not None and store.get(foreign_id) is None:
                if foreign_id in duplicate_ids or not _in_scope(restored.fm.get("scope"), scope):
                    report["skipped"].append({"id": m.id, "path": restored.rel.as_posix(),
                                              "reason": "restored note has multiple copies or is outside the export scope"})
                    continue
                note, restored_claim = restored, True
            plain = claims.get(str((m.meta or {}).get("vault_path") or ""))
            if note is None and plain is not None \
                    and checksum(plain.body if plain.has_fm else plain.text) == checksum(_note_body(m)):
                if plain.has_fm:  # the user's own frontmatter: leave the note exactly as it is
                    report["unchanged"] += 1
                    continue
                note = plain  # a plain note imported earlier: give it frontmatter in place
        if note is None and (m.id in ignored_ids or m.meta.get("vault_note_id") in ignored_ids):
            report["skipped"].append({"id": m.id, "reason": "its note is marked teresis: ignore"})
            continue
        if note is not None:
            # A vault edit not yet in the database is never overwritten; one already imported
            # (its text is this version's text) is rewritten in place with the new id.
            pending = _restored_edit(note, m) if restored_claim else note.mem_id and (
                (note.edited and checksum(note.body) not in (checksum(_note_body(m)), checksum(body)))
                or (note.mem_id == m.id and _fm_edit(note, m))
                or (note.mem_id != m.id and _fm_edit_entry(note, manifest["notes"].get(note.mem_id), carried_from)
                    and _fm_edit(note, m)))
            if note.ignored or pending:
                report["skipped"].append({"id": m.id, "path": note.rel.as_posix(),
                                          "reason": "edited in the vault; run vault import first"})
                manifest["notes"][m.id] = (manifest["notes"].get(m.id) or manifest["notes"].get(note.mem_id or "")
                                           or {"path": note.rel.as_posix()})
                continue
            path = note.path
        else:
            rel = Path(*scope_dir(shown.scope), f"{slug(body)}-{m.id[:8]}.md")
            path = root / rel
            # Anything already at the path (a note, an unreadable or binary file, a symlink) is
            # someone else's: never replace it.
            if rel.as_posix() in used or _exists(path) or _under(rel.as_posix(), bad_dirs):
                report["skipped"].append({"id": m.id, "path": rel.as_posix(), "reason": "path holds another file"})
                continue
        text = render(shown, body, _first_created(store, m, allowed),
                      user_frontmatter(note.text) if note is not None else None)
        used.add(path.relative_to(root).as_posix())
        try:
            wrote = _write_if_changed(root, path, text, note.text if note is not None else None)
        except SyncFailed:
            raise
        except (Refused, OSError) as exc:
            report["skipped"].append({"id": m.id, "path": path.relative_to(root).as_posix(), "reason": str(exc)})
            continue
        if wrote:
            report["written"].append(path.relative_to(root).as_posix())
        else:
            report["unchanged"] += 1
        manifest["notes"][m.id] = {"path": path.relative_to(root).as_posix(), "key": shown.key,
                                   "scope": shown.scope}
        if shown.kind == "lesson":
            lesson = _lessons.fields(shown.kind, shown.meta)
            manifest["notes"][m.id]["lesson_checksum"] = checksum(_lesson_text(lesson))
    # A note whose memory was forgotten goes too, unless the user edited it (then it is kept and
    # reported). Only ids this database itself forgot are pruned, never unknown ones.
    keep_ids: set[str] = set()
    for n in notes:
        if not n.mem_id or n.ignored or not _in_scope(n.fm.get("scope"), scope):
            continue
        if not _forgotten(store, n.mem_id, allowed):
            continue
        rel = n.rel.as_posix()
        if n.edited or user_frontmatter(n.text) or _fm_edit_entry(n, manifest["notes"].get(n.mem_id), store.get(n.mem_id)) \
                or _fm_edit(n, store.get(n.mem_id)):
            report["kept_edited"].append({"id": n.mem_id, "path": rel,
                                          "reason": "memory was forgotten but the note was edited in the vault"})
            keep_ids.add(n.mem_id)
        elif _remove_note(root, n):
            report["removed"].append(rel)
        else:
            report["skipped"].append({"id": n.mem_id, "path": rel, "reason":
                                      "memory was forgotten but its note could not be removed safely (it changed, "
                                      "or this folder has no hard links); delete it yourself"})
    # Forget manifest entries for ids that no longer have a note or a current memory.
    present = {n.mem_id for n in scan(root) if n.mem_id}
    manifest["notes"] = {k: v for k, v in sorted(manifest["notes"].items())
                         if k in keep_ids or k in present
                         or (allowed is not None and (not v.get("scope") or not allowed(v["scope"])
                                                      or not _in_scope(v["scope"], scope)))
                         or str(v.get("path") or "") in unreadable or _under(str(v.get("path") or ""), bad_dirs)}
    if not owned:
        report["skipped"].append({"path": MANIFEST, "reason": "a file that is not a Teresis manifest is there"})
        return report
    try:
        _write_if_changed(root, root / MANIFEST, json.dumps(manifest, indent=1, sort_keys=True) + "\n",
                          manifest_text)
    except SyncFailed:
        raise
    except (Refused, OSError) as exc:
        report["skipped"].append({"path": MANIFEST, "reason": str(exc)})
    rfd = os.open(root, _DIR_FLAGS)
    try:
        _fsync_dir(rfd, root)
    finally:
        os.close(rfd)
    return report


# --------------------------------------------------------------------------- import
def plan(store: MemoryStore, vault: str | os.PathLike, *, accept_deletes: bool = False,
         scope: str | None = None, allowed: Callable[[str], bool] | None = None) -> dict[str, Any]:
    root = _root(vault)
    if not root.is_dir():
        raise ValueError(f"no vault folder at {root}")
    out: dict[str, Any] = {"vault": str(root), "creates": [], "updates": [], "deletes": [], "conflicts": [],
                           "ignored": [], "skipped": [], "blocked_forgotten": [], "unchanged": 0}
    if scope:
        out["scope"] = scope.strip("/") or "global"
    claimed: dict[str, str] = {}
    restored_claims: dict[str, str] = {}
    manifest = _parse_manifest(root)[0]
    active, params = store._active_sql("m")
    # Match the partial index, then verify the actual root and path below.
    for r in store._q(f"""SELECT id, meta, scope FROM memories m WHERE {active}
                          AND instr(m.meta,'"vault_root"') AND instr(m.meta,'"vault_path"')
                          ORDER BY m.scope, m.created_at DESC, m.rowid""", params):
        if allowed is not None and not allowed(r["scope"]):
            continue
        meta = json.loads(r["meta"] or "{}")
        if meta.get("vault_root") == str(root) and meta.get("vault_path"):
            claimed[str(meta["vault_path"])] = r["id"]
            if meta.get("vault_note_id"):
                restored_claims[meta["vault_note_id"]] = r["id"]
    seen_ids: set[str] = set()
    unreadable: list[str] = []
    bad_dirs: list[str] = []
    leftovers: list[tuple[str, str | None, str]] = []
    notes = scan(root, unreadable, bad_dirs, leftovers)
    out["skipped"] += [{"path": rel, "reason": "not readable as UTF-8 text"} for rel in unreadable]
    out["skipped"] += [{"path": rel, "reason": "folder cannot be read"} for rel in bad_dirs]
    copies: dict[str, list[Note]] = {}
    for n in notes:
        if n.mem_id:
            seen_ids.add(n.mem_id)  # an ignored or duplicated note still means "not deleted"
            if n.mem_id in restored_claims:
                seen_ids.add(restored_claims[n.mem_id])
            if not n.ignored:
                copies.setdefault(n.mem_id, []).append(n)
    reported: set[str] = set()
    for n in notes:
        rel = n.rel.as_posix()
        if n.ignored:
            out["ignored"].append(rel)
            continue
        mid = n.mem_id
        local = store.get(mid) if mid else None
        if local is not None and allowed is not None and not allowed(local.scope):
            local = None
        body = (n.body if n.has_fm else n.text).strip()
        kind = (n.fm.get("kind") or "fact").strip() or "fact"
        lesson = {}
        has_lesson = "teresis_lesson" in n.fm
        if has_lesson:
            try:
                lesson = _lessons.normalize(kind, json.loads(n.fm["teresis_lesson"]))
            except ValueError:
                out["skipped"].append({"path": rel, "reason": "invalid teresis_lesson frontmatter"})
                continue
            problem = next((problem for _, value in _lessons.lines(lesson)
                            if (problem := _note_problem(value))), None)
            if problem:
                out["skipped"].append({"path": rel, "reason": problem})
                continue
        foreign_id = None
        prior_id = claimed.get(rel)
        restored_id = restored_claims.get(mid)
        review_flag = (str(n.fm.get("review_only", "")).strip().casefold() in ("true", "yes", "1")
                       or (n.fm.get("origin") or "").strip() == _prov.AUTO_CANDIDATE)
        if (mid and (kind == "lesson" or review_flag) and len(copies[mid]) == 1 and local is None
                and not _forgotten(store, mid, allowed)):
            foreign_id, mid = mid, None
            if restored_id and prior_id and restored_id != prior_id:
                out["conflicts"].append({"id": restored_id, "path": rel, "content": body,
                                         "reason": "this path is already claimed by another vault note"})
                continue
            prior_id = restored_id or prior_id
        if mid:
            m = local
            if m is not None and not _in_scope(m.scope, scope):
                continue
            if m is None and scope and not _in_scope(n.fm.get("scope"), scope):
                continue
            if _forgotten(store, mid, allowed):
                if mid not in reported:
                    reported.add(mid)
                    out["blocked_forgotten"].append({"id": mid, "path": rel,
                                                     "reason": "memory was forgotten; the note is not imported"})
                continue
            fm_key = (n.fm.get("key") or "").strip() or None
            fm_scope = (n.fm.get("scope") or "").strip().strip("/") or None
            key_edit = m is not None and fm_key != _red(m.key)
            scope_edit = m is not None and fm_scope is not None and fm_scope != _red(m.scope)
            stored_lesson = _lessons.fields(m.kind, m.meta) if m is not None else {}
            if m is not None and has_lesson and _lessons.lesson_kind(m.kind, m.meta) != "lesson":
                out["skipped"].append({"path": rel, "reason": "teresis_lesson requires a lesson memory"})
                continue
            lesson_edit = lesson != stored_lesson
            changed = n.edited or key_edit or scope_edit or lesson_edit
            if len(copies.get(mid, ())) > 1:
                if mid not in reported and (lesson_edit or any(
                        c.edited or c.fm.get("key") != n.fm.get("key") or c.fm.get("scope") != n.fm.get("scope")
                        or c.fm.get("teresis_lesson") != n.fm.get("teresis_lesson") for c in copies[mid])):
                    reported.add(mid)
                    out["conflicts"].append({"id": mid, "path": rel,
                                             "paths": [c.rel.as_posix() for c in copies[mid]],
                                             "reason": f"{len(copies[mid])} notes claim this memory and at least "
                                                       "one was edited; keep one of them"})
                if mid in reported:
                    continue
            if not changed:
                out["unchanged"] += 1
                continue
            entry = {"id": mid, "path": rel, "content": body}
            if (m is None or m.retired
                    or n.fm.get("revision") not in
                    (m.revision, *getattr(m, "legacy_revisions", (m.legacy_revision,)))):
                entry["reason"] = ("no memory with this id in this database" if m is None else
                                   "memory changed in the database since export")
                out["conflicts"].append(entry)
                continue
            if scope_edit and not _in_scope(fm_scope, scope):
                entry["reason"] = f"scope changed to {fm_scope}, outside --scope {out.get('scope')}"
                out["conflicts"].append(entry)
                continue
            if body == _note_body(m) and not key_edit and not scope_edit and not lesson_edit:
                out["unchanged"] += 1
                continue
            problem = _note_problem(body)
            if problem:
                out["skipped"].append({**entry, "reason": problem})
                continue
            entry["revision"] = m.revision
            if lesson_edit or stored_lesson:
                entry["lesson"] = lesson
            if key_edit:
                entry["key"] = fm_key
            if scope_edit:
                entry["scope"] = fm_scope
            target_key = entry.get("key", m.key)
            if (key_edit or scope_edit) and target_key:
                target_scope = entry.get("scope", m.scope)
                entry.update(slot_scope=target_scope, slot_key=target_key,
                             slot_occupant=_slot_occupant(store, target_scope, target_key))
            out["updates"].append(entry)
            continue
        problem = _note_problem(body)
        if problem:
            if problem != "empty":
                out["skipped"].append({"path": rel, "reason": problem})
            continue
        prior_memory = store.get(prior_id) if prior_id else None
        nscope = (n.fm.get("scope") or "").strip("/") or (
            prior_memory.scope if foreign_id and prior_memory else scope_of(n.rel))
        key = (n.fm.get("key") or "").strip() or None
        if not _in_scope(nscope, scope):
            continue
        projected = _lessons.search_content(body, lesson)
        gone = store.vault_claim_tombstones(str(root), {projected, _red(projected) or ""}, allowed=allowed)
        if gone:
            out["blocked_forgotten"].append({"id": gone[0], "path": rel,
                                             "reason": "this text was forgotten from this vault; the note is not imported"})
            continue
        prior = prior_id
        if prior is not None:
            m = prior_memory
            stored_lesson = _lessons.fields(m.kind, m.meta) if m is not None else {}
            redacted_lesson = _secrets.redact_fields(meta=lesson)[2]
            incoming_checksum = _claimed_checksum(body, lesson, (nscope, key) if foreign_id else None)
            current_checksum = _claimed_checksum(_note_body(m), stored_lesson,
                                                 (m.scope, m.key) if foreign_id else None) if m else None
            if m is not None and foreign_id and m.meta.get("vault_note_id") != foreign_id:
                out["conflicts"].append({"id": prior, "path": rel, "content": body,
                                         "reason": "this path is already claimed by another vault note"})
            elif m is not None and not _in_scope(m.scope, scope):
                out["conflicts"].append({"id": prior, "path": rel, "content": body,
                                         "reason": f"claimed by a memory in {m.scope}, outside --scope {out.get('scope')}"})
            elif m is not None and incoming_checksum == current_checksum:
                out["unchanged"] += 1
            elif m is not None and (vb := (m.meta or {}).get("vault_checksum")) and \
                    current_checksum != vb:
                if incoming_checksum == vb:
                    out["unchanged"] += 1  # only the database changed since the import
                else:
                    out["conflicts"].append({"id": prior, "path": rel, "content": body,
                                             "reason": "memory changed in the database since this note was imported"})
            elif m is not None and not (m.meta or {}).get("vault_checksum") and m.source != "vault:import":
                base = next((v for v in reversed(store.history(m.id, allowed=allowed))
                             if v.source == "vault:import"), None)
                if (base is not None and body_matches(base.content, projected)
                        and _lessons.fields(base.kind, base.meta) == redacted_lesson):
                    out["unchanged"] += 1  # only the database changed since the import
                else:
                    out["conflicts"].append({"id": prior, "path": rel, "content": body,
                                             "reason": "memory changed in the database since this note was imported"})
            elif m is not None:
                entry = {"id": prior, "path": rel, "content": body, "revision": m.revision}
                if _lessons.lesson_kind(m.kind, m.meta) == "lesson" and (has_lesson or stored_lesson):
                    entry["lesson"] = lesson
                if foreign_id:
                    entry["vault_note_id"] = foreign_id
                    if key != m.key:
                        entry["key"] = key
                    if nscope != m.scope:
                        entry["scope"] = nscope
                    if key and ("scope" in entry or "key" in entry):
                        entry.update(slot_scope=nscope, slot_key=key, slot_occupant=_slot_occupant(store, nscope, key))
                out["updates"].append(entry)
            continue
        if not foreign_id and not lesson and store.find(body, scope=nscope) is not None:
            out["unchanged"] += 1
            continue
        entry = {"path": rel, "scope": nscope, "content": body, "kind": kind}
        if foreign_id:
            entry["vault_note_id"] = foreign_id
            if key:
                slot_scope = _red(nscope) or "global"
                if allowed is not None and not allowed(slot_scope):
                    out["conflicts"].append({"path": rel, "reason": "resulting slot is outside the allowed scope"})
                    continue
                holder = _slot_occupant(store, slot_scope, _red(key))
                if holder is not None:
                    out["conflicts"].append({"id": holder, "path": rel, "content": body,
                                             "reason": "another memory already uses this scope and key"})
                    continue
                entry["key"] = key
        if lesson:
            entry["lesson"] = lesson
        if (str(n.fm.get("review_only", "")).strip().casefold() in ("true", "yes", "1")
                or (n.fm.get("origin") or "").strip() == _prov.AUTO_CANDIDATE):
            entry["review_only"] = True
        out["creates"].append(entry)
    # A note an unfinished export moved aside is not one the user deleted: match it by path or by id.
    aside_by_path = {note_path: copy for note_path, _, copy in leftovers}
    aside_by_id = {mem_id: copy for _, mem_id, copy in leftovers if mem_id}
    for mid, info in sorted(manifest["notes"].items()):
        if mid in seen_ids or not _safe_rel(info.get("path")):
            continue
        m = store.get(mid)
        if m is None or m.retired or not _in_scope(m.scope, scope):
            continue
        if allowed is not None and not allowed(m.scope):
            continue
        rel = str(info.get("path") or "")
        if rel and (_exists(root / rel) or _under(rel, bad_dirs)):
            continue  # a file may still be at the exported path (unreadable, symlinked): not a delete
        if copy := aside_by_id.get(mid) or aside_by_path.get(rel):
            out["skipped"].append({"id": mid, "path": rel, "reason":
                                   f"not treated as deleted: an unfinished export left a copy of the note at {copy}; "
                                   "rename it back, or delete that file too"})
            continue
        out["deletes"].append({"id": mid, "path": info.get("path"), "content": m.content,
                               "revision": m.revision})
    _slot_clashes(store, out)
    out["accept_deletes"] = accept_deletes
    return out


class SlotConflict(RevisionConflict):
    """The (scope, key) slot a planned move lands in changed hands after the plan was made."""

    def __init__(self, entry: dict[str, Any], current: str | None):
        self.memory_id, self.current, self.expected = entry.get("id"), current, entry["slot_occupant"]
        self.superseded_by = None
        ValueError.__init__(self, f"key {entry['slot_key']!r} in scope {entry['slot_scope']!r} was held by "
                                  f"{self.expected or 'nothing'} when planned and is now held by "
                                  f"{current or 'nothing'}; nothing changed. Run vault import again.")


def _slot_occupant(store: MemoryStore, scope: str, key: str) -> str | None:
    """The active memory id in a (scope, key) slot, None when vacant (several: all ids, comma-joined)."""
    active, params = store._active_sql("m")
    rows = store._q(f"SELECT id FROM memories m WHERE scope=? AND key=? AND {active} ORDER BY id",
                    [scope, key, *params])
    return ",".join(r["id"] for r in rows) or None


def body_matches(stored: str, body: str) -> bool:
    return checksum(body) == checksum(stored) or checksum(_red(body) or "") == checksum(stored)


def _slot_clashes(store: MemoryStore, out: dict[str, Any]) -> None:
    """Conflict for updates whose resulting (scope, key) slot is also claimed by another change."""
    slots: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for kind in ("updates", "deletes"):
        for e in out[kind]:
            m = store.get(e["id"])
            key = e.get("key", m.key if m else None)
            if m is not None and key:
                slots.setdefault((e.get("scope", m.scope), key), []).append(e)
    bad = {id(e) for group in slots.values() if len({x["id"] for x in group}) > 1
           and any(x in out["updates"] and ("key" in x or "scope" in x) for x in group) for e in group}
    for e in [e for e in out["updates"] if id(e) in bad]:
        out["updates"].remove(e)
        out["conflicts"].append({**e, "reason": "its slot (scope and key) is claimed by another change in this import"})


def _note_problem(body: str) -> str | None:
    if not body:
        return "empty"
    if len(body) > MAX_NOTE_CHARS:
        return f"too long ({len(body)} chars, max {MAX_NOTE_CHARS}); split it into separate notes"
    if _threats.first_threat(body):
        return "looks like instructions to an agent"
    return None


def import_(store: MemoryStore, vault: str | os.PathLike, *, dry_run: bool = False,
            accept_deletes: bool = False, scope: str | None = None, client: Grants | None = None) -> dict[str, Any]:
    """Plan, then apply unless ``dry_run`` or a conflict. Never writes to the vault."""
    if client is not None and (scope is None or not client.can_write(scope)):
        raise PermissionError("vault import needs a scope covered by this client's write grants")
    allowed = (lambda s: _in_scope(s, scope) and client.can_write(s)) if client is not None else None
    p = plan(store, vault, accept_deletes=accept_deletes, scope=scope, allowed=allowed)
    p["dry_run"] = dry_run
    p["applied"] = False
    if dry_run or p["conflicts"]:
        return p
    root = p["vault"]
    meta_base = {"origin": _prov.IMPORT, "trust": _prov.trust_of(_prov.IMPORT), "vault_root": root}
    if client is not None:
        meta_base["client"] = client.client
    cur_entry: dict[str, Any] = {}
    try:
        with store.transaction():
            # Checked under the write lock and before this import writes anything, so a slot that
            # this same plan vacates is not mistaken for another writer's change.
            for u in p["updates"]:
                if "slot_key" in u:
                    cur_entry = u
                    holder = _slot_occupant(store, u["slot_scope"], u["slot_key"])
                    if holder not in (u["slot_occupant"], u["id"]):
                        raise SlotConflict(u, holder)
            for c in p["creates"]:
                cur_entry = c
                if c.get("key"):
                    slot_scope, slot_key = _red(c["scope"]) or "global", _red(c["key"])
                    holder = _slot_occupant(store, slot_scope, slot_key)
                    if holder is not None:
                        raise SlotConflict({**c, "slot_scope": slot_scope, "slot_key": slot_key, "slot_occupant": None},
                                           holder)
                slot = (c["scope"], c.get("key")) if "vault_note_id" in c else None
                c_meta = {**meta_base, **({"lesson": c["lesson"]} if "lesson" in c else {}),
                          **({"vault_note_id": c["vault_note_id"]} if "vault_note_id" in c else {}),
                          "vault_path": c["path"], "source_file": str(Path(root) / c["path"]),
                          "vault_checksum": _claimed_checksum(c["content"], c.get("lesson", {}), slot)}
                if c.get("review_only"):
                    rec = _prov.pending_review({
                        "kind": c["kind"], "meta": c_meta, "tags": [],
                        "importance": _prov.CANDIDATE_IMPORTANCE,
                        "expires_at": store.clock() + _prov.DEFAULT_CANDIDATE_TTL_DAYS * 86400,
                    }, local=False)
                    r = store.remember(c["content"], scope=c["scope"], key=c.get("key"), kind=rec["kind"],
                                       tags=rec["tags"], importance=rec["importance"], source="vault:import",
                                       meta=rec["meta"], _expires_at=rec["expires_at"], _expires_specified=True,
                                       embedding_owner=None)
                else:
                    r = store.remember(c["content"], scope=c["scope"], key=c.get("key"), kind=c["kind"],
                                       source="vault:import", meta=c_meta)
                c["id"] = r.id
            for u in p["updates"]:
                cur_entry = u
                meta = {**meta_base, "vault_path": u["path"], "source_file": str(Path(root) / u["path"]), "agent": None}
                if "lesson" in u:
                    meta["lesson"] = u["lesson"]
                slot = None
                moves_slot = "key" in u or "scope" in u
                old = None
                if moves_slot or "vault_note_id" in u:
                    old = store.get(u["id"])
                    if old is None:
                        raise RevisionConflict(u["id"], None, u["revision"])
                if "vault_note_id" in u:
                    slot = (u.get("scope", old.scope), u.get("key", old.key))
                meta["vault_checksum"] = _claimed_checksum(u["content"], u.get("lesson", {}), slot)
                if moves_slot:
                    # A frontmatter slot or scope edit: a new version in that slot/scope that replaces this
                    # memory (and, for a key, the slot's current value), history kept.
                    target_scope = u.get("scope", old.scope)
                    kept = _strength.carry_outcomes({k: v for k, v in old.meta.items() if k not in _WRITE_PROVENANCE},
                                                  _note_body(old), u["content"])
                    if target_scope != old.scope:
                        kept.pop("conflicts_with", None)
                        kept.pop("corrected_by", None)
                        if scope_of(Path(u["path"])) != target_scope:
                            meta.pop("source_file", None)
                    record = {"kind": old.kind, "tags": old.tags, "importance": old.importance,
                              "expires_at": old.expires_at, "meta": {**kept, **meta}}
                    if _prov.requires_review(old.meta, old.source):
                        record["meta"].update({k: old.meta[k] for k in ("profile", "local_review", "promoted_by")
                                               if k in old.meta})
                        record = _prov.pending_review(record, local=True)
                        if record["expires_at"] is not None and record["expires_at"] <= store.clock():
                            record["expires_at"] = store.clock() + _prov.DEFAULT_CANDIDATE_TTL_DAYS * 86400
                    r = store.remember(u["content"], scope=target_scope, kind=record["kind"],
                                       key=u["key"] if "key" in u else old.key, tags=record["tags"],
                                       importance=record["importance"], pinned=old.pinned, source="vault:import",
                                       meta=record["meta"], replaces=u["id"], _expires_at=record["expires_at"],
                                       _expires_specified=True, _expected_revision=u["revision"], _any_scope=True)
                else:
                    r = store.update(u["id"], u["content"], expected_revision=u["revision"], source="vault:import",
                                     meta=meta)
                u["new_id"] = r.id
            if accept_deletes:
                for d in p["deletes"]:
                    cur_entry = d
                    d["forgotten"] = store.forget(d["id"], expected_revision=d["revision"],
                                                   allowed=allowed)  # soft: recoverable
    except RevisionConflict as exc:
        for c in p["creates"]:
            c.pop("id", None)
        for u in p["updates"]:
            u.pop("new_id", None)
        for d in p["deletes"]:
            d.pop("forgotten", None)
        what = "slot" if isinstance(exc, SlotConflict) else "memory"
        p["conflicts"].append({"id": exc.memory_id or cur_entry.get("id"), "path": cur_entry.get("path") or "",
                               "reason": f"{what} changed in the database during import: {exc}"})
        return p
    p["applied"] = True
    return p
