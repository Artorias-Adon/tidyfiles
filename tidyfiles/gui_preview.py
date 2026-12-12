# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the desktop preview off the Tk thread. All inputs are snapshots."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

from .archives import check_cancel
from .categories import CATEGORIES
from .organizer import (
    ConflictPolicy, Organizer, OrganizerError, Plan, PlannedFile, PlannedOutput,
    ScanResult, _check_directory, _Targets,
)
from .paths import human_size, resolve_path


@dataclass(frozen=True, slots=True)
class Options:
    source: str
    destination: str
    recursive: bool
    extract: bool
    tool: str
    seven_zip: str
    categorized: bool
    selected: frozenset[str]
    conflict: ConflictPolicy


@dataclass(slots=True)
class Inventory:
    result: ScanResult
    exclusion: Path | None
    recursive: bool
    counts: dict[str, int]
    sizes: dict[str, int]
    packed: dict[str, int]


def scan(organizer: Organizer, options: Options, cached: Inventory | None,
         cancel: Event) -> tuple[Inventory, Path]:
    source = resolve_path(options.source)
    destination = resolve_path(options.destination) if options.destination else source / "整理结果"
    if destination == source:
        raise OrganizerError("输出文件夹不能与源文件夹相同，请选择其他位置。")
    if destination.exists() and not destination.is_dir():
        raise OrganizerError("输出路径已被文件占用，请选择文件夹。")
    exclusion = destination if source in destination.parents else None
    archive_options = (options.tool, options.seven_zip) if options.extract else None
    check_cancel(cancel)
    if (cached and cached.result.source == source and cached.exclusion == exclusion
            and cached.recursive == options.recursive
            and cached.result.archive_options == archive_options):
        return cached, destination

    result = organizer.scan(
        source, recursive=options.recursive, exclude=[exclusion] if exclusion else [],
        extract=options.extract, archive_tool=options.tool, seven_zip=options.seven_zip,
        cancel_event=cancel,
    )
    check_cancel(cancel)
    counts = {category.key: 0 for category in CATEGORIES}
    sizes, packed = counts.copy(), counts.copy()
    for entry in result.files:
        archive = result.archives.get(entry.source)
        for item in archive.members if archive else (entry,):
            check_cancel(cancel)
            key = item.category.key
            counts[key] += 1
            sizes[key] += item.size
            if archive:
                packed[key] += 1
    return Inventory(result, exclusion, options.recursive, counts, sizes, packed), destination


ACTIONS = {
    "renamed": "重命名", "overwrite": "覆盖", "skip": "跳过", "in_place": "已在原位",
    "error": "不可用", "blocked": "中止", "copy": "复制", "extract": "提取",
}
NOTES = {
    "renamed": "目标同名，自动重命名以保留两者",
    "overwrite": "将覆盖目标中的同名文件",
    "skip": "按同名策略跳过，保留已有文件",
    "in_place": "文件已在目标位置，无需写入",
    "blocked": "同一压缩包中有更早的文件无法写入，后续成员将停止处理",
}


@dataclass(slots=True)
class FileRow:
    item: PlannedFile
    output: PlannedOutput
    target: Path
    action: str
    error: str = ""

    def cells(self, plan: Plan) -> tuple[str, ...]:
        relative = self.item.entry.relative
        name = self.output.member or relative
        source = str(relative) if self.output.member else str(relative.parent)
        return (name.name, source if source != "." else "源文件夹",
                str(self.target.relative_to(plan.destination)), human_size(self.output.size),
                ACTIONS[self.action])

    def details(self, plan: Plan) -> tuple[str, str, str]:
        source = str(self.item.entry.source)
        if self.output.member:
            source += f"  ›  {self.output.member}"
        note = self.error or NOTES.get(self.action, "")
        return source, str(self.target), note


@dataclass(slots=True)
class InfoRow:
    values: tuple[str, ...]
    source: Path
    target: Path | None
    note: str
    action: str = ""

    def cells(self, plan: Plan) -> tuple[str, ...]:
        return self.values

    def details(self, plan: Plan) -> tuple[str, str, str]:
        return str(self.source), str(self.target or "—"), self.note


