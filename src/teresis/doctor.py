"""Check local memory stores and pin desktop MCP launchers to one SQLite file."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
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
from .storage_paths import default_db_path, studio_journal

SERVER_NAME = "teresis"


# --------------------------------------------------------------------------- command
def _db_path(db: str | os.PathLike | None) -> Path:
    return (Path(db).expanduser() if db else default_db_path()).resolve()


def server_command(db: Path, client: str | None = None,
                   scopes: Iterable[str] = ()) -> tuple[str, list[str], dict[str, str]]:
    """How an MCP client should launch this install (console script when available).

    With ``client`` the launch stays held to that client's grants (``serve --client``), with the
    launcher's own ``--scope`` values; without one it is the unnamed ``--scope global`` launch."""
    if client:
        serve = ["serve", "--client", client, *[x for sc in scopes for x in ("--scope", sc)], "--db", str(db)]
    else:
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


class AmbiguousLauncher(ValueError):
    """A saved Teresis launcher names a client in a way setup will not rewrite."""


@dataclass(frozen=True)
class Launch:
    client: str | None = None
    scopes: tuple[str, ...] = ()
    db: Path | None = None


def _restriction(entry: Any) -> Launch:
    """What a saved launcher restricts: the ``serve --client`` id and its ``--scope`` values.

    An entry with no ``--client`` (or none at all) is the unnamed launch: ``Launch()``.
    Anything that might name a client but cannot be read exactly raises AmbiguousLauncher, so
    setup refuses instead of dropping or guessing a restriction: an abbreviated or repeated
    ``--client``, a missing or invalid id, ``--client`` outside ``serve``, or other options next
    to it that setup would not keep."""
    from .clients import clean_id

    if not isinstance(entry, dict):
        return Launch()
    args = entry.get("args")
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        if "--c" in json.dumps(args):
            raise AmbiguousLauncher("its args are not a list of strings but mention a client option")
        return Launch()
    names = [a.split("=", 1)[0] for a in args]
    hits = [i for i, n in enumerate(names) if len(n) >= 3 and n.startswith("--c") and "--client".startswith(n)]
    if not hits:
        return Launch()
    if len(hits) > 1:
        raise AmbiguousLauncher("it has more than one --client option")
    if names[hits[0]] != "--client":
        raise AmbiguousLauncher(f"{names[hits[0]]!r} abbreviates --client; write --client <id> in full")
    if "serve" not in args or args.index("serve") > hits[0]:
        raise AmbiguousLauncher("--client is not an option of `serve`")
    serve = args.index("serve")
    if any(a.startswith("-") and a != "-m" for a in args[:serve]):
        raise AmbiguousLauncher("it has options before `serve` that setup would not keep")
    client, scopes, db = None, [], None
    i, rest = 0, args[serve + 1:]
    while i < len(rest):
        tok = rest[i]
        name, eq, val = tok.partition("=")
        if name in ("--client", "--scope", "-s", "--db") and not eq:
            if i + 1 >= len(rest):
                raise AmbiguousLauncher(f"{name} has no value")
            val = rest[i + 1]
            i += 2
        elif name in ("--client", "--scope", "--db") and eq:
            i += 1
        else:
            raise AmbiguousLauncher(f"it has {tok!r} next to --client, which setup would not keep; edit it by hand")
        if name == "--client":
            try:
                client = clean_id(val)
            except ValueError:
                raise AmbiguousLauncher(f"--client {val!r} is not a valid client id") from None
            if client != val:
                raise AmbiguousLauncher(f"--client {val!r} is not written exactly as the id {client!r}")
        elif name == "--db":
            if not val:
                raise AmbiguousLauncher("--db has no value")
            db = Path(val).expanduser().resolve()
        else:
            if not val.strip():
                raise AmbiguousLauncher("--scope has no value")
            scopes.append(val)
    return Launch(client, tuple(scopes), db)


def _target_launch(entry: Any, db: Path) -> Launch:
    """The launch setup should pin: the saved restriction kept, or the unnamed default.

    A named launcher pinned to another database is refused: its grants live in that database."""
    cur = _restriction(entry)
    if cur.client and cur.db is not None and cur.db != db:
        raise AmbiguousLauncher(f"it runs client {cur.client!r} against {cur.db}, whose grants would not apply "
                                f"to {db}; move it by hand")
    return cur


