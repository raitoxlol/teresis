"""Encrypted multi-machine sync (`teresis sync`), standard library only.

A bundle is a single JSON file: PBKDF2-HMAC-SHA256 derives an encryption key and a MAC key
from a passphrase, ChaCha20 (IETF 96-bit nonce) encrypts the JSONL payload, and
HMAC-SHA256 over the metadata plus ciphertext authenticates it (encrypt-then-MAC). Nothing
leaves the machine unencrypted and no third-party crypto dependency is required.

Merging is deterministic and idempotent: memories are matched by ``id`` and ordered by
``updated_at``; a keyed slot (``scope`` + ``key``) that exists under two different ids keeps
the newer value and supersedes the older one, so history survives a merge in both directions.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import os
import shlex
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Iterable

from .store import Memory, MemoryStore, claim_hash_of

FORMAT = "teresis-sync/1"
DEFAULT_KEY_ENV = "TERESIS_SYNC_KEY"
KDF_ITERATIONS = 200_000
_M = 0xFFFFFFFF

_FIELDS = (
    "id", "scope", "kind", "key", "content", "tags", "meta", "source", "importance", "pinned",
    "created_at", "updated_at", "accessed_at", "access_count", "expires_at",
    "superseded_by", "superseded_at", "deleted_at",
)


# --------------------------------------------------------------------------- crypto
def _rotl(v: int, n: int) -> int:
    return ((v << n) & _M) | (v >> (32 - n))


def _quarter(s: list[int], a: int, b: int, c: int, d: int) -> None:
    s[a] = (s[a] + s[b]) & _M; s[d] ^= s[a]; s[d] = _rotl(s[d], 16)
    s[c] = (s[c] + s[d]) & _M; s[b] ^= s[c]; s[b] = _rotl(s[b], 12)
    s[a] = (s[a] + s[b]) & _M; s[d] ^= s[a]; s[d] = _rotl(s[d], 8)
    s[c] = (s[c] + s[d]) & _M; s[b] ^= s[c]; s[b] = _rotl(s[b], 7)


def chacha20_xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    """ChaCha20 (RFC 8439, 96-bit nonce, 32-bit block counter). Symmetric."""
    if len(key) != 32:
        raise ValueError("chacha20 needs a 32-byte key")
    if len(nonce) != 12:
        raise ValueError("chacha20 needs a 12-byte nonce")
    const = struct.unpack("<4I", b"expand 32-byte k")
    key_words = struct.unpack("<8I", key)
    nonce_words = struct.unpack("<3I", nonce)
    out = bytearray()
    for counter in range((len(data) + 63) // 64):
        state = list(const) + list(key_words) + [counter & _M, *nonce_words]
        w = state[:]
        for _ in range(10):
            _quarter(w, 0, 4, 8, 12); _quarter(w, 1, 5, 9, 13)
            _quarter(w, 2, 6, 10, 14); _quarter(w, 3, 7, 11, 15)
            _quarter(w, 0, 5, 10, 15); _quarter(w, 1, 6, 11, 12)
            _quarter(w, 2, 7, 8, 13); _quarter(w, 3, 4, 9, 14)
        block = struct.pack("<16I", *[((w[i] + state[i]) & _M) for i in range(16)])
        out += bytes(a ^ b for a, b in zip(data[len(out): len(out) + 64], block))
    return bytes(out)


def _keys(passphrase: str, salt: bytes) -> tuple[bytes, bytes]:
    raw = hashlib.pbkdf2_hmac("sha256", passphrase.encode(), salt, KDF_ITERATIONS, dklen=64)
    return raw[:32], raw[32:]


def _meta_bytes(meta: dict[str, Any]) -> bytes:
    return json.dumps(meta, sort_keys=True, separators=(",", ":")).encode()


def encrypt(payload: bytes, passphrase: str) -> dict[str, Any]:
    salt, nonce = os.urandom(16), os.urandom(12)
    enc_key, mac_key = _keys(passphrase, salt)
    ciphertext = chacha20_xor(enc_key, nonce, payload)
    meta = {
        "format": FORMAT,
        "kdf": {"name": "pbkdf2-hmac-sha256", "iterations": KDF_ITERATIONS,
                "salt": base64.b64encode(salt).decode()},
        "cipher": {"name": "chacha20-hmac-sha256", "nonce": base64.b64encode(nonce).decode()},
    }
    mac = hmac.new(mac_key, _meta_bytes(meta) + ciphertext, hashlib.sha256).digest()
    return {
        **meta,
        "mac": base64.b64encode(mac).decode(),
        "ciphertext": base64.b64encode(ciphertext).decode(),
        "plain_bytes": len(payload),
    }


def decrypt(bundle: dict[str, Any], passphrase: str) -> bytes:
    if bundle.get("format") != FORMAT:
        raise ValueError(f"unsupported bundle format {bundle.get('format')!r}")
    salt = base64.b64decode(bundle["kdf"]["salt"])
    nonce = base64.b64decode(bundle["cipher"]["nonce"])
    ciphertext = base64.b64decode(bundle["ciphertext"])
    enc_key, mac_key = _keys(passphrase, salt)
    meta = {k: bundle[k] for k in ("format", "kdf", "cipher")}
    want = hmac.new(mac_key, _meta_bytes(meta) + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(want, base64.b64decode(bundle["mac"])):
        raise ValueError("wrong passphrase or corrupted bundle (MAC mismatch)")
    return chacha20_xor(enc_key, nonce, ciphertext)


def passphrase(env: str = DEFAULT_KEY_ENV, *, confirm: bool = False) -> str:
    value = os.environ.get(env, "")
    if value:
        return value
    if not os.isatty(0):
        raise SystemExit(f"set {env} (or pass --key-env NAME) to encrypt or decrypt a sync bundle")
    first = getpass.getpass("sync passphrase: ")
    if not value and confirm and getpass.getpass("confirm passphrase: ") != first:
        raise SystemExit("passphrases did not match")
    if not first:
        raise SystemExit("passphrase must be non-empty")
    return first


# --------------------------------------------------------------------------- bundle
def _tomb_scopes(raw: Any) -> list[str]:
    """The scopes a tombstone names: one scope string, a list, or a JSON-encoded list."""
    if isinstance(raw, str) and raw.lstrip().startswith("["):
        try:
            raw = json.loads(raw)
        except ValueError:
            pass
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    return [s for s in (str(v).strip().strip("/") for v in items if v) if s]


def _scope_field(scopes: list[str]) -> str:
    """Tombstone ``scope`` value: a plain string for one scope (older readers), else a JSON list."""
    return scopes[0] if len(scopes) == 1 else json.dumps(scopes)


def _payload(store: MemoryStore, scopes: Iterable[str] | None = None) -> bytes:
    wanted = {s.strip("/") for s in scopes} if scopes else None
    lines = []
    for rec in store.export():
        if wanted and rec["scope"] not in wanted:
            continue
        lines.append(json.dumps(rec, sort_keys=True))
    # Hard deletes travel as bare ids (plus scope, never text), so peers drop their stale copies
    # too. A scoped bundle carries only the tombstones of the scopes it covers.
    for t in tombstone_records(store):
        if wanted:
            matched = [s for s in _tomb_scopes(t.get("scope")) if s in wanted]
            if not matched:
                continue
            t = {**t, "scope": _scope_field(matched)}
        lines.append(json.dumps(t, sort_keys=True))
    return ("\n".join(lines) + ("\n" if lines else "")).encode()


def export_bundle(store: MemoryStore, out: Path, passphrase_value: str, scopes: Iterable[str] | None = None) -> dict[str, Any]:
    payload = _payload(store, scopes)
    bundle = encrypt(payload, passphrase_value)
    bundle["memories"] = sum(1 for line in payload.splitlines() if line and "tombstone" not in json.loads(line))
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.is_symlink():
        raise ValueError(f"refusing to write bundle through symlink {out}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for _ in range(16):
        tmp = out.with_name(f".{out.name}.{os.urandom(6).hex()}.tmp")
        try:
            fd = os.open(tmp, flags, 0o600)
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError(f"could not create a temporary file next to {out}")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(bundle, indent=1) + "\n")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return {"path": str(out), "memories": bundle["memories"], "bytes": out.stat().st_size,
            "plain_bytes": bundle["plain_bytes"]}


def read_bundle(path: Path, passphrase_value: str) -> list[dict[str, Any]]:
    bundle = json.loads(path.read_text())
    payload = decrypt(bundle, passphrase_value)
    return [json.loads(line) for line in payload.decode().splitlines() if line.strip()]


# --------------------------------------------------------------------------- merge
def tombstone_records(store: MemoryStore) -> list[dict[str, Any]]:
    """The store's hard-delete tombstones as merge records."""
    out = []
    for t in store.tombstones():
        rec = {"tombstone": t["id"], "deleted_at": t["deleted_at"]}
        if t.get("scope"):
            rec["scope"] = t["scope"]
        if t.get("row_updated_at") is not None:
            rec["row_updated_at"] = t["row_updated_at"]
        if t.get("claim_hash"):  # opaque hash, no text or path: keeps a forgotten vault note forgotten
            rec["claim_hash"] = t["claim_hash"]
        out.append(rec)
    return out


