"""Encrypted multi-machine sync (`teresis sync`) with optional ChaCha20 acceleration.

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
import io
import json
import math
import os
import shlex
import shutil
import sqlite3
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Iterable

from . import hermes_capture as _capture
from . import provenance as _prov
from .lessons import SEARCH_PROJECTION
from . import secrets as _secrets
from .text import content_hash
from . import strength as _strength
from .schema import check_database_overlap, check_output_path
from .store import (
    Memory,
    MemoryStore,
    _BAD_SCOPE,
    _cutoff_for_scope,
    _merged_scope,
    _parse_rev_bounds,
    _parse_scope_cutoffs,
    _record_matches_revisions,
    _revision_set,
    _scope_field,
    _tomb_scopes,
    claim_hash_of,
)

FORMAT = "teresis-sync/1"
DEFAULT_KEY_ENV = "TERESIS_SYNC_KEY"
KDF_ITERATIONS = 200_000
_M = 0xFFFFFFFF

_FIELDS = (
    "id", "scope", "kind", "key", "content", "tags", "meta", "source", "importance", "pinned",
    "created_at", "updated_at", "accessed_at", "access_count", "expires_at",
    "superseded_by", "superseded_at", "deleted_at",
)
# Tombstone flag: its ``revisions`` add to what the ``row_updated_at`` cutoff covers. Without it a
# tombstone that names versions removes only those (see ``merge``).
_EXTENDS_CUTOFF = "revisions_extend_cutoff"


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
    # The library can carry into the next nonce word after 2**32 blocks.
    # Keep the original counter semantics beyond that point.
    if len(data) <= (1 << 32) * 64:
        result = _chacha20_native(key, nonce, data)
        if result is not None:
            return result
    return _chacha20_python(key, nonce, data)


def _chacha20_native(key: bytes, nonce: bytes, data: bytes) -> bytes | None:
    try:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
    except ImportError:
        return None

    # Supply the same final four state words as the Python implementation:
    # little-endian counter zero followed by all 96 bits of the bundle nonce.
    try:
        stream = Cipher(algorithms.ChaCha20(key, bytes(4) + nonce), mode=None).encryptor()
    except UnsupportedAlgorithm:
        return None
    return stream.update(data) + stream.finalize()


def _chacha20_python(key: bytes, nonce: bytes, data: bytes) -> bytes:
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
def _payload(store: MemoryStore, scopes: Iterable[str] | None = None) -> bytes:
    return _encode_payload(store, scopes)[0]


def _encode_payload(store: MemoryStore, scopes: Iterable[str] | None) -> tuple[bytes, int]:
    wanted = {s.strip("/") for s in scopes} if scopes else None
    # An empty scope in a bundle request matches nothing. Store queries treat it as "global".
    selected = sorted(wanted - {""}) if wanted else None
    payload = io.BytesIO()
    count = 0
    with store._snapshot():
        for rec in store.export(scope=selected, portable=True):
            # Reporter tags stay local. Owner JSONL exports keep them.
            rec["meta"] = _strength.without_reporters(rec.get("meta"))
            payload.write(json.dumps(rec, sort_keys=True).encode())
            payload.write(b"\n")
            count += 1
        tombstones = tombstone_records(store)
    # Hard deletes travel as bare ids (plus scope, never text), so peers drop their stale copies
    # too. A scoped bundle carries only the tombstones of the scopes it covers.
    for t in tombstones:
        if wanted:
            matched = [s for s in _tomb_scopes(t.get("scope")) if s in wanted]
            if not matched:
                continue
            t = {**t, "scope": _scope_field(matched)}
            if "review_only_scopes" in t:
                t["review_only_scopes"] = [scope for scope in t["review_only_scopes"] if scope in matched]
            raw_sc = t.get("scope_cutoffs")
            if raw_sc is not None:
                all_cuts = _parse_scope_cutoffs(raw_sc)
                sliced = {s: all_cuts[s] for s in matched if s in all_cuts}
                if "" in all_cuts:
                    for s in matched:
                        sliced[s] = max(sliced.get(s, all_cuts[""]), all_cuts[""])
                t.pop("scope_cutoffs", None)
                if sliced:
                    t["row_updated_at"] = max(sliced.values())
                    if len(set(sliced.values())) > 1 or len(sliced) < len(matched):
                        t["scope_cutoffs"] = sliced
                    if t.get("revisions"):
                        t[_EXTENDS_CUTOFF] = True
                else:
                    t.pop(_EXTENDS_CUTOFF, None)
                    if not t.get("revisions"):
                        t.pop("row_updated_at", None)
                        continue
                    rb = t.get("revision_bounds")
                    if isinstance(rb, dict) and rb:
                        t["row_updated_at"] = max(rb.values())
                    else:
                        t.pop("row_updated_at", None)
        payload.write(json.dumps(t, sort_keys=True).encode())
        payload.write(b"\n")
    return payload.getvalue(), count


def _write_bundle(out: Path, data: bytes) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp", dir=out.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def export_bundle(store: MemoryStore, out: Path, passphrase_value: str, scopes: Iterable[str] | None = None) -> dict[str, Any]:
    check_output_path(out, store.path)
    payload, count = _encode_payload(store, scopes)
    bundle = encrypt(payload, passphrase_value)
    bundle["memories"] = count
    _write_bundle(out, (json.dumps(bundle, indent=1) + "\n").encode())
    return {"path": str(out), "memories": bundle["memories"], "bytes": out.stat().st_size,
            "plain_bytes": bundle["plain_bytes"]}


def read_bundle(path: Path, passphrase_value: str) -> list[dict[str, Any]]:
    return _decode_bundle(path.read_bytes(), passphrase_value)


def _decode_bundle(data: bytes, passphrase_value: str) -> list[dict[str, Any]]:
    bundle = json.loads(data)
    if not isinstance(bundle, dict):
        raise ValueError("expected a sync bundle object")
    try:
        payload = decrypt(bundle, passphrase_value)
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid sync bundle metadata") from exc
    records = [json.loads(line) for line in payload.splitlines() if line.strip()]
    if any(not isinstance(rec, dict) for rec in records):
        raise ValueError("expected JSON objects in the sync bundle")
    return records


# --------------------------------------------------------------------------- merge
def merge_database(source: Path, destination: Path, *, dry_run: bool = False) -> dict[str, int]:
    """Read one peer snapshot before opening the destination. Never initialise or migrate the peer."""
    if not source.is_file():
        raise ValueError(f"no database at {source}")
    check_database_overlap(source, destination)
    check_database_overlap(destination, source)
    try:
        with MemoryStore(source, read_only=True, embedder=None, reranker=None) as peer, peer._snapshot():
            peer._q("SELECT id, scope, kind, content, created_at, updated_at FROM memories LIMIT 0")
            records = list(peer.export(portable=True))
            records.extend(tombstone_records(peer))
    except (sqlite3.Error, TypeError, ValueError) as exc:
        raise ValueError(f"cannot read merge source {source}: {exc}") from exc
    return merge_into(destination, records, dry_run=dry_run)


def merge_into(destination: Path, records: Iterable[dict[str, Any]], *, dry_run: bool = False) -> dict[str, int]:
    """Preview against the existing file in read-only mode or an empty, disposable store."""
    empty = dry_run and (not destination.exists() or destination.stat().st_size == 0)
    with MemoryStore(":memory:" if empty else destination, read_only=dry_run and not empty,
                     embedder=None, reranker=None) as store:
        return merge(store, records, dry_run=dry_run)


def tombstone_records(store: MemoryStore) -> list[dict[str, Any]]:
    """The store's hard-delete tombstones as merge records."""
    out = []
    tombstones = store.tombstones()
    marks = store.review_marks(t["id"] for t in tombstones)
    marked_scopes: dict[str, list[str]] = {}
    for mid, scope in sorted(marks):
        marked_scopes.setdefault(mid, []).append(scope)
    for t in tombstones:
        rec: dict[str, Any] = {"tombstone": t["id"], "deleted_at": t["deleted_at"]}
        scopes = marked_scopes.get(t["id"], [])
        if t.get("scope"):
            scopes = [scope for scope in scopes if scope in _tomb_scopes(t["scope"])]
        if scopes:
            rec["review_only_scopes"] = scopes
        if t.get("scope"):
            rec["scope"] = t["scope"]
        cuts = _parse_scope_cutoffs(
            t.get("scope_cutoffs"), t.get("scope"),
            t["row_updated_at"] if t.get("row_updated_at") is not None else t["deleted_at"],
        ) if "scope_cutoffs" in t else (
            _parse_scope_cutoffs(None, t.get("scope"), t["row_updated_at"])
            if t.get("row_updated_at") is not None else {}
        )
        if cuts:
            rec["row_updated_at"] = max(cuts.values())
            if len(cuts) > 1 or len(_tomb_scopes(t.get("scope"))) > 1:
                rec["scope_cutoffs"] = cuts
        elif t.get("row_updated_at") is not None:
            rec["row_updated_at"] = t["row_updated_at"]
        if t.get("claim_hash"):  # opaque hash, no text or path: keeps a forgotten vault note forgotten
            rec["claim_hash"] = t["claim_hash"]
        if t.get("hermes_source_keys"):  # opaque aliases block capture replay without any host ids
            rec["hermes_source_keys"] = t["hermes_source_keys"]
        if t.get("revisions"):  # bare hashes of the deleted versions: they never come back
            rec["revisions"] = t["revisions"]
            if t.get("rev_bounds"):
                rec["revision_bounds"] = t["rev_bounds"]
            if cuts:  # ours name versions *besides* the cutoff, not instead of it
                rec[_EXTENDS_CUTOFF] = True
        out.append(rec)
    return out