def _same_launch(entry: Any, db: Path, want: Launch) -> bool:
    """A named launcher matches when it launches this install for the same client, scopes and DB
    (option order is the owner's); the unnamed launcher must match setup's entry exactly."""
    if not want.client:
        return entry == _mcp_entry(db)
    expected = _mcp_entry(db, want)
    try:
        got = _restriction(entry)
    except AmbiguousLauncher:
        return False
    return (isinstance(entry, dict) and entry.get("command") == expected["command"]
            and entry.get("env", {}) == expected.get("env", {}) and got == Launch(want.client, want.scopes, db)
            and set(entry) <= {"command", "args", "env", "type"})


def _mcp_entry(db: Path, launch: Launch | None = None) -> dict[str, Any]:
    launch = launch or Launch()
    command, args, env = server_command(db, launch.client, launch.scopes)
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


def _claude_locals(data: Any) -> list[tuple[str, Launch, Any]]:
    """Claude Code's local-scope Teresis launchers: ``projects[<path>].mcpServers.teresis`` in
    ``~/.claude.json`` (what a plain ``claude mcp add`` writes). Raises AmbiguousLauncher naming the
    project when one cannot be read exactly."""
    projects = data.get("projects") if isinstance(data, dict) else None
    out = []
    for path, proj in (projects.items() if isinstance(projects, dict) else ()):
        entry = _configured_entry(proj, "mcpServers")
        if entry is None:
            continue
        try:
            out.append((str(path), _restriction(entry), entry))
        except AmbiguousLauncher as exc:
            raise AmbiguousLauncher(f"its project launcher for {path} is unclear: {exc}") from None
    return out


def _claude_conflict(top: Any, top_launch: Launch, locals_: list[tuple[str, Launch, Any]]) -> str | None:
    """Why user-scope and project-scope Claude Code launchers disagree about the client, or None.

    Claude Code uses a project's own launcher there and the user-scope one everywhere else. With
    a named launcher in either place, every launcher must name the same client: an unnamed one,
    or one for another client, would open more than the owner granted in some projects."""
    named = sorted({lc.client for _, lc, _ in locals_ if lc.client} | ({top_launch.client} - {None}))
    if not named:
        return None                                   # all unnamed: the single-owner setup
    if len(named) > 1:
        where = ", ".join(f"{p} ({lc.client or 'unnamed'})" for p, lc, _ in locals_)
        return f"its launchers name different clients ({', '.join(named)}): user scope " \
               f"({top_launch.client or ('unnamed' if top is not None else 'none')}), projects {where}"
    unnamed = [p for p, lc, _ in locals_ if not lc.client]
    if unnamed:
        return f"project launcher(s) for {', '.join(unnamed)} are unnamed while client {named[0]} is held elsewhere"
    if top is not None and not top_launch.client:
        return f"the user-scope launcher is unnamed while project launchers are held to client {named[0]}"
    return None


_CLAUDE_FIX = ("hold every launcher to one client — add a named user-scope launcher with "
               "`claude mcp add --scope user teresis -- teresis serve --client <id>` (or remove the user-scope "
               "one with `claude mcp remove --scope user teresis`), and remove or rename conflicting project "
               "launchers with `claude mcp remove --scope local teresis` from that project — then rerun "
               "`teresis setup`")


def _write_json(config: Path, db: Path, *, dry_run: bool, claude: bool = False) -> str:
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
    try:
        launch = _target_launch(servers.get(SERVER_NAME), db)
        locals_ = _claude_locals(data) if claude else []
    except AmbiguousLauncher as exc:
        return f"failed: the Teresis launcher in {config} may restrict a client, but {exc}; nothing was changed"
    if claude:
        named = sorted({lc.client for _, lc, _ in locals_ if lc.client})
        why = _claude_conflict(servers.get(SERVER_NAME), launch, locals_)
        if why is None and named and not launch.client:
            why = (f"project launchers are held to client {named[0]} and setup would add an unnamed user-scope "
                   "launcher that every other project could use without that restriction")
        if why:
            return f"failed: Claude Code {why}; nothing was changed. To fix: {_CLAUDE_FIX}"
    if _same_launch(servers.get(SERVER_NAME), db, launch):
        return "already configured" + (f" (client {launch.client})" if launch.client else "")
    entry = _mcp_entry(db, launch)
    servers[SERVER_NAME] = entry
    if dry_run:
        return f"would write {config}"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return f"configured {config}" + (f" (kept client {launch.client})" if launch.client else "")