def _tombstone_revisions(rec: dict[str, Any]) -> frozenset[str] | None:
    """The versions a peer tombstone says it deleted (``revision`` / ``revisions``), if it names any."""
    found: list[Any] = []
    for field in ("revision", "revisions"):
        value = rec.get(field)
        found += [value] if isinstance(value, str) else list(value) if isinstance(value, (list, tuple)) else []
    return frozenset(v for v in found if isinstance(v, str) and v) or None


def _record_revision(rec: dict[str, Any]) -> str | None:
    """``Memory.revision`` of an incoming record, or None when it is too malformed to have one."""
    try:
        tags, meta = rec.get("tags") or [], rec.get("meta") or {}
        if isinstance(meta, str):
            meta = json.loads(meta)
        importance = rec.get("importance")
        return Memory(
            id=str(rec.get("id") or ""), scope=str(rec.get("scope") or "global").strip("/") or "global",
            kind=rec.get("kind") or "fact", content=str(rec.get("content") or ""), key=rec.get("key"),
            tags=tags.split() if isinstance(tags, str) else list(tags), meta=meta,
            importance=0.5 if importance is None else float(importance), pinned=bool(rec.get("pinned")),
            expires_at=rec.get("expires_at"), superseded_by=rec.get("superseded_by"),
            deleted_at=rec.get("deleted_at"),
        ).revision
    except (TypeError, ValueError, AttributeError):
        return None


