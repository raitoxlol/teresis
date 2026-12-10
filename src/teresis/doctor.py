"""Pin desktop MCP launchers to one SQLite file and check their saved configuration."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sqlite3
import sys
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 has no standard-library TOML parser.
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        tomllib = None

from . import __version__
from .store import MemoryStore, default_db_path

SERVER_NAME = "teresis"


# --------------------------------------------------------------------------- command
def _db_path(db: str | os.PathLike | None) -> Path:
    return (Path(db).expanduser() if db else default_db_path()).resolve()


def server_command(db: Path) -> tuple[str, list[str], dict[str, str]]:
    """How an MCP client should launch this install (console script when available)."""
    serve = ["serve", "--scope", "global", "--db", str(db)]
    env: dict[str, str] = {}
    exe = shutil.which("teresis")
    if exe:
        return os.path.abspath(exe), serve, env
    src = Path(__file__).resolve().parents[1]
    if src.is_file() and zipfile.is_zipfile(src):  # running from teresis.pyz: there is no package directory
        return sys.executable or "python3", [str(src), *serve], env
    if (src / "teresis" / "__init__.py").exists():
        env["PYTHONPATH"] = str(src)
    return sys.executable or "python3", ["-m", "teresis", *serve], env


# --------------------------------------------------------------------------- clients
@dataclass(frozen=True)
class Client:
    id: str
    name: str
    config: Path
    kind: str  # "json" | "toml" | "hermes"

    def detected(self) -> bool:
        if self.kind == "hermes":
            return self.config.exists()
        if self.id == "claude-code":
            return self.config.exists() or shutil.which("claude") is not None
        return self.config.exists() or self.config.parent.exists()


def clients(home: Path | None = None) -> list[Client]:
    h = home or Path.home()
    # Like Hermes and `teresis hermes install`, honour $HERMES_HOME unless a home was given.
    hermes_home = Path(os.environ["HERMES_HOME"]).expanduser() if home is None and os.environ.get("HERMES_HOME") \
        else h / ".hermes"
    return [
        Client("claude-code", "Claude Code", h / ".claude.json", "json"),
        Client("cursor", "Cursor", h / ".cursor" / "mcp.json", "json"),
        Client("codex", "Codex", h / ".codex" / "config.toml", "toml"),
        Client("hermes", "Hermes Agent", hermes_home, "hermes"),
    ]


def _mcp_entry(db: Path) -> dict[str, Any]:
    command, args, env = server_command(db)
    entry: dict[str, Any] = {"command": command, "args": args}
    if env:
        entry["env"] = env
    return entry


def _configured_entry(data: Any, key: str) -> Any:
    servers = data.get(key) if isinstance(data, dict) else None
    return servers.get(SERVER_NAME) if isinstance(servers, dict) else None


def _without_codex_entry(data: dict[str, Any]) -> dict[str, Any]:
    servers = data.get("mcp_servers")
    if not isinstance(servers, dict):
        return data
    result = dict(data)
    others = {key: val for key, val in servers.items() if key != SERVER_NAME}
    if others:
        result["mcp_servers"] = others
    else:
        result.pop("mcp_servers")
    return result


def _write_json(config: Path, db: Path, *, dry_run: bool) -> str:
    data: dict[str, Any] = {}
    if config.exists():
        try:
            data = json.loads(config.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError:
            return "failed: config is not valid JSON"
        if not isinstance(data, dict):
            return "failed: config root is not an object"
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        return "failed: mcpServers is not an object"
    entry = _mcp_entry(db)
    if servers.get(SERVER_NAME) == entry:
        return "already configured"
    servers[SERVER_NAME] = entry
    if dry_run:
        return f"would write {config}"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return f"configured {config}"


_TOML_BLOCK = re.compile(r"^\[mcp_servers\.teresis\]\n(?:(?!\[).*(?:\n|\Z))*", re.M)


def _toml_block(db: Path) -> str:
    command, args, env = server_command(db)

    def quote(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)

    lines = [
        "[mcp_servers.teresis]",
        f"command = {quote(command)}",
        f"args = {quote(args)}",
    ]
    if env:
        lines.append("env = { " + ", ".join(f"{k} = {quote(v)}" for k, v in env.items()) + " }")
    return "\n".join(lines) + "\n"


def _write_toml(config: Path, db: Path, *, dry_run: bool) -> str:
    block = _toml_block(db)
    text = config.read_text(encoding="utf-8") if config.exists() else ""
    current = _TOML_BLOCK.search(text)
    before = None
    if tomllib is None and text.strip():
        return "failed: preserving existing Codex TOML requires Python 3.11+ or optional tomli"
    if tomllib is not None:
        try:
            before = tomllib.loads(text)
        except ValueError:
            return "failed: config is not valid TOML"
    if current:
        if current.group(0).strip() == block.strip():
            return "already configured"
        action = "replace [mcp_servers.teresis] in"
        text = _TOML_BLOCK.sub(lambda _: block, text, count=1)
    else:
        action = "append [mcp_servers.teresis] to"
        text = (text.rstrip() + "\n\n" + block) if text.strip() else block
    if tomllib is not None:
        try:
            parsed = tomllib.loads(text)
        except ValueError:
            return "failed: updating this Teresis entry would produce invalid TOML"
        if _configured_entry(parsed, "mcp_servers") != _mcp_entry(db):
            return "failed: could not verify the updated Teresis entry"
        if _without_codex_entry(parsed) != _without_codex_entry(before):
            return "failed: updating the Teresis entry would change other Codex settings"
    if dry_run:
        return f"would {action} {config}"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(text, encoding="utf-8")
    return f"configured {config}"


def setup(home: Path | None = None, *, db: str | os.PathLike | None = None,
          only: Iterable[str] | None = None, dry_run: bool = False,
          hermes_profile: str | None = None) -> list[dict[str, str]]:
    """Wire detected MCP clients to one absolute DB; activate Hermes when ``hermes_profile`` is given."""
    path = _db_path(db)
    wanted = {s.strip() for s in only} if only else None
    rows: list[dict[str, str]] = []
    for client in clients(home):
        if wanted and client.id not in wanted:
            continue
        if not client.detected():
            rows.append({"client": client.id, "name": client.name, "status": "skipped", "detail": "not installed"})
            continue
        try:
            if client.kind == "json":
                detail = _write_json(client.config, path, dry_run=dry_run)
            elif client.kind == "toml":
                detail = _write_toml(client.config, path, dry_run=dry_run)
            elif hermes_profile:
                from .hermes_install import activate

                # Without --db the profile keeps the Hermes default (its own private database),
                # not the standalone MCP default.
                res = activate(hermes_profile, path if db else None, dry_run=dry_run)
                detail = f"{res['status']}: profile {res['profile']} -> {res['db']}"
                status = "already" if res["status"] == "already" else "configured"
                rows.append({"client": client.id, "name": client.name, "status": status, "detail": detail})
                continue
            else:
                plugin_root = client.config / "plugins"
                dest = plugin_root / "teresis"
                if os.path.lexists(dest):
                    install_detail = f"existing Hermes plugin path (unchanged, not verified): {dest}; verify it works before continuing"
                elif plugin_root.is_symlink():
                    raise ValueError("refusing to install through a symlinked Hermes plugin directory")
                elif dry_run:
                    install_detail = f"would install Hermes provider in {client.config}"
                else:
                    from .hermes_setup import install

                    install_detail = f"installed {install(client.config)}"
                detail = (f"{install_detail}; run `teresis hermes install --activate --profile default` "
                          f"(or pass `--hermes-profile default`) to select memory.provider=teresis "
                          + (f"and pin plugins.teresis.db_path to {path}" if db else
                             "and pin the profile's own database ($HERMES_HOME/teresis/memory.db)"))
                rows.append({"client": client.id, "name": client.name, "status": "partial", "detail": detail})
                continue
        except (OSError, ValueError) as exc:
            detail = f"failed: {exc}"
        status = ("failed" if detail.startswith("failed")
                  else "configured" if detail.startswith(("configured", "would")) else "already")
        rows.append({"client": client.id, "name": client.name, "status": status, "detail": detail})
    return rows


# --------------------------------------------------------------------------- doctor
@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fatal: bool = False
    warning: bool = False


def _check_python() -> Check:
    v = sys.version_info
    return Check("python", v >= (3, 10), f"{v.major}.{v.minor}.{v.micro} (needs ≥ 3.10)", fatal=True)


def _check_sqlite() -> Check:
    try:
        c = sqlite3.connect(":memory:")
        c.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='trigram')")
        c.execute("INSERT INTO t VALUES ('postgresql')")
        hit = c.execute("SELECT count(*) FROM t WHERE t MATCH 'gre'").fetchone()[0]
        c.close()
    except sqlite3.Error as exc:
        return Check("sqlite-fts5", False, f"{sqlite3.sqlite_version}: {exc}", fatal=True)
    return Check("sqlite-fts5", hit == 1, f"{sqlite3.sqlite_version} with FTS5 + trigram", fatal=True)


def _check_store(db: Path) -> Check:
    try:
        store = MemoryStore(db, embedder=None)
    except Exception as exc:
        return Check("store", False, str(exc), fatal=True)
    try:
        res = store.remember("doctor probe: teresis can write and read", scope="__doctor__", kind="event",
                             importance=0.1, source="teresis doctor")
        hits = store.recall("doctor probe write read", scope="__doctor__", k=3, touch=False)
        found = any(m.id == res.id for m in hits)
        store.forget(res.id, hard=True)
        return Check("store", found, f"round trip ok at {db}" if found else "wrote a probe but recall missed it",
                     fatal=True)
    finally:
        store.close()


def _check_db(db: Path) -> Check:
    if not db.exists():
        return Check("db-file", False, f"{db} does not exist yet (created on first write)")
    size = db.stat().st_size
    writable = os.access(db.parent, os.W_OK)
    return Check("db-file", writable, f"{db} ({size / 1024:.0f} KB, {'writable' if writable else 'read-only'})")


def _check_db_permissions(db: Path) -> Check:
    """Owner-only file mode: a memory file can hold private facts, so group/other bits warn."""
    if os.name == "nt":
        return Check("db-perms", True, "POSIX modes not applicable")
    if not db.exists():
        return Check("db-perms", True, "no db file yet")
    mode = stat.S_IMODE(db.stat().st_mode)
    if mode & 0o077:
        return Check("db-perms", False, f"{db} is {mode:04o} (group/other can read it) — run `chmod 600 {db}`",
                     warning=True)
    return Check("db-perms", True, f"{db} is {mode:04o}")


def _check_provenance(db: Path) -> tuple[Check, dict[str, Any]]:
    """Counts by origin/kind, the candidate queue, and rows whose origin is not trusted."""
    from . import review

    try:
        store = MemoryStore(db, embedder=None)
        try:
            rep = review.report(store)
        finally:
            store.close()
    except Exception as exc:
        return Check("provenance", False, str(exc)), {}
    origins = ", ".join(f"{k} {v}" for k, v in sorted(rep["by_origin"].items())) or "no rows"
    detail = f"{rep['active']} active ({origins}); {rep['candidates']} candidate(s) waiting for review"
    bad = len(rep["untrusted"])
    if bad:
        detail += f"; {bad} row(s) with an untrusted origin: run `teresis review` or `teresis scrub`"
    return Check("provenance", bad == 0, detail), rep


def _check_embedder() -> Check:
    from . import embed as _embed

    emb = _embed.from_env()
    if emb is None:
        return Check("embedder", True, "not configured (lexical only — fully supported)")
    try:
        vec = emb.embed(["ping"])[0]
    except Exception as exc:
        return Check("embedder", False, f"{emb.name}: {exc}")
    return Check("embedder", bool(vec), f"{emb.name} → {len(vec)} dims")


def _yaml_section(cfg: Path, section: str) -> dict[str, str]:
    """Direct scalar children of a top-level ``section:`` in a Hermes config.yaml (zero deps)."""
    try:
        lines = cfg.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    out: dict[str, str] = {}
    inside, child = False, -1
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            inside, child = stripped.partition("#")[0].rstrip() == f"{section}:", -1
            continue
        if not inside:
            continue
        if child < 0:
            child = indent
        if indent == child and ":" in stripped:
            key, value = stripped.split(":", 1)
            out[key.strip()] = value.split(" #", 1)[0].strip().strip("'\"")
    return out


def _hermes_profiles(root: Path) -> list[tuple[str, Path]]:
    """(name, home) for the default Hermes home and each named profile under it."""
    found = [("default", root)]
    profiles = root / "profiles"
    if profiles.is_dir():
        found.extend((p.name, p) for p in sorted(profiles.iterdir()) if p.is_dir())
    return found


def _check_hermes_profile(name: str, home: Path) -> tuple[Check, bool] | None:
    """(check, selected) for one Hermes profile, or None when the profile has no Teresis at all.

    ``selected`` is True when the profile's memory.provider is teresis."""
    from .hermes_install import _plugin_version
    from .hermes_setup import _PLUGIN_INIT, _profile_db_path, _read_teresis_yaml_config
    from .store import SCHEMA_VERSION

    label = "client:hermes" if name == "default" else f"client:hermes/{name}"
    activate = f"teresis hermes install --activate --profile {name}"
    provider = _yaml_section(home / "config.yaml", "memory").get("provider", "")
    plugin = home / "plugins" / "teresis"
    if provider != "teresis":
        if os.path.lexists(plugin):
            shown = provider or "the built-in memory"
            return Check(label, False, f"{home}: Teresis plugin installed but memory.provider is {shown}; "
                         f"run `{activate}` to select it"), False
        return None
    manifest = plugin / "plugin.yaml"
    if not manifest.is_file():
        return Check(label, False, f"{home}: memory.provider is teresis but {plugin} has no plugin.yaml; "
                     f"run `{activate}`"), True
    try:
        found = _plugin_version(manifest.read_text(encoding="utf-8"))
    except OSError as exc:
        return Check(label, False, f"{manifest}: {exc}"), True
    ours = _plugin_version(f"version: {__version__}")
    shown = ".".join(map(str, found)) if found else "unknown"
    if found is None or (ours is not None and found < ours):
        wrapper = plugin / "__init__.py"
        cli_copy = wrapper.is_file() and wrapper.read_text(encoding="utf-8", errors="replace") == _PLUGIN_INIT
        fix = f"run `{activate}`" if cli_copy else "update it the way it was installed (for example `hermes plugins update teresis`)"
        return Check(label, False, f"{home}: plugin files are Teresis {shown}, older than this CLI "
                     f"({__version__}); {fix}"), True
    cfg = _read_teresis_yaml_config(home)
    configured = cfg.get("db_path", "")
    db = _profile_db_path(configured, home.absolute())
    if configured.strip() and not db.is_absolute():
        return Check(label, False, f"{home}: plugins.teresis.db_path {configured!r} is not absolute"), True
    capture = "on" if cfg.get("capture_turns", "").lower() == "true" else "off"
    if db.exists():
        try:
            conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
            try:
                version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                has_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                                         "AND name = 'memories'").fetchone() is not None
                rows = (conn.execute("SELECT count(*) FROM memories WHERE deleted_at IS NULL").fetchone()[0]
                        if has_table and version <= SCHEMA_VERSION else 0)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            return Check(label, False, f"{home}: database {db} is not readable: {exc}"), True
        if version > SCHEMA_VERSION:
            return Check(label, False, f"{home}: database {db} has schema {version}, newer than this CLI "
                         f"supports ({SCHEMA_VERSION}); upgrade Teresis"), True
        where = f"{db} ({rows} memories)"
    else:
        where = f"{db} (created on first write)"
    return Check(label, True, f"plugin {shown}, provider teresis, turn capture {capture}, db {where}"), True


