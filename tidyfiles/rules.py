# SPDX-License-Identifier: GPL-3.0-or-later
"""File selection, exact duplicate detection and portable output names."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

from .archives import check_cancel
from .categories import extension_of

if TYPE_CHECKING:
    from .organizer import FileEntry

DUPLICATES = {"off": "全部导入", "first": "保留首个", "newest": "保留最新", "oldest": "保留最早"}
_MULTI_SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst")


def split_name(name: str) -> tuple[str, str]:
    for suffix in _MULTI_SUFFIXES:
        if name.casefold().endswith(suffix) and len(name) > len(suffix):
            return name[:-len(suffix)], name[-len(suffix):]
    path = Path(name)
    return path.stem, path.suffix


def _component(name: str) -> str:
    if (not name or name.endswith((" ", ".")) or PureWindowsPath(name).is_reserved()
            or any(char in '<>:"/\\|?*' or ord(char) < 32 for char in name)
            or len(name.encode("utf-16-le")) > 510):
        raise ValueError(f"文件名或子目录无效：{name!r}")
    return name


def subpath(value: str) -> Path:
    return Path(*(_component(part) for part in value.replace("\\", "/").split("/")))


def extension(value: str) -> str:
    value = value.removeprefix(".").casefold()
    if "." in value or value != value.strip():
        raise ValueError("扩展名请使用单个后缀，如 jpg")
    return _component(value)


def parse_date(value: str) -> date:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except ValueError:
        pass
    raise ValueError(f"日期格式应为 YYYY-MM-DD：{value}")


@dataclass(frozen=True, slots=True)
class Filters:
    extensions: frozenset[str] = frozenset()
    keywords: tuple[str, ...] = ()
    min_bytes: int = 0
    max_bytes: int | None = None
    modified_from: date | None = None
    modified_to: date | None = None

    def __post_init__(self):
        if self.min_bytes < 0 or self.max_bytes is not None and self.max_bytes < self.min_bytes:
            raise ValueError("大小范围无效，请填写非负字节数，最大值不能小于最小值")
        if self.modified_from and self.modified_to and self.modified_from > self.modified_to:
            raise ValueError("起始日期不能晚于结束日期")

    def matches(self, path: Path, size: int, mtime_ns: int) -> bool:
        if size < self.min_bytes or self.max_bytes is not None and size > self.max_bytes:
            return False
        if self.extensions and extension_of(path) not in self.extensions:
            return False
        if self.keywords and not any(word in path.name.casefold() for word in self.keywords):
            return False
        if self.modified_from or self.modified_to:
            day = datetime.fromtimestamp(mtime_ns // 1_000_000_000).date()
            if self.modified_from and day < self.modified_from or self.modified_to and day > self.modified_to:
                return False
        return True


@dataclass(frozen=True, slots=True)
class Rename:
    prefix: str = ""
    suffix: str = ""
    find: str = ""
    replace: str = ""
    regex: bool = False
    start: int | None = None
    width: int = 3
    _pattern: re.Pattern | None = field(default=None, init=False, repr=False)

    def __post_init__(self):
        if self.start is not None and not 0 <= self.start <= 999999999 or not 1 <= self.width <= 9:
            raise ValueError("起始编号应为 0 至 999999999，位数应为 1 至 9")
        if (self.replace or self.regex) and not self.find:
            raise ValueError("请填写要替换的内容或正则表达式")
        _component(self.prefix + "x" + self.suffix + "x")
        if self.regex:
            try:
                pattern = re.compile(self.find)
                pattern.sub(self.replace, "")  # validate group references even on empty scans
            except (re.error, IndexError, OverflowError) as exc:
                raise ValueError(f"正则表达式或替换内容无效：{exc}") from exc
            object.__setattr__(self, "_pattern", pattern)
        else:
            _component("x" + self.replace + "x")

    def apply(self, name: str, index: int) -> str:
        if not (self.prefix or self.suffix or self.find or self.start is not None):
            return name
        stem, ext = split_name(name)
        if self._pattern:
            stem = self._pattern.sub(self.replace, stem)
        elif self.find:
            stem = stem.replace(self.find, self.replace)
        number = "" if self.start is None else f"_{self.start + index:0{self.width}d}"
        new = self.prefix + stem + self.suffix + number
        if not new.strip():
            raise ValueError(f"改名后文件名为空：{name}")
        return _component(new + ext)


@dataclass(frozen=True, slots=True)
class Rules:
    filters: Filters = Filters()
    rename: Rename = Rename()
    deduplicate: str = "off"
    subfolder: Path = Path()
    folders: dict[str, Path] = field(default_factory=dict)
    cleanup_empty: bool = False

    @classmethod
    def parse(cls, data: dict) -> Rules:
        """Parse typed values from either front end."""
        filters = dict(data.get("filters", {}))
        for key in ("modified_from", "modified_to"):
            if key in filters:
                filters[key] = parse_date(filters[key])
        filters["extensions"] = frozenset(extension(x) for x in filters.get("extensions", []))
        filters["keywords"] = tuple(word.casefold() for word in filters.get("keywords", []))
        folders = {}
        for key, value in data.get("folders", {}).items():
            ext = extension(key)
            if ext in folders:
                raise ValueError(f"自定义分类的扩展名重复：{key}")
            folders[ext] = subpath(value)
        return cls(Filters(**filters), Rename(**data.get("rename", {})),
                   data.get("deduplicate", "off"),
                   subpath(data["subfolder"]) if "subfolder" in data else Path(),
                   folders, data.get("cleanup_empty", False))

    def target(self, base: Path, default: str, name: str, index: int) -> Path:
        folder = self.folders.get(extension_of(name), default) if self.folders else default
        return base / self.subfolder / folder / self.rename.apply(name, index)


def _digest(entry: FileEntry, cancel) -> bytes:
    check_cancel(cancel)
    if entry.source.resolve() != entry.source:
        raise OSError("源文件已变为链接")
    digest = hashlib.sha256()
    with entry.source.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            check_cancel(cancel)
            digest.update(chunk)
    entry.check_stat(entry.source.lstat())
    return digest.digest()


def duplicates(entries: list[FileEntry], policy: str, cancel) -> dict[Path, Path]:
    """Only ordinary, selected files participate. Never discard a source."""
    if policy == "off":
        return {}
    sizes = Counter(entry.size for entry in entries)
    groups: dict[bytes, list[FileEntry]] = {}
    for entry in entries:
        if sizes[entry.size] > 1:
            try:
                groups.setdefault(_digest(entry, cancel), []).append(entry)
            except OSError as exc:
                raise OSError(f"无法查重，请检查文件并重新扫描：{entry.source} · {exc}") from exc
    skipped = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        keep = group[0]
        if policy != "first":
            select = max if policy == "newest" else min
            keep = select(group, key=lambda x: x.mtime_ns)
        skipped.update({entry.source: keep.source for entry in group if entry is not keep})
    return skipped
