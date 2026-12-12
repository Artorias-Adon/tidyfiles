# SPDX-License-Identifier: GPL-3.0-or-later
"""Platform paths and small display helpers."""

from __future__ import annotations

import os
import sys
import unicodedata
from pathlib import Path

APP_NAME = "TidyFiles"


def reservation_key(path: str | os.PathLike[str]) -> str:
    """Compare planned names before they exist, without changing their spelling."""
    if sys.platform == "darwin":
        # normcase is a no-op on macOS, including on default APFS volumes.
        # Prefer an extra rename/skip to overwriting a source on an alias.
        return unicodedata.normalize("NFD", os.fspath(path).casefold())
    return os.path.normcase(path)


def _mac_directory(path: Path) -> Path:
    """Recover the stored spelling of existing directories, including parents
    of a new output folder. Path.resolve() alone can preserve user-typed case.
    """
    import fcntl

    parent = path
    while True:
        try:
            fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except (FileNotFoundError, NotADirectoryError):
            if parent == parent.parent:
                return path
            parent = parent.parent
            continue
        try:
            raw = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
            stored = Path(os.fsdecode(raw.partition(b"\0")[0]))
            if stored.is_absolute() and reservation_key(stored) == reservation_key(parent):
                return stored / path.relative_to(parent)
            return path
        finally:
            os.close(fd)


def data_dir() -> Path:
    """Return the per-user directory used for settings and reports."""

    if os.name == "nt":
        base = os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_DATA_HOME")
        root = Path(base) if base else Path.home() / ".local" / "share"
    return root / APP_NAME


def reports_dir() -> Path:
    return data_dir() / "reports"


def history_dir() -> Path:
    return data_dir().resolve() / "history"


def settings_path() -> Path:
    return data_dir() / "settings.json"


def human_size(size: int) -> str:
    """Format a byte count using compact binary units."""

    value = float(max(0, size))
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} {unit}"
            if value >= 100:
                return f"{value:.0f} {unit}"
            if value >= 10:
                return f"{value:.1f} {unit}"
            return f"{value:.2f} {unit}"
        value /= 1024
    return f"{value:.1f} PB"


def middle_ellipsis(text: str, limit: int = 54) -> str:
    """Shorten a path-like string while keeping both ends visible."""

    if len(text) <= limit:
        return text
    if limit < 7:
        return text[:limit]
    left = (limit - 1) // 2
    right = limit - left - 1
    return f"{text[:left]}…{text[-right:]}"


def tail_ellipsis(text: str, limit: int = 54) -> str:
    """Shorten a path while preserving its most specific trailing part."""

    if len(text) <= limit:
        return text
    if limit < 2:
        return text[-limit:] if limit else ""
    return "…" + text[-(limit - 1) :]


def resolve_path(value: str | os.PathLike[str]) -> Path:
    """Expand ``~`` and return an absolute path without requiring existence."""

    path = Path(value).expanduser()
    try:
        resolved = path.resolve(strict=False)
    except OSError:
        return path.absolute()
    if sys.platform == "darwin":
        try:
            return _mac_directory(resolved)
        except OSError:
            pass  # Some volumes or permissions do not allow F_GETPATH.
    return resolved
