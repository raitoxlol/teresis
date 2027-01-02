"""Markdown handovers from an already scoped project report."""

from datetime import datetime, timezone
from html import escape
from urllib.parse import quote

from .rendering import prompt_text


_ESCAPES = str.maketrans({c: "\\" + c for c in "\\`*_[]!~|#"})
_REMINDER = "Selected previews may omit details. Verify the saved evidence before acting."


def _text(value):
    """Keep stored text on one line and inert in CommonMark."""
    return escape(prompt_text(value), quote=False).translate(_ESCAPES)


def _code(value):
    # Imported IDs may themselves contain Markdown delimiters or HTML.
    if any(c in value for c in "`<>"):
        return _text(value)
    return f"`{prompt_text(value)}`"


def _utc(timestamp):
    try:
        return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OSError, OverflowError, ValueError):
        return f"Unix time {timestamp}"


def _preview(row, label):
    key = row.get("key") or row["kind"]
    mid = row["id"]
    identifier = f"ID (encoded) {_code(quote(mid))}" if "`" in mid else f"ID {_code(mid)}"
    return (f"- {_text(label)} · {_text(key)} · {_text(row['content'])} "
            f"· {identifier} · revision {_code(row['revision'])}")


def _changes(report):
    mark = report["checkpoint"]
    counts = report["counts"]
    items = report["items"]
    total = counts["added"] + counts["revised"] + counts["edited"]
    summary = ", ".join(f"{counts[key]} {key}" for key in ("added", "revised", "edited", "unavailable"))
    parts = [f"## Changes since {_code(mark['name'])}", f"Saved {_utc(mark['saved_at'])}",
             f"{summary} · {len(items)} of {total} shown"]
    if items:
        parts.append("\n".join(_preview(row, row["change"].capitalize()) for row in items))
    return "\n\n".join(parts)


def changes_markdown(report: dict) -> str:
    """Render a single page of Project.changes, keeping unavailable memories anonymous."""
    title = f"# Project changes · {_code(report['checkpoint']['scope'])}"
    return "\n\n".join((title, _changes(report), _REMINDER))


def _open_work(report):
    if step := report.get("next"):
        yield f"**Next step** · {_text(step['action'])} {_text(step['kind'])} {_code(step['id'])}"
    blocked = report["blocked"]
    if blocked["total"]:
        yield f"## Blockers · {len(blocked['items'])} of {blocked['total']} shown"
        yield "\n".join(f"- ID {_code(row['id'])} · {_text(', '.join(row['reasons']).replace('_', ' '))}"
                        for row in blocked["items"])
    tasks = report["handoffs"]
    if tasks["total"]:
        yield f"## Open handoffs · {len(tasks['items'])} of {tasks['total']} shown"
        yield "\n".join(f"- {_text(row['action'])} {_code(row['id'])}" for row in tasks["items"])


def selected_lines(report, *, markdown=False):
    """Keep current and historical evidence paired. Only the live rows are citation targets."""
    rows = report["highlights"]
    if not rows:
        if not report.get("handoffs", {}).get("total") and not report.get("blocked", {}).get("total"):
            yield "No visible memory previews in this project."
        return
    labels = {"todo": "Open", "changed": "Current", "decision": "Decision", "done": "Reported done"}

    def line(row, label):
        if markdown:
            return _preview(row, label)
        key = f" · {row['key']}" if row.get("key") else ""
        return f"{label}{key} · {row['content']} [{row['id']}]"

    for row in rows:
        label = labels.get(row["section"], "Pinned" if row["pinned"] else "Recent")
        yield line(row, label)
        if old := row.get("outdated"):
            yield line(old, "Outdated")
    if not any(row["section"] == "todo" for row in rows):
        yield "No explicit to-do shown."
    if not any("outdated" in row for row in rows):
        yield "No comparable earlier value shown."
    if report["more"]:
        yield "More memories available. Showing selected previews only."


def resume_markdown(report: dict) -> str:
    """Render Project.resume without looking up any additional records."""
    parts = [f"# Project handover · {_code(report['scope'])}", f"As of {_utc(report['as_of'])}"]
    if report.get("goals"):
        from .goal_cli import evidence_lines, focus_task, lines
        focus = focus_task(report)
        if focus:
            parts.extend(_text(line) for line in evidence_lines(focus))
        parts.append("## Ongoing goals")
        parts.extend("\n".join("- " + _text(line) for line in lines(goal, shown=focus)) for goal in report["goals"])
    if "blocked" in report:
        parts.extend(_open_work(report))
    if report.get("guidance"):
        parts.append(_text(report["guidance"]["text"]))
    if "changes" in report:
        parts.append(_changes(report["changes"]))
    if report.get("brief"):
        if selection := "\n".join(selected_lines(report, markdown=True)):
            parts.extend(("## Selected memories", selection))
    elif rows := report["highlights"]:
        parts.append(f"## Pinned and recent · {len(rows)} shown")
        parts.append("\n".join(_preview(row, "Pinned" if row["pinned"] else "Recent") for row in rows))
    elif "changes" not in report and not report.get("handoffs", {}).get("total"):
        parts.append("No current previews in this scope.")
    parts.append(_REMINDER)
    return "\n\n".join(parts)
