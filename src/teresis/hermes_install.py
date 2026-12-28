"""Explicit opt-in to Teresis in a single named Hermes profile."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

from .hermes_setup import (
    PLUGIN_KEY,
    SHARED_DB,
    _PLUGIN_INIT,
    _profile_db_path,
    profile_db_path,
    import_memories,
    install,
    package_text,
    package_tree,
)
from .storage_paths import default_db_path

_BUILTIN = {"", "default", "builtin", "built-in", "none"}
_PROVIDER_KEY = "memory.provider"
_DB_KEY = "plugins.teresis.db_path"
_CAPTURE_KEY = "plugins.teresis.capture_turns"
# Before 0.2.0 these were on by default; since then they are off unless the profile sets them.
_OLD_DEFAULT_ON = ("plugins.teresis.capture_turns", "plugins.teresis.auto_extract")
_DEFAULTS_FLIPPED_IN = (0, 2, 0)


def _plugin_version(manifest_text: str) -> tuple[int, ...] | None:
    """First ``version:`` line of a plugin manifest as an int tuple."""
    for line in manifest_text.splitlines():
        match = re.match(r"^version:\s*[\"']?([0-9]+(?:\.[0-9]+)*)", line)
        if match:
            return tuple(int(part) for part in match.group(1).split("."))
    return None


def _copy_is_stale(dest: Path) -> bool:
    """True when the installed copy differs from the package this CLI ships."""
    target = dest / "teresis"
    if target.is_symlink():
        return False  # a --link dev install is left alone
    manifest = dest / "plugin.yaml"
    if not manifest.is_file() or manifest.read_text(encoding="utf-8") != package_text("plugin.yaml"):
        return True
    if not target.is_dir():
        return True

    def tree(root: Path) -> dict[str, bytes]:
        out = {}
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if "__pycache__" in rel.parts or path.suffix == ".pyc":
                continue
            out[os.fspath(rel)] = path.read_bytes()
        return out

    return package_tree() != tree(target)


def _validate_db(path: Path, dry_run: bool) -> None:
    """Fail before any Hermes config write if ``path`` cannot serve as a Teresis database."""
    import sqlite3
    if path.exists():
        mode = path.stat().st_mode
        if stat.S_ISDIR(mode):
            raise ValueError(f"Teresis db_path {path} is a directory, not a SQLite database file")
        if not stat.S_ISREG(mode):
            raise ValueError(f"Teresis db_path {path} is not a regular file")
        if not os.access(path, os.R_OK | os.W_OK):
            raise ValueError(f"Teresis db_path {path} is not readable and writable")
        from .store import SCHEMA_VERSION

        try:
            conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
            try:
                if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise sqlite3.DatabaseError("integrity check failed")
                found = int(conn.execute("PRAGMA user_version").fetchone()[0])
                tables, views = set(), set()
                if found <= SCHEMA_VERSION:  # a newer file is refused below, whatever it holds
                    for kind, name in conn.execute(
                            "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'view')"
                            " AND name NOT LIKE 'sqlite!_%' ESCAPE '!'"):
                        (tables if kind == "table" else views).add(name)
                    if "memories" in tables:
                        conn.execute("SELECT 1 FROM memories LIMIT 1").fetchall()
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise ValueError(f"Teresis db_path {path} is not a usable SQLite database: {exc}") from exc
        if found > SCHEMA_VERSION:
            raise ValueError(f"Teresis db_path {path} has schema version {found}, newer than this build "
                             f"supports ({SCHEMA_VERSION})")
        if "memories" not in tables:
            if found:
                raise ValueError(f"Teresis db_path {path} is stamped schema version {found} but has no memories table")
            if tables or views:  # includes a view named memories, which MemoryStore cannot index
                raise ValueError(f"Teresis db_path {path} is another SQLite database: it has tables or views "
                                 "but no memories table")
        return
    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if not parent.is_dir():
        raise ValueError(f"Teresis db_path parent {parent} is not a directory")
    if not os.access(parent, os.W_OK | os.X_OK):
        raise ValueError(f"Teresis db_path directory {parent} is not writable")


def activate(profile: str, db: str | os.PathLike | None = None, *, dry_run: bool = False,
             capture_turns: bool | None = None, import_existing: bool | None = None) -> dict[str, str]:
    """Install and select Teresis without switching away from another provider or pin.

    ``capture_turns`` None turns conversation saving on for a first install, and leaves every existing install as it is.
    ``import_existing`` None imports existing MEMORY.md/USER.md on a first install when present."""
    hermes = shutil.which("hermes")
    if not hermes:
        raise ValueError("Hermes CLI was not found on PATH")
    if not profile.strip() or profile.startswith("-"):
        raise ValueError("specify an existing Hermes profile (use 'default' for the default)")
    def run(*args: str, missing: str | None = None) -> str | None:
        command = [hermes, "--profile", profile, "config", *args]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError(f"could not run Hermes config {args[0]} for profile {profile!r}") from exc
        if result.returncode:
            if missing and f"Config key not set: {missing}" in result.stderr:
                return None
            raise ValueError(f"Hermes config {args[0]} failed for profile {profile!r}; "
                             "check the profile name, Hermes version and saved config")
        return result.stdout.strip()

    def get(key: str):
        raw = run("get", key, "--json", missing=key)
        try:
            return None if raw is None else json.loads(raw)
        except ValueError as exc:
            raise ValueError(f"Hermes did not return a JSON value for {key}") from exc

    raw_config = run("path")
    config = Path(raw_config or "")
    if not config.is_absolute() or config.name != "config.yaml" or not config.parent.is_dir():
        raise ValueError(f"Hermes did not resolve an existing profile directory for {profile!r}")
    home = config.parent.resolve()
    plugin_root = home / "plugins"
    dest = plugin_root / PLUGIN_KEY

    def require_compatible_provider() -> str:
        value = get(_PROVIDER_KEY)
        if value is not None and not isinstance(value, str):
            raise ValueError("Hermes memory.provider is not a provider name")
        current = (value or "").strip()
        if current not in _BUILTIN and current != PLUGIN_KEY:
            raise ValueError(f"Hermes profile {profile!r} already selects {current!r}; "
                             "nothing was switched")
        return current

    provider = require_compatible_provider()
    disabled = get("plugins.disabled")
    if disabled is not None and not isinstance(disabled, list):
        raise ValueError("Hermes plugins.disabled is not a list")
    if disabled and PLUGIN_KEY in disabled:
        raise ValueError("Teresis is explicitly disabled in this profile; enable it in Hermes first")
    db_config = get(_DB_KEY)
    if db_config is not None and not isinstance(db_config, str):
        raise ValueError("Hermes Teresis db_path is not a path string")
    if (db_config or "").strip().lower() == SHARED_DB and not os.environ.get("TERESIS_DB"):
        raise ValueError("This profile uses a shared database. Set TERESIS_DB to the same absolute path "
                         "Hermes uses before activation, or set plugins.teresis.db_path in Hermes explicitly.")
    pinned = _profile_db_path(db_config, home) if db_config and db_config.strip() else None
    if pinned is not None and not pinned.is_absolute():
        raise ValueError("Hermes Teresis db_path must be absolute or start with $HERMES_HOME")
    candidate = Path(db).expanduser() if db else pinned or profile_db_path(home)
    default_journal = profile_db_path(home).with_suffix(".agent")
    if db is None and pinned is None and os.path.lexists(default_journal):
        if os.path.lexists(candidate):
            raise ValueError(f"Hermes profile {profile!r} has both databases. Choose --db {candidate} "
                             f"or --db {default_journal} explicitly.")
        candidate = default_journal
    path = candidate.resolve()
    if pinned is not None and pinned.resolve() != path:
        raise ValueError(f"Hermes profile {profile!r} already has a different Teresis db_path; "
                         "choose the same database or change the path explicitly in Hermes")

    native = candidate.suffix == ".agent"
    if native:
        from .hermes_agent import JournalProvider, journal_path, validate_settings

        path = journal_path(home, str(candidate))
        if not JournalProvider({}).is_available():
            raise ValueError("install the native Teresis wheel matching the Hermes Python version before activation")
        linked = dest / "teresis"
        if linked.is_symlink() and linked.resolve() != Path(__file__).resolve().parent:
            raise ValueError("use a native wheel or link this profile to the same native Teresis package first")
        settings = get("plugins.teresis")
        if settings is not None and not isinstance(settings, dict):
            raise ValueError("expected a mapping for plugins.teresis")
        validate_settings(settings or {})
        if capture_turns or import_existing:
            raise ValueError("native Hermes memory supports explicit facts only. Disable capture and Markdown import.")
        if path.exists():
            from ._mmap_native import AgentEngine

            try:
                AgentEngine.verify_file(str(path))
            except (RuntimeError, ValueError) as exc:
                raise ValueError("journal verification failed, check the private copy before activation") from exc
    elif path.suffix == ".agent":
        raise ValueError("choose the private .agent path directly")
    elif db is None and pinned is None and provider == PLUGIN_KEY and not path.exists():
        # Some older builds used an empty db_path for the shared database, resolved in
        # the environment Hermes runs in (its .env, a service unit), which this CLI cannot see
        # reliably. Pinning the new private default would hide every memory saved there, so
        # always ask. Only show the path available in this process.
        where = default_db_path()
        raise ValueError(
            f"Hermes profile {profile!r} already uses Teresis with an empty db_path, which in some "
            f"older builds meant the shared database ($TERESIS_DB in Hermes' environment, else the XDG default; here: "
            f"{where}). Nothing was changed or copied. To keep those memories, rerun with --db <that path> (or set "
            "plugins.teresis.db_path to 'shared'); facts it saved as USER are in the 'user' scope, so also set "
            "plugins.teresis.extra_scopes to 'user'. To start a private database for this profile instead, rerun "
            f"with --db {profile_db_path(home)}.")

    if not native:
        _validate_db(path, dry_run)

    if plugin_root.is_symlink() or dest.is_symlink():
        raise ValueError("refusing to install through a symlinked Hermes plugin directory")
    first_install = pinned is None and provider != PLUGIN_KEY and not dest.exists()
    if not native and capture_turns is None and first_install and get(_CAPTURE_KEY) is None:
        capture_turns = True
    if not native and import_existing is None and first_install:
        mem_dir = home / "memories"
        import_existing = (mem_dir / "MEMORY.md").is_file() or (mem_dir / "USER.md").is_file()
    stale = False
    if dest.exists():
        wrapper = dest / "__init__.py"
        if (not wrapper.is_file() or wrapper.read_text(encoding="utf-8") != _PLUGIN_INIT
                or not (dest / "plugin.yaml").is_file() or not (dest / "teresis/hermes.py").is_file()):
            raise ValueError("a non-Teresis-CLI plugin already occupies this slot; use Hermes' native memory setup")
        stale = _copy_is_stale(dest)
        # The old plugin wrote USER facts to the shared ``user`` scope; this one keeps them per profile.
        old_shared_user = stale and "share_user_scope" not in (dest / "teresis/hermes.py").read_text(encoding="utf-8")
        if stale:
            old = _plugin_version((dest / "plugin.yaml").read_text(encoding="utf-8"))
            new = _plugin_version(package_text("plugin.yaml"))
            old_str = ".".join(map(str, old)) if old is not None else "unknown"
            new_str = ".".join(map(str, new)) if new is not None else "unknown"
            if old is not None and new is not None and old > new:
                raise ValueError(f"Hermes profile {profile!r} has Teresis plugin {old_str}, "
                                 f"newer than this CLI ({new_str}); upgrade the Teresis CLI")

    unchanged = dest.is_dir() and pinned is not None and provider == PLUGIN_KEY and not stale
    if not dry_run and not unchanged:
        if not dest.exists() or stale:
            install(home)
        if pinned is None:
            run("set", _DB_KEY, str(path))
            if get(_DB_KEY) != str(path):
                raise ValueError("Hermes did not persist the selected Teresis db_path; provider not switched")
        # Recheck before selecting (another app may have changed the slot since preflight).
        if require_compatible_provider() != PLUGIN_KEY:
            run("set", _PROVIDER_KEY, PLUGIN_KEY)
        if get(_PROVIDER_KEY) != PLUGIN_KEY:
            raise ValueError("Hermes did not persist memory.provider=teresis; provider not verified")
    updated = stale and pinned is not None and provider == PLUGIN_KEY
    result = {"profile": profile, "plugin": str(dest), "db": str(path),
              "status": "already" if unchanged else "planned" if dry_run
              else "updated" if updated else "configured"}
    if stale:
        result["plugin_update"] = f"{old_str} → {new_str}"
        if old is not None and old < _DEFAULTS_FLIPPED_IN:
            # The profile ran with these on without saying so; the new code turns them off.
            unset = [key for key in _OLD_DEFAULT_ON
                     if get(key) is None and not (capture_turns and key == _CAPTURE_KEY)]
            if unset:
                result["defaults_now_off"] = unset
        extra = get("plugins.teresis.extra_scopes")
        if (old_shared_user and get("plugins.teresis.share_user_scope") is None
                and "user" not in [s.strip("/ ") for s in str(extra or "").split(",")]):
            result["user_scope_now_private"] = True
            # The value to set: existing extra scopes kept, ``user`` added.
            result["extra_scopes_with_user"] = ",".join(
                [s.strip("/ ") for s in str(extra or "").split(",") if s.strip("/ ")] + ["user"])

    def capture_on() -> bool:
        value = get(_CAPTURE_KEY)
        return value is True or (isinstance(value, str) and value in ("true", "True"))

    if native:
        result.update(backend="native", capture_turns="unsupported")
    elif capture_turns:
        if dry_run:
            result["capture_turns"] = "planned"
        else:
            if not capture_on():
                run("set", _CAPTURE_KEY, "true")
                if not capture_on():
                    raise ValueError("Hermes did not persist plugins.teresis.capture_turns")
            result["capture_turns"] = "on"
    elif not dry_run and capture_on():
        if capture_turns is False:
            run("set", _CAPTURE_KEY, "false")
            if capture_on():
                raise ValueError("Hermes did not persist plugins.teresis.capture_turns")
        else:
            result["capture_turns"] = "on"
    if import_existing:
        imp = import_memories(home, db_path=path, dry_run=dry_run)
        if imp["memory_entries"] or imp["user_entries"]:
            result["imported"] = {
                "created": imp["created"],
                "duplicates": imp["duplicates"],
                "memory_entries": imp["memory_entries"],
                "user_entries": imp["user_entries"],
                "dry_run": imp["dry_run"],
            }
    return result
