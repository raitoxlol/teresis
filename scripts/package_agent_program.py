#!/usr/bin/env python3
"""Build ``teresis-agent`` for this machine and pack it for download.

    python3 scripts/package_agent_program.py --out dist

Writes ``teresis-agent-VERSION-SYSTEM-ARCH.tar.gz`` and a ``.sha256`` file beside it. Nothing is written
unless the program needs only system libraries, runs on the oldest supported system, and saves and finds
a memory with no Python in reach. For a Linux program that also runs on older systems, build in
manylinux_2_28, as .github/workflows/agent-program.yml does. Needs only the standard library, a C++20
compiler, and ``objdump`` (Linux) or Xcode's command line tools (macOS).
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("native/agent/main.cpp", "native/agent/store.cpp", "native/agent/model.cpp", "native/engine.cpp")
GLIBC = "2.28"
MACOS = "11.0"
# What every glibc system has. libstdc++ and libgcc are linked in, because old systems have old ones.
LINUX_LIBRARIES = re.compile(r"(libc|libm|libpthread|libdl|librt)\.so\.\d+|ld-linux[\w-]*\.so\.\d+")


def numbers(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def source_version() -> str:
    return re.search(r'^__version__ = "([^"]+)"', (ROOT / "src/teresis/__init__.py").read_text("utf-8"), re.M)[1]


def target() -> str:
    system = {"Linux": "linux", "Darwin": "macos"}.get(platform.system())
    arch = {"x86_64": "x86_64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine())
    if not system or not arch or (system, arch) == ("macos", "x86_64"):
        raise SystemExit(f"no download is built for {platform.system()} {platform.machine()}")
    return f"{system}-{arch}"


def build(out: Path) -> None:
    flags = ["-std=c++20", "-O3", "-pthread"]
    env = dict(os.environ)
    if platform.system() == "Linux":
        flags += ["-static-libstdc++", "-static-libgcc", "-s"]
    else:
        env["MACOSX_DEPLOYMENT_TARGET"] = MACOS
        flags += ["-arch", "arm64"]
    compiler = env.get("CXX", "c++")

    def compile_one(source):
        made = out.with_name(Path(source).stem + ".o")
        subprocess.run([compiler, *flags, "-c", source, "-o", str(made)], cwd=ROOT, env=env, check=True)
        return str(made)

    with ThreadPoolExecutor(os.cpu_count()) as pool:
        objects = list(pool.map(compile_one, SOURCES))
    subprocess.run([compiler, *flags, *objects, "-o", str(out)], env=env, check=True)
    if platform.system() == "Darwin":
        subprocess.run(["strip", "-x", str(out)], check=True)
        # Apple Silicon kills a program whose signature does not match, and strip changes the file.
        subprocess.run(["codesign", "--force", "--sign", "-", str(out)], check=True)


def linux_problems(dump: str, newest: str) -> list[str]:
    """What in ``objdump -p`` output would stop the program on a system with glibc ``newest``."""
    found = [f"needs {name}" for name in re.findall(r"^\s*NEEDED\s+(\S+)", dump, re.M)
             if not LINUX_LIBRARIES.fullmatch(name)]
    wanted = set(re.findall(r"\bGLIBC_(\d+(?:\.\d+)+)", dump))
    if not wanted:
        found.append("no glibc version found")
    return found + [f"needs glibc {v}" for v in sorted(wanted, key=numbers) if numbers(v) > numbers(newest)]


def macos_problems(libraries: str, commands: str, newest: str) -> list[str]:
    """The same for ``otool -L`` and ``otool -l`` output."""
    found = [f"needs {path}" for path in re.findall(r"^\s+(\S+) \(compat", libraries, re.M)
             if not path.startswith(("/usr/lib/", "/System/Library/"))]
    wanted = re.findall(r"^\s*minos (\S+)", commands, re.M)
    if not wanted:
        found.append("no minimum macOS found")
    return found + [f"needs macOS {v}" for v in wanted if numbers(v) > numbers(newest)]


def check_links(program: Path, glibc: str) -> None:
    def read(*command):
        return subprocess.run([*command, str(program)], capture_output=True, text=True, check=True).stdout
    problems = (linux_problems(read("objdump", "-p"), glibc) if platform.system() == "Linux"
                else macos_problems(read("otool", "-L"), read("otool", "-l"), MACOS))
    if problems:
        raise SystemExit("not packed: the program " + ", ".join(problems))


def check_runs(program: Path, version: str) -> None:
    """Save in one process and find in another, with an empty environment."""
    def run(*args, messages=()):
        lines = "".join(json.dumps(m) + "\n" for m in messages)
        done = subprocess.run([str(program), *args], input=lines, capture_output=True, text=True, env={}, timeout=60)
        if done.returncode:
            raise SystemExit(f"not packed: {args} exited {done.returncode}: {done.stderr.strip()}")
        return done.stdout

    def call(name, **arguments):
        return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}

    told = run("--version").strip()
    if told != f"teresis-agent {version}":
        raise SystemExit(f"not packed: the program says {told!r}, the source is {version}. "
                         "Run scripts/build_agent_guard.py")
    with tempfile.TemporaryDirectory() as folder:
        db = str(Path(folder) / "check.agent")
        run("--db", db, "--session", "one", messages=[
            call("memory_read", request="r1", version=0, keys=["port"]),
            call("memory_publish", request="p1", receipt=1, key="port", text="The gateway listens on 8080", inputs=[])])
        reply = run("--db", db, "--session", "two", messages=[call("memory_sync"),
                                                             call("memory_find", query="gateway port"),
                                                             call("memory_read", request="r2", version=2,
                                                                  keys=["port"])])
    if '"keys": ["port"]' not in reply or "The gateway listens on 8080" not in reply:
        raise SystemExit(f"not packed: a saved memory was not found again: {reply.strip()[:500]}")


def pack(program: Path, name: str, out: Path, *, executable: str = "teresis-agent",
         notices: tuple[Path, ...] = ()) -> Path:
    """One folder with the program and licence. The same program always gives the same bytes."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for source, filename, mode in ((program, executable, 0o755), (ROOT / "LICENSE", "LICENSE", 0o644),
                                       *((path, path.name, 0o644) for path in notices)):
            data = source.read_bytes()
            entry = tarfile.TarInfo(f"{name}/{filename}")
            entry.size, entry.mode = len(data), mode
            tar.addfile(entry, io.BytesIO(data))
    archive = out / f"{name}.tar.gz"
    archive.write_bytes(gzip.compress(raw.getvalue(), mtime=0))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (out / f"{archive.name}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return archive


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="dist", help="folder for the archive (default: dist)")
    ap.add_argument("--glibc", default=GLIBC, help=f"oldest glibc a Linux program must run on (default: {GLIBC})")
    args = ap.parse_args(argv)
    version, out = source_version(), Path(args.out).resolve()
    name = f"teresis-agent-{version}-{target()}"
    with tempfile.TemporaryDirectory() as folder:
        program = Path(folder) / "teresis-agent"
        build(program)
        check_links(program, args.glibc)
        check_runs(program, version)
        out.mkdir(parents=True, exist_ok=True)
        archive = pack(program, name, out)
    print(f"built {archive} ({archive.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
