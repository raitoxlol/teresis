#!/usr/bin/env python3
"""Build and smoke-test the opt-in Blood agent archive for this machine."""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

import package_agent_program as cpp

BLOOD_VERSION = "0.0.19"
# Published in the immutable anomalyco/blood v0.0.19 release.
TOOLCHAIN_SHA256 = {
    "linux-x86_64": "1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8",
    "linux-arm64": "248d179c4d42c238a05ab8508b5de2c9ee32782290532274e8056393e46d1e90",
    "macos-arm64": "7cbb55dae59d7224e2d1fb1c6a204a4d360105c258f7a8a0e463637ced922128",
}
ENTRY = "inspect.main"
PROGRAM = "teresis-agent-blood"
MACOS = "15.0"
GLIBC = "2.39"
# The program contains compiled Blood library code, so its notices ship with it.
NOTICES = {"LICENSE": "BLOOD-LICENSE.txt", "THIRD-PARTY-NOTICES.md": "BLOOD-THIRD-PARTY-NOTICES.md",
           "UNICODE-LICENSE.txt": "UNICODE-LICENSE.txt"}


def build(folder, target):
    asset = f"blood-{BLOOD_VERSION}-{target}.tar.gz"
    archive = folder / asset
    url = f"https://github.com/anomalyco/blood/releases/download/v{BLOOD_VERSION}/{asset}"
    subprocess.run(["curl", "-fsSL", "--max-filesize", "150000000", "--max-time", "240",
                    "-o", str(archive), url], check=True)
    with archive.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != TOOLCHAIN_SHA256[target]:
        raise SystemExit(f"Blood toolchain SHA-256 mismatch for {asset}")
    print(f"Verified {asset} SHA-256 {digest} ({archive.stat().st_size} bytes)", flush=True)
    toolchain = folder / "toolchain"
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(toolchain, filter="data")
    archive.unlink()
    (blood,) = toolchain.rglob("blood")
    notices = []
    for source, name in NOTICES.items():
        notices.append(folder / name)
        shutil.copyfile(blood.parent / source, notices[-1])
    program = folder / PROGRAM
    env = {**os.environ, "BLOOD_CPU": "generic", "MACOSX_DEPLOYMENT_TARGET": MACOS}
    subprocess.run([str(blood), "--db", str(folder / "blood-db"),
                    "build", "--release", ENTRY, "-o", str(program)],
                   cwd=cpp.ROOT / "experiments/blood", env=env, check=True)
    return program, tuple(notices)


def check_links(program):
    def inspect(*command):
        return subprocess.check_output([*command, str(program)], text=True)

    if platform.system() == "Darwin":
        links, commands = inspect("otool", "-L"), inspect("otool", "-l")
        print(links, end="")
        print("Mach-O minimum macOS:", ", ".join(re.findall(r"^\s*minos (\S+)", commands, re.M)))
        problems = cpp.macos_problems(links, commands, MACOS)
    else:
        print(inspect("ldd"), end="")
        dump = inspect("objdump", "-p")
        versions = re.findall(r"\bGLIBC_(\d+(?:\.\d+)+)", dump)
        print("ELF minimum glibc:", max(versions, key=cpp.numbers, default="unknown"))
        problems = cpp.linux_problems(dump, GLIBC)
    if problems:
        raise SystemExit("Binary dependencies: " + ", ".join(problems))


def smoke(program, reference, version, folder):
    def run(binary, *args, messages=()):
        stdin = "".join(json.dumps(msg) + "\n" for msg in messages)
        return subprocess.run([str(binary), *args], input=stdin, capture_output=True,
                              text=True, env={}, timeout=60, check=True).stdout

    def request(method, number, **params):
        return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}

    def call(number, name, **arguments):
        return request("tools/call", number, name=name, arguments=arguments)

    def results(binary, *messages):
        reply = [json.loads(line) for line in run(binary, *args, messages=messages).splitlines()]
        if [msg.get("id") for msg in reply] != [msg["id"] for msg in messages if "id" in msg]:
            raise SystemExit(f"Unexpected MCP reply IDs from {binary.name}")
        if any("result" not in msg or msg["result"].get("isError") for msg in reply):
            raise SystemExit(f"MCP call failed in {binary.name}: {reply}")
        return [msg["result"] for msg in reply]

    if run(program, "--version").strip() != f"teresis-agent {version}":
        raise SystemExit(f"Packed program version does not match {version}")

    init = request("initialize", 1, protocolVersion="2025-03-26", capabilities={},
                   clientInfo={"name": "packaging-smoke", "version": "1"})
    ready = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    saves = (init, ready, call(2, "memory_read", request="r1", version=0, keys=["port"]),
             call(3, "memory_publish", request="p1", receipt=1, key="port",
                  text="The gateway listens on 8080", inputs=[]))
    more = (init, ready, call(2, "memory_read", request="r2", version=2, keys=["port", "host"]),
            call(3, "memory_publish", request="p2", receipt=3, key="host",
                 text="The gateway runs in Oslo", inputs=[]))
    steps = (init, ready, request("tools/list", 2), call(3, "memory_sync"),
             call(4, "memory_find", query="gateway port"))

    # Each program starts a journal, the other adds to it, and both read it.
    replies, journals = [], []
    for first, second in ((reference, program), (program, reference)):
        db = folder / f"{first.name}.check.agent"
        args = ("--db", str(db), "--session", "packaging-smoke")
        saved = [results(first, *saves), results(second, *more)]
        before = db.read_bytes()
        replies.append([*saved, results(first, *steps), results(second, *steps)])
        if db.read_bytes() != before:
            raise SystemExit("Reading changed the journal")
        journals.append(before)
        # Each engine must also be able to compact the other's replacement.
        for compacting in first, second:
            report = run(compacting, "compact", "--db", str(db), "--keep-revisions", "2")
            if json.loads(report) != {"oldest_revision": 3}:
                raise SystemExit(f"Unexpected retention boundary from {compacting.name}")
            for reader in first, second:
                if results(reader, *steps) != replies[-1][2]:
                    raise SystemExit(f"{reader.name} changed answers after {compacting.name} compacted")
    found = replies[0][2]
    if (replies[0] != replies[1] or journals[0] != journals[1] or found != replies[0][3]
            or found[0].get("protocolVersion") != "2025-03-26"
            or sorted(found[-1].get("structuredContent", {}).get("keys", [])) != ["host", "port"]):
        raise SystemExit("C++ and Blood journal smoke failed")
    print("Passed version, MCP initialize/tools, and saves and reads in both directions with C++, byte for byte")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("dist"))
    args = parser.parse_args()
    version, target = cpp.source_version(), cpp.target()
    name = f"{PROGRAM}-{version}-{target}"
    with tempfile.TemporaryDirectory(prefix="teresis-blood-package-") as work:
        folder = Path(work)
        program, notices = build(folder, target)
        archive = cpp.pack(program, name, folder, executable=PROGRAM, notices=notices)
        with tarfile.open(archive, "r:gz") as packed:
            packed.extractall(folder / "unpacked", filter="data")
        unpacked = folder / "unpacked" / name / PROGRAM
        check_links(unpacked)
        reference = folder / "teresis-agent"
        cpp.build(reference)
        smoke(unpacked, reference, version, folder)
        args.out.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(archive, args.out / archive.name)
        shutil.copyfile(folder / f"{archive.name}.sha256", args.out / f"{archive.name}.sha256")
        print(f"Built {args.out / archive.name} ({archive.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
