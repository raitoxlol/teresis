"""Keep install routes together and prepare a pinned Hermes catalog entry."""
import argparse
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
FIELDS = {
    "pyproject.toml": 'version = "{}"',
    "src/teresis/__init__.py": '__version__ = "{}"',
    "src/teresis/plugin.yaml": "version: {}",
    "native/agent/shared.h": 'inline constexpr std::string_view version = "{}";',
    "experiments/blood/shared.blood": 'const SHARED_VERSION: str = "{}"',
    "server.json": '  "version": "{}",',
}


def prepare(root, new=None):
    """Validate every field before changing any file."""
    if new is not None and not re.fullmatch(VERSION, new):
        raise ValueError("Use a release number like 0.9.1")
    edits = {}
    current = None
    for name, template in FIELDS.items():
        path = root / name
        data = path.read_text(encoding="utf-8")
        templates = [template]
        if name == "server.json":
            templates.append("    " + template)
        for line in templates:
            pattern = re.escape(line).replace(re.escape("{}"), f"({VERSION})")
            matches = re.findall(f"^{pattern}$", data, re.M)
            if len(matches) != 1 or current is not None and matches != [current]:
                raise ValueError(f"Missing or inconsistent version in {name}")
            current = matches[0]
            if new:
                data = re.sub(f"^{pattern}$", line.format(new), data, flags=re.M)
        edits[path] = data
    if new:
        if tuple(map(int, new.split("."))) <= tuple(map(int, current.split("."))):
            raise ValueError(f"Choose a version newer than {current}")
        for path, data in edits.items():
            path.write_text(data, encoding="utf-8")
    return new or current


def catalog_fields(version, sha):
    return {"sha": sha, "version": f'"{version}"',
            "docs_url": f"https://github.com/raitoxlol/teresis/blob/{sha}/src/teresis/README.md"}


def pin(path, fields):
    data = path.read_text(encoding="utf-8")
    for key, value in {"name": "teresis", "repo": "https://github.com/raitoxlol/teresis",
                       "subdir": "src/teresis"}.items():
        if re.findall(f"^{key}: (.*)$", data, re.M) != [value]:
            raise ValueError(f"Unexpected Hermes catalog {key}")
    for key, value in fields.items():
        data, count = re.subn(f"^{key}: .*$", f"{key}: {value}", data, flags=re.M)
        if count != 1:
            raise ValueError(f"Expected one catalog {key}")
    path.write_text(data, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--bump", metavar="X.Y.Z")
    action.add_argument("--catalog", type=Path, metavar="TERESIS_YAML")
    action.add_argument("--summary", action="store_true")
    args = parser.parse_args()
    version = prepare(ROOT, args.bump)
    print(f"Teresis {version}")
    if args.catalog or args.summary:
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

        if git("status", "--porcelain", "--", "src/teresis", *FIELDS):
            raise ValueError("Commit the release files before pinning Hermes")
        fields = catalog_fields(version, git("rev-parse", "HEAD"))
        if args.catalog:
            pin(args.catalog, fields)
        print("\nHermes catalog (review disclosures and validate before submission)\n\n```yaml")
        for key, value in fields.items():
            print(f"{key}: {value}")
        print("```\n\nVerify PyPI, GitHub downloads, MCP Registry, Hermes catalog and site links.")


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        raise SystemExit(str(exc))
