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
  recoverable), and only for memories the last export wrote (``.teresis-vault.json``).
* Export redacts credential-shaped text, and an export with no changes rewrites nothing.

Core module, zero dependencies.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from . import provenance as _prov
from . import secrets as _secrets
from . import threats as _threats
from .store import Memory, MemoryStore

MANIFEST = ".teresis-vault.json"
SKIP_KINDS = ("episode", _prov.CANDIDATE_KIND)
MAX_NOTE_CHARS = 4000  # same cap as one MCP memory: a note is one statement, not a document
_SAFE_PART = re.compile(r"[^A-Za-z0-9._ -]+")
_FM_LINE = re.compile(r"^([A-Za-z0-9_]+):\s*(.*)$")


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


def parse(text: str) -> tuple[dict[str, str], str, bool]:
    """``(frontmatter, body, has_frontmatter)`` for a note's text."""
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}, text, False
    end = text.find("\n---\n", 4)
    if end < 0:
        if text.rstrip().endswith("\n---") and text.find("\n---", 4) == len(text.rstrip()) - 4:
            end = len(text.rstrip()) - 4
        else:
            return {}, text, False
    head, body = text[4:end], text[end + 5:]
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


def render(m: Memory, body: str, created: float) -> str:
    lines = ["---", f"teresis_id: {m.id}", f"scope: {_q(m.scope)}", f"kind: {_q(m.kind)}"]
    if m.key:
        lines.append(f"key: {_q(m.key)}")
    lines.append(f"origin: {_prov.effective_origin(m.meta, m.source, m.kind)}")
    if m.agent:
        lines.append(f"agent: {_q(m.agent)}")
    if m.tags:
        lines.append("tags: [" + ", ".join(_q(t) for t in m.tags) + "]")
    lines += [f"created: {_iso(created)}", f"updated: {_iso(m.created_at)}",
              f"revision: {m.revision}", f"checksum: {checksum(body)}", "---", body.strip(), ""]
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


def scan(root: Path, unreadable: list[str] | None = None,
         bad_dirs: list[str] | None = None) -> list[Note]:
    """Every Markdown note under ``root``, skipping hidden folders and anything symlinked.

    Notes that cannot be read as UTF-8 are skipped and their paths added to ``unreadable``;
    folders that cannot be listed are added to ``bad_dirs``."""
    notes: list[Note] = []
    if not root.is_dir():
        return notes

    def onerror(exc: OSError) -> None:
        if bad_dirs is not None and exc.filename:
            try:
                bad_dirs.append(Path(exc.filename).relative_to(root).as_posix())
            except ValueError:
                pass

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=onerror):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not (here / d).is_symlink())
        for name in sorted(filenames):
            if not name.endswith(".md") or name.startswith("."):
                continue
            path = here / name
            if path.is_symlink() or not path.is_file():
                continue
            try:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                with os.fdopen(fd, "rb") as fh:
                    text = fh.read().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                if unreadable is not None:
                    unreadable.append(path.relative_to(root).as_posix())
                continue
            notes.append(Note(path, path.relative_to(root), text))
    return notes


def _read_manifest(root: Path) -> dict[str, Any]:
    p = root / MANIFEST
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() and not p.is_symlink() else {}
    except (OSError, ValueError):
        data = {}
    notes = data.get("notes") if isinstance(data, dict) else None
    return {"version": 1, "notes": notes if isinstance(notes, dict) else {}}


class Refused(ValueError):
    """A vault write that would be unsafe (outside DIR, through a symlink, over a foreign file)."""