def _tombstone_revisions(rec: dict[str, Any]) -> frozenset[str] | None:
    """The versions a peer tombstone says it deleted (``revision`` / ``revisions``), if it names any."""
    return (_revision_set(rec.get("revision")) | _revision_set(rec.get("revisions"))) or None


# Origins a merge may keep as claimed. Anything stronger (user-typed, user-explicit-tool)
# is clamped to IMPORT: a peer can assert a person typed something, but the proof of that
# never leaves the machine it happened on. Weaker rows (auto-candidate, system-turn) stay
# clamped down so peer checkpoints and quarantined rows keep their lower standing here.
_HUMAN_ORIGINS = (_prov.USER_TYPED, _prov.USER_TOOL)


def _merge_meta(meta: Any) -> dict[str, Any]:
    """Provenance for a merged row: the peer's claim is data, not proof.

    Human-tier origins are clamped to ``import`` (still injectable when the content passes the
    render-time gate -- merging is itself the trust decision) and ``trust`` is recomputed from
    the clamped origin. The writer's claim is preserved *losslessly* as ``peer_origin`` /
    ``peer_trust``: present whenever the clamped values differ from what was written, even when
    the claim is empty (an explicit null then, so key presence -- never truthiness -- is what
    reconstructs it). The checksum in ``Memory._revision`` covers exactly that reconstructed
    claim, so one version hashes identically on every machine and a tombstone naming it still
    lands no matter how often the row changed hands. ``promoted_by`` is kept: it only lifts
    auto-candidate rows, and a peer that wanted to bypass the quarantine could write plain
    facts anyway."""
    m = meta
    if isinstance(m, str):
        try:
            m = json.loads(m)
        except ValueError:
            m = {}
    m = dict(m) if isinstance(m, dict) else {}
    origin = m.get("origin")
    trust = m.get("trust")
    # Reporter tags are keyed to the database that recorded them and are not trusted identity
    # here: a peer's never enter this database's distinct-reporter counts.
    out = {k: v for k, v in m.items()
           if k not in ("origin", "trust", "peer_origin", "peer_trust", *_strength.REPORTER_FIELDS,
                     *_strength.COUNT_FIELDS)}
    if origin in _HUMAN_ORIGINS or origin not in _prov.ORIGINS:
        # A human, unknown or missing origin never survives a merge, so finding one here proves
        # the record is still in the exact form its writer produced: the claim is these very
        # fields, and any peer_* keys it carries are foreign stuffing rather than custody.
        clamped_trust = _prov.trust_of(_prov.IMPORT)
        out["peer_origin"] = origin  # the claim survives as data (possibly null); its force does not
        if trust != clamped_trust:
            out["peer_trust"] = trust
        origin = _prov.IMPORT
        trust = clamped_trust
    else:
        # A valid non-human origin is either an original write or a merge survivor whose claim
        # chain already rides in the peer_* keys. Carry the chain through untouched, and capture
        # a trust claim the recompute would otherwise erase.
        if "peer_origin" in m:
            out["peer_origin"] = m["peer_origin"]
        if "peer_trust" in m:
            out["peer_trust"] = m["peer_trust"]
        recomputed = _prov.trust_of(origin)
        if "peer_trust" not in out and trust != recomputed:
            out["peer_trust"] = trust
        trust = recomputed
    out["origin"] = origin
    out["trust"] = trust
    return out


