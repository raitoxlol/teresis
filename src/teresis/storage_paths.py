"""Resolve local data files before loading either storage backend."""

from importlib.util import find_spec
import os
from pathlib import Path


def default_db_path() -> Path:
    if env := os.environ.get("TERESIS_DB"):
        return Path(env).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(Path.home(), ".local", "share")
    return Path(base) / "teresis" / "memory.db"


def studio_journal(db: str | None, *, create: bool = True) -> Path | None:
    """An explicit path wins. Never silently switch between existing stores."""
    if db or os.environ.get("TERESIS_DB"):
        path = Path(db).expanduser() if db else default_db_path()
        return path if path.suffix == ".agent" else None
    legacy = default_db_path()
    journal = legacy.with_suffix(".agent")
    if os.path.lexists(legacy):
        if os.path.lexists(journal):
            raise ValueError(f"both stores exist, select --db {journal} or --db {legacy}")
        return None
    if os.path.lexists(journal) or (create and find_spec("teresis._mmap_native") is not None):
        return journal
    return None


def sqlite_workspace(db: str | os.PathLike | None) -> Path:
    """Do not start a second workspace next to the user's only journal."""
    if db is not None:
        return Path(db)
    legacy = default_db_path()
    if not os.environ.get("TERESIS_DB") and not os.path.lexists(legacy) and os.path.lexists(legacy.with_suffix(".agent")):
        raise ValueError("your workspace is a native journal. Use teresis recall or teresis ui, "
                         "or select a separate SQLite database with --db")
    return legacy