_TOML_BLOCK = re.compile(r"^\[mcp_servers\.teresis\]\n(?:(?!\[).*(?:\n|\Z))*", re.M)


def _toml_block(db: Path, launch: Launch | None = None) -> str:
    launch = launch or Launch()
    command, args, env = server_command(db, launch.client, launch.scopes)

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
    try:
        launch = _target_launch(_configured_entry(before, "mcp_servers"), db)
    except AmbiguousLauncher as exc:
        return f"failed: the Teresis launcher in {config} may restrict a client, but {exc}; nothing was changed"
    block = _toml_block(db, launch)
    if launch.client and _same_launch(_configured_entry(before, "mcp_servers"), db, launch):
        return f"already configured (client {launch.client})"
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
        if _configured_entry(parsed, "mcp_servers") != _mcp_entry(db, launch):
            return "failed: could not verify the updated Teresis entry"
        if _without_codex_entry(parsed) != _without_codex_entry(before):
            return "failed: updating the Teresis entry would change other Codex settings"
    if dry_run:
        return f"would {action} {config}"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(text, encoding="utf-8")
    return f"configured {config}" + (f" (kept client {launch.client})" if launch.client else "")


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
                detail = _write_json(client.config, path, dry_run=dry_run, claude=client.id == "claude-code")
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
    import sqlite3

    try:
        c = sqlite3.connect(":memory:")
        c.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='trigram')")
        c.execute("INSERT INTO t VALUES ('postgresql')")
        hit = c.execute("SELECT count(*) FROM t WHERE t MATCH 'gre'").fetchone()[0]
        c.close()
    except sqlite3.Error as exc:
        return Check("sqlite-fts5", False, f"{sqlite3.sqlite_version}: {exc}", fatal=True)
    return Check("sqlite-fts5", hit == 1, f"{sqlite3.sqlite_version} with FTS5 + trigram", fatal=True)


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
    from .store import MemoryStore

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


def _check_hermes_journal(label: str, home: Path, cfg: dict[str, str], version: str) -> Check:
    """Match the private provider's constraints without opening a writable store."""
    from .hermes_agent import journal_path, validate_settings

    try:
        validate_settings(cfg)
        path = journal_path(home, cfg.get("db_path", ""))
    except (OSError, ValueError) as exc:
        return Check(label, False, f"{home}: native journal configuration invalid: {exc}")

    return _verify_journal(label, path, f"plugin {version}, provider teresis, native journal {path}",
                           allow_missing=True)


def _verify_journal(label: str, path: Path, detail: str, *, allow_missing: bool = False) -> Check:
    """Replay without opening a writer, creating a sidecar or repairing a torn tail."""
    if not allow_missing and not path.exists():
        return Check(label, False, f"{detail} does not exist")
    try:
        from ._mmap_native import AgentEngine
        verify = AgentEngine.verify_file
    except (ImportError, AttributeError, OSError):
        return Check(label, False, f"{detail}: native support unavailable in this CLI, install a Teresis native wheel")
    if allow_missing and not path.exists():
        return Check(label, True, f"{detail} (will be created on first use)")
    try:
        revision = verify(str(path))
    except (OSError, RuntimeError, ValueError) as exc:
        return Check(label, False, f"{detail}: verification failed: {exc}")
    return Check(label, True, f"{detail} (verified through revision {revision})")


