#!/usr/bin/env python3
"""Generate native/agent/shared.h: what the standalone agent program shares with the Python server.

The Python source stays the only place to edit the safety rules, tool descriptions and version.
Run this after changing them. `--check` exits 1 if the header is out of date.
"""
import json
import re
import sys
import unicodedata
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "native" / "agent" / "shared.h"
UNICODE = "16.0.0"
sys.path.insert(0, str(ROOT / "src"))
sys.modules.setdefault("teresis._mmap_native", mock.MagicMock())

from teresis import __version__, provenance, secrets, threats  # noqa: E402
from teresis.agent_mcp import AgentServer  # noqa: E402
from teresis.mcp import SUPPORTED  # noqa: E402


def raw(text):
    assert ')~"' not in text and text.isascii()
    # Compilers may limit one literal, and adjacent literals join.
    return "\n    ".join(f'R"~({text[i:i + 2000]})~"' for i in range(0, len(text), 2000))


def ranges(name, test, chars):
    out = []
    for c in map(ord, filter(test, chars)):
        if out and out[-1][1] == c - 1:
            out[-1][1] = c
        else:
            out.append([c, c])
    lines = [", ".join(f"{{{a:#x},{b:#x}}}" for a, b in out[i:i + 6]) for i in range(0, len(out), 6)]
    return f"inline constexpr Range {name}[] = {{\n    " + ",\n    ".join(lines) + "};\n"


def check_case_rules(chars):
    """The program hard-codes these facts about letters outside ASCII."""
    others = chars[128:]
    folds = {}
    for letter in "abcdefghijklmnopqrstuvwxyz":
        found = "".join(re.findall(letter, others, re.I))
        assert found == "".join(re.findall(letter.upper(), others, re.I))
        if found:
            folds[letter] = found
    assert folds == {"i": "\u0130\u0131", "k": "\u212a", "s": "\u017f"}, folds
    assert set(re.findall("[a-z]", others, re.I)) == set("".join(folds.values()))
    assert {c for c in others if any(x.isascii() for x in c.lower())} == {"\u0130", "\u212a"}
    assert set(re.findall(r"\s", chars)) == {c for c in chars if c.isspace()}
    for i in range(0, len(chars), 8192):
        chunk = chars[i:i + 8192]
        assert re.findall(r"\w", chunk) == [c for c in chunk if c.isalnum() or c == "_"]


def rules():
    """The part that can change with a normal edit. It is the same for every Python version."""
    out = ["struct Rule { std::string_view kind, pattern; bool ignore_case, dot_all; };\n"]
    known = re.UNICODE | re.IGNORECASE | re.DOTALL
    for name, items in (("secret_rules", [(r.kind, r.pattern) for r in secrets._RULES]),
                        ("threat_rules", [(pid, rx) for rx, pid in threats._COMPILED]),
                        ("journal_rules", [("memory_block", provenance._MEMORY_BLOCK)])):
        out.append(f"inline constexpr Rule {name}[] = {{\n")
        for kind, rx in items:
            assert not rx.flags & ~known, kind
            flags = ", ".join("true" if rx.flags & f else "false" for f in (re.IGNORECASE, re.DOTALL))
            out.append(f'    {{"{kind}", {raw(rx.pattern.removeprefix("(?i)"))}, {flags}}},\n')
        out.append("};\n")
    out.append("inline constexpr std::string_view journal_markers[] = {\n    "
               + ", ".join(raw(m) for m in provenance._LOWER_MARKERS) + "};\n")
    for name, words in (("placeholder_words", secrets._PLACEHOLDER_WORDS), ("not_passwords", secrets._NOT_PASSWORDS)):
        out.append(f"inline constexpr std::string_view {name}[] = {{\n    "
                   + ", ".join(f'"{w}"' for w in sorted(words)) + "};\n")
    out.append(f"inline constexpr std::string_view threat_reply = {raw(threats.rejection_message('%'))};\n")
    out.append(f'inline constexpr std::string_view version = "{__version__}";\n')
    out.append("inline constexpr std::string_view protocols[] = {" + ", ".join(f'"{v}"' for v in SUPPORTED) + "};\n")
    out.append(f"inline constexpr std::string_view instructions = {raw(AgentServer.instructions)};\n")
    for key, enabled in (("tools", False), ("tools_with_passages", True), ("tools_with_reasoning", True)):
        schemas = AgentServer.schemas(enabled, key == "tools_with_reasoning")
        out.append(f"inline constexpr std::string_view {key} = {raw(json.dumps(schemas))};\n")
    return "".join(out)


def characters():
    # Keep one compact string for the regex scans. Avoid materializing a
    # million individual Python strings, even temporarily during join().
    # The 0x800-wide block starting at 0xD800 contains exactly the surrogates.
    chars = "".join("".join(map(chr, range(i, i + 0x800)))
                    for i in range(0, sys.maxunicode + 1, 0x800) if i != 0xD800)
    check_case_rules(chars)
    return chars


def tables():
    chars = characters()
    return (ranges("alphanumeric", str.isalnum, chars) + ranges("digit", str.isdigit, chars)
            + ranges("decimal", str.isdecimal, chars) + ranges("space", str.isspace, chars))


HEAD = f"""#pragma once
#include <string_view>

// Generated by scripts/build_agent_guard.py from the Python server. Do not edit.
// Character tables: Unicode {UNICODE}.
namespace teresis::agent::shared {{
struct Range {{ char32_t first, last; }};
"""
MARK = "// Rules and texts\n"
TAIL = "} // namespace teresis::agent::shared\n"


def main():
    same_unicode = unicodedata.unidata_version == UNICODE
    if "--check" in sys.argv[1:]:
        have = TARGET.read_text()
        good = have.endswith(MARK + rules() + TAIL) and (not same_unicode or have.startswith(HEAD + tables() + MARK))
        if not good:
            print("native/agent/shared.h is out of date. Run scripts/build_agent_guard.py", file=sys.stderr)
        return not good
    if not same_unicode:
        sys.exit(f"needs a Python with Unicode {UNICODE}, such as 3.14")
    TARGET.write_text(HEAD + tables() + MARK + rules() + TAIL)


if __name__ == "__main__":
    sys.exit(main())
