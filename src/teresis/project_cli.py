"""Project commands and the short text report shared with memory_resume."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

from . import brief
from .rendering import prompt_label


COMMANDS = ("goal", "resume", "checkpoint", "changes", "restore", "citations")


def add_parsers(sub, common):
    def command(name, help_text):
        parser = sub.add_parser(name, parents=[common], help=help_text)
        parser.add_argument("-s", "--scope", help="one exact scope (default global or first grant)")
        parser.add_argument("--client", dest="project_client", metavar="ID", help="registered local client ID")
        return parser

    resume = command("resume", "return to a project with current facts, changes and open work")
    resume.add_argument("--since", metavar="NAME", help="compare with this private checkpoint")
    resume.add_argument("--brief", action="store_true",
                        help="see decisions, revisions and recorded work without a checkpoint or detailed goals")
    resume.add_argument("--limit", type=int, default=5, help="items per section (1–8)")

    check = command("citations", "check cited IDs and revisions against one project")
    check.add_argument("document", nargs="?", default="-",
                       help="Teresis Markdown, Ask or JSON report (default stdin). Exits 1 on stale references.")

    mark = command("checkpoint", "save, list or drop private checkpoints")
    mark.add_argument("operation", choices=["save", "list", "drop"])
    mark.add_argument("name", nargs="?", help="a short name for save or drop")

    changes = command("changes", "see current values that changed since a checkpoint")
    changes.add_argument("name", help="checkpoint name")
    changes.add_argument("--limit", type=int, default=20, help="page size (1–100)")
    changes.add_argument("--offset", type=int, default=0, help="number of changed records to skip")
    for parser in (resume, changes):
        parser.add_argument("--markdown", action="store_true", help="print a Markdown handover with cited previews")

    restore = command("restore", "preview an earlier version or apply a reviewed preview")
    restore.add_argument("id", help="retained earlier memory ID")
    restore.add_argument("--apply", metavar="TOKEN", help="copy the previewed text to a new version")

    from . import goal_cli
    goal_cli.parser(command("goal", "optional recurring work, local checks and approved guidance"))


def _time(value):
    try:
        return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (OSError, OverflowError, ValueError):
        return f"Unix time {value}"


def _mark(row):
    count = "1 memory" if row["size"] == 1 else f"{row['size']} memories"
    return f"{row['name']} · {count} · {_time(row['saved_at'])}"


def _fact(row):
    label = row.get("key") or row["kind"]
    return f"[{row['id']}] {label} · {row['content']}"


def changes_text(data):
    counts = data["counts"]
    summary = ", ".join(f"{counts[key]} {key}" for key in ("added", "revised", "edited", "unavailable"))
    lines = [f"Since {data['checkpoint']['name']} · {summary}"]
    lines.extend(f"  {row['change']}  {_fact(row)}" for row in data["items"])
    if data["more"]:
        lines.append(f"  More changes from offset {data['next_offset']}")
    return "\n".join(lines)


def resume_text(report):
    lines = [f"Project · {prompt_label(report['scope'])}"]
    if report.get("goals"):
        from . import goal_cli
        focus = goal_cli.focus_task(report)
        if focus:
            lines.extend(goal_cli.evidence_lines(focus))
        for goal in report["goals"]:
            lines.extend(goal_cli.lines(goal, shown=focus))
        if report.get("more_goals"):
            lines.append("More goals available through memory_goal list.")
    if report.get("next"):
        action = report["next"]
        lines.append(f"Next · {action['action']} {action['kind']} [{prompt_label(action['id'])}]")
    if report.get("guidance"):
        lines.append(report["guidance"]["text"])
    if "blocked" in report:
        blocked = report["blocked"]
        if blocked["total"]:
            lines.append(f"Needs a check · {blocked['total']}")
        for item in blocked["items"]:
            reasons = ", ".join(r.replace("_", " ") for r in item["reasons"])
            lines.append(f"  [{prompt_label(item['id'])}] {reasons}")
        tasks = report["handoffs"]
        if tasks["total"]:
            lines.append(f"Open handoffs · {tasks['total']}")
        for item in tasks["items"]:
            title = item["task"] or ("goal work stopped" if item.get("stopped") else "supporting evidence changed")
            lines.append(f"  [{item['id']}] {item['action']} · {title}")
    if "changes" in report:
        lines.append(changes_text(report["changes"]))
    if report.get("brief"):
        lines.extend(brief.selected_lines(report))
    elif report["highlights"]:
        lines.append("Pinned and recent")
        lines.extend(f"  {'★ ' if item['pinned'] else ''}{_fact(item)}" for item in report["highlights"])
    elif "changes" not in report and not report.get("handoffs", {}).get("total"):
        lines.append("No current facts in this scope.")
    return "\n".join(lines)


def _check_document(project, path):
    from . import citation_input

    if path == "-":
        if sys.stdin.isatty():
            raise ValueError("provide a report file or pipe a Teresis report into citations")
        document = sys.stdin.read(citation_input.MAX_CHARS + 1)
    else:
        with open(path, encoding="utf-8") as handle:
            document = handle.read(citation_input.MAX_CHARS + 1)
    return project.check_citations(citation_input.parse(document))


def citation_summary(result):
    counts = " · ".join(f"{n} {status}" for status, n in result["counts"].items())
    return counts + "\nChecks cited versions only. Review the claims separately."


def _citation_text(result):
    lines = [citation_summary(result)]
    for row in result["items"]:
        current = f" · {row['current_id']} @ {row['current_revision']}" if "current_id" in row else ""
        lines.append(f"{row['position']}. {row['status']}{current}")
    return "\n".join(lines)


def run(project, args) -> int:
    if getattr(args, "markdown", False) and args.json:
        raise ValueError("choose either --markdown or --json")
    if args.cmd == "goal":
        from . import goal_cli
        return goal_cli.run(project, args)
    if args.cmd == "citations":
        result = _check_document(project, args.document)
        text = _citation_text(result)
    elif args.cmd == "resume":
        result = project.resume(since=args.since, limit=args.limit, brief=args.brief)
        text = brief.resume_markdown(result) if args.markdown else resume_text(result)
        if args.brief and result["highlights"] and not args.markdown:
            client = f" --client {project.client}" if project.client else ""
            text += f"\nInspect a source with teresis{client} get ID."
    elif args.cmd == "changes":
        result = project.changes(args.name, limit=args.limit, offset=args.offset)
        text = brief.changes_markdown(result) if args.markdown else changes_text(result)
    elif args.cmd == "restore":
        if args.apply is None:
            result = project.preview_restore(args.id)
            current, source = result["current"], result["source"]
            expiry = _time(result["expires_at"]) if result["expires_at"] is not None else "no expiry"
            text = (f"Current [{current['id']}] {json.dumps(current['content'], ensure_ascii=False)}\n"
                    f"Earlier [{source['id']}] {json.dumps(source['content'], ensure_ascii=False)}\n"
                    f"A new version will keep the current controls · {expiry}\n"
                    f"To apply this preview, repeat the command with --apply {result['token']}")
        else:
            result = project.restore(args.id, args.apply)
            text = f"Restored as {result['id']} · replaced {result['replaced_id']}"
    elif args.operation == "list":
        if args.name is not None:
            raise ValueError("checkpoint list takes no name")
        result = project.checkpoints()
        text = "\n".join(map(_mark, result["checkpoints"])) or "No checkpoints in this scope."
    elif args.operation == "save":
        result = project.checkpoint(args.name)
        text = f"Checkpoint · {_mark(result)}"
    else:
        result = project.drop_checkpoint(args.name)
        text = f"Dropped {args.name}" if result["removed"] else "No such checkpoint."
    print(json.dumps(result, ensure_ascii=False) if args.json else text)
    return 1 if args.cmd == "citations" and not result["all_current"] else 0
