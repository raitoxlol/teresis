"""Validation and text projection for structured lesson memories."""

from __future__ import annotations

from typing import Any

_TEXT = {"type": "string", "minLength": 1}
_LIST = {"type": "array", "items": _TEXT}
_SCHEMA = {
    "trigger": _TEXT,
    "steps": _LIST,
    "checks": _LIST,
    "why": _TEXT,
    "dead_ends": _LIST,
}
_ACCOUNTABLE = {"when": _TEXT, "how": {**_LIST, "minItems": 1}, "check": {**_LIST, "minItems": 1},
                "source": _TEXT, "exception": _TEXT}
_REQUIRED = ("when", "how", "check", "source")
SCHEMA = {"type": "object", "additionalProperties": False, "properties": {**_SCHEMA, **_ACCOUNTABLE},
          "description": "Fields for kind lesson. Accountable lessons require when, how, check, and source.",
          "oneOf": [{"properties": {k: False for k in _ACCOUNTABLE}},
                    {"properties": {k: False for k in _SCHEMA}, "required": list(_REQUIRED)}]}
SEARCH_PROJECTION = "_lesson_search_projected"


def normalize(kind: str, lesson: Any) -> dict[str, Any]:
    if kind != "lesson":
        raise ValueError("lesson fields require kind lesson")
    if not isinstance(lesson, dict):
        raise ValueError("lesson must be an object")
    schema_fields = _ACCOUNTABLE if lesson.keys() & _ACCOUNTABLE.keys() else _SCHEMA
    if lesson.keys() - schema_fields.keys():
        raise ValueError("use only recognized fields from one lesson format")
    if schema_fields is _ACCOUNTABLE and any(not lesson.get(k) for k in _REQUIRED):
        raise ValueError("accountable lessons require when, how, check, and source")

    def clean(value: Any, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"lesson.{field} must contain non-empty text")
        return value.strip()

    result: dict[str, Any] = {}
    for field, schema in schema_fields.items():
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


def lesson_kind(kind: str, meta: Any) -> str:
    if kind == "candidate" and isinstance(meta, dict) and meta.get("candidate_kind") == "lesson":
        return "lesson"
    return kind


def normalize_meta(kind: str, meta: dict[str, Any] | None) -> dict[str, Any] | None:
    if lesson_kind(kind, meta) != "lesson" or "lesson" not in (meta or {}):
        return meta
    return {**meta, "lesson": normalize("lesson", meta["lesson"])}


def fields(kind: str, meta: Any) -> dict[str, Any]:
    if lesson_kind(kind, meta) == "lesson" and isinstance(meta, dict) and "lesson" in meta:
        try:
            return normalize("lesson", meta["lesson"])
        except ValueError:
            pass  # metadata in databases created before structured lessons was unrestricted
    return {}


def _search_suffix(lesson: dict[str, Any]) -> str:
    parts = [lesson.get("when") or lesson.get("trigger", ""), *lesson.get("steps", [])]
    return "".join("\n\n" + part for part in parts if part)


def summary(content: str, kind: str, meta: Any) -> str:
    """Separate a generated search suffix from text that the author typed."""
    if lesson_kind(kind, meta) == "lesson" and isinstance(meta, dict) and meta.get(SEARCH_PROJECTION) is True:
        return content.removesuffix(_search_suffix(fields(kind, meta)))
    return content


def search_content(content: str, lesson: dict[str, Any]) -> str:
    return content + _search_suffix(lesson)


def display_fields(lesson: dict[str, Any], *, active: bool) -> dict[str, Any]:
    if not active:
        return {k: v for k, v in lesson.items() if k not in ("how", "steps", "check", "checks")}
    return {k: v for k, v in lesson.items() if k != "how"}


def lines(lesson: dict[str, Any]) -> list[tuple[str, str]]:
    result = []
    if when := lesson.get("when") or lesson.get("trigger"):
        result.append(("When", when))
    result.extend((f"Step {n}", step) for n, step in enumerate(lesson.get("how", lesson.get("steps", [])), 1))
    result.extend(("Check", check) for check in lesson.get("check", lesson.get("checks", [])))
    for field in ("source", "exception"):
        if field in lesson:
            result.append((field.capitalize(), lesson[field]))
    if "why" in lesson:
        result.append(("Why", lesson["why"]))
    result.extend(("Dead end", item) for item in lesson.get("dead_ends", []))
    return result


def decision(lesson: dict[str, Any], observed: str, exception_present: bool | None) -> dict[str, Any]:
    """Return steps only for a confirmed condition with no applicable exception."""
    if "when" not in lesson or "how" not in lesson:
        return {"status": "not_applicable", "reason": "no accountable procedure"}
    if " ".join(observed.casefold().split()) != " ".join(lesson["when"].casefold().split()):
        return {"status": "not_applicable", "reason": "condition not matched"}
    if exception_present is True or ("exception" in lesson and exception_present is not False):
        return {"status": "not_applicable", "reason": "exception present or unchecked"}
    return {"status": "apply", **{k: lesson[k] for k in ("how", "check", "source")}}
