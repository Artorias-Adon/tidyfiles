# SPDX-License-Identifier: GPL-3.0-or-later
"""Version 1 task contract. The published schema also drives strict input validation."""

from __future__ import annotations

import os
from pathlib import Path

from . import __version__
from .archive_jobs import MODES
from .archives import MAX_BYTES, MAX_DEPTH, MAX_MEMBERS, MAX_NESTED, TOOL_LABELS, ArchiveOptions, find_7zip, find_bsdtar
from .categories import CATEGORIES, CATEGORY_BY_KEY
from .gui_preview import Options
from .organizer import ConflictPolicy
from .paths import resolve_path
from .rules import DUPLICATES, Rules, subpath

VERSION = 1
EXIT_CODES = {"ok": 0, "failed": 1, "invalid": 2, "partial": 3, "cancelled": 130}
MAX_DETAIL_BYTES = 256 * 1024
MAX_DETAIL_ROWS = 1000
MAX_ISSUES = 10
EXAMPLE = {"version": VERSION, "sources": ["."], "destination": "整理结果", "recursive": False}
OPERATIONS = ["organize", "archive_list", "archive_test", "compress"]
EXAMPLES = [
    {**EXAMPLE, "extract": True, "archives": {"depth": 3, "suffixes": ["jpg", ".png"],
                                             "ignore_junk": True, "only": True}},
    {**EXAMPLE, "extract": True, "archives": {"members": [{"source": "A.zip", "path": "B.tar/图/a.jpg"}],
                                             "depth": 2}},
    {"version": 1, "sources": ["."], "operation": "archive_list", "archives": {"depth": 2}},
    {"version": 1, "sources": ["."], "operation": "archive_test"},
    {"version": 1, "sources": ["."], "destination": "输出", "operation": "compress",
     "compression": {"mode": "per_folder"}},
    {"version": 1, "sources": ["."], "destination": "输出", "operation": "compress",
     "compression": {"mode": "merged", "name": "备份.zip"}},
]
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
        operation={**TEXT, "enum": OPERATIONS, "default": "organize"},
        sources=_list(), destination=TEXT, recursive={**FLAG, "default": True},
        types=_list({**TEXT, "enum": list(CATEGORY_BY_KEY)}),
        flat=FLAG, extract=FLAG, archive_tool={**TEXT, "enum": list(TOOL_LABELS), "default": "auto"},
        conflict={**TEXT, "enum": [policy.value for policy in ConflictPolicy], "default": "skip"},
        delete_source=FLAG, cleanup_empty=FLAG,
        archives=_object(depth={"type": "integer", "minimum": 1, "maximum": MAX_DEPTH, "default": 1},
                         only={"type": "boolean", "description": "Exclude ordinary files. Defaults true for members or suffixes."},
                         ignore_junk=FLAG, suffixes=_list(),
                         members=_list({**_object(source=TEXT, path=TEXT), "required": ["source", "path"]})),
        compression=_object(mode={**TEXT, "enum": list(MODES), "default": "per_folder"}, name=TEXT),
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
    "required": ["version", "sources"],
    "if": {"properties": {"operation": {"enum": ["archive_list", "archive_test"]}}, "required": ["operation"]},
    "else": {"required": ["destination"]},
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


def normalize_suffixes(values):
    result = []
    for text in values:
        value = text.removeprefix(".").casefold()
        if not value or value != value.strip() or len(subpath(value).parts) != 1 or value.startswith("."):
            raise ValueError("请输入后缀，如 jpg 或 .tar.gz")
        result.append("." + value)
    return tuple(result)


def task_options(task: dict, config_path: Path | None = None) -> Options:
    validate(task)
    operation = task.get("operation", "organize")
    archive = task.get("archives", {})
    if operation in {"organize", "compress"} and "destination" not in task:
        raise ValueError("task.destination: required")
    if operation != "organize":
        common = {"version", "operation", "sources", "destination", "archives"}
        if operation == "compress":
            extra = task.keys() - common - {"compression", "conflict"}
            if task.get("conflict") == "overwrite" or archive.keys() - {"ignore_junk"}:
                raise ValueError("compress supports rename/skip and archives.ignore_junk only")
            if "name" in task.get("compression", {}) and task["compression"].get("mode") != "merged":
                raise ValueError("compression.name requires merged")
        else:
            extra = task.keys() - common - {"recursive", "archive_tool"}
            if archive.keys() - {"depth"}:
                raise ValueError("Listing and integrity checks always include all members")
        if extra:
            raise ValueError(f"Unsupported options for {operation}: {sorted(extra)}")
    elif "compression" in task or (not task.get("extract") and ("archive_tool" in task or "archives" in task)):
        raise ValueError("Use operation=compress for compression, extract=true for archive options")
    members = None
    if "members" in archive:
        members = frozenset((resolve_path(item["source"]), subpath(item["path"])) for item in archive["members"])
    archives = ArchiveOptions(archive.get("depth", 1), normalize_suffixes(archive.get("suffixes", ())),
                              members, archive.get("ignore_junk", False),
                              archive.get("only", members is not None or "suffixes" in archive))
    if task.get("cleanup_empty") and not task.get("recursive", True):
        raise ValueError("cleanup_empty requires recursive=true")
    if "width" in task.get("rename", {}) and "start" not in task["rename"]:
        raise ValueError("rename.width requires rename.start")
    return Options(
        source=task["sources"][0], extra_sources=tuple(task["sources"][1:]), destination=task.get("destination", ""),
        archives=archives,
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
        "app_version": __version__, "operations": OPERATIONS, "schema": SCHEMA, "example": EXAMPLE,
        "archive_examples": EXAMPLES,
        "archive_operations": {
            "archive_list": "Read-only. Use --details [--offset N] for source and member paths.",
            "archive_test": "Preview lists headers. --execute checks every payload without publishing files.",
            "compress": "ZIP, recursive, skip/rename only. per_folder groups immediate subfolders, "
                        "per_source uses each root, merged uses one ZIP. Never deletes originals.",
            "organize": "extract=true enables archives. depth counts the outer package as 1. "
                        "members[].source is the archive path relative to cwd or absolute, path is a slash-separated leaf.",
            "password": "Traditional ZipCrypto only. Use --config FILE --password-stdin and pipe one UTF-8 line.",
            "limits": {"max_depth": MAX_DEPTH, "bytes_per_archive": MAX_BYTES,
                       "members_per_archive": MAX_MEMBERS, "nested_per_archive": MAX_NESTED},
        },
        "types": {c.key: {"folder": c.folder, "extensions": sorted(c.extensions)} for c in CATEGORIES},
        "backends": {
            "builtin": {"available": True, "formats": ["zip", "tar", "tar.gz", "tgz", "tar.bz2",
                                                      "tbz2", "tar.xz", "txz"]},
            "bsdtar": {"available": bool(tar and seven_zip), "bsdtar": tar, "seven_zip": bool(seven_zip),
                       "decoders": sorted(formats)},
        },
        "run": f"{python} -m tidyfiles run --config - --json [--preview | --execute] "
               "[--confirm PLAN_ID] [--details] [--limit N] [--offset N] [--progress]",
        "defaults": "Preview, copy, skip conflicts, summary only. Relative paths use the working directory.",
        "confirmation": "For delete_source, cleanup_empty or overwrite, preview first. "
                        "Pass the resulting plan_id to --execute --confirm. Re-preview if stale.",
        "limits": {"detail_rows": MAX_DETAIL_ROWS, "detail_bytes": MAX_DETAIL_BYTES, "issues": MAX_ISSUES},
        "exit_codes": EXIT_CODES,
    }