def _record_matches_names(rec: dict[str, Any], revs: frozenset[str],
                          rbounds: dict[str, float], fallback_bound: float) -> bool:
    """Revision match against the record as it arrived or as it would be stored.

    Merge redacts credential-shaped spans before anything is hashed, so the copy of a hostile
    record that would land here is its redacted form: a tombstone naming that version must
    recognise it in either shape (``import_`` already checks both)."""
    if _record_matches_revisions(rec, revs, rbounds, fallback_bound):
        return True
    content = str(rec.get("content") or "")
    redacted = _secrets.redact_secrets(content)[0]
    if redacted != content:
        return _record_matches_revisions({**rec, "content": redacted}, revs, rbounds, fallback_bound)
    return False


def _row_meta(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _slot_order(row: sqlite3.Row | dict[str, Any]) -> tuple[float, str]:
    # The same edit wins on both peers, even if their clocks agree.
    return -float(row["updated_at"]), str(row["id"])


def _first_replacement(local: sqlite3.Row | dict[str, Any], peer: dict[str, Any]) -> str | None:
    """Two copies of a shared fact can record different offline corrections."""
    if not local["superseded_by"] or not peer.get("superseded_by") \
            or peer.get("superseded_at") is None or local["superseded_by"] == peer["superseded_by"]:
        return None
    for row in (local, peer):
        end = row["superseded_at"]
        if not isinstance(end, (int, float)) or not float(row["created_at"]) <= end <= float(row["updated_at"]):
            return None  # Only explicit replacements, never inferred links between competing edits.
        meta = _row_meta(row["meta"])
        if meta.get("local_review_successor") or _prov.requires_review(meta, row["source"]):
            return None
    # The old fact ends at the first correction. On a tie, visit the losing
    # correction first so the chain still ends at the winner from _slot_order.
    return max((-row["superseded_at"], str(row["superseded_by"])) for row in (local, peer))[1]


def _order_peer_history(c: sqlite3.Connection, scope: str, key: str) -> None:
    """Join competing edits to the same successor in time order after a late arrival."""
    rows = c.execute(
        "SELECT id, created_at, updated_at, superseded_by, superseded_at, meta, source FROM memories"
        " WHERE scope=? AND key=? AND deleted_at IS NULL AND kind<>?", [scope, key, _prov.CANDIDATE_KIND])
    chains: dict[tuple[str, float], list[sqlite3.Row]] = {}
    for row in sorted(rows, key=_slot_order):
        if _prov.requires_review(_row_meta(row["meta"]), row["source"]):
            continue
        # Local corrections advance updated_at when retiring their predecessor.
        # Sync leaves each competing edit's timestamp intact and records the
        # winning edit's time as the end of the losing edit's visible interval.
        target = row["superseded_by"]
        end = row["superseded_at"]
        chain = chains.get((target, end))
        if not chain or not (row["updated_at"] < end or row["created_at"] == row["updated_at"] == end):
            chain = []
        elif chain[-1]["id"] != target:
            successor = chain[-1]
            c.execute("UPDATE memories SET superseded_by=?, superseded_at=? WHERE id=?",
                      [successor["id"], successor["updated_at"], row["id"]])
        chain.append(row)
        chains[row["id"], row["updated_at"]] = chain


def merge(store: MemoryStore, records: Iterable[dict[str, Any]], *, dry_run: bool = False) -> dict[str, int]:
    """Deterministic, idempotent merge. Newer ``updated_at`` wins; keyed slots supersede.

    A memory hard-forgotten here (its id is in ``tombstones``) is never brought back by a peer
    that still has it, and a version a tombstone names is never brought back at any timestamp. A tombstone record from a peer (``{"tombstone": id}``) hard-deletes that
    id here too, so a forget on one machine reaches the others -- but only when the local row was
    not written after the peer deleted it, and only in the scope the tombstone names. A tombstone
    that names the versions it deleted (``revision`` / ``revisions``) removes a local row only when
    that row is one of them (one flagged ``revisions_extend_cutoff``, as ours are, also covers
    everything up to its cutoff); an older revision format counts only up to the tombstone's cutoff.

    A record never changes the scope of an existing id: such a record is skipped whole. Supersession
    and soft delete travel even past a later metadata edit here. Deletes run first, then updates to
    existing ids, then inserts, so neither a doomed nor a just-replaced keyed row blocks its
    replacement. Everything, deletes and tombstones included, is one transaction."""
    counts = {"inserted": 0, "updated": 0, "skipped": 0, "superseded": 0, "forgotten": 0,
              "kept_newer": 0}
    records = list(records)
    peer_tombs: dict[str, tuple[float, str | None]] = {}
    peer_scope_cutoffs: dict[str, dict[str, float]] = {}
    peer_rev_bounds: dict[str, dict[str, float]] = {}
    peer_claims: dict[str, str] = {}
    peer_capture_keys: dict[str, list] = {}
    review_marks: set[tuple[str, str]] = set()
    # one (rule_scopes_or_None, per_scope_cutoffs, legacy_cut, versions, rev_bounds, extends) per tombstone
    peer_rules: dict[str, list[tuple[frozenset[str] | None, dict[str, float], float,
                                     frozenset[str] | None, dict[str, float], bool]]] = {}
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
            rec_scopes_list = _tomb_scopes(r.get("scope"))
            rec_scopes = frozenset(rec_scopes_list) if rec_scopes_list else None
            review_marks.update(_prov.tombstone_review_marks(r, rec_scopes_list))
            prev = peer_tombs.get(mid)
            scope = _merged_scope(r.get("scope"), prev[1] if prev else None)
            peer_tombs[mid] = (max(when, prev[0]) if prev else when, scope)
            revs = _tombstone_revisions(r)
            extends = bool(r.get(_EXTENDS_CUTOFF))
            raw_sc = r.get("scope_cutoffs")
            legacy_cut = seen_at if seen_at is not None else when
            rbounds = _parse_rev_bounds(r.get("revision_bounds"), revs or (), legacy_cut)
            merged_rb = peer_rev_bounds.setdefault(mid, {})
            for k, v in rbounds.items():
                merged_rb[k] = max(merged_rb.get(k, v), v)
            if revs is not None and not extends and raw_sc is None:
                rec_cuts: dict[str, float] = {}
            else:
                rec_cuts = _parse_scope_cutoffs(raw_sc, r.get("scope"), legacy_cut)
            merged_cuts = peer_scope_cutoffs.setdefault(mid, {})
            for k, v in rec_cuts.items():
                merged_cuts[k] = max(merged_cuts.get(k, v), v)
            peer_rules.setdefault(mid, []).append((rec_scopes, rec_cuts, legacy_cut, revs, rbounds, extends))
            if claim := claim_hash_of(r.get("claim_hash")):
                peer_claims.setdefault(mid, claim)
            if isinstance(keys := r.get("hermes_source_keys"), list):
                peer_capture_keys.setdefault(mid, []).extend(keys)
    records = [r for r in records if isinstance(r, dict) and not r.get("tombstone")]

    def _updated(rec: dict[str, Any]) -> float:
        try:
            return float(rec["updated_at"] if rec.get("updated_at") is not None else rec.get("created_at") or 0)
        except (TypeError, ValueError, OverflowError):
            return 0.0

    def _rec_scope(rec: dict[str, Any]) -> str:
        return str(rec.get("scope") or "global").strip("/") or "global"

    def cutoff_for(mid: str, scope: str | None) -> float | None:
        return _cutoff_for_scope(peer_scope_cutoffs.get(mid, {}), scope)

    def names(mid: str) -> frozenset[str]:
        return frozenset().union(*(revs or () for _, _, _, revs, _, _ in peer_rules.get(mid, ())))

    def named(mid: str, rec: dict[str, Any]) -> bool:
        """Does a peer tombstone cover this incoming version by current or bounded legacy hash?"""
        rscope = _rec_scope(rec)
        for rscopes, _, leg_cut, revs, rbounds, _ in peer_rules.get(mid, ()):
            if rscopes is not None and rscope not in rscopes:
                continue
            if revs and _record_matches_names(rec, revs, rbounds, leg_cut):
                return True
        return False

    def deletes(mid: str, row: Any) -> bool:
        """Does any one of the id's tombstones cover this local row?"""
        updated = float(row["updated_at"] or 0)
        rscope = row["scope"]
        mem = None
        for rscopes, rcuts, leg_cut, revs, rbounds, extends in peer_rules[mid]:
            if rscopes is not None and rscope not in rscopes:
                continue
            rcut = _cutoff_for_scope(rcuts, rscope)
            if (revs is None or extends) and rcut is not None and updated <= rcut:
                return True
            if revs is None:
                continue
            mem = mem or Memory.from_row(row)
            # An older format does not see every field, so it never outranks a later write.
            portable = Memory(**_prov.portable_record(mem.to_dict()))
            if portable.revision in revs or mem.revision in revs or any(
                    h in revs and updated <= rbounds.get(h, leg_cut)
                    for h in (*mem.legacy_revisions, *portable.legacy_revisions)):
                return True
        return False

    def legacy_bound(mid: str) -> float | None:
        vals = [leg_cut for _, _, leg_cut, _, _, _ in peer_rules.get(mid, ())]
        return max(vals) if vals else None

    # A marked version still identifies a proposal when a delete covers its payload.
    # Capture aliases, like review marks, belong only to the matching scope.
    record_capture_keys: dict[tuple[str, str], list[str]] = {}
    for raw in records:
        rscope = _rec_scope(raw)
        if not raw.get("id") or not raw.get("content") or _BAD_SCOPE.search(rscope):
            continue
        identity = (str(raw["id"]), rscope)
        if isinstance(keys := raw.get("hermes_source_keys"), list):
            record_capture_keys.setdefault(identity, []).extend(keys)
        if _prov.requires_review(_row_meta(raw.get("meta")), raw.get("source")):
            review_marks.add(identity)
    affected = set(peer_tombs) | {str(r.get("id") or "") for r in records}
    with (store._snapshot() if dry_run else store._write()) as c:
        stored = store._tombstone_rules(c, affected)
        review_marks.update(store._review_marks(c, affected))
        if not dry_run:
            store._save_review_marks(c, review_marks)
        known = set(stored)
        apply: dict[str, tuple[float, str | None]] = {}
        keep_revs: dict[str, tuple[float, str | None]] = {}
        to_delete: list[str] = []
        replay_keys = set()
        for mid, (when, scope) in peer_tombs.items():
            row = c.execute("SELECT * FROM memories WHERE id=?", [mid]).fetchone()
            if row is not None:
                if scope and row["scope"] not in _tomb_scopes(scope):
                    counts["skipped"] += 1
                    continue
                if not deletes(mid, row):  # edited here after what the peer deleted (or unmatched revision-only)
                    counts["kept_newer"] += 1
                    if names(mid):  # still remember any named forgotten revisions against later replay
                        keep_revs[mid] = (when, scope or row["scope"])
                    continue
                to_delete.append(mid)
            if mid not in known or mid in to_delete:
                apply[mid] = (when, scope or (row["scope"] if row is not None else None))
            if mid in peer_capture_keys:
                replay_keys.add(mid)
        doomed = set(to_delete)
        merge_known = [m for m in peer_tombs if m in known and m not in doomed and m not in keep_revs]
        counts["forgotten"] = len(to_delete)
        # Deletes first, in this same transaction: a doomed row must not block an incoming record,
        # such as the replacement for its keyed slot.
        if not dry_run:
            for mid in sorted(replay_keys):
                _capture.save_source_keys(c, mid, peer_capture_keys[mid])
            for mid, (when, scope) in keep_revs.items():
                store._add_tombstones(c, [mid], at=when, scopes={mid: scope},
                                      versions={mid: legacy_bound(mid)}, claims=peer_claims,
                                      revisions={mid: names(mid)}, scope_cutoffs={mid: {}},
                                      rev_bounds={mid: peer_rev_bounds.get(mid, {})},
                                      include_local=False)
            for mid in merge_known:
                store._add_tombstones(c, [mid], at=peer_tombs[mid][0], scopes={mid: peer_tombs[mid][1]},
                                      versions={mid: legacy_bound(mid)}, claims=peer_claims,
                                      revisions={mid: names(mid)}, scope_cutoffs={mid: peer_scope_cutoffs.get(mid, {})},
                                      rev_bounds={mid: peer_rev_bounds.get(mid, {})},
                                      include_local=False)
            for mid, (when, scope) in apply.items():
                if mid not in doomed:
                    store._add_tombstones(c, [mid], at=when, scopes={mid: scope},
                                          versions={mid: legacy_bound(mid)}, claims=peer_claims,
                                          revisions={mid: names(mid)},
                                          scope_cutoffs={mid: peer_scope_cutoffs.get(mid, {})},
                                          rev_bounds={mid: peer_rev_bounds.get(mid, {})},
                                          include_local=False)
            for mid in to_delete:
                store._hard_delete(c, [mid], at=apply[mid][0], scope=apply[mid][1],
                                   cascade=False, versions={mid: legacy_bound(mid)},
                                   claims=peer_claims, revisions={mid: names(mid)},
                                   scope_cutoffs={mid: peer_scope_cutoffs.get(mid, {})},
                                   rev_bounds={mid: peer_rev_bounds.get(mid, {})})
        # A preview reads the destination without a write lock. Remember the
        # affected ids and keyed slots so later records see earlier changes.
        planned: dict[str, dict[str, Any]] = {}
        slots: dict[tuple[str, str], set[str]] = {}

        def stage(rec: dict[str, Any]) -> None:
            mid = rec["id"]
            if old := planned.get(mid):
                slot = (old["scope"], old["key"])
                if slot in slots:
                    slots[slot].discard(mid)
            # Repeated ids need the same provenance and review state as a stored row.
            for field in ("superseded_by", "superseded_at", "deleted_at"):
                rec.setdefault(field, None)
            planned[mid] = rec
            if rec["key"] and rec["kind"] != _prov.CANDIDATE_KIND \
                    and rec["deleted_at"] is None and rec["superseded_by"] is None:
                slots.setdefault((rec["scope"], rec["key"]), set()).add(mid)

        def local_row(mid: str) -> Any:
            if dry_run and (mid in planned or mid in doomed):
                return planned.get(mid)
            return c.execute("SELECT * FROM memories WHERE id=?", [mid]).fetchone()

        def key_members(scope: str, key: str) -> Iterable[Any]:
            for row in c.execute(
                "SELECT id, updated_at FROM memories WHERE scope=? AND key=?"
                " AND superseded_by IS NULL AND deleted_at IS NULL AND kind<>?",
                [scope, key, _prov.CANDIDATE_KIND],
            ):
                if not dry_run or (row["id"] not in doomed and row["id"] not in planned):
                    yield row
            for mid in slots.get((scope, key), ()):
                yield planned[mid]

        def successor_leads_back(new_id: str, old_id: str) -> bool:
            """Would ``old_id -> new_id`` close a supersession loop among the local rows?"""
            seen: set[str] = set()
            while new_id and new_id not in seen:
                if new_id == old_id:
                    return True
                seen.add(new_id)
                row = local_row(new_id)
                new_id = row["superseded_by"] if row is not None else None
            return False

        def settle_review(rec: dict[str, Any], before: Any = None) -> None:
            # The prepass collected all peer marks, including covered proposals.
            # Ordinary rows need no second read after the insert or update.
            if (rec["id"], rec["scope"]) not in review_marks and (
                    before is None or not _prov.requires_review(_row_meta(before["meta"]), before["source"])):
                return
            row = local_row(rec["id"])
            if row is None or row["scope"] != rec["scope"]:
                return
            m = Memory.from_row(row)
            prior = Memory.from_row(before) if before is not None else None
            pending = _prov.pending_review(m.to_dict(), local=bool(prior and m.meta == prior.meta))
            meta = pending["meta"]
            if prior and _prov.requires_review(prior.meta, prior.source):
                for field in ("profile", "embedding_owner"):
                    if field in prior.meta:
                        meta[field] = prior.meta[field]
            local_review = _prov.local_review(prior.meta) if prior else None
            expiries = [e for e in (pending["expires_at"], rec.get("expires_at"),
                                   local_review.get("expires_at") if local_review else
                                   prior.expires_at if prior else None)
                        if isinstance(e, (int, float)) and math.isfinite(e)]
            if expiries:
                pending["expires_at"] = min(expiries)
            if prior is not None and local_review and not m.retired \
                    and prior.content == m.content and prior.key == m.key \
                    and _prov.proposal(prior.kind, prior.meta) == _prov.proposal(pending["kind"], meta) \
                    and all(prior.meta.get(k) == meta.get(k) for k in ("lesson", SEARCH_PROJECTION)) \
                    and not covers_review(m.id, m.scope, local_review):
                state = {**local_review, "expires_at": pending["expires_at"]}
                approved = {**meta, "local_review": state, "promoted_by": prior.meta["promoted_by"],
                            "promoted_at": prior.meta["promoted_at"]}
                tags = [t for t in pending["tags"] if t != _prov.CANDIDATE_KIND]
                if dry_run:
                    stage({**row, "kind": prior.kind, "tags": " ".join(tags),
                           "meta": json.dumps(approved, sort_keys=True), "expires_at": None,
                           "importance": prior.importance})
                elif (m.kind, m.tags, m.meta, m.expires_at, m.importance) != (
                        prior.kind, tags, approved, None, prior.importance):
                    c.execute("UPDATE memories SET kind=?, tags=?, meta=?, expires_at=NULL, importance=? WHERE id=?",
                              [prior.kind, " ".join(tags), json.dumps(approved, sort_keys=True),
                               prior.importance, m.id])
                    store._link_relations(c, m.id, m.scope, prior.kind, m.content, approved, m.source, m.updated_at)
                return
            if dry_run:
                stage({**row, "kind": pending["kind"], "tags": " ".join(pending["tags"]),
                       "meta": json.dumps(meta, sort_keys=True), "expires_at": pending["expires_at"],
                       "importance": pending["importance"]})
            else:
                store._write_pending_review(c, m, pending)

        def covers_review(mid: str, scope: str, state: dict[str, Any]) -> bool:
            for scopes, cuts, _, revs, _, extends in peer_rules.get(mid, ()):
                if scopes is not None and scope not in scopes:
                    continue
                cutoff = _cutoff_for_scope(cuts, scope) if revs is None or extends else None
                if _prov.deletion_covers_review(state, revs or (), cutoff):
                    return True
            return False

        def clear_written_cutoff(rec: dict[str, Any]) -> None:
            mid, scope = rec["id"], rec["scope"]
            # A stale delete rejected by a newer local row never installed a cutoff.
            # A store with no prior deletions may not even have a tombstones table.
            if mid not in stored and mid not in apply:
                return
            old = stored.get(mid)
            old_cut = _cutoff_for_scope(old[0], scope) if old else None
            peer_cut = cutoff_for(mid, scope)
            cuts = [cut for cut in (old_cut, peer_cut) if cut is not None]
            if cuts and _updated(rec) > max(cuts) and not dry_run:
                store._clear_tombstone_scope_cutoff(c, mid, scope)

        def apply_existing(rec: dict[str, Any], local: Any) -> None:
            if rec["scope"] != local["scope"]:
                # An id never changes scope (a move is a new version under a new id), and content
                # must never cross scopes: nothing from this record applies.
                counts["skipped"] += 1
                return
            if not dry_run and (keys := record_capture_keys.pop((rec["id"], rec["scope"]), None)):
                _capture.save_source_keys(c, rec["id"], keys)
            same_edit = rec.get("key") and rec["key"] == local["key"] and rec["content"] == local["content"]
            first = _first_replacement(local, rec) if same_edit else None
            if float(rec["updated_at"] or 0) <= float(local["updated_at"] or 0):
                # Lifecycle transitions (soft delete, supersession) only ever move forward, so they
                # travel even when this row was edited later (say, pinned) or never rewritten.
                accepted = float(local["updated_at"] or 0)
                changes: dict[str, Any] = {}
                if rec.get("superseded_by") and (local["superseded_by"] is None or first == rec["superseded_by"]) \
                        and not successor_leads_back(rec["superseded_by"], rec["id"]):
                    changes.update(superseded_by=rec["superseded_by"], superseded_at=rec.get("superseded_at"))
                    # Relaying the same keyed edit must preserve its original
                    # timestamp. Its successor's arrival is a separate event.
                    if not (same_edit and rec["updated_at"] == accepted):
                        accepted = max(accepted, float(rec.get("superseded_at") or rec["updated_at"] or 0))
                if rec.get("deleted_at") is not None and local["deleted_at"] is None:
                    changes["deleted_at"] = rec["deleted_at"]
                    accepted = max(accepted, float(rec["deleted_at"]))
                if changes:
                    changes["updated_at"] = accepted
                    if dry_run:
                        stage({**local, **changes})
                    else:
                        store._invalidate_episode_successors(c, [rec["id"]])
                        sets = ", ".join(f"{field}=?" for field in changes)
                        c.execute(f"UPDATE memories SET {sets} WHERE id=?", [*changes.values(), rec["id"]])
                    counts["updated"] += 1
                else:
                    counts["skipped"] += 1
                return
            # A newer row that never saw this one's replacement or delete must not undo it.
            sup_by = rec.get("superseded_by") or local["superseded_by"]
            sup_at = rec["superseded_at"] if rec.get("superseded_at") is not None else local["superseded_at"]
            if first and first == local["superseded_by"]:
                sup_by, sup_at = local["superseded_by"], local["superseded_at"]
            del_at = rec["deleted_at"] if rec.get("deleted_at") is not None else local["deleted_at"]
            lmeta = _row_meta(local["meta"])
            same_text = local["content"].strip() == rec["content"].strip()
            if same_text and _prov.effective_origin(lmeta, local["source"], rec["kind"]) in _HUMAN_ORIGINS:
                # Human provenance verified on this machine is not revoked by a peer copy that
                # lost it in transit (merge clamps peer claims to the import tier) -- but only
                # when the content is provably the same memory. A peer that edited the text
                # gets import-tier provenance like any other merged write.
                rmeta = _row_meta(rec["meta"])
                rmeta.pop("peer_origin", None)
                rmeta.pop("peer_trust", None)
                rmeta["origin"] = lmeta["origin"]
                # Verbatim, not trust_of(): the row is still the version written here, so its
                # checksum provenance must stay byte-identical to what that write carried.
                if "trust" in lmeta:
                    rmeta["trust"] = lmeta["trust"]
                else:
                    rmeta.pop("trust", None)
                rec["meta"] = json.dumps(rmeta, sort_keys=True)
            # Feedback recorded here (reporter tags, confirmation, stale reports) survives a peer
            # update of the same text, and only then.
            # Local state replaces the peer's outright, so a key cleared here (say stale_count after
            # a fresh confirmation) is not brought back by the peer copy.
            if same_text:
                kept = {k: lmeta[k] for k in _strength.OUTCOME_FIELDS if k in lmeta}
                rmeta = _row_meta(rec["meta"])
                rmeta = {k: v for k, v in rmeta.items() if k not in _strength.OUTCOME_FIELDS}
                rec["meta"] = json.dumps({**rmeta, **kept}, sort_keys=True)
            if sup_by and lmeta.get("local_review_successor") == sup_by:
                # A peer's later metadata edit must not publish this database's approval.
                rec["meta"] = json.dumps({**json.loads(rec["meta"]), "local_review_successor": sup_by},
                                         sort_keys=True)
            if dry_run:
                stage(dict(rec, superseded_by=sup_by, superseded_at=sup_at, deleted_at=del_at))
                counts["updated"] += 1
                return
            if (sup_by and not local["superseded_by"]) or (del_at is not None and local["deleted_at"] is None):
                store._invalidate_episode_successors(c, [rec["id"]])
            c.execute(
                "UPDATE memories SET kind=?, key=?, content=?, tags=?, meta=?, source=?,"
                " importance=?, pinned=?, created_at=?, updated_at=?, accessed_at=?, access_count=?,"
                " expires_at=?, superseded_by=?, superseded_at=?, deleted_at=?, content_hash=?"
                " WHERE id=?",
                [rec["kind"], rec.get("key"), rec["content"], rec["tags"], rec["meta"],
                 rec.get("source"), rec.get("importance", 0.5), int(bool(rec.get("pinned"))),
                 rec["created_at"], rec["updated_at"], rec.get("accessed_at"),
                 rec.get("access_count", 0), rec.get("expires_at"), sup_by,
                 sup_at, del_at, rec["content_hash"], rec["id"]],
            )
            if local["content"] != rec["content"]:
                store._discard_content_indexes(c, rec["id"], local["content"])
                store._link_entities(c, rec["id"], rec["content"], float(rec["updated_at"]))
            store._link_relations(c, rec["id"], rec["scope"], rec["kind"], rec["content"],
                                  _row_meta(rec["meta"]), rec.get("source"), float(rec["updated_at"]))
            clear_written_cutoff(rec)
            counts["updated"] += 1

        def prepare(raw: dict[str, Any]) -> tuple[dict[str, Any], Any] | None:
            mid = raw.get("id")
            if named(mid, raw):
                return None
            rscope = _rec_scope(raw)
            upd = _updated(raw)
            if mid in stored:
                t_cuts, t_scope, t_revs, t_rbounds, t_fallback = stored[mid]
                if (t_scope is None or rscope in _tomb_scopes(t_scope)) \
                        and _record_matches_names(raw, t_revs, t_rbounds, t_fallback):
                    return None
                t_cut = _cutoff_for_scope(t_cuts, rscope)
                if t_cut is not None and upd <= t_cut and (t_scope is None or rscope in _tomb_scopes(t_scope)):
                    return None
            if mid in peer_tombs:
                p_cut = cutoff_for(mid, rscope)
                _, p_scope = peer_tombs[mid]
                if p_cut is not None and upd <= p_cut and (p_scope is None or rscope in _tomb_scopes(p_scope)):
                    return None
            rec = {k: raw[k] for k in _FIELDS if k in raw}
            if not rec.get("id") or not rec.get("content"):
                return None
            rec.setdefault("kind", "fact")
            if rec.get("created_at") is None:
                rec["created_at"] = store.clock() if rec.get("updated_at") is None else rec["updated_at"]
            if rec.get("updated_at") is None:
                rec["updated_at"] = rec["created_at"]
            rec["scope"] = rscope
            if _BAD_SCOPE.search(rec["scope"]):
                return None
            tags = rec.get("tags") or []
            rec["tags"] = " ".join(tags) if isinstance(tags, list) else str(tags)
            current = local_row(mid)
            has_local_mark = current is not None and current["scope"] == rscope and _prov.requires_review(
                _row_meta(current["meta"]), current["source"])
            rkey, rtags, rmeta, rsource, _ = _secrets.redact_fields(
                key=rec.get("key"), tags=rec["tags"], meta=_merge_meta(rec.get("meta")),
                source=rec.get("source"))
            rec["key"], rec["tags"], rec["source"] = rkey, rtags, rsource
            rmeta.pop("local_review", None)
            successor = rmeta.pop("local_review_successor", None)
            if successor and successor == rec.get("superseded_by"):
                rec.update(superseded_at=None, superseded_by=None)
            if (mid, rscope) in review_marks or has_local_mark:
                rec = _prov.pending_review({**rec, "meta": rmeta})
                rmeta = rec["meta"]
                rec["tags"] = " ".join(rec["tags"])
            rec["meta"] = json.dumps(rmeta, sort_keys=True)

            # An unchanged replay cannot win the timestamp comparison. Even an old
            # copy can carry a lifecycle change, review state or capture aliases.
            if (current is not None and current["scope"] == rscope
                    and rec["updated_at"] == current["updated_at"] and rec["content"] == current["content"]
                    and not rec.get("superseded_by") and rec.get("deleted_at") is None
                    and not has_local_mark and (mid, rscope) not in review_marks
                    and (mid, rscope) not in record_capture_keys):
                return None
            # A peer bundle is untrusted input. Credential-shaped spans are redacted before the
            # hash is computed, exactly as remember() does, so raw secrets never reach SQLite.
            rec["content"] = _secrets.redact_secrets(str(rec["content"]))[0]
            rec["content_hash"] = content_hash(rec["content"])
            return rec, current

        # Pass 1: ids already here. Their replacements and deletes land before any new row competes
        # for the same keyed slot.
        incoming: list[dict[str, Any]] = []
        for raw in records:
            prepared = prepare(raw)
            if prepared is None:
                counts["skipped"] += 1
                continue
            rec, local = prepared
            if local is None:
                incoming.append(rec)
            else:
                apply_existing(rec, local)
                settle_review(rec, local)
        # Pass 2: new ids.
        late: set[tuple[str, str]] = set()
        for rec in incoming:
            local = local_row(rec["id"])
            if local is not None:  # the same new id twice in one batch
                apply_existing(rec, local)
                settle_review(rec, local)
                continue
            # Keyed slot arriving under a different id: keep the newer value, keep both histories.
            if rec.get("key") and rec.get("kind") != _prov.CANDIDATE_KIND \
                    and not _prov.requires_review(_row_meta(rec["meta"]), rec.get("source")) \
                    and rec.get("deleted_at") is None and not rec.get("superseded_by"):
                # An in-place edit can move an id onto an already occupied key.
                current = list(key_members(rec["scope"], rec["key"]))
                clash = min(current, key=_slot_order, default=None)
                if clash is not None:
                    # Only fill in history behind one unambiguous current value.
                    # A late edit cannot narrow a deletion cutoff or bypass a local approval.
                    if float(clash["updated_at"]) >= float(rec["updated_at"]) and (
                            len(current) > 1 or rec["id"] in stored or rec["id"] in peer_tombs
                            or _prov.local_review(_row_meta(local_row(clash["id"])["meta"]))):
                        counts["skipped"] += 1
                        continue
                    counts["superseded"] += 1
                    if _slot_order(clash) < _slot_order(rec):
                        rec.update(superseded_by=clash["id"], superseded_at=clash["updated_at"])
                    elif dry_run:
                        stage({**local_row(clash["id"]), "superseded_by": rec["id"],
                               "superseded_at": rec["updated_at"]})
                    else:
                        store._invalidate_episode_successors(c, [clash["id"]])
                        c.execute(
                            "UPDATE memories SET superseded_by=?, superseded_at=? WHERE id=?",
                            [rec["id"], rec["updated_at"], clash["id"]],
                        )
            if dry_run:
                stage(rec)
                settle_review(rec)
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
            if keys := record_capture_keys.pop((rec["id"], rec["scope"]), None):
                _capture.save_source_keys(c, rec["id"], keys)
            store._link_entities(c, rec["id"], rec["content"], float(rec["updated_at"]))
            store._link_relations(c, rec["id"], rec["scope"], rec["kind"], rec["content"],
                                  _row_meta(rec["meta"]), rec.get("source"), float(rec["updated_at"]))
            clear_written_cutoff(rec)
            settle_review(rec, None)
            if rec.get("key") and rec.get("superseded_by"):
                late.add((rec["scope"], rec["key"]))
            counts["inserted"] += 1
        # A tombstone or a covered proposal can supply the mark without an accepted row.
        if not dry_run:
            for scope, key in late:
                _order_peer_history(c, scope, key)
            for mid, scope in review_marks | {(mid, "") for mid in peer_tombs}:
                row = local_row(mid)
                if row is not None and (not scope or row["scope"] == scope):
                    settle_review({**dict(row), "expires_at": None}, row)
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


def _download(target: str) -> bytes:
    host, remote = _split_target(target)
    if shutil.which("ssh") is None:
        raise SystemExit("ssh is not available")
    try:
        res = subprocess.run(["ssh", host, f"cat {shlex.quote(remote)}"], check=True, capture_output=True)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"could not fetch bundle from {host} (ssh exited {exc.returncode})") from exc
    return res.stdout


def pull(target: str, out: Path) -> None:
    """Copy an encrypted bundle without opening it."""
    check_output_path(out, None)
    data = _download(target)
    _write_bundle(out, data)
    print(f"pulled {target} → {out} ({len(data) / 1024:.0f} KB)")


def pull_bundle(target: str, out: Path | None, passphrase_value: str, *, database: Path) -> list[dict[str, Any]]:
    """Check the downloaded bundle before replacing a previous copy or returning records to merge."""
    if out is not None:
        check_output_path(out, database)
    data = _download(target)
    records = _decode_bundle(data, passphrase_value)
    if out is not None:
        _write_bundle(out, data)
    return records
