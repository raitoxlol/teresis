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

from . import provenance as _prov
from . import review as _review
from . import secrets as _secrets
from . import strength as _strength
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
    wanted = {s.strip("/") for s in scopes} if scopes else None
    lines = []
    for rec in store.export():
        if wanted and rec["scope"] not in wanted:
            continue
        # Reporter tags are local to this database: peers never receive them (owner JSONL export keeps them).
        rec = {**rec, "meta": _strength.without_reporters(rec.get("meta"))}
        lines.append(json.dumps(rec, sort_keys=True))
    # Hard deletes travel as bare ids (plus scope, never text), so peers drop their stale copies
    # too. A scoped bundle carries only the tombstones of the scopes it covers.
    for t in tombstone_records(store):
        if wanted:
            matched = [s for s in _tomb_scopes(t.get("scope")) if s in wanted]
            if not matched:
                continue
            t = {**t, "scope": _scope_field(matched)}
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
        rec: dict[str, Any] = {"tombstone": t["id"], "deleted_at": t["deleted_at"]}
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
    records = [r for r in records if isinstance(r, dict) and not r.get("tombstone")]

    def _updated(rec: dict[str, Any]) -> float:
        try:
            return float(rec.get("updated_at") or rec.get("created_at") or 0)
        except (TypeError, ValueError):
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
            if mem.revision in revs or any(h in revs and updated <= rbounds.get(h, leg_cut)
                                           for h in mem.legacy_revisions):
                return True
        return False

    def legacy_bound(mid: str) -> float | None:
        vals = [leg_cut for _, _, leg_cut, _, _, _ in peer_rules.get(mid, ())]
        return max(vals) if vals else None

    newest_by_scope: dict[tuple[str, str], float] = {}
    outlived_scopes: dict[str, set[str]] = {}
    for r in records:
        mid = r.get("id")
        if mid in peer_tombs:
            rscope = _rec_scope(r)
            upd = _updated(r)
            if not named(mid, r):  # a row rejected only by its revision hash must not inflate broad cutoffs
                newest_by_scope[(mid, rscope)] = max(upd, newest_by_scope.get((mid, rscope), 0.0))
            rcut = cutoff_for(mid, rscope)
            if rcut is not None and upd > rcut and not named(mid, r):
                outlived_scopes.setdefault(mid, set()).add(rscope)
    # A record in this batch written after what the tombstone deleted outlives that scope's cutoff
    # (while preserving any named revisions and any other scopes' cutoffs).
    for mid, dead_scopes in outlived_scopes.items():
        counts["kept_newer"] += 1
        cuts = peer_scope_cutoffs.get(mid, {})
        for s in dead_scopes:
            cuts.pop(s, None)
        cuts.pop("", None)
        if not cuts and not names(mid):
            del peer_tombs[mid]
            peer_scope_cutoffs.pop(mid, None)
    # What is left of the batch's versions is covered: the stored tombstone must block them later too.
    for (mid, rscope), nupd in newest_by_scope.items():
        if mid in peer_tombs:
            cuts = peer_scope_cutoffs.get(mid, {})
            if rscope in cuts:
                cuts[rscope] = max(cuts[rscope], nupd)
            elif "" in cuts:
                cuts[""] = max(cuts[""], nupd)
    with store._write() as c:
        stored = store._tombstone_rules(c, set(peer_tombs) | {str(r.get("id") or "") for r in records})
        known = set(stored)
        apply: dict[str, tuple[float, str | None]] = {}
        keep_revs: dict[str, tuple[float, str | None]] = {}
        to_delete: list[str] = []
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
        # A stored tombstone only blocks versions it saw: a newer distinct record outlives that scope's
        # cutoff, while keeping named revisions and other scopes' cutoffs intact.
        cleared_scopes: dict[str, set[str]] = {}
        for rec in records:
            mid = rec.get("id")
            if mid not in stored:
                continue
            t_cuts, t_scope, t_revs, t_rbounds, t_fallback = stored[mid]
            rscope = _rec_scope(rec)
            combined_cuts = dict(t_cuts)
            if mid in peer_scope_cutoffs:
                for k, v in peer_scope_cutoffs[mid].items():
                    combined_cuts[k] = max(combined_cuts.get(k, v), v)
            t_cut = _cutoff_for_scope(combined_cuts, rscope)
            if t_cut is not None and _updated(rec) > t_cut \
                    and (t_scope is None or rscope in _tomb_scopes(t_scope)) \
                    and not named(mid, rec) \
                    and not _record_matches_names(rec, t_revs, t_rbounds, t_fallback):
                cleared_scopes.setdefault(mid, set()).add(rscope)
        if cleared_scopes and not dry_run:
            for mid, scs in cleared_scopes.items():
                for sc in scs:
                    store._clear_tombstone_scope_cutoff(c, mid, sc)
        # Update in-memory effective cutoffs for prepare() and merge_known.
        eff_stored: dict[str, tuple[dict[str, float], str | None, frozenset[str], dict[str, float], float]] = {}
        for mid, (t_cuts, t_scope, t_revs, t_rbounds, t_fallback) in stored.items():
            cuts = dict(t_cuts)
            for sc in cleared_scopes.get(mid, ()):
                cuts.pop(sc, None)
                cuts.pop("", None)
            eff_stored[mid] = (cuts, t_scope, t_revs, t_rbounds, t_fallback)
        doomed = set(to_delete)
        merge_known = [m for m in peer_tombs if m in known and m not in doomed and m not in keep_revs]
        counts["forgotten"] = len(to_delete)
        # Deletes first, in this same transaction: a doomed row must not block an incoming record,
        # such as the replacement for its keyed slot.
        if not dry_run:
            for mid, (when, scope) in keep_revs.items():
                store._add_tombstones(c, [mid], at=when, scopes={mid: scope},
                                      versions={mid: legacy_bound(mid)}, claims=peer_claims,
                                      revisions={mid: names(mid)}, scope_cutoffs={mid: {}},
                                      rev_bounds={mid: peer_rev_bounds.get(mid, {})},
                                      include_local=False)
            for mid in merge_known:
                # Never re-add a cutoff for a scope that was just cleared by a newer record in this batch.
                p_cuts = {k: v for k, v in peer_scope_cutoffs.get(mid, {}).items()
                          if k not in cleared_scopes.get(mid, ()) and not (cleared_scopes.get(mid) and k == "")}
                store._add_tombstones(c, [mid], at=peer_tombs[mid][0], scopes={mid: peer_tombs[mid][1]},
                                      versions={mid: legacy_bound(mid)}, claims=peer_claims,
                                      revisions={mid: names(mid)}, scope_cutoffs={mid: p_cuts},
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
        retired: set[str] = set()  # replaced or deleted by this batch (a dry run still holds them as active)

        def successor_leads_back(new_id: str, old_id: str) -> bool:
            """Would ``old_id -> new_id`` close a supersession loop among the local rows?"""
            seen: set[str] = set()
            while new_id and new_id not in seen:
                if new_id == old_id:
                    return True
                seen.add(new_id)
                row = c.execute("SELECT superseded_by FROM memories WHERE id=?", [new_id]).fetchone()
                new_id = row["superseded_by"] if row is not None else None
            return False

        demoted: set[str] = set()  # sent back to review in this batch (a dry run doesn't write)

        def review_guard(rec: dict[str, Any], local: Any) -> bool:
            """Keep review-only candidates and reviewers' approvals intact. True when handled.

            Only an approval by a reviewer (``promoted_by`` review/ui-review) may take a
            review-only row out of quarantine, whichever peer's write is newer. When that cannot
            be verified, the row stays a candidate for review or is left untouched."""
            def load(raw: Any) -> dict[str, Any]:
                try:
                    out = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
                except (ValueError, TypeError):
                    return {}
                return out if isinstance(out, dict) else {}
            lmeta, rmeta = load(local["meta"]), load(rec.get("meta"))
            marked = (lmeta.get("review_only") or rmeta.get("review_only")
                      or local["source"] in _review.REVIEW_SOURCES or rec.get("source") in _review.REVIEW_SOURCES)
            if not marked:
                return False
            cand = _prov.CANDIDATE_KIND
            l_cand, r_cand = local["kind"] == cand, rec["kind"] == cand
            l_reviewed = lmeta.get("promoted_by") in _review.REVIEWERS
            r_reviewed = rmeta.get("promoted_by") in _review.REVIEWERS
            live = not (rec.get("deleted_at") or rec.get("superseded_by"))
            if not l_cand and l_reviewed and not r_reviewed:
                # A review here is never undone by a peer's quarantined copy or unreviewed
                # promotion: keep this copy's approval and let the rest (deletes, supersession,
                # pins) merge as usual.
                rec.update(kind=local["kind"], tags=local["tags"], expires_at=local["expires_at"],
                           meta=json.dumps({**rmeta, **{k: lmeta[k] for k in
                                            ("promoted_by", "promoted_at", "review_only") if k in lmeta},
                                            "review_only": True}, sort_keys=True))
                return False
            if not l_cand and not l_reviewed and live and rec["id"] not in demoted:
                # Promoted here without review before the mark arrived: back to review. A repeat
                # of this id in the batch then merges as a candidate would (dry run included).
                demoted.add(rec["id"])
                meta = {k: v for k, v in lmeta.items() if k not in ("promoted_by", "promoted_at")}
                meta["review_only"] = True
                tags = " ".join(dict.fromkeys([*str(local["tags"] or "").split(), "candidate"]))
                if not dry_run:
                    c.execute("UPDATE memories SET kind=?, tags=?, meta=?, expires_at=? WHERE id=?",
                              [cand, tags, json.dumps(meta, sort_keys=True),
                               rec.get("expires_at") if r_cand else None, rec["id"]])
                counts["updated"] += 1
                return True
            l_cand = l_cand or rec["id"] in demoted
            if l_cand and not r_cand and live:
                if r_reviewed:
                    # A reviewer's approval applies even when this copy was touched later; only
                    # the approval travels, and this copy keeps its own tags.
                    if float(rec["updated_at"] or 0) > float(local["updated_at"] or 0):
                        return False
                    meta = {**lmeta, "review_only": True, "promoted_by": rmeta["promoted_by"],
                            "promoted_at": rmeta.get("promoted_at")}
                    tags = " ".join(t for t in str(local["tags"] or "").split() if t != "candidate")
                    if not dry_run:
                        c.execute("UPDATE memories SET kind=?, tags=?, meta=?, expires_at=? WHERE id=?",
                                  [rec["kind"], tags, json.dumps(meta, sort_keys=True),
                                   rec.get("expires_at"), rec["id"]])
                    counts["updated"] += 1
                    return True
                # An unreviewed promotion is not applied, and its timestamp does not advance this
                # copy, so a reviewer's earlier approval still applies when it arrives.
                if not lmeta.get("review_only") and not dry_run:
                    c.execute("UPDATE memories SET meta=? WHERE id=?",
                              [json.dumps({**lmeta, "review_only": True}, sort_keys=True), rec["id"]])
                counts["skipped"] += 1
                return True
            if l_cand and not lmeta.get("review_only") and rmeta.get("review_only") and not dry_run:
                # The mark travels even on an older record (say, this copy was pinned later).
                c.execute("UPDATE memories SET meta=? WHERE id=?",
                          [json.dumps({**lmeta, "review_only": True}, sort_keys=True), rec["id"]])
            return False

        def apply_existing(rec: dict[str, Any], local: Any) -> None:
            if rec["scope"] != local["scope"]:
                # An id never changes scope (a move is a new version under a new id), and content
                # must never cross scopes: nothing from this record applies.
                counts["skipped"] += 1
                return
            if review_guard(rec, local):
                return
            if float(rec["updated_at"] or 0) <= float(local["updated_at"] or 0):
                # Lifecycle transitions (soft delete, supersession) only ever move forward, so they
                # travel even when this row was edited later (say, pinned) or never rewritten.
                lt = float(local["updated_at"] or 0)
                sets, vals, accepted = [], [], lt
                if rec.get("superseded_by") and local["superseded_by"] is None \
                        and not successor_leads_back(rec["superseded_by"], rec["id"]):
                    sets += ["superseded_by=?", "superseded_at=?"]
                    vals += [rec["superseded_by"], rec.get("superseded_at")]
                    accepted = max(accepted, float(rec.get("superseded_at") or rec["updated_at"] or 0))
                if rec.get("deleted_at") and local["deleted_at"] is None:
                    sets.append("deleted_at=?")
                    vals.append(rec["deleted_at"])
                    accepted = max(accepted, float(rec["deleted_at"]))
                if sets:
                    retired.add(rec["id"])
                    sets.append("updated_at=?")
                    vals.append(accepted)
                    if not dry_run:
                        c.execute(f"UPDATE memories SET {', '.join(sets)} WHERE id=?", [*vals, rec["id"]])
                    counts["updated"] += 1
                else:
                    counts["skipped"] += 1
                return
            # A newer row that never saw this one's replacement or delete must not undo it.
            sup_by = rec.get("superseded_by") or local["superseded_by"]
            sup_at = rec.get("superseded_at") or local["superseded_at"]
            del_at = rec.get("deleted_at") or local["deleted_at"]
            if sup_by or del_at:
                retired.add(rec["id"])
            try:
                lmeta = json.loads(local["meta"] or "{}")
            except ValueError:
                lmeta = {}
            if (
                _prov.effective_origin(lmeta, local["source"], rec["kind"]) in _HUMAN_ORIGINS
                and local["content_hash"] == rec["content_hash"]
            ):
                # Human provenance verified on this machine is not revoked by a peer copy that
                # lost it in transit (merge clamps peer claims to the import tier) -- but only
                # when the content is provably the same memory. A peer that edited the text
                # gets import-tier provenance like any other merged write.
                try:
                    rmeta = json.loads(rec["meta"])
                except ValueError:
                    rmeta = {}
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
            if str(local["content"]).strip() == str(rec["content"]).strip():
                kept = {k: lmeta[k] for k in _strength.OUTCOME_FIELDS if k in lmeta} if isinstance(lmeta, dict) else {}
                try:
                    rmeta = json.loads(rec["meta"])
                except ValueError:
                    rmeta = {}
                if not isinstance(rmeta, dict):
                    rmeta = {}
                rmeta = {k: v for k, v in rmeta.items() if k not in _strength.OUTCOME_FIELDS}
                rec["meta"] = json.dumps({**rmeta, **kept}, sort_keys=True)
            if local["kind"] == _prov.CANDIDATE_KIND and (
                    lmeta.get("review_only") or local["source"] in _review.REVIEW_SOURCES):
                # A review-only candidate keeps its mark, and only a reviewer's approval may leave
                # quarantine: a peer's corroboration or marker promotion does not.
                try:
                    rmeta = json.loads(rec["meta"] or "{}")
                except ValueError:
                    rmeta = {}
                rmeta["review_only"] = True
                if rec["kind"] != _prov.CANDIDATE_KIND and rmeta.get("promoted_by") not in _review.REVIEWERS:
                    rec = {**rec, "kind": _prov.CANDIDATE_KIND, "tags": local["tags"],
                           "expires_at": local["expires_at"]}
                    rmeta.pop("promoted_by", None)
                    rmeta.pop("promoted_at", None)
                rec["meta"] = json.dumps(rmeta, sort_keys=True)
            if not dry_run:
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
                store._link_entities(c, rec["id"], rec["content"], float(rec["updated_at"]))
                try:
                    merged_meta = json.loads(rec["meta"] or "{}")
                except ValueError:
                    merged_meta = {}
                store._link_relations(c, rec["id"], rec["scope"], rec["kind"], rec["content"],
                                      merged_meta, rec.get("source"), float(rec["updated_at"]))
            counts["updated"] += 1

        def prepare(raw: dict[str, Any]) -> dict[str, Any] | None:
            mid = raw.get("id")
            if named(mid, raw):
                return None
            rscope = _rec_scope(raw)
            upd = _updated(raw)
            if mid in eff_stored:
                t_cuts, t_scope, t_revs, t_rbounds, t_fallback = eff_stored[mid]
                if (t_scope is None or rscope in _tomb_scopes(t_scope)) \
                        and _record_matches_names(raw, t_revs, t_rbounds, t_fallback):
                    return None
                t_cut = _cutoff_for_scope(t_cuts, rscope)
                if t_cut is not None and upd <= t_cut and (t_scope is None or rscope in _tomb_scopes(t_scope)):
                    return None
            if mid in apply:
                p_cut = cutoff_for(mid, rscope)
                _, p_scope = apply[mid]
                if p_cut is not None and upd <= p_cut and (p_scope is None or rscope in _tomb_scopes(p_scope)):
                    return None
            rec = {k: raw.get(k) for k in _FIELDS if k in raw}
            if not rec.get("id") or not rec.get("content"):
                return None
            rec.setdefault("scope", "global")
            rec.setdefault("kind", "fact")
            rec.setdefault("created_at", rec.get("updated_at") or store.clock())
            rec.setdefault("updated_at", rec["created_at"])
            rec["scope"] = str(rec["scope"]).strip("/") or "global"
            if _BAD_SCOPE.search(rec["scope"]):
                return None
            tags = rec.get("tags") or []
            rec["tags"] = " ".join(tags) if isinstance(tags, list) else str(tags)
            # A peer bundle is untrusted input. Credential-shaped spans are redacted before the
            # hash is computed, exactly as remember() does, so raw secrets never reach SQLite.
            rec["content"] = _secrets.redact_secrets(str(rec["content"]))[0]
            rkey, rtags, rmeta, rsource, _ = _secrets.redact_fields(
                key=rec.get("key"), tags=rec["tags"], meta=_merge_meta(rec.get("meta")),
                source=rec.get("source"))
            rec["key"], rec["tags"], rec["source"] = rkey, rtags, rsource
            rec["meta"] = json.dumps(rmeta, sort_keys=True)
            rec["content_hash"] = hashlib.sha256(
                " ".join(str(rec["content"]).casefold().split()).encode()
            ).hexdigest()[:32]
            return rec

        def local_row(mid: str) -> Any:
            return c.execute("SELECT * FROM memories WHERE id=?", [mid]).fetchone()

        # Pass 1: ids already here. Their replacements and deletes land before any new row competes
        # for the same keyed slot.
        incoming: list[dict[str, Any]] = []
        for raw in records:
            rec = prepare(raw)
            if rec is None:
                counts["skipped"] += 1
                continue
            local = local_row(rec["id"])
            if local is None:
                incoming.append(rec)
            else:
                apply_existing(rec, local)
        # Pass 2: new ids.
        for rec in incoming:
            local = local_row(rec["id"])
            if local is not None:  # the same new id twice in one batch
                apply_existing(rec, local)
                continue
            # Keyed slot arriving under a different id: keep the newer value, keep both histories.
            if rec.get("key") and not rec.get("deleted_at") and not rec.get("superseded_by"):
                clash = next((row for row in c.execute(
                    "SELECT id, updated_at FROM memories WHERE scope=? AND key=? AND superseded_by IS NULL"
                    " AND deleted_at IS NULL AND id<>?",
                    [rec["scope"], rec["key"], rec["id"]],
                    # a dry run still holds the doomed and retired rows
                ).fetchall() if row["id"] not in doomed and row["id"] not in retired), None)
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
            try:
                merged_meta = json.loads(rec["meta"] or "{}")
            except ValueError:
                merged_meta = {}
            store._link_relations(c, rec["id"], rec["scope"], rec["kind"], rec["content"],
                                  merged_meta, rec.get("source"), float(rec["updated_at"]))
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
