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
import shutil
import subprocess
import sys
import tempfile
import zipapp
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = "import sys\nfrom teresis.cli import main\n\nsys.exit(main())\n"


def build_pyz(package_root: Path, out: Path) -> Path:
    """A zip app from a directory that contains the ``teresis`` package (``src`` or an unpacked wheel)."""
    with tempfile.TemporaryDirectory() as td:
        stage = Path(td) / "app"
        shutil.copytree(Path(package_root) / "teresis", stage / "teresis",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (stage / "__main__.py").write_text(MAIN, encoding="utf-8")
        zipapp.create_archive(stage, out, interpreter="/usr/bin/env python3", compressed=True)
    return Path(out)


def write_sums(files: list[Path], out: Path) -> Path:
    lines = [f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}" for f in sorted(files)]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def smoke_pyz(pyz: Path, version: str) -> None:
    """The zip app must start, report this version and carry its exit code."""
    ran = subprocess.run([sys.executable, str(pyz), "--version"], capture_output=True, text=True)
    if ran.returncode != 0 or ran.stdout.strip() != f"teresis {version}":
        raise SystemExit(f"{pyz.name} --version printed {ran.stdout.strip()!r} (exit {ran.returncode}); "
                         f"expected 'teresis {version}'\n{ran.stderr}")
    failing = subprocess.run([sys.executable, str(pyz), "hermes", "install", "--link", "--home", "/nonexistent/x"],
                             capture_output=True, text=True)
    if failing.returncode == 0:
        raise SystemExit(f"{pyz.name} exits 0 for a command that fails")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="dist", help="directory for the release files (default: dist)")
    ap.add_argument("--pyz-only", action="store_true", help="build only teresis.pyz, from src/ (no `build` needed)")
    args = ap.parse_args(argv)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)

    if args.pyz_only:
        version = next(line.split('"')[1] for line in (ROOT / "src/teresis/__init__.py").read_text().splitlines()
                       if line.startswith("__version__"))
        pyz = build_pyz(ROOT / "src", out / "teresis.pyz")
        smoke_pyz(pyz, version)
        print(f"built {pyz}")
        return 0

    subprocess.run([sys.executable, "-m", "build", "--outdir", str(out), str(ROOT)], check=True)
    wheels = sorted(out.glob("teresis-*.whl"))
    sdists = sorted(out.glob("teresis-*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise SystemExit(f"expected one wheel and one sdist in {out}, found {[p.name for p in wheels + sdists]}")
    version = wheels[0].name.split("-")[1]
    with tempfile.TemporaryDirectory() as td, zipfile.ZipFile(wheels[0]) as z:
        z.extractall(td)
        pyz = build_pyz(Path(td), out / "teresis.pyz")
    smoke_pyz(pyz, version)
    sums = write_sums([wheels[0], sdists[0], pyz], out / "SHA256SUMS")
    print(f"built {wheels[0].name}, {sdists[0].name}, {pyz.name}, {sums.name} in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