def _check_hermes_profile(name: str, home: Path) -> tuple[Check, bool] | None:
    """(check, selected) for one Hermes profile, or None when the profile has no Teresis at all.

    ``selected`` is True when the profile's memory.provider is teresis."""
    from .hermes_agent import use_journal
    from .hermes_install import _plugin_version
    from .hermes_setup import _PLUGIN_INIT, _profile_db_path, _profile_env_db, _read_teresis_yaml_config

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
    # Hermes loads its profile's .env before choosing a fresh store.
    automatic = not cfg and _profile_env_db(home) is None
    if use_journal(cfg, automatic=automatic, home=home):
        if not configured and os.path.lexists(db):
            return Check(label, False, f"{home}: both memory.db and memory.agent exist, "
                         "set plugins.teresis.db_path explicitly"), True
        return _check_hermes_journal(label, home, cfg, shown), True
    if db.suffix == ".agent":
        return Check(label, False, f"{home}: set plugins.teresis.db_path to a private journal explicitly"), True
    capture = "on" if cfg.get("capture_turns", "").lower() == "true" else "off"
    if db.exists():
        import sqlite3
        from .store import SCHEMA_VERSION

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
    held = ""
    raw_client = cfg.get("client", "").strip()
    if raw_client:
        from .clients import clean_id
        try:
            held_id = clean_id(raw_client)
        except ValueError:
            return Check(label, False, f"{home}: plugins.teresis.client {raw_client!r} is not a valid client id; "
                         f"the provider will not start"), True
        if not _client_registered(db, held_id):
            return Check(label, False, f"{home}: plugins.teresis.client is {held_id!r}, which is not registered in "
                         f"{db}; the profile reads and writes nothing — run `teresis clients grant {held_id} "
                         f"hermes/{name} --write`"), True
        held = f", held to client {held_id}"
    return Check(label, True, f"plugin {shown}, provider teresis, turn capture {capture}, db {where}{held}"), True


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
    data: Any = None
    try:
        raw = client.config.read_text(encoding="utf-8")
        if client.kind == "json":
            data = json.loads(raw or "{}")
            entry = _configured_entry(data, "mcpServers")
        else:
            if tomllib is None:
                return Check(name, False, "Codex config unverified: needs Python 3.11+ or optional tomli")
            entry = _configured_entry(tomllib.loads(raw), "mcp_servers")
    except (OSError, ValueError) as exc:
        return Check(name, False, f"{client.config}: {exc}")
    try:
        launch = _restriction(entry)
        locals_ = _claude_locals(data) if client.id == "claude-code" else []
    except AmbiguousLauncher as exc:
        return Check(name, False, f"{client.config}: the Teresis launcher may restrict a client, but {exc}; "
                     f"review it by hand (`teresis setup` will not rewrite it)")
    if locals_:
        why = _claude_conflict(entry, launch, locals_)
        if why:
            return Check(name, False, f"{client.config}: Claude Code {why}. To fix: {_CLAUDE_FIX}")
        for path, lc, local in locals_:
            if not lc.client:
                continue
            bad = _local_problem(local, lc, db)
            if bad:
                return Check(name, False, f"{client.config}: project launcher for {path}: {bad}")
        if entry is None and any(lc.client for _, lc, _ in locals_):
            held = locals_[0][1].client
            return Check(name, True, f"{client.config}: no user-scope launcher; project launchers for "
                         f"{', '.join(p for p, _, _ in locals_)} pin {db} as client {held} (agent not started)")
    expected = _mcp_entry(db, launch)
    if launch.client:
        matches = (launch.db == db and isinstance(entry, dict) and entry.get("command") == expected["command"]
                   and entry.get("env", {}) == expected.get("env", {}))
    else:
        matches = isinstance(entry, dict) and entry.get("args") == expected["args"] and \
            entry.get("command") == expected["command"] and entry.get("env", {}) == expected.get("env", {})
    if (not matches or entry.get("enabled", True) is not True or entry.get("disabled", False) is not False
            or entry.get("url") or not os.access(expected["command"], os.X_OK)):
        return Check(name, False, f"{client.config}: no matching enabled launcher pinned to {db} "
                     f"— review configuration or run `teresis setup` with the same DB")
    if launch.client:
        if not _client_registered(db, launch.client):
            return Check(name, False, f"{client.config}: launcher is held to client {launch.client!r}, which is not "
                         f"registered in {db}; it will refuse to start — run `teresis clients grant "
                         f"{launch.client} <scope>`")
        return Check(name, True, f"{client.config}: saved launcher pins {db} as client {launch.client} "
                     f"(grants apply; agent not started)")
    return Check(name, True, f"{client.config}: saved launcher pins {db} (agent not started)")


def _local_problem(entry: Any, launch: Launch, db: Path) -> str | None:
    """Why a named Claude Code project launcher would not run as that client against ``db``."""
    target = launch.db or (Path(str((entry.get("env") or {}).get("TERESIS_DB"))).expanduser().resolve()
                           if (entry.get("env") or {}).get("TERESIS_DB") else default_db_path().resolve())
    if target != db:
        return (f"held to client {launch.client} but runs against {target}, not {db}; re-add it with "
                f"`--db {db}` (setup does not edit project launchers)")
    command = entry.get("command")
    resolved = command if command and os.path.isabs(str(command)) else shutil.which(str(command or ""))
    if (entry.get("enabled", True) is not True or entry.get("disabled", False) is not False or entry.get("url")
            or not resolved or not os.access(resolved, os.X_OK)):
        return f"held to client {launch.client} but it is disabled or its command {command!r} is not runnable"
    if not _client_registered(db, launch.client):
        return (f"held to client {launch.client!r}, which is not registered in {db}; it will refuse to start — "
                f"run `teresis clients grant {launch.client} <scope>`")
    return None


