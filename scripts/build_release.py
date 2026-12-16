#!/usr/bin/env python3
"""Build the release files: wheel, sdist, ``teresis.pyz`` and ``SHA256SUMS``.

    pip install build
    python scripts/build_release.py --out dist

``teresis.pyz`` is a zip app of the wheel's package. It has its own ``__main__.py`` that exits with the
return code of ``teresis.cli.main``: the stub ``zipapp`` writes for ``main="pkg:func"`` discards it, so a
failing command would exit 0. Each file is checked after it is built. The standard library is enough for
the zip app; the wheel and sdist need the ``build`` package.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipapp
import zipfile
from configparser import ConfigParser
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = "import sys\nfrom teresis.cli import main\n\nsys.exit(main())\n"


def release_version(root: Path) -> str:
    """Check the literal versions before building, including on Python 3.10 without tomllib."""
    project = (root / "pyproject.toml").read_text(encoding="utf-8").partition("\n[project]\n")[2]
    versions = re.findall(r'^version = "(\d+\.\d+\.\d+)"$', project.partition("\n[")[0], re.M)
    if len(versions) != 1:
        raise SystemExit("expected one literal [project] version in pyproject.toml")
    version = versions[0]
    for name, pattern in (("__init__.py", r'^__version__ = "([^"]+)"$'), ("plugin.yaml", r"^version: (.+)$")):
        path = root / "src/teresis" / name
        if re.findall(pattern, path.read_text(encoding="utf-8"), re.M) != [version]:
            raise SystemExit(f"{path} must declare version {version} from pyproject.toml")
    server = json.loads((root / "server.json").read_text(encoding="utf-8"))
    packages = server.get("packages", [])
    if (server.get("version") != version or not packages
            or any(p.get("identifier") != "teresis" or p.get("version") != version for p in packages)):
        raise SystemExit(f"server.json and all its Teresis packages must declare version {version}")
    return version


def build_pyz(package_root: Path, out: Path) -> Path:
    """A zip app from a directory that contains the ``teresis`` package (``src`` or an unpacked wheel)."""
    with tempfile.TemporaryDirectory() as td:
        stage = Path(td) / "app"
        shutil.copytree(Path(package_root) / "teresis", stage / "teresis",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (stage / "__main__.py").write_text(MAIN, encoding="utf-8")
        zipapp.create_archive(stage, out, interpreter="/usr/bin/env python3", compressed=True)
    return Path(out)


def checksums(files: list[Path]) -> str:
    lines = [f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}" for f in sorted(files)]
    return "\n".join(lines) + "\n"


def write_sums(files: list[Path], out: Path) -> Path:
    out.write_text(checksums(files), encoding="utf-8")
    return out


def release_files(out: Path, version: str) -> tuple[Path, Path, Path]:
    return out / f"teresis-{version}-py3-none-any.whl", out / f"teresis-{version}.tar.gz", out / "teresis.pyz"


def check_archives(root: Path, out: Path, version: str) -> None:
    """Reject stale files, including a stale package with fresh checksums and the right name."""
    base = f"teresis-{version}"
    wheel, sdist, pyz = release_files(out, version)
    sums = out / "SHA256SUMS"
    if set(out.iterdir()) != {wheel, sdist, pyz, sums}:
        raise SystemExit(f"expected only {wheel.name}, {sdist.name}, {pyz.name} and {sums.name} in {out}")
    if sums.read_text(encoding="utf-8") != checksums([wheel, sdist, pyz]):
        raise SystemExit(f"{sums} does not match release files")

    package = root / "src/teresis"
    expected = {p.relative_to(package).as_posix(): p.read_bytes() for p in package.rglob("*")
                if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"}

    def check_package(path: Path, files: dict[str, bytes]) -> None:
        if files != expected:
            changed = sorted(k for k in files.keys() | expected.keys() if files.get(k) != expected.get(k))
            raise SystemExit(f"{path.name} differs from src/teresis: {changed}")

    def check_metadata(path: Path, data: bytes) -> None:
        headers = BytesParser().parsebytes(data, headersonly=True)
        if headers.get_all("Name") != ["teresis"] or headers.get_all("Version") != [version]:
            raise SystemExit(f"{path.name} metadata must identify teresis {version}")
        if data.partition(b"\n\n")[2] != (root / "README.md").read_bytes():
            raise SystemExit(f"{path.name} has a stale project description")

    for path in (wheel, pyz):
        with zipfile.ZipFile(path) as archive:
            extras = [n for n in archive.namelist() if not n.startswith("teresis/")
                      and not (n.startswith(f"{base}.dist-info/") if path == wheel else n == "__main__.py")]
            if extras:
                raise SystemExit(f"{path.name} contains unexpected entries: {extras}")
            if path == wheel:
                check_metadata(path, archive.read(f"{base}.dist-info/METADATA"))
                if archive.read(f"{base}.dist-info/licenses/LICENSE") != (root / "LICENSE").read_bytes():
                    raise SystemExit(f"{path.name} has a stale license")
                entries = ConfigParser()
                entries.read_string(archive.read(f"{base}.dist-info/entry_points.txt").decode("utf-8"))
                if (entries.get("console_scripts", "teresis", fallback=None) != "teresis.cli:main"
                        or entries.get("hermes_agent.memory_providers", "teresis", fallback=None) != "teresis.hermes"):
                    raise SystemExit(f"{wheel.name} lacks the CLI or Hermes entry point")
            elif archive.read("__main__.py") != MAIN.encode():
                raise SystemExit(f"{pyz.name} has an unexpected entry point")
            check_package(path, {i.filename.removeprefix("teresis/"): archive.read(i) for i in archive.infolist()
                                 if i.filename.startswith("teresis/") and not i.is_dir()})
    with tarfile.open(sdist, "r:gz") as archive:
        for item in archive:
            name = item.name.removeprefix(f"{base}/")
            if (not item.isdir() and name not in {"LICENSE", "README.md", "pyproject.toml", "PKG-INFO", "setup.cfg"}
                    and not name.startswith(("src/teresis/", "src/teresis.egg-info/", "tests/"))):
                raise SystemExit(f"{sdist.name} contains unexpected entry {item.name}")
        check_metadata(sdist, archive.extractfile(f"{base}/PKG-INFO").read())
        for name in ("pyproject.toml", "README.md", "LICENSE"):
            if archive.extractfile(f"{base}/{name}").read() != (root / name).read_bytes():
                raise SystemExit(f"{sdist.name} contains a different {name}")
        prefix = f"{base}/src/teresis/"
        check_package(sdist, {m.name.removeprefix(prefix): archive.extractfile(m).read()
                              for m in archive if m.name.startswith(prefix) and m.isfile()})


def smoke_version(archive: Path, version: str) -> None:
    """Run the packaged CLI without importing a checkout from PYTHONPATH."""
    args = [sys.executable, "-I"]
    if archive.suffix == ".whl":
        args += ["-c", "import sys; sys.path.insert(0, sys.argv.pop(1)); from teresis.cli import main; sys.exit(main())"]
    ran = subprocess.run([*args, str(archive), "--version"], capture_output=True, text=True)
    if ran.returncode != 0 or ran.stdout.strip() != f"teresis {version}":
        raise SystemExit(f"{archive.name} --version printed {ran.stdout.strip()!r} (exit {ran.returncode}); "
                         f"expected 'teresis {version}'\n{ran.stderr}")


def smoke_pyz(pyz: Path, version: str) -> None:
    """The zip app must start, report this version and carry its exit code."""
    smoke_version(pyz, version)
    failing = subprocess.run([sys.executable, "-I", str(pyz), "hermes", "install", "--link", "--home", "/nonexistent/x"],
                             capture_output=True, text=True)
    if failing.returncode != 1:
        raise SystemExit(f"{pyz.name} must exit 1 for a link install, got {failing.returncode}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="dist", help="directory for the release files (default: dist)")
    ap.add_argument("--pyz-only", action="store_true", help="build only teresis.pyz, from src/ (no `build` needed)")
    ap.add_argument("--no-isolation", action="store_true", help="use locally installed build dependencies offline")
    args = ap.parse_args(argv)
    version = release_version(ROOT)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)

    if args.pyz_only:
        if (out / "SHA256SUMS").exists():
            raise SystemExit("--pyz-only would invalidate SHA256SUMS, use a separate output directory")
        pyz = build_pyz(ROOT / "src", out / "teresis.pyz")
        smoke_pyz(pyz, version)
        print(f"built {pyz}")
        return 0

    flags = ["--no-isolation"] if args.no_isolation else []
    subprocess.run([sys.executable, "-m", "build", *flags, "--outdir", str(out), str(ROOT)], check=True)
    wheel, sdist, pyz = release_files(out, version)
    with tempfile.TemporaryDirectory() as td, zipfile.ZipFile(wheel) as z:
        z.extractall(td)
        build_pyz(Path(td), pyz)
    sums = write_sums([wheel, sdist, pyz], out / "SHA256SUMS")
    check_archives(ROOT, out, version)
    smoke_version(wheel, version)
    smoke_pyz(pyz, version)
    print(f"built {wheel.name}, {sdist.name}, {pyz.name}, {sums.name} in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
