# SPDX-License-Identifier: GPL-3.0-or-later
"""Version 1 task contract. The published schema also drives strict input validation."""

from __future__ import annotations

import os
from pathlib import Path

from . import __version__
from .archives import TOOL_LABELS, find_7zip, find_bsdtar
from .categories import CATEGORIES, CATEGORY_BY_KEY
from .gui_preview import Options
from .organizer import ConflictPolicy
from .rules import DUPLICATES, Rules

VERSION = 1
EXIT_CODES = {"ok": 0, "failed": 1, "invalid": 2, "partial": 3, "cancelled": 130}
MAX_DETAIL_BYTES = 256 * 1024
MAX_DETAIL_ROWS = 1000
MAX_ISSUES = 10
EXAMPLE = {"version": VERSION, "sources": ["."], "destination": "整理结果", "recursive": False}
TEXT = {"type": "string", "minLength": 1}
FLAG = {"type": "boolean", "default": False}
NUMBER = {"type": "integer", "minimum": 0}
DATE = {**TEXT, "format": "date"}


def _object(**properties):
    return {"type": "object", "additionalProperties": False, "properties": properties}


def _list(items=TEXT):
    return {"type": "array", "items": items, "minItems": 1}


SCHEMA = {
    **_object(
        version={"type": "integer", "enum": [VERSION]},
        operation={**TEXT, "enum": ["organize"], "default": "organize"},
        sources=_list(), destination=TEXT, recursive={**FLAG, "default": True},
        types=_list({**TEXT, "enum": list(CATEGORY_BY_KEY)}),
        flat=FLAG, extract=FLAG, archive_tool={**TEXT, "enum": list(TOOL_LABELS), "default": "auto"},
        conflict={**TEXT, "enum": [policy.value for policy in ConflictPolicy], "default": "skip"},
        delete_source=FLAG, cleanup_empty=FLAG,
        filters=_object(extensions=_list(), keywords=_list(), min_bytes=NUMBER, max_bytes=NUMBER,
                        modified_from=DATE, modified_to=DATE),
        deduplicate={**TEXT, "enum": list(DUPLICATES), "default": "off",
                     "description": "SHA-256 of selected ordinary files only. Omitted copies stay at source."},
        rename=_object(prefix={"type": "string"}, suffix={"type": "string"}, find=TEXT,
                       replace={"type": "string"}, regex=FLAG, start={**NUMBER, "maximum": 999999999},
                       width={"type": "integer", "minimum": 1, "maximum": 9, "default": 3}),
        subfolder=TEXT, folders={"type": "object", "additionalProperties": TEXT,
                                "description": "extension -> relative folder, overriding flat or category"},
    ),
    "required": ["version", "sources", "destination"],
}


def validate(value, schema=SCHEMA, path="task"):
    kind = schema["type"]
    expected = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int}[kind]
    if type(value) is not expected:
        raise ValueError(f"{path}: expected {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path}: expected one of {schema['enum']}")
    if kind == "object":
        for key in schema.get("required", ()):
            if key not in value:
                raise ValueError(f"{path}.{key}: required")
        for key, child in value.items():
            rule = schema.get("properties", {}).get(key, schema["additionalProperties"])
            if not rule:
                raise ValueError(f"{path}.{key}: unknown field")
            validate(child, rule, f"{path}.{key}")
    elif kind == "array":
        if len(value) < schema["minItems"]:
            raise ValueError(f"{path}: empty array")
        for index, child in enumerate(value):
            validate(child, schema["items"], f"{path}[{index}]")
    elif kind == "string":
        value.encode("utf-8")
        if "\0" in value or schema.get("minLength") and not value.strip():
            raise ValueError(f"{path}: invalid string")
    elif kind == "integer" and not schema.get("minimum", value) <= value <= schema.get("maximum", value):
        raise ValueError(f"{path}: out of range")


def task_options(task: dict, config_path: Path | None = None) -> Options:
    validate(task)
    if not task.get("extract") and "archive_tool" in task:
        raise ValueError("archive_tool requires extract=true")
    if task.get("cleanup_empty") and not task.get("recursive", True):
        raise ValueError("cleanup_empty requires recursive=true")
    if "width" in task.get("rename", {}) and "start" not in task["rename"]:
        raise ValueError("rename.width requires rename.start")
    return Options(
        source=task["sources"][0], extra_sources=tuple(task["sources"][1:]), destination=task["destination"],
        recursive=task.get("recursive", True), extract=task.get("extract", False),
        tool=task.get("archive_tool", "auto"), seven_zip="", categorized=not task.get("flat", False),
        selected=frozenset(task.get("types", CATEGORY_BY_KEY)), filter_flat=True,
        conflict=ConflictPolicy(task.get("conflict", "skip")), rules=Rules.parse(task),
        delete_source=task.get("delete_source", False), config_path=config_path,
    )


def capabilities():
    tar = bool(find_bsdtar())
    seven_zip, formats = find_7zip()
    python = "python" if os.name == "nt" else "python3"
    return {
        "app_version": __version__, "operations": ["organize"], "schema": SCHEMA, "example": EXAMPLE,
        "types": {c.key: {"folder": c.folder, "extensions": sorted(c.extensions)} for c in CATEGORIES},
        "backends": {
            "builtin": {"available": True, "formats": ["zip", "tar", "tar.gz", "tgz", "tar.bz2",
                                                      "tbz2", "tar.xz", "txz"]},
            "bsdtar": {"available": bool(tar and seven_zip), "bsdtar": tar, "seven_zip": bool(seven_zip),
                       "decoders": sorted(formats)},
        },
        "run": f"{python} -m tidyfiles run --config - --json [--preview | --execute] "
               "[--confirm PLAN_ID] [--details] [--limit N] [--progress]",
        "defaults": "Preview, copy, skip conflicts, summary only. Relative paths use the working directory.",
        "confirmation": "For delete_source, cleanup_empty or overwrite, preview first. "
                        "Pass the resulting plan_id to --execute --confirm. Re-preview if stale.",
        "limits": {"detail_rows": MAX_DETAIL_ROWS, "detail_bytes": MAX_DETAIL_BYTES, "issues": MAX_ISSUES},
        "exit_codes": EXIT_CODES,
    }
