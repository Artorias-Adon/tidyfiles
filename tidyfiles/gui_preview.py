# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared desktop and JSON preview. No Tk dependency. All inputs are snapshots."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event

from .archives import ArchiveOptions, check_cancel
from .categories import CATEGORIES
from .media import Media
from .organizer import (
    ConflictPolicy, Organizer, OrganizerError, Plan, PlannedFile, PlannedOutput,
    ScanResult, _check_directory, _Targets, empty_candidates, stamp,
)
from .paths import human_size, resolve_path
from .rules import Rules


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
    extra_sources: tuple[str, ...] = ()
    rules: Rules = field(default_factory=Rules)
    delete_source: bool = False
    filter_flat: bool = False
    config_path: Path | None = None
    archives: ArchiveOptions = ArchiveOptions()
    media: Media | None = None


@dataclass(slots=True)
class Inventory:
    result: ScanResult
    exclusion: Path | None
    recursive: bool
    counts: dict[str, int]
    sizes: dict[str, int]
    packed: dict[str, int]


def scan(organizer: Organizer, options: Options, cached: Inventory | None,
         cancel: Event, password=None) -> tuple[Inventory, Path]:
    source = resolve_path(options.source)
    roots = tuple(dict.fromkeys([source, *(resolve_path(path) for path in options.extra_sources)]))
    destination = resolve_path(options.destination) if options.destination else source / "整理结果"
    if any(destination == root or destination in root.parents for root in roots):
        raise OrganizerError("输出文件夹不能与源文件夹相同，也不能包含源文件夹。")
    if destination.exists() and not destination.is_dir():
        raise OrganizerError("输出路径已被文件占用，请选择文件夹。")
    exclusion = destination if any(root in destination.parents for root in roots) else None
    archive_options = (options.tool, options.seven_zip, options.archives.depth, bool(password),
                       options.archives.ignore_junk) if options.extract else None
    check_cancel(cancel)
    if (cached and cached.result.roots == roots and cached.exclusion == exclusion
            and cached.recursive == options.recursive
            and cached.result.archive_options == archive_options):
        return cached, destination

    result = organizer.scan_many(
        roots, recursive=options.recursive, exclude=[p for p in (exclusion, options.config_path) if p],
        extract=options.extract, archive_tool=options.tool, seven_zip=options.seven_zip,
        cancel_event=cancel, archives=options.archives, password=password,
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
    "convert": "转换",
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
        if len(plan.roots) > 1:
            relative = self.item.entry.source
        source = str(relative) if self.output.member else str(relative.parent)
        action = "改名" if self.action in ("copy", "extract") and name.name != self.target.name else ACTIONS[self.action]
        return (name.name, source if source != "." else "源文件夹",
                str(self.target.relative_to(plan.destination)), human_size(self.output.size),
                action)

    def details(self, plan: Plan) -> tuple[str, str, str]:
        source = str(self.item.entry.source)
        if self.output.member:
            source += f"  ›  {self.output.member}"
        note = self.error or NOTES.get(self.action, "")
        if plan.media:
            info = plan.media.items[self.item.entry.source]
            meta = f"关联 {info.owner.name}" if info.owner else f"{info.width} × {info.height} · {info.codec.upper()}"
            if info.convert:
                meta += " → " + info.convert.upper()
            note = " · ".join(filter(None, (meta, note)))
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
    cleanup: list[InfoRow] = field(default_factory=list)
    duplicates: list[InfoRow] = field(default_factory=list)
    groups: dict[Path, int] = field(default_factory=dict)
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
        archive = row.action != "kept" if isinstance(row, InfoRow) else row.item.archive
        return "全部写入成功后删除原包" if archive else "写入成功后删除源文件"


def _desktop_skips(preview: Preview, inventory: Inventory) -> dict[Path, list[Path]]:
    groups = {}
    for source, kept in preview.plan.duplicates.items():
        groups.setdefault(kept, []).append(source)
        note = f"内容相同，已选择 {kept}"
        preview.skipped.append(InfoRow(
            (source.name, str(source.parent), note, "—", "重复"), source, kept, note, "duplicate",
        ))
        preview.retained[source] = "保留原件"
    for issue in inventory.result.issues:
        preview.skipped.append(InfoRow(
            (issue.path.name, str(issue.path.parent), issue.message, "—", "跳过"),
            issue.path, None, issue.message, "error",
        ))
        preview.retained[issue.path] = "保留原件"
    return groups


def build_preview(organizer: Organizer, options: Options, inventory: Inventory,
                  destination: Path, cancel: Event, *, desktop: bool = True, password=None,
                  recovery=None, reserved=(), media_progress=None) -> Preview:
    """Resolve one shared plan. Agent runs can omit display-only rows and duplicate groups."""
    plan = organizer.build_plan(
        inventory.result, destination, categorized=options.categorized,
        selected_categories=options.selected, extract=options.extract,
        archive_tool=options.tool, seven_zip=options.seven_zip,
        rules=options.rules, filter_flat=options.filter_flat, cancel_event=cancel,
        archives=options.archives, password=password, media=options.media, media_progress=media_progress,
    )
    if options.config_path:
        plan = replace(plan, protected_sources=plan.protected_sources | {options.config_path})
    if reserved:
        plan = replace(plan, protected_sources=plan.protected_sources.union(reserved))
    if recovery is not None:
        plan = recovery(plan)
    preview = Preview(plan, options.conflict)
    groups = _desktop_skips(preview, inventory) if desktop else {}
    if plan.media:
        for item in plan.files:
            preview.retained[item.entry.source] = "保留原件"
        if desktop:
            for path, (_, message) in plan.media.issues.items():
                preview.skipped.append(InfoRow((path.name, str(path.parent), message, "—", "异常"),
                                                path, None, message, "error"))
                preview.retained[path] = "保留原件"

    # Use the engine's resolver and the same reservation order as execution.
    targets = _Targets(plan.protected_sources, directories=plan.output_dirs)
    checked_dirs: set[Path] = set()
    overwrites = {}
    source_stamps = {} if options.delete_source or options.conflict is ConflictPolicy.OVERWRITE else None
    categories = CATEGORIES if desktop else ()
    totals = {c.key: [0, 0, 0, set()] for c in categories}
    for item in plan.files:
        check_cancel(cancel)
        archive, entry = item.archive, item.entry
        if source_stamps is not None:
            source_stamps[entry.source] = stamp(entry.source.lstat())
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
                    if action == "overwrite":
                        overwrites[target] = stamp(target.lstat())
                except (OSError, RuntimeError) as error:
                    target, action, error_text = output.target, "error", str(error)
                    blocked = True
            if action == "normal":
                action = "extract" if archive else "convert" if output.convert else "copy"
            row = FileRow(item, output, target, action, error_text)
            preview.files.append(row)
            if desktop:
                total = totals[output.category.key]
                total[0] += 1
                total[1] += int(archive is not None)
                total[2] += output.size
                total[3].add(output.target.parent)
            preview.size += output.size
            preview.packed += int(archive is not None)
            if action in ("renamed", "overwrite", "skip", "in_place"):
                preview.conflicts.append(row)
            if action in ("skip", "in_place", "error", "blocked"):
                if desktop:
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
        if reason and desktop:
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
        if archive.empty_archives:
            notes.append(f"{archive.empty_archives} 个空包")
        if skipped:
            notes.append(f"{skipped} 个未写入")
        if reason or notes:
            preview.retained[entry.source] = "保留原包"
        status = reason or "，".join(notes) or "已全选"
        preview.packages.append(InfoRow(
            (str(entry.source if len(plan.roots) > 1 else entry.relative),
             archive.backend or "—", f"{count} / {total}", status),
            entry.source, destination if count else None, status, "error" if blocked else action,
        ))

    if groups:
        selected = {row.item.entry.source: row for row in preview.files if row.item.entry.source in groups}
        for number, (kept, copies) in enumerate(groups.items(), 1):
            check_cancel(cancel)
            preview.groups[kept] = number
            row = selected[kept]
            size = human_size(row.output.size)
            for path in (kept, *copies):
                primary = path == kept
                action = "kept" if primary else "duplicate"
                label = ACTIONS[row.action] if primary else "跳过"
                note = (f"第 {number} 组已选此文件 · {row.error or NOTES.get(row.action, '内容完全相同')}"
                        if primary else f"第 {number} 组已选 {kept}")
                preview.duplicates.append(InfoRow(
                    (f"{number} · {'选中' if primary else '副本'}", path.name, str(path.parent), size, label),
                    path, row.target if primary else None, note, action,
                ))
    for category in categories:
        count, packed, size, folders = totals[category.key]
        if count:
            folder = next(iter(folders)) if len(folders) == 1 else destination
            note = category.description if len(folders) == 1 else f"分布在 {len(folders)} 个子目录"
            preview.categories.append(InfoRow(
                (category.folder, f"{count:,}", f"{packed:,}", human_size(size)),
                plan.source, folder, note,
            ))
    cleanup = ()
    cleanup_ids = {}
    if options.rules.cleanup_empty:
        deleting = {item.entry.source for item in plan.files
                    if options.delete_source and item.entry.source not in preview.retained}
        cleanup = empty_candidates(inventory.result, destination, deleting, cancel)
        for path in cleanup:
            info = path.lstat()
            cleanup_ids[path] = (info.st_dev, info.st_ino)
            if desktop:
                note = "仅在整理无失败且目录实际为空时删除"
                preview.cleanup.append(InfoRow((path.name, str(path.parent), note, "—", "清理"),
                                               path, None, note))
    preview.plan = replace(plan, cleanup=cleanup, cleanup_ids=cleanup_ids, source_stamps=source_stamps,
                           overwrites=overwrites, retain=frozenset(preview.retained))
    return preview