@dataclass(slots=True)
class Preview:
    plan: Plan
    conflict: ConflictPolicy
    files: list[FileRow] = field(default_factory=list)
    conflicts: list[FileRow] = field(default_factory=list)
    skipped: list[FileRow | InfoRow] = field(default_factory=list)
    packages: list[InfoRow] = field(default_factory=list)
    categories: list[InfoRow] = field(default_factory=list)
    retained: dict[Path, str] = field(default_factory=dict)
    size: int = 0
    packed: int = 0
    writes: int = 0

    def disposition(self, row: FileRow | InfoRow, delete: bool) -> str:
        if isinstance(row, InfoRow) and not row.action:
            return ""
        source = row.item.entry.source if isinstance(row, FileRow) else row.source
        if source in self.retained:
            return self.retained[source]
        if not delete:
            return "保留原件"
        return "全部写入成功后删除原包" if (
            isinstance(row, InfoRow) or row.item.archive
        ) else "写入成功后删除源文件"


def build_preview(organizer: Organizer, options: Options, inventory: Inventory,
                  destination: Path, cancel: Event) -> Preview:
    plan = organizer.build_plan(
        inventory.result, destination, categorized=options.categorized,
        selected_categories=options.selected, extract=options.extract,
        archive_tool=options.tool, seven_zip=options.seven_zip,
    )
    preview = Preview(plan, options.conflict)
    for issue in inventory.result.issues:
        preview.skipped.append(InfoRow(
            (issue.path.name, str(issue.path.parent), issue.message, "—", "跳过"),
            issue.path, None, issue.message, "error",
        ))
        preview.retained[issue.path] = "保留原件"

    # Use the engine's resolver and the same reservation order as execution.
    targets = _Targets(plan.protected_sources)
    checked_dirs: set[Path] = set()
    for item in plan.files:
        check_cancel(cancel)
        archive, entry = item.archive, item.entry
        skipped = 0
        blocked = False
        for output in item.outputs:
            check_cancel(cancel)
            error_text = ""
            if blocked:
                target, action = output.target, "blocked"
            else:
                try:
                    directory = output.target.parent
                    if directory not in checked_dirs:
                        _check_directory(directory)
                        checked_dirs.add(directory)
                    target, action = targets.choose(item, output, options.conflict, cancel)
                except (OSError, RuntimeError) as error:
                    target, action, error_text = output.target, "error", str(error)
                    blocked = True
            if action == "normal":
                action = "extract" if archive else "copy"
            row = FileRow(item, output, target, action, error_text)
            preview.files.append(row)
            preview.size += output.size
            preview.packed += int(archive is not None)
            if action in ("renamed", "overwrite", "skip", "in_place"):
                preview.conflicts.append(row)
            if action in ("skip", "in_place", "error", "blocked"):
                preview.skipped.append(row)
                skipped += 1
                preview.retained[entry.source] = "保留原件"
            else:
                preview.writes += 1
                targets.reserve(target)
        if not archive:
            continue

        count, total = len(item.outputs), len(archive.members)
        reason = archive.error
        if not reason and not count:
            reason = "没有匹配的包内文件"
        action = "error" if archive.error else "skip" if not count else "extract"
        if reason:
            preview.skipped.append(InfoRow(
                (entry.source.name, str(entry.relative.parent) if entry.relative.parent.parts else "源文件夹",
                 reason, "—", ACTIONS[action]),
                entry.source, None, reason, action,
            ))
        notes = []
        if total > count:
            notes.append(f"{total - count} 个未选")
        if archive.empty_dirs:
            notes.append(f"{archive.empty_dirs} 个空目录")
        if skipped:
            notes.append(f"{skipped} 个未写入")
        if reason or notes:
            preview.retained[entry.source] = "保留原包"
        status = reason or "，".join(notes) or "已全选"
        preview.packages.append(InfoRow(
            (str(entry.relative), archive.backend or "—", f"{count} / {total}", status),
            entry.source, destination if count else None, status, "error" if blocked else action,
        ))

    for category in CATEGORIES:
        key = category.key
        if (options.categorized or options.extract) and key not in options.selected:
            continue
        if count := inventory.counts[key]:
            folder = destination / category.folder if plan.categorized else destination
            preview.categories.append(InfoRow(
                (category.folder, f"{count:,}", f"{inventory.packed[key]:,}",
                 human_size(inventory.sizes[key])),
                plan.source, folder, category.description,
            ))
    return preview
