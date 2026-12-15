"""Exercise the release checks with small archives and no build or network dependency."""

import hashlib
import io
import json
import shutil
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_release as release  # noqa: E402
import stage_downstream as downstream  # noqa: E402


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("pyproject.toml", "README.md", "LICENSE", "server.json", "src/teresis/__init__.py", "src/teresis/plugin.yaml",
                     "src/teresis/README.md"):
            source = self.root / name
            source.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, source)
        self.version = release.release_version(self.root)

    def test_drift_stops_even_the_source_zip_build(self):
        for name in ("pyproject.toml", "src/teresis/__init__.py", "src/teresis/plugin.yaml"):
            with self.subTest(name=name):
                path = self.root / name
                original = path.read_text()
                path.write_text(original.replace(self.version, "9.9.9"))
                with patch.object(release, "ROOT", self.root), self.assertRaises(SystemExit):
                    release.main(["--pyz-only", "--out", str(self.root / "dist")])
                self.assertFalse((self.root / "dist/teresis.pyz").exists())
                path.write_text(original)

    def test_registry_and_each_package_must_match(self):
        path = self.root / "server.json"
        registry = json.loads(path.read_text())
        for change in ({"version": "9.9.9"}, {"packages": []},
                       {"packages": registry["packages"] + [{"identifier": "teresis", "version": "9.9.9"}]}):
            with self.subTest(change=change):
                path.write_text(json.dumps({**registry, **change}))
                with self.assertRaisesRegex(SystemExit, "server.json"):
                    release.release_version(self.root)

    def archives(self, bad=""):
        out = self.root / "release"
        out.mkdir(exist_ok=True)
        base = f"teresis-{self.version}"
        wheel, sdist, pyz = out / f"{base}-py3-none-any.whl", out / f"{base}.tar.gz", out / "teresis.pyz"
        package = {f"teresis/{p.name}": p.read_bytes() for p in (self.root / "src/teresis").iterdir()}

        def metadata(kind):
            version = "9.9.9" if bad == kind else self.version
            readme = b"stale" if bad == "description" else (self.root / "README.md").read_bytes()
            return f"Name: teresis\nVersion: {version}\n\n".encode() + readme

        for archive in (wheel, pyz):
            with zipfile.ZipFile(archive, "w") as z:
                if archive == wheel:
                    if bad == "stray":
                        z.writestr("stray/__init__.py", "pass")
                    z.writestr(f"{base}.dist-info/METADATA", metadata("wheel"))
                    license = b"stale" if bad == "license" else (self.root / "LICENSE").read_bytes()
                    z.writestr(f"{base}.dist-info/licenses/LICENSE", license)
                    entries = ("[console_scripts]\nteresis = teresis.cli:main\n"
                               "[hermes_agent.memory_providers]\nteresis = teresis.hermes\n")
                    z.writestr(f"{base}.dist-info/entry_points.txt", "" if bad == "entries" else entries)
                else:
                    z.writestr("__main__.py", release.MAIN)
                for name, data in package.items():
                    z.writestr(name, b"stale" if bad == archive.suffix else data)
        with tarfile.open(sdist, "w:gz") as tar:
            files = {"PKG-INFO": metadata("sdist"), "pyproject.toml": (self.root / "pyproject.toml").read_bytes(),
                     **{f"src/{k}": v for k, v in package.items()}}
            for name in ("README.md", "LICENSE"):
                files[name] = b"stale" if bad == name else (self.root / name).read_bytes()
            if bad in ("setup.py", "src/extra/m.py"):
                files[bad] = b"pass"
            if bad == "plugin":
                del files["src/teresis/plugin.yaml"]
            for name, data in files.items():
                info = tarfile.TarInfo(f"{base}/{name}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        release.write_sums([wheel, sdist, pyz], out / "SHA256SUMS")
        return out

    def test_archives_are_checked_even_with_consistent_checksums(self):
        release.check_archives(self.root, self.archives(), self.version)
        for bad in ("wheel", "sdist", ".whl", ".pyz", "plugin", "entries", "README.md", "LICENSE", "stray",
                    "setup.py", "src/extra/m.py", "description", "license"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                release.check_archives(self.root, self.archives(bad), self.version)

    def test_checksums_and_output_set_must_be_exact(self):
        out = self.archives()
        with patch.object(release, "ROOT", self.root), self.assertRaisesRegex(SystemExit, "invalidate"):
            release.main(["--pyz-only", "--out", str(out)])
        (out / "SHA256SUMS").write_text("")
        with self.assertRaisesRegex(SystemExit, "SHA256SUMS"):
            release.check_archives(self.root, out, self.version)
        out = self.archives()
        (out / "teresis-old.tar.gz").touch()
        with self.assertRaises(SystemExit):
            release.check_archives(self.root, out, self.version)

    def test_rejects_short_unknown_or_dirty_commit(self):
        head = "a" * 40
        for pin in ("", "main", head[:12], "z" * 40, head + "\n"):
            with self.subTest(pin=pin), self.assertRaisesRegex(SystemExit, "full"):
                downstream.check_pin(self.root, pin)
        with patch.object(downstream.subprocess, "check_output", return_value=head):
            with self.assertRaisesRegex(SystemExit, "checked out"):
                downstream.check_pin(self.root, "b" * 40)
        with patch.object(downstream.subprocess, "check_output", side_effect=[head, " M src/teresis/plugin.yaml"]):
            with self.assertRaisesRegex(SystemExit, "differ"):
                downstream.check_pin(self.root, head)

    def test_stage_uses_verified_sdist_and_pin_and_preserves_unrelated_fields(self):
        entries, out, assets = self.root / "public", self.root / "draft", self.archives()
        formula, catalog = downstream.FORMULA, downstream.CATALOG
        (entries / formula).parent.mkdir(parents=True)
        (entries / catalog).parent.mkdir(parents=True)
        (entries / formula).write_text('  url "old"\n  sha256 "old"\n  depends_on "python@3.13"\n')
        (entries / catalog).write_text('sha: old\ndocs_url: old\nversion: "old"\nsubdir: src/teresis\n')
        digests = {p: hashlib.sha256((entries / p).read_bytes()).hexdigest() for p in (formula, catalog)}
        pin = "a" * 40
        with patch.object(downstream, "check_pin"), patch.dict(downstream.SNAPSHOTS, digests):
            downstream.stage(self.root, assets, entries, out, pin)
            archive = assets / f"teresis-{self.version}.tar.gz"
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            self.assertEqual((out / formula).read_text(),
                             f'  url "{archive.as_uri()}"\n  sha256 "{digest}"\n  depends_on "python@3.13"\n')
            docs = (self.root / "src/teresis/README.md").as_uri()
            self.assertEqual((out / catalog).read_text(),
                             f'sha: {pin}\ndocs_url: {docs}\nversion: "{self.version}"\nsubdir: src/teresis\n')
            with self.assertRaisesRegex(SystemExit, "new directory"):
                downstream.stage(self.root, assets, entries, entries, pin)
            (entries / catalog).write_text("changed")
            failed = self.root / "failed"
            with self.assertRaisesRegex(SystemExit, "public entry"):
                downstream.stage(self.root, assets, entries, failed, pin)
            self.assertFalse(failed.exists())
