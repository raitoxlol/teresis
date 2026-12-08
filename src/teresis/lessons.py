"""Validation and text projection for structured lesson memories."""

from __future__ import annotations

from typing import Any

_TEXT = {"type": "string", "minLength": 1}
_SCHEMA = {
    "trigger": _TEXT,
    "steps": {"type": "array", "items": _TEXT},
    "checks": {"type": "array", "items": _TEXT},
    "why": _TEXT,
    "dead_ends": {"type": "array", "items": _TEXT},
}
SCHEMA = {"type": "object", "additionalProperties": False, "properties": _SCHEMA,
          "description": "Optional fields for kind lesson. Include the reason in each dead end."}


def normalize(kind: str, lesson: Any) -> dict[str, Any]:
    if kind != "lesson":
        raise ValueError("lesson fields require kind lesson")
    if not isinstance(lesson, dict) or lesson.keys() - _SCHEMA.keys():
        raise ValueError("lesson must be an object with trigger, steps, checks, why or dead_ends")

    def clean(value: Any, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"lesson.{field} must contain non-empty text")
        return value.strip()

    result: dict[str, Any] = {}
    for field, schema in _SCHEMA.items():
        if field not in lesson:
            continue
        value = lesson[field]
        if schema["type"] == "array":
            if not isinstance(value, list):
                raise ValueError(f"lesson.{field} must be a list of strings")
            if value:
                result[field] = [clean(item, field) for item in value]
        else:
            result[field] = clean(value, field)
    return result


def normalize_meta(kind: str, meta: dict[str, Any] | None) -> dict[str, Any] | None:
    if meta is None or "lesson" not in meta:
        return meta
    return {**meta, "lesson": normalize(kind, meta["lesson"])}


def fields(kind: str, meta: Any) -> dict[str, Any]:
    if kind == "lesson" and isinstance(meta, dict) and "lesson" in meta:
        try:
            return normalize(kind, meta["lesson"])
        except ValueError:
            pass  # metadata in databases created before structured lessons was unrestricted
    return {}


def _search_suffix(lesson: dict[str, Any]) -> str:
    parts = [lesson.get("trigger", ""), *lesson.get("steps", [])]
    return "".join("\n\n" + part for part in parts if part)


def summary(content: str, lesson: dict[str, Any]) -> str:
    return content.removesuffix(_search_suffix(lesson))


def search_content(content: str, lesson: dict[str, Any]) -> str:
    return summary(content, lesson) + _search_suffix(lesson)


def lines(lesson: dict[str, Any]) -> list[tuple[str, str]]:
    result = []
    if "trigger" in lesson:
        result.append(("When", lesson["trigger"]))
    result.extend((f"Step {n}", step) for n, step in enumerate(lesson.get("steps", []), 1))
    result.extend(("Check", check) for check in lesson.get("checks", []))
    if "why" in lesson:
        result.append(("Why", lesson["why"]))
    result.extend(("Dead end", item) for item in lesson.get("dead_ends", []))
    return result