def merge(store: MemoryStore, records: Iterable[dict[str, Any]], *, dry_run: bool = False) -> dict[str, int]:
    """Deterministic, idempotent merge. Newer ``updated_at`` wins; keyed slots supersede.

    A memory hard-forgotten here (its id is in ``tombstones``) is never brought back by a peer
    that still has it. A tombstone record from a peer (``{"tombstone": id}``) hard-deletes that
    id here too, so a forget on one machine reaches the others -- but only when the local row was
    not written after the peer deleted it, and only in the scope the tombstone names. A tombstone
    that names the versions it deleted (``revision`` / ``revisions``) removes a local row only when
    that row is one of them; an older revision format counts only up to the tombstone's cutoff.
    Deletes run before any insert, so a doomed keyed row never blocks its replacement. Everything,
    deletes and tombstones included, is one transaction."""
    counts = {"inserted": 0, "updated": 0, "skipped": 0, "superseded": 0, "forgotten": 0,
              "kept_newer": 0}
    records = list(records)
    peer_tombs: dict[str, tuple[float, str | None]] = {}
    peer_cutoffs: dict[str, float] = {}
    peer_claims: dict[str, str] = {}
    peer_rules: dict[str, list[tuple[float, frozenset[str] | None]]] = {}  # one (cutoff, versions) per tombstone
    for r in records:
        if isinstance(r, dict) and r.get("tombstone"):
            try:
                when = float(r.get("deleted_at") or 0)
            except (TypeError, ValueError):
                when = 0.0
            try:
                seen_at = float(r["row_updated_at"]) if r.get("row_updated_at") is not None else None
            except (TypeError, ValueError):
                seen_at = None
            mid = str(r["tombstone"])
            raw = r.get("scope")
            if isinstance(raw, (list, tuple)):
                raw = _scope_field(_tomb_scopes(raw)) if raw else None
            scope = str(raw).strip("/") if raw else None
            prev = peer_tombs.get(mid)
            peer_tombs[mid] = (max(when, prev[0]) if prev else when, scope or (prev[1] if prev else None))
            # Each tombstone has its own cutoff; the newest wins, as when they arrive one by one.
            rec_cut = seen_at if seen_at is not None else when
            peer_cutoffs[mid] = max(rec_cut, peer_cutoffs.get(mid, rec_cut))
            peer_rules.setdefault(mid, []).append((rec_cut, _tombstone_revisions(r)))
            if claim := claim_hash_of(r.get("claim_hash")):
                peer_claims.setdefault(mid, claim)
    records = [r for r in records if isinstance(r, dict) and not r.get("tombstone")]

    def _updated(rec: dict[str, Any]) -> float:
        try:
            return float(rec.get("updated_at") or rec.get("created_at") or 0)
        except (TypeError, ValueError):
            return 0.0

    def cutoff(mid: str) -> float:
        # Per tombstone, the newest version the deleting peer saw (its row's updated_at); its wall
        # clock only for older tombstones that carry no version, so a fast or slow clock cannot
        # decide a versioned one.
        return peer_cutoffs[mid]

    def named(mid: str, rec: dict[str, Any]) -> bool:
        """Does a tombstone name exactly this incoming version?"""
        wanted = frozenset().union(*(revs or () for _, revs in peer_rules.get(mid, ())))
        return bool(wanted) and _record_revision(rec) in wanted

    def deletes(mid: str, row: Any) -> bool:
        """Does any one of the id's tombstones cover this local row? Without named versions: not
        written after its cutoff. With them: the row is one of those versions."""
        updated = float(row["updated_at"] or 0)
        mem = None
        for cut, revs in peer_rules[mid]:
            if revs is None:
                if updated <= cut:
                    return True
                continue
            mem = mem or Memory.from_row(row)
            # An older format does not see every field, so it never outranks a later write.
            if mem.revision in revs or (updated <= cut and not revs.isdisjoint(mem.legacy_revisions)):
                return True
        return False

    newest: dict[str, float] = {}
    outlived: set[str] = set()
    for r in records:
        mid = r.get("id")
        if mid in peer_tombs:
            newest[mid] = max(_updated(r), newest.get(mid, 0.0))
            if _updated(r) > cutoff(mid) and not named(mid, r):
                outlived.add(mid)
    # A record in this batch written after what the tombstone deleted outlives the tombstone.
    for mid in [m for m in peer_tombs if m in outlived]:
        counts["kept_newer"] += 1
        del peer_tombs[mid]
    # What is left of the batch's versions is covered: the stored tombstone must block them later too.
    for mid in peer_tombs:
        peer_cutoffs[mid] = max(peer_cutoffs[mid], newest.get(mid, peer_cutoffs[mid]))
    with store._write() as c:
        stored = store._tombstone_state(c, set(peer_tombs) | {str(r.get("id") or "") for r in records})
        known = set(stored)
        apply: dict[str, tuple[float, str | None]] = {}
        to_delete: list[str] = []
        local_versions: dict[str, float | None] = {}
        for mid, (when, scope) in peer_tombs.items():
            if mid in known:
                continue
            row = c.execute("SELECT * FROM memories WHERE id=?", [mid]).fetchone()
            if row is not None:
                if scope and row["scope"] not in _tomb_scopes(scope):
                    counts["skipped"] += 1
                    continue
                if not deletes(mid, row):  # edited here after what the peer deleted
                    counts["kept_newer"] += 1
                    continue
                to_delete.append(mid)
                local_versions[mid] = max(cutoff(mid), float(row["updated_at"] or 0))
            apply[mid] = (when, scope or (row["scope"] if row is not None else None))
        # A stored tombstone only blocks versions it saw: a newer record (same scope) outlives it.
        overridden: set[str] = set()
        for rec in records:
            mid = rec.get("id")
            if mid not in stored:
                continue
            t_cut, t_scope = stored[mid]
            if mid in peer_tombs:
                t_cut = max(t_cut, cutoff(mid))
                t_scope = t_scope or peer_tombs[mid][1]
            rscope = str(rec.get("scope") or "global").strip("/") or "global"
            if _updated(rec) > t_cut and (t_scope is None or rscope in _tomb_scopes(t_scope)) \
                    and not named(mid, rec):
                overridden.add(mid)
        gone = (known - overridden) | set(apply)
        if overridden and not dry_run:
            marks = ",".join("?" * len(overridden))
            c.execute(f"DELETE FROM tombstones WHERE id IN ({marks})", sorted(overridden))
        merge_known = [m for m in peer_tombs if m in known and m not in overridden]
        doomed = set(to_delete)
        counts["forgotten"] = len(to_delete)
        # Deletes first, in this same transaction: a doomed row must not block an incoming record,
        # such as the replacement for its keyed slot.
        if not dry_run:
            for mid in merge_known:
                store._add_tombstones(c, [mid], at=peer_tombs[mid][0], scopes={mid: peer_tombs[mid][1]},
                                      versions={mid: cutoff(mid)}, claims=peer_claims)
            for mid, (when, scope) in apply.items():
                if mid not in doomed:
                    store._add_tombstones(c, [mid], at=when, scopes={mid: scope},
                                          versions={mid: cutoff(mid)}, claims=peer_claims)
            for mid in to_delete:
                store._hard_delete(c, [mid], at=apply[mid][0], cutoff=cutoff(mid), scope=apply[mid][1],
                                   cascade=False, versions={mid: local_versions[mid]} if mid in local_versions else None,
                                   claims=peer_claims)
        for rec in records:
            if rec.get("id") in gone:
                counts["skipped"] += 1
                continue
            rec = {k: rec.get(k) for k in _FIELDS if k in rec}
            if not rec.get("id") or not rec.get("content"):
                counts["skipped"] += 1
                continue
            rec.setdefault("scope", "global")
            rec.setdefault("kind", "fact")
            rec.setdefault("created_at", rec.get("updated_at") or store.clock())
            rec.setdefault("updated_at", rec["created_at"])
            rec["scope"] = str(rec["scope"]).strip("/") or "global"
            tags = rec.get("tags") or []
            rec["tags"] = " ".join(tags) if isinstance(tags, list) else str(tags)
            if not isinstance(rec.get("meta"), str):
                rec["meta"] = json.dumps(rec.get("meta") or {})
            rec["content_hash"] = hashlib.sha256(
                " ".join(str(rec["content"]).casefold().split()).encode()
            ).hexdigest()[:32]

            local = c.execute("SELECT * FROM memories WHERE id=?", [rec["id"]]).fetchone()
            if local is not None:
                if float(rec["updated_at"] or 0) <= float(local["updated_at"] or 0):
                    # Lifecycle transitions (soft delete, supersession) travel even when the row
                    # itself was not rewritten, unless a genuinely newer local edit followed them.
                    lt = float(local["updated_at"] or 0)
                    sets, vals, accepted = [], [], lt
                    if rec.get("superseded_by") and local["superseded_by"] is None \
                            and float(rec.get("superseded_at") or rec["updated_at"] or 0) >= lt:
                        sets += ["superseded_by=?", "superseded_at=?"]
                        vals += [rec["superseded_by"], rec.get("superseded_at")]
                        accepted = max(accepted, float(rec.get("superseded_at") or rec["updated_at"] or 0))
                    if rec.get("deleted_at") and local["deleted_at"] is None \
                            and float(rec["deleted_at"]) >= lt:
                        sets.append("deleted_at=?")
                        vals.append(rec["deleted_at"])
                        accepted = max(accepted, float(rec["deleted_at"]))
                    if sets:
                        sets.append("updated_at=?")
                        vals.append(accepted)
                        if not dry_run:
                            c.execute(f"UPDATE memories SET {', '.join(sets)} WHERE id=?", [*vals, rec["id"]])
                        counts["updated"] += 1
                    else:
                        counts["skipped"] += 1
                    continue
                # A newer row that never saw this one's replacement or delete must not undo it, and
                # an id never changes scope (a move is a new version under a new id).
                rec["scope"] = local["scope"]
                sup_by = rec.get("superseded_by") or local["superseded_by"]
                sup_at = rec.get("superseded_at") or local["superseded_at"]
                del_at = rec.get("deleted_at") or local["deleted_at"]
                if not dry_run:
                    c.execute(
                        "UPDATE memories SET scope=?, kind=?, key=?, content=?, tags=?, meta=?, source=?,"
                        " importance=?, pinned=?, created_at=?, updated_at=?, accessed_at=?, access_count=?,"
                        " expires_at=?, superseded_by=?, superseded_at=?, deleted_at=?, content_hash=?"
                        " WHERE id=?",
                        [rec["scope"], rec["kind"], rec.get("key"), rec["content"], rec["tags"], rec["meta"],
                         rec.get("source"), rec.get("importance", 0.5), int(bool(rec.get("pinned"))),
                         rec["created_at"], rec["updated_at"], rec.get("accessed_at"),
                         rec.get("access_count", 0), rec.get("expires_at"), sup_by,
                         sup_at, del_at, rec["content_hash"], rec["id"]],
                    )
                    store._link_entities(c, rec["id"], rec["content"], float(rec["updated_at"]))
                counts["updated"] += 1
                continue

            # Keyed slot arriving under a different id: keep the newer value, keep both histories.
            if rec.get("key") and not rec.get("deleted_at") and not rec.get("superseded_by"):
                clash = next((row for row in c.execute(
                    "SELECT id, updated_at FROM memories WHERE scope=? AND key=? AND superseded_by IS NULL"
                    " AND deleted_at IS NULL AND id<>?",
                    [rec["scope"], rec["key"], rec["id"]],
                ).fetchall() if row["id"] not in doomed), None)  # a dry run still holds the doomed rows
                if clash is not None and float(clash["updated_at"] or 0) >= float(rec["updated_at"] or 0):
                    counts["skipped"] += 1
                    continue
                if clash is not None:
                    counts["superseded"] += 1
                    if not dry_run:
                        rec["superseded_by"] = rec.get("superseded_by") or None
                        c.execute(
                            "UPDATE memories SET superseded_by=?, superseded_at=? WHERE id=?",
                            [rec["id"], rec["updated_at"], clash["id"]],
                        )
            if dry_run:
                counts["inserted"] += 1
                continue
            c.execute(
                "INSERT INTO memories (id, scope, kind, key, content, tags, meta, source, importance, pinned,"
                " content_hash, created_at, updated_at, accessed_at, access_count, expires_at, superseded_by,"
                " superseded_at, deleted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [rec["id"], rec["scope"], rec["kind"], rec.get("key"), rec["content"], rec["tags"], rec["meta"],
                 rec.get("source"), rec.get("importance", 0.5), int(bool(rec.get("pinned"))),
                 rec["content_hash"], rec["created_at"], rec["updated_at"], rec.get("accessed_at"),
                 rec.get("access_count", 0), rec.get("expires_at"), rec.get("superseded_by"),
                 rec.get("superseded_at"), rec.get("deleted_at")],
            )
            store._link_entities(c, rec["id"], rec["content"], float(rec["updated_at"]))
            counts["inserted"] += 1
    if to_delete and not dry_run:
        store._scrub_indexes()
    return counts


# --------------------------------------------------------------------------- transport
def _split_target(target: str) -> tuple[str, str]:
    if ":" not in target:
        raise SystemExit("target must look like host:/path/to/bundle.json")
    host, path = target.split(":", 1)
    if not host or not path:
        raise SystemExit("target must look like host:/path/to/bundle.json")
    return host, path


def push(bundle_path: Path, target: str) -> None:
    host, remote = _split_target(target)
    if shutil.which("ssh") is None:
        raise SystemExit("ssh is not available")
    data = bundle_path.read_bytes()
    subprocess.run(["ssh", host, f"cat > {shlex.quote(remote)}"], input=data, check=True)
    print(f"pushed {bundle_path} → {host}:{remote} ({len(data) / 1024:.0f} KB)")


def pull(target: str, out: Path) -> None:
    host, remote = _split_target(target)
    if shutil.which("ssh") is None:
        raise SystemExit("ssh is not available")
    res = subprocess.run(["ssh", host, f"cat {shlex.quote(remote)}"], check=True, capture_output=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(res.stdout)
    print(f"pulled {host}:{remote} → {out} ({len(res.stdout) / 1024:.0f} KB)")
