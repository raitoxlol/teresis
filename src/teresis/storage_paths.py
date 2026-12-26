"""Resolve local data files before loading either storage backend."""

from importlib.util import find_spec
import os
from pathlib import Path


def default_db_path() -> Path:
    if env := os.environ.get("TERESIS_DB"):
        return Path(env).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(Path.home(), ".local", "share")
    return Path(base) / "teresis" / "memory.db"


def studio_journal(db: str | None) -> Path | None:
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
    if os.path.lexists(journal) or find_spec("teresis._mmap_native") is not None:
        return journal
    return None