def _check_hermes(root: Path) -> list[Check]:
    found = []
    for name, home in _hermes_profiles(root):
        try:
            result = _check_hermes_profile(name, home)
        except (OSError, ValueError) as exc:
            result = (Check("client:hermes" if name == "default" else f"client:hermes/{name}", False,
                            f"{home}: {exc}"), True)
        if result:
            found.append(result)
    if any(selected for _, selected in found):
        # Another profile uses Teresis: a copy left in a profile that does not select it is harmless.
        for check, selected in found:
            if not selected:
                check.ok, check.detail = True, check.detail.replace(" to select it", " to use it there")
    checks = [check for check, _ in found]
    return checks or [Check("client:hermes", True, f"{root}: no Hermes profile uses Teresis "
                            "(run `teresis hermes install --activate --profile <name>` to opt in)")]


def _check_client(client: Client, db: Path) -> Check:
    name = f"client:{client.id}"
    if not client.detected():
        return Check(name, True, "not installed (skipped)")
    if not client.config.exists():
        return Check(name, False, f"{client.config} missing — run `teresis setup`")
    try:
        raw = client.config.read_text(encoding="utf-8")
        if client.kind == "json":
            entry = _configured_entry(json.loads(raw or "{}"), "mcpServers")
        else:
            if tomllib is None:
                return Check(name, False, "Codex config unverified: needs Python 3.11+ or optional tomli")
            entry = _configured_entry(tomllib.loads(raw), "mcp_servers")
    except (OSError, ValueError) as exc:
        return Check(name, False, f"{client.config}: {exc}")
    expected = _mcp_entry(db)
    if (not isinstance(entry, dict) or entry.get("command") != expected["command"]
            or entry.get("args") != expected["args"] or entry.get("env", {}) != expected.get("env", {})
            or entry.get("enabled", True) is not True or entry.get("disabled", False) is not False
            or entry.get("url") or not os.access(expected["command"], os.X_OK)):
        return Check(name, False, f"{client.config}: no matching enabled launcher pinned to {db} "
                     f"— review configuration or run `teresis setup` with the same DB")
    return Check(name, True, f"{client.config}: saved launcher pins {db} (agent not started)")


