"""Draw the README pictures as plain SVG, in the DESIGN.md palette.

Run from the repo root:  python3 docs/img/charts.py

Numbers are copied from the result tables in docs/benchmarks.md. Change them there and here together.
"""

from __future__ import annotations

from html import escape
from pathlib import Path

OUT = Path(__file__).resolve().parent

PAPER = "#ffffff"
SURFACE = "#f3f6f1"
INK = "#0c2b1f"
ACTION = "#123a2a"
MUTED = "#40574a"
OCHRE = "#d9af5b"
OCHRE_TINT = "#fbf4e3"
OCHRE_INK = "#6f5112"
SAGE = "#b8cbb4"
LINE = "#dfe7dc"

SERIF = "Cormorant, 'Iowan Old Style', Georgia, 'Times New Roman', serif"
SANS = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, 'SFMono-Regular', Menlo, Consolas, monospace"


def text(x, y, s, size=14, fill=INK, weight=400, anchor="start", family=SANS, extra=""):
    return (
        f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
        f'fill="{fill}" text-anchor="{anchor}"{extra}>{escape(s)}</text>'
    )


def frame(w, h, body, title, subtitle):
    head = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="{escape(title)}">',
        f"<title>{escape(title)}</title>",
        f'<rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="16" fill="{PAPER}" stroke="{LINE}"/>',
        text(32, 50, title, 28, INK, 500, family=SERIF),
        text(32, 76, subtitle, 13.5, MUTED),
    ]
    return "\n".join(head + body + ["</svg>\n"])


def hbars(name, title, subtitle, rows, vmax, fmt, note, label_w=300, w=860):
    """rows: (label, value, kind) where kind is 'ours', 'other' or 'quoted'."""
    top, row_h, bar_h = 104, 34, 20
    x0, x1 = 32 + label_w, w - 96
    body = []
    for i, (label, value, kind) in enumerate(rows):
        y = top + i * row_h
        ours = kind == "ours"
        fill = ACTION if ours else SAGE
        if ours:
            body.append(f'<rect x="20" y="{y - 6}" width="{w - 40}" height="{row_h - 2}" rx="8" fill="{OCHRE_TINT}"/>')
        bw = (x1 - x0) * value / vmax
        body.append(text(32, y + 15, label, 14, INK if kind != "quoted" else MUTED, 600 if ours else 400))
        body.append(f'<rect x="{x0}" y="{y}" width="{bw:.1f}" height="{bar_h}" rx="5" fill="{fill}"/>')
        body.append(text(x0 + bw + 8, y + 15, fmt(value), 13.5, OCHRE_INK if ours else MUTED, 600 if ours else 400, family=MONO))
    h = top + len(rows) * row_h + 34
    body.append(text(32, h - 20, note, 12.5, MUTED))
    (OUT / name).write_text(frame(w, h, body, title, subtitle))


def grouped(name, title, subtitle, groups, series, note, w=860):
    """groups: (label, [value per series], out_of). Bars show percent of out_of."""
    top, group_h, bar_h, label_w = 112, 58, 18, 250
    x0, x1 = 32 + label_w, w - 110
    body = []
    lx = x0
    for sname, color in series:
        body.append(f'<rect x="{lx}" y="90" width="12" height="12" rx="3" fill="{color}"/>')
        body.append(text(lx + 18, 101, sname, 13, INK))
        lx += 34 + len(sname) * 7.4
    for i, (label, values, out_of) in enumerate(groups):
        y = top + i * group_h
        body.append(text(32, y + 24, label, 14, INK, 500))
        body.append(text(32, y + 42, f"{out_of} questions", 12, MUTED))
        for j, ((sname, color), v) in enumerate(zip(series, values)):
            by = y + 6 + j * (bar_h + 4)
            bw = (x1 - x0) * v / out_of
            body.append(f'<rect x="{x0}" y="{by}" width="{x1 - x0}" height="{bar_h}" rx="5" fill="{SURFACE}"/>')
            body.append(f'<rect x="{x0}" y="{by}" width="{bw:.1f}" height="{bar_h}" rx="5" fill="{color}"/>')
            body.append(text(x1 + 10, by + 14, f"{v}/{out_of}", 13, OCHRE_INK if j == 0 else MUTED, 600 if j == 0 else 400, family=MONO))
    h = top + len(groups) * group_h + 30
    body.append(text(32, h - 18, note, 12.5, MUTED))
    (OUT / name).write_text(frame(w, h, body, title, subtitle))


def box(x, y, w, h, label, sub=None, fill=PAPER, stroke=LINE, color=INK, weight=500, size=15):
    out = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{fill}" stroke="{stroke}"/>']
    cy = y + h / 2 + (0 if sub else 5)
    out.append(text(x + w / 2, cy - (2 if sub else 0), label, size, color, weight, "middle"))
    if sub:
        out.append(text(x + w / 2, cy + 16, sub, 12, MUTED if fill != ACTION else SAGE, 400, "middle", family=MONO))
    return out


def arrow(x1, y1, x2, y2):
    return f'<path d="M{x1} {y1} C{(x1 + x2) / 2} {y1}, {(x1 + x2) / 2} {y2}, {x2 - 6} {y2}" fill="none" stroke="{SAGE}" stroke-width="1.6" marker-end="url(#a)"/>'