def _write_if_changed(root: Path, path: Path, text: str) -> bool:
    """Atomically write ``text`` to ``path`` (inside ``root``) unless it already holds it.

    The temporary file has a random name and is created with O_EXCL|O_NOFOLLOW in the target
    folder, so a planted symlink can never redirect the write. An existing file is replaced
    only when it is a regular file we can read as text."""
    if not _inside(root, path.parent if path.parent.exists() else root) or path.is_symlink():
        raise Refused(f"refusing to write outside the vault: {path}")
    if _exists(path):
        try:
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode):
                raise Refused(f"refusing to replace something that is not a plain file: {path}")
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as fh:
                if fh.read().decode("utf-8") == text:
                    return False
        except (OSError, UnicodeDecodeError) as exc:
            raise Refused(f"refusing to replace a file it cannot read: {path} ({exc})") from None
    cur = root
    for part in path.parent.relative_to(root).parts:  # create folders one by one, never via a symlink
        cur = cur / part
        if cur.is_symlink():
            raise Refused(f"refusing to write through a symlinked folder: {cur}")
        cur.mkdir(exist_ok=True)
    if not _inside(root, path.parent):
        raise Refused(f"refusing to write outside the vault: {path}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for _ in range(16):
        tmp = path.parent / f".{path.name}.{os.urandom(6).hex()}.teresis-tmp"
        try:
            fd = os.open(tmp, flags, 0o666)
            break
        except FileExistsError:
            continue
    else:
        raise Refused(f"could not create a temporary file next to {path}")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return True


def _remove_note(root: Path, note: Note) -> bool:
    """Delete one unedited managed note. Only a regular file inside the vault, never a symlink."""
    try:
        st = os.lstat(note.path)
        if not stat.S_ISREG(st.st_mode) or not _inside(root, note.path.parent):
            return False
        os.unlink(note.path)
        return True
    except OSError:
        return False


def _active(store: MemoryStore, scope: str | None) -> list[Memory]:
    active, params = store._active_sql("m")
    sql = f"SELECT * FROM memories m WHERE {active} AND m.kind NOT IN ({','.join('?' * len(SKIP_KINDS))})"
    params = [*params, *SKIP_KINDS]
    if scope:
        s = scope.strip("/") or "global"
        sql += " AND (m.scope=? OR m.scope LIKE ?)"
        params += [s, s.replace("%", r"\%").replace("_", r"\_") + "/%"]
        sql = sql.replace("LIKE ?", "LIKE ? ESCAPE '\\'")
    return [Memory.from_row(r) for r in store._q(sql + " ORDER BY m.created_at, m.id", params)]


def _in_scope(scope: str | None, restrict: str | None) -> bool:
    if not restrict:
        return True
    r = restrict.strip("/") or "global"
    s = (scope or "global").strip("/") or "global"
    return s == r or s.startswith(r + "/")


def _head(store: MemoryStore, memory_id: str) -> Memory | None:
    """The current version a (possibly superseded) id leads to, or None when it is gone."""
    seen: set[str] = set()
    cur = store.get(memory_id)
    while cur is not None and cur.superseded_by and cur.id not in seen:
        seen.add(cur.id)
        cur = store.get(cur.superseded_by)
    if cur is None or cur.superseded_by or cur.deleted_at:
        return None
    return cur


def _forgotten(store: MemoryStore, memory_id: str) -> bool:
    """The id was forgotten in this database: hard-deleted (tombstone) or soft-deleted."""
    m = store.get(memory_id)
    if m is None:
        return store.is_tombstoned(memory_id)
    seen: set[str] = set()
    while m is not None and m.superseded_by and m.id not in seen:
        seen.add(m.id)
        nxt = store.get(m.superseded_by)
        if nxt is None:
            return store.is_tombstoned(m.superseded_by)
        m = nxt
    return bool(m is not None and m.deleted_at)


def _first_created(store: MemoryStore, m: Memory) -> float:
    chain = store.history(m.id)
    return chain[0].created_at if chain else m.created_at


def _red(value: str | None) -> str | None:
    return None if value is None else _secrets.redact_secrets(value)[0]


def _redacted(m: Memory) -> tuple[Memory, bool]:
    """A copy of ``m`` whose text, slot, scope, tags and author carry no credential-shaped text."""
    body = _red(m.content) or ""
    key, scope = _red(m.key), _red(m.scope) or "global"
    tags = [_red(t) or "" for t in m.tags]
    meta = dict(m.meta or {})
    if meta.get("agent"):
        meta["agent"] = _red(str(meta["agent"]))
    changed = (body, key, scope, tags, meta.get("agent")) != (m.content, m.key, m.scope, m.tags,
                                                               (m.meta or {}).get("agent"))
    out = Memory(**{**m.__dict__, "content": body, "key": key, "scope": scope, "tags": tags, "meta": meta})
    return out, changed


# --------------------------------------------------------------------------- export
def export(store: MemoryStore, vault: str | os.PathLike, *, scope: str | None = None) -> dict[str, Any]:
    root = _root(vault)
    root.mkdir(parents=True, exist_ok=True)
    unreadable: list[str] = []
    bad_dirs: list[str] = []
    notes = scan(root, unreadable, bad_dirs)
    by_id: dict[str, Note] = {}
    ignored_ids: set[str] = set()
    for n in notes:
        if n.mem_id and n.ignored:
            ignored_ids.add(n.mem_id)
        elif n.mem_id:
            by_id.setdefault(n.mem_id, n)
    # A note for an older version is carried forward to the current one, in place.
    carried: dict[str, Note] = {}
    for mid, n in by_id.items():
        head = _head(store, mid)
        if head is not None and head.id != mid and head.id not in by_id:
            carried.setdefault(head.id, n)
    claims: dict[str, Note] = {n.rel.as_posix(): n for n in notes if not n.has_fm or
                               (not n.mem_id and not n.ignored)}
    manifest = _read_manifest(root)
    report: dict[str, Any] = {"vault": str(root), "written": [], "unchanged": 0, "skipped": [], "redacted": 0,
                              "removed": [], "kept_edited": []}
    used: set[str] = set()
    for m in _active(store, scope):
        shown, changed = _redacted(m)
        if changed:
            report["redacted"] += 1
        body = shown.content
        text = render(shown, body, _first_created(store, m))
        note = by_id.get(m.id) or carried.get(m.id)
        if note is None and (m.meta or {}).get("vault_root") == str(root):
            plain = claims.get(str((m.meta or {}).get("vault_path") or ""))
            if plain is not None and checksum(plain.body if plain.has_fm else plain.text) == checksum(m.content):
                if plain.has_fm:  # the user's own frontmatter: leave the note exactly as it is
                    report["unchanged"] += 1
                    continue
                note = plain  # a plain note imported earlier: give it frontmatter in place
        if note is None and m.id in ignored_ids:
            report["skipped"].append({"id": m.id, "reason": "its note is marked teresis: ignore"})
            continue
        if note is not None:
            # A vault edit not yet in the database is never overwritten; one already imported
            # (its text is this version's text) is rewritten in place with the new id.
            pending = note.mem_id and note.edited and checksum(note.body) not in (checksum(m.content), checksum(body))
            if note.ignored or pending:
                report["skipped"].append({"id": m.id, "path": note.rel.as_posix(),
                                          "reason": "edited in the vault; run vault import first"})
                manifest["notes"][m.id] = manifest["notes"].get(m.id) or {"path": note.rel.as_posix()}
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
        used.add(path.relative_to(root).as_posix())
        try:
            wrote = _write_if_changed(root, path, text)
        except (Refused, OSError) as exc:
            report["skipped"].append({"id": m.id, "path": path.relative_to(root).as_posix(), "reason": str(exc)})
            continue
        if wrote:
            report["written"].append(path.relative_to(root).as_posix())
        else:
            report["unchanged"] += 1
        manifest["notes"][m.id] = {"path": path.relative_to(root).as_posix()}
    # A note whose memory was forgotten goes too, unless the user edited it (then it is kept and
    # reported). Only ids this database itself forgot are pruned, never unknown ones.
    for n in notes:
        if not n.mem_id or n.ignored or not _in_scope(n.fm.get("scope"), scope):
            continue
        if not _forgotten(store, n.mem_id):
            continue
        rel = n.rel.as_posix()
        if n.edited:
            report["kept_edited"].append({"id": n.mem_id, "path": rel,
                                          "reason": "memory was forgotten but the note was edited in the vault"})
        elif _remove_note(root, n):
            report["removed"].append(rel)
    # Forget manifest entries for ids that no longer have a note or a current memory.
    present = {n.mem_id for n in scan(root) if n.mem_id}
    manifest["notes"] = {k: v for k, v in sorted(manifest["notes"].items())
                         if k in present and _head(store, k) is not None}
    try:
        _write_if_changed(root, root / MANIFEST, json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    except (Refused, OSError) as exc:
        report["skipped"].append({"path": MANIFEST, "reason": str(exc)})
    return report


# --------------------------------------------------------------------------- import
def plan(store: MemoryStore, vault: str | os.PathLike, *, accept_deletes: bool = False,
         scope: str | None = None) -> dict[str, Any]:
    root = _root(vault)
    if not root.is_dir():
        raise ValueError(f"no vault folder at {root}")
    out: dict[str, Any] = {"vault": str(root), "creates": [], "updates": [], "deletes": [], "conflicts": [],
                           "ignored": [], "skipped": [], "blocked_forgotten": [], "unchanged": 0}
    if scope:
        out["scope"] = scope.strip("/") or "global"
    claimed: dict[str, str] = {}
    active, params = store._active_sql("m")
    for r in store._q(f"SELECT id, meta FROM memories m WHERE {active} AND m.meta LIKE ?",
                      [*params, '%"vault_path"%']):
        meta = json.loads(r["meta"] or "{}")
        if meta.get("vault_root") == str(root) and meta.get("vault_path"):
            claimed[str(meta["vault_path"])] = r["id"]
    seen_ids: set[str] = set()
    unreadable: list[str] = []
    bad_dirs: list[str] = []
    notes = scan(root, unreadable, bad_dirs)
    out["skipped"] += [{"path": rel, "reason": "not readable as UTF-8 text"} for rel in unreadable]
    out["skipped"] += [{"path": rel, "reason": "folder cannot be read"} for rel in bad_dirs]
    copies: dict[str, list[Note]] = {}
    for n in notes:
        if n.mem_id:
            seen_ids.add(n.mem_id)  # an ignored or duplicated note still means "not deleted"
            if not n.ignored:
                copies.setdefault(n.mem_id, []).append(n)
    reported: set[str] = set()
    for n in notes:
        rel = n.rel.as_posix()
        if n.ignored:
            out["ignored"].append(rel)
            continue
        mid = n.mem_id
        body = (n.body if n.has_fm else n.text).strip()
        if mid:
            m = store.get(mid)
            if m is not None and not _in_scope(m.scope, scope):
                continue
            if m is None and scope and not _in_scope(n.fm.get("scope"), scope):
                continue
            if _forgotten(store, mid):
                if mid not in reported:
                    reported.add(mid)
                    out["blocked_forgotten"].append({"id": mid, "path": rel,
                                                     "reason": "memory was forgotten; the note is not imported"})
                continue
            fm_key = (n.fm.get("key") or "").strip() or None
            fm_scope = (n.fm.get("scope") or "").strip().strip("/") or None
            key_edit = m is not None and fm_key != _red(m.key)
            scope_edit = m is not None and fm_scope is not None and fm_scope != _red(m.scope)
            changed = n.edited or key_edit or scope_edit
            if len(copies.get(mid, ())) > 1:
                if mid not in reported and any(c.edited or c.fm.get("key") != n.fm.get("key")
                                               or c.fm.get("scope") != n.fm.get("scope") for c in copies[mid]):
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
            if (m is None or m.superseded_by or m.deleted_at
                    or n.fm.get("revision") not in (m.revision, m.legacy_revision)):
                entry["reason"] = ("no memory with this id in this database" if m is None else
                                   "memory changed in the database since export")
                out["conflicts"].append(entry)
                continue
            if scope_edit and not _in_scope(fm_scope, scope):
                entry["reason"] = f"scope changed to {fm_scope}, outside --scope {out.get('scope')}"
                out["conflicts"].append(entry)
                continue
            if body == m.content and not key_edit and not scope_edit:
                out["unchanged"] += 1
                continue
            problem = _note_problem(body)
            if problem:
                out["skipped"].append({**entry, "reason": problem})
                continue
            entry["revision"] = m.revision
            if key_edit:
                entry["key"] = fm_key
            if scope_edit:
                entry["scope"] = fm_scope
            out["updates"].append(entry)
            continue
        problem = _note_problem(body)
        if problem:
            if problem != "empty":
                out["skipped"].append({"path": rel, "reason": problem})
            continue
        nscope = (n.fm.get("scope") or "").strip("/") or scope_of(n.rel)
        if not _in_scope(nscope, scope):
            continue
        prior = claimed.get(rel)
        if prior is not None:
            m = store.get(prior)
            if m is not None and m.content == body:
                out["unchanged"] += 1
            elif m is not None:
                out["updates"].append({"id": prior, "path": rel, "content": body, "revision": m.revision})
            continue
        if store.find(body, scope=nscope) is not None:
            out["unchanged"] += 1
            continue
        out["creates"].append({"path": rel, "scope": nscope, "content": body,
                               "kind": (n.fm.get("kind") or "fact").strip() or "fact"})
    for mid, info in sorted(_read_manifest(root)["notes"].items()):
        if mid in seen_ids:
            continue
        m = store.get(mid)
        if m is None or m.superseded_by or m.deleted_at or not _in_scope(m.scope, scope):
            continue
        rel = str((info or {}).get("path") or "")
        if rel and (_exists(root / rel) or _under(rel, bad_dirs)):
            continue  # a file may still be at the exported path (unreadable, symlinked): not a delete
        out["deletes"].append({"id": mid, "path": (info or {}).get("path"), "content": m.content})
    out["accept_deletes"] = accept_deletes
    return out


def _note_problem(body: str) -> str | None:
    if not body:
        return "empty"
    if len(body) > MAX_NOTE_CHARS:
        return f"too long ({len(body)} chars, max {MAX_NOTE_CHARS}); split it into separate notes"
    if _threats.first_threat(body):
        return "looks like instructions to an agent"
    return None


def import_(store: MemoryStore, vault: str | os.PathLike, *, dry_run: bool = False,
            accept_deletes: bool = False, scope: str | None = None) -> dict[str, Any]:
    """Plan, then apply unless ``dry_run`` or a conflict. Never writes to the vault."""
    p = plan(store, vault, accept_deletes=accept_deletes, scope=scope)
    p["dry_run"] = dry_run
    p["applied"] = False
    if dry_run or p["conflicts"]:
        return p
    root = p["vault"]
    meta_base = {"origin": _prov.IMPORT, "trust": _prov.trust_of(_prov.IMPORT), "vault_root": root}
    for c in p["creates"]:
        r = store.remember(c["content"], scope=c["scope"], kind=c["kind"], source="vault:import",
                           meta={**meta_base, "vault_path": c["path"], "source_file": str(Path(root) / c["path"])})
        c["id"] = r.id
    for u in p["updates"]:
        meta = {**meta_base, "vault_path": u["path"], "source_file": str(Path(root) / u["path"]), "agent": None}
        if "key" in u or "scope" in u:
            # A frontmatter slot or scope edit: a new version in that slot/scope that replaces this
            # memory (and, for a key, the slot's current value), history kept.
            old = store.get(u["id"])
            r = store.remember(u["content"], scope=u.get("scope", old.scope), kind=old.kind,
                               key=u["key"] if "key" in u else old.key, tags=old.tags,
                               importance=old.importance, pinned=old.pinned, source="vault:import",
                               meta={**old.meta, **meta}, replaces=u["id"], _expires_at=old.expires_at,
                               _expires_specified=True, _expected_revision=u["revision"], _any_scope=True)
        else:
            r = store.update(u["id"], u["content"], expected_revision=u["revision"], source="vault:import",
                             meta=meta)
        u["new_id"] = r.id
    if accept_deletes:
        for d in p["deletes"]:
            d["forgotten"] = store.forget(d["id"])  # soft delete: recoverable
    p["applied"] = True
    return p