def live_proof(db: str | os.PathLike | None = None) -> dict[str, Any]:
    """Run a clean remember -> recall -> hard-delete round trip and report measured latency."""
    path = _db_path(db)
    token = uuid.uuid4().hex[:12]
    scope = "_teresis_proof"
    fact = f"Teresis live proof check {token} succeeded."
    store = MemoryStore(path, embedder=None)
    try:
        t0 = time.perf_counter()
        saved = store.remember(fact, scope=scope, kind="fact", source="teresis:doctor-proof")
        write_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        t1 = time.perf_counter()
        hits = store.recall(f"live proof check {token}", scope=scope, inherit=False, k=3, touch=False)
        recall_ms = round((time.perf_counter() - t1) * 1000.0, 2)
        found = any(h.id == saved.id and token in h.content for h in hits)
        store.forget(saved.id, hard=True)
        still_present = store.get(saved.id) is not None
        ok = bool(found and not still_present)
        return {
            "ok": ok,
            "db": str(path),
            "write_ms": write_ms,
            "recall_ms": recall_ms,
            "cleaned": not still_present,
        }
    finally:
        store.close()


def run_doctor(db: str | os.PathLike | None = None, *, home: Path | None = None, embed: bool = False,
               proof: bool = False) -> dict[str, Any]:
    path = _db_path(db)
    checks: list[Check] = [_check_python(), _check_sqlite(), _check_store(path), _check_db(path),
                           _check_db_permissions(path)]
    if proof:
        try:
            pr = live_proof(path)
            checks.append(Check("live_proof", pr["ok"],
                                f"remember ({pr['write_ms']} ms) -> recall ({pr['recall_ms']} ms) -> deleted cleanly"))
        except Exception as exc:
            checks.append(Check("live_proof", False, str(exc)))
    if embed:
        checks.append(_check_embedder())
    try:
        store = MemoryStore(path, embedder=None)
        stats = store.stats()
        store.close()
        checks.append(Check("graph", True, f"{stats.get('entities', 0)} entities, {stats.get('links', 0)} links"))
    except Exception as exc:
        checks.append(Check("graph", False, str(exc)))
    prov_check, prov = _check_provenance(path)
    checks.append(prov_check)
    for client in clients(home):
        if client.kind == "hermes" and client.detected():
            checks.extend(_check_hermes(client.config))
        else:
            checks.append(_check_client(client, path))
    failed = [c for c in checks if not c.ok and not c.warning]
    return {
        "provenance": prov,
        "ok": not any(c.fatal for c in failed) and not failed,
        "version": __version__,
        "db": str(path),
        "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail, "fatal": c.fatal,
                    "warning": c.warning} for c in checks],
        "failed": len(failed),
    }