def architecture():
    w, h = 960, 452
    body = [
        f'<defs><marker id="a" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L10 5L0 10z" fill="{SAGE}"/></marker></defs>'
    ]
    cols = [32, 330, 640]
    for x, label in zip(cols, ["Your agents", "One way in for each", "One file on your machine"]):
        body.append(text(x, 112, label.upper(), 11.5, MUTED, 600, extra=' letter-spacing="1.2"'))
    agents = [("Hermes Agent", "memory provider"), ("Claude Code", None), ("Codex", None), ("Cursor", None), ("Your app or script", None)]
    ways = [("Hermes provider", "teresis hermes install"), ("MCP server", "teresis serve"), ("HTTP API", "teresis http"), ("CLI", "teresis recall …"), ("Python API", "MemoryStore()")]
    ys = [130 + i * 62 for i in range(5)]
    for (a, asub), (wl, wsub), y in zip(agents, ways, ys):
        first = a == "Hermes Agent"
        body += box(cols[0], y, 230, 48, a, asub, OCHRE_TINT if first else PAPER, OCHRE if first else LINE, weight=600 if first else 500)
        body += box(cols[1], y, 240, 48, wl, wsub, SURFACE, SURFACE)
    # agents -> ways (Claude Code, Codex, Cursor all use MCP)
    links = [(0, 0), (1, 1), (2, 1), (3, 1), (4, 2), (4, 3), (4, 4)]
    for a, b in links:
        body.append(arrow(cols[0] + 230, ys[a] + 24, cols[1], ys[b] + 24))
    # store
    sx, sy, sw, sh = cols[2], 130, 288, 296
    body.append(f'<rect x="{sx}" y="{sy}" width="{sw}" height="{sh}" rx="16" fill="{ACTION}"/>')
    body.append(text(sx + 22, sy + 36, "memory.db", 24, PAPER, 500, family=SERIF))
    body.append(text(sx + 22, sy + 56, "SQLite · WAL · many agents at once", 12, SAGE, family=MONO))
    items = [
        "Facts with full version history",
        "Scopes: global › user › project",
        "BM25 + typo-tolerant trigrams",
        "Entities and typed relations",
        "Optional vectors for paraphrases",
        "Secrets redacted before storage",
    ]
    for i, it in enumerate(items):
        iy = sy + 92 + i * 32
        body.append(f'<circle cx="{sx + 28}" cy="{iy - 4}" r="4" fill="{OCHRE}"/>')
        body.append(text(sx + 42, iy, it, 13.5, "#f1e9d6"))
    for y in ys:
        body.append(arrow(cols[1] + 240, y + 24, sx, sy + 40 + (y - ys[0]) * 0.86))
    (OUT / "architecture.svg").write_text(
        frame(w, h, body, "Every agent shares one memory", "No server to run, no cloud account. Writes make zero LLM calls.")
    )


def main():
    architecture()
    hbars(
        "locomo-retrieval.svg",
        "LoCoMo retrieval: is the evidence in the top 5?",
        "recall_any@5 on 1,536 questions. Same harness, same data, no LLM calls, all on CPU.",
        [
            ("Teresis + all-minilm + reranker", 0.730, "ours"),
            ("Teresis + all-minilm", 0.689, "ours"),
            ("Teresis, no model", 0.684, "ours"),
            ("total-agent-memory 14.10", 0.612, "other"),
            ("SQLite FTS5 (BM25)", 0.606, "other"),
            ("LanceDB hybrid", 0.589, "other"),
            ("mem0 OSS 2.2.1 hybrid", 0.564, "other"),
            ("holographic (Hermes plugin)", 0.562, "other"),
            ("bm25s", 0.513, "other"),
            ("engram-search 0.1.7", 0.484, "other"),
            ("mem0 OSS 2.2.1 vector only", 0.449, "other"),
            ("ChromaDB (all-minilm)", 0.448, "other"),
        ],
        0.8,
        lambda v: f"{v:.3f}",
        "Source: bench/locomo.py. Full table and caveats in docs/benchmarks.md.",
    )
    grouped(
        "hermes-live.svg",
        "A real Hermes agent, 200 facts later",
        "Facts told across 40 sessions, then asked in fresh sessions. String-match grading, no LLM judge.",
        [
            ("Direct facts", (40, 21), 40),
            ("Paraphrased questions", (20, 13), 20),
            ("Preferences", (10, 3), 10),
            ("Changed values (newest wins)", (20, 13), 20),
            ("Never told (must say so)", (10, 10), 10),
        ],
        [("Hermes + Teresis: 100/100", ACTION), ("Stock Hermes: 60/100", SAGE)],
        "Source: bench/hermes_live.py, one run per arm. At 30 facts both scored 29/30; the gap opens once memory outgrows the built-in file.",
    )
    hbars(
        "locomo-answers.svg",
        "LoCoMo answer accuracy (J score)",
        "gpt-4o-mini answers and judges, 1,540 questions. Grey rows are quoted from the mem0 paper (2025).",
        [
            ("Full conversation in context (paper)", 72.90, "quoted"),
            ("Teresis + all-minilm", 71.69, "ours"),
            ("Teresis, no model", 71.36, "ours"),
            ("Teresis + all-minilm + reranker", 71.30, "ours"),
            ("Mem0 graph (paper)", 68.44, "quoted"),
            ("Mem0 (paper)", 66.88, "quoted"),
            ("Zep (paper)", 65.99, "quoted"),
            ("LangMem (paper)", 58.10, "quoted"),
            ("OpenAI memory (paper)", 52.90, "quoted"),
        ],
        80,
        lambda v: f"{v:.2f}",
        "Source: bench/locomo_qa.py, one run per Teresis row. Not like-for-like with the quoted rows.",
    )


if __name__ == "__main__":
    main()