def _client_registered(db: Path, client: str) -> bool:
    """Read-only: is ``client`` registered in ``db``? (doctor never writes grants)"""
    if not db.exists():
        return False
    import sqlite3

    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='clients'").fetchone() is None:
                return False
            return conn.execute("SELECT 1 FROM clients WHERE id=?", [client]).fetchone() is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def live_proof(db: str | os.PathLike | None = None) -> dict[str, Any]:
    """Exercise remember and recall in the live store without committing a probe or a tombstone."""
    if studio_journal(os.fspath(db) if db else None, create=False) is not None:
        raise ValueError("live proof requires a SQLite database. Use doctor for read-only journal verification.")
    from .store import MemoryStore

    path = _db_path(db)
    token = uuid.uuid4().hex[:12]
    scope = f"_teresis_proof/{token}"
    fact = f"Teresis live proof check {token} succeeded."
    with MemoryStore(path, embedder=None, reranker=None) as store:
        with store.transaction() as conn:
            conn.execute("SAVEPOINT doctor_probe")
            t0 = time.perf_counter()
            saved = store.remember(fact, scope=scope, kind="fact", source="teresis:doctor-proof")
            write_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            t1 = time.perf_counter()
            hits = store.recall(f"live proof check {token}", scope=scope, inherit=False, k=3, touch=False)
            recall_ms = round((time.perf_counter() - t1) * 1000.0, 2)
            found = any(h.id == saved.id and token in h.content for h in hits)
            conn.execute("ROLLBACK TO doctor_probe")
            conn.execute("RELEASE doctor_probe")
        cleaned = store.get(saved.id) is None
        return {
            "ok": found and cleaned,
            "db": str(path),
            "write_ms": write_ms,
            "recall_ms": recall_ms,
            "cleaned": cleaned,
        }


def _report(path: Path | str, checks: list[Check], prov: dict[str, Any]) -> dict[str, Any]:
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


def _journal_doctor(path: Path, *, embed: bool, proof: bool) -> dict[str, Any]:
    from .journal_memory import _private

    detail = f"read-only verification of native journal {path}"
    try:
        _private(path)
        _private(Path(str(path) + "-index"))
        store = _verify_journal("store", path, detail)
    except (OSError, ValueError) as exc:
        store = Check("store", False, f"{detail} failed: {exc}")
    store.fatal = True
    checks = [_check_python(), store]
    if proof:
        checks.append(Check("live_proof", False, "--proof requires a SQLite rollback. No journal probe was written."))
    if embed:
        checks.append(Check("embedder", False, "--embed is unavailable for journals. No service was contacted."))
    return _report(path, checks, {})


def run_doctor(db: str | os.PathLike | None = None, *, home: Path | None = None, embed: bool = False,
               proof: bool = False) -> dict[str, Any]:
    # Resolve the same existing workspace as Studio before any SQLite probe.
    # On a fresh home keep Doctor's established SQLite setup behavior.
    try:
        journal = studio_journal(os.fspath(db) if db else None, create=False)
    except (OSError, RuntimeError, ValueError) as exc:
        return _report("(unselected)", [_check_python(), Check("store", False, str(exc), fatal=True)], {})
    if journal is not None:
        return _journal_doctor(journal.absolute(), embed=embed, proof=proof)

    from .store import MemoryStore

    path = _db_path(db)
    checks = [_check_python(), _check_sqlite()]
    try:
        pr = live_proof(path)
        ok = pr["ok"]
        detail = f"round trip ok at {path}" if ok else "wrote a probe but recall missed it"
        if not pr["cleaned"]:
            detail = "the probe was still present after rollback"
        timing = f"remember ({pr['write_ms']} ms) -> recall ({pr['recall_ms']} ms) -> rolled back"
    except Exception as exc:
        ok, detail = False, str(exc)
    checks.extend([Check("store", ok, detail, fatal=True), _check_db(path), _check_db_permissions(path)])
    if proof:
        checks.append(Check("live_proof", ok, timing if ok else detail))
    if embed:
        checks.append(_check_embedder())
    try:
        with MemoryStore(path, embedder=None, reranker=None) as store:
            stats = store.stats()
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
    return _report(path, checks, prov)
