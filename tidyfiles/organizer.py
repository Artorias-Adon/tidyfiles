# SPDX-License-Identifier: GPL-3.0-or-later
"""Core scanning, planning and file-moving engine.

The engine is deliberately UI-free: the Tkinter app and the CLI both build on
top of the same tested functions.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from itertools import islice
from pathlib import Path
from typing import Callable, Iterable, Iterator

from .archives import (
    TOOL_LABELS, ArchiveAction, ArchiveOptions, Member, TransferCancelled, archive_candidate,
    check_cancel, extract_archive, inspect_archive,
)
from .categories import CATEGORIES, CATEGORY_BY_KEY, Category, category_for
from .media import Media, Review, convert, inspect_media
from .paths import history_dir, reports_dir, reservation_key, resolve_path
from .rules import Rules, duplicates, split_name


class OrganizerError(Exception):
    """A user-facing problem that prevents an operation from starting."""


class Operation(str, Enum):
    COPY = "copy"
    MOVE = "move"

    @property
    def label(self) -> str:
        return "复制" if self is Operation.COPY else "移动"


class ConflictPolicy(str, Enum):
    RENAME = "rename"
    SKIP = "skip"
    OVERWRITE = "overwrite"

    @property
    def label(self) -> str:
        return {
            ConflictPolicy.RENAME: "保留两者",
            ConflictPolicy.SKIP: "略过新文件",
            ConflictPolicy.OVERWRITE: "覆盖旧文件",
        }[self]

    @property
    def description(self) -> str:
        return {
            ConflictPolicy.RENAME: "保留旧文件，新文件自动重命名后导入",
            ConflictPolicy.SKIP: "保留旧文件，不导入新文件",
            ConflictPolicy.OVERWRITE: "用新文件覆盖旧文件",
        }[self]


@dataclass(frozen=True, slots=True)
class ScanIssue:
    path: Path
    message: str


@dataclass(frozen=True, slots=True)
class FileEntry:
    source: Path
    relative: Path
    size: int
    category: Category
    mtime_ns: int | None = None

    def check_stat(self, info: os.stat_result) -> None:
        if (not stat.S_ISREG(info.st_mode) or info.st_size != self.size
                or self.mtime_ns is not None and info.st_mtime_ns != self.mtime_ns):
            raise OSError("源文件已改变，请重新扫描")


@dataclass(frozen=True, slots=True)
class ScanResult:
    source: Path
    files: tuple[FileEntry, ...]
    issues: tuple[ScanIssue, ...] = ()
    cancelled: bool = False
    archives: dict[Path, ArchiveAction] = field(default_factory=dict)
    archive_options: tuple[str, str, int, bool, bool] | None = None
    roots: tuple[Path, ...] = ()
    directories: tuple[Path, ...] = ()
    protected_sources: frozenset[Path] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # All plans from this inventory protect the same paths, even when
        # filters change. Resolve their parents afresh at preview/execution.
        object.__setattr__(self, "protected_sources", frozenset(entry.source for entry in self.files))

    def contents(self) -> Iterator[Member | FileEntry]:
        if not self.archives:
            yield from self.files
            return
        for entry in self.files:
            if entry.source in self.archives:
                yield from self.archives[entry.source].members
            else:
                yield entry

    @property
    def total_size(self) -> int:
        return sum(entry.size for entry in self.contents())

    def counts(self) -> dict[str, int]:
        counts = {category.key: 0 for category in CATEGORIES}
        for entry in self.contents():
            counts[entry.category.key] += 1
        return counts


@dataclass(frozen=True, slots=True)
class PlannedOutput:
    member: Path | None
    target: Path
    category: Category
    size: int
    convert: str = ""


@dataclass(frozen=True, slots=True)
class PlannedFile:
    entry: FileEntry
    target_dir: Path
    outputs: tuple[PlannedOutput, ...]
    archive: ArchiveAction | None = None

    @property
    def target(self) -> Path:
        return self.target_dir if self.archive else self.outputs[0].target


@dataclass(frozen=True, slots=True)
class Plan:
    source: Path
    destination: Path
    categorized: bool
    selected_categories: frozenset[str]
    files: tuple[PlannedFile, ...]
    protected_sources: frozenset[Path]
    roots: tuple[Path, ...] = ()
    duplicates: dict[Path, Path] = field(default_factory=dict)
    cleanup: tuple[Path, ...] = ()
    overwrites: dict[Path, tuple[int, ...]] | None = None
    source_stamps: dict[Path, tuple[int, ...]] | None = None
    retain: frozenset[Path] = frozenset()
    output_dirs: frozenset[Path] = frozenset()
    cleanup_ids: dict[Path, tuple[int, int]] = field(default_factory=dict)
    media: Review | None = None

    @property
    def total_size(self) -> int:
        return sum(output.size for item in self.files for output in item.outputs)

    def counts(self) -> dict[str, int]:
        counts = {category.key: 0 for category in CATEGORIES}
        for item in self.files:
            for output in item.outputs:
                counts[output.category.key] += 1
        return counts

    def preview(self, conflict: ConflictPolicy) -> Iterator[str]:
        targets = _Targets(self.protected_sources, directories=self.output_dirs)
        checked_dirs: set[Path] = set()
        for item in self.files:
            yield str(item.entry.relative) + (f" · {item.archive.backend}" if item.archive and item.archive.backend else "")
            if item.archive and item.archive.error:
                yield f"  无法处理：{item.archive.error}"
                continue
            for output in item.outputs:
                try:
                    directory = output.target.parent
                    if directory not in checked_dirs:
                        _check_directory(directory)
                        checked_dirs.add(directory)
                    target, resolution = targets.choose(item, output, conflict)
                except OSError as error:
                    yield f"  无法规划 {output.target}：{_friendly_error(error)}"
                    continue
                skipped = resolution in {"skip", "in_place"}
                note = "（略过）" if skipped else "（覆盖）" if resolution == "overwrite" else ""
                yield f"  {output.member or item.entry.source.name} → {target}{note}"
                if not skipped:
                    targets.reserve(target)
            if item.archive:
                omitted = len(item.archive.members) - len(item.outputs)
                if not item.outputs:
                    yield "  没有匹配的成员，保留原包"
                elif omitted or item.archive.empty_dirs or item.archive.empty_archives:
                    yield (f"  {omitted} 个文件未选，{item.archive.empty_dirs} 个空目录，"
                           f"{item.archive.empty_archives} 个空包，保留原包")


@dataclass(frozen=True, slots=True)
class MemberOutcome:
    member: Path
    target: Path
    status: str
    message: str = ""
    sha256: str = ""


@dataclass(frozen=True, slots=True)
class FileOutcome:
    source: Path
    target: Path
    category: Category
    size: int
    status: str
    message: str = ""
    members: tuple[MemberOutcome, ...] = ()
    deleted: bool = False
    written: int = 0
    sha256: str = ""
    overwritten: bool = False
    target_stamp: tuple[int, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status in {"copied", "moved", "extracted"}


@dataclass(frozen=True, slots=True)
class ProgressEvent:
    done: int
    total: int
    outcome: FileOutcome


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    operation: Operation
    conflict: ConflictPolicy
    destination: Path
    outcomes: tuple[FileOutcome, ...]
    cancelled: bool = False
    report_path: Path | None = None
    report_error: str | None = None
    started_at: str = ""
    finished_at: str = ""
    removed_dirs: tuple[Path, ...] = ()
    cleanup_issues: tuple[ScanIssue, ...] = ()
    run_id: str = ""

    @property
    def copied(self) -> int:
        return sum(1 for item in self.outcomes if item.status == "copied")

    @property
    def moved(self) -> int:
        return sum(1 for item in self.outcomes if item.status == "moved")

    @property
    def completed(self) -> int:
        return self.copied + self.moved + self.extracted

    @property
    def extracted(self) -> int:
        return sum(item.status == "extracted" for item in self.outcomes)

    @property
    def skipped(self) -> int:
        return sum(1 for item in self.outcomes if item.status == "skipped")

    @property
    def failed(self) -> int:
        return sum(1 for item in self.outcomes if item.status == "failed")

    @property
    def total_size(self) -> int:
        return sum(item.size for item in self.outcomes if item.ok)


class Organizer:
    """Stateless facade around the file operations."""

    def scan_many(self, roots: tuple[Path, ...], *, recursive=True, exclude=(), **kwargs) -> ScanResult:
        """Scan each subtree once, retaining *all* requested roots for cleanup protection."""
        unique = tuple(dict.fromkeys(resolve_path(root) for root in roots))
        if not unique:
            raise OrganizerError("请至少选择一个源文件夹")
        for root in unique:
            if not root.is_dir():
                raise OrganizerError(f"源文件夹不存在或不可用：{root}")
        scans = []
        for root in unique:
            if recursive and any(parent in unique for parent in root.parents):
                continue
            result = self.scan(root, recursive=recursive, exclude=exclude, **kwargs)
            scans.append(result)
            if result.cancelled:
                break
        if len(scans) == len(unique) == 1:
            return scans[0]
        return ScanResult(
            unique[0], tuple(entry for scan in scans for entry in scan.files),
            tuple(issue for scan in scans for issue in scan.issues), scans[-1].cancelled,
            {k: v for scan in scans for k, v in scan.archives.items()}, scans[0].archive_options,
            unique, tuple(path for scan in scans for path in scan.directories),
        )

    def scan(
        self,
        source: str | os.PathLike[str],
        *,
        recursive: bool = True,
        exclude: Iterable[str | os.PathLike[str]] = (),
        extract: bool = False,
        archive_tool: str = "auto",
        seven_zip: str = "",
        archives: ArchiveOptions = ArchiveOptions(),
        password: bytes | None = None,
        verify: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> ScanResult:
        """Scan ``source`` and classify every regular file.

        The destination is passed via ``exclude`` so an output folder nested in
        the source tree is never scanned or re-sorted.
        """

        source_path = resolve_path(source)
        if not source_path.exists():
            raise OrganizerError(f"源文件夹不存在：{source_path}")
        if not source_path.is_dir():
            raise OrganizerError(f"源路径不是文件夹：{source_path}")

        private = history_dir()
        if _private_path(source_path, private):
            raise OrganizerError("不能整理本机执行记录目录")
        excluded = {resolve_path(item) for item in exclude} | {private}
        files: list[FileEntry] = []
        directories: list[Path] = []
        issues: list[ScanIssue] = []
        cancelled = False

        # Keep DirEntry metadata (especially the size returned by Windows'
        # directory enumeration) and close each directory before descending.
        pending = [(source_path, Path())]
        while pending and not cancelled:
            directory, relative = pending.pop()
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            if directory != source_path:
                resolved = resolve_path(directory)
                if resolved in excluded or resolved != directory or reservation_key(resolved) == reservation_key(private):
                    continue
            children = []
            try:
                with os.scandir(directory) as entries:
                    directories.append(directory)
                    for entry in entries:
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled = True
                            break
                        path = Path(entry.path)
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError as error:
                            issues.append(ScanIssue(path, _friendly_error(error)))
                            continue
                        if stat.S_ISLNK(info.st_mode):
                            issues.append(ScanIssue(path, "已跳过符号链接"))
                        elif stat.S_ISDIR(info.st_mode):
                            if recursive:
                                children.append(entry.name)
                        elif stat.S_ISREG(info.st_mode) and path not in excluded:
                            files.append(FileEntry(path, relative / entry.name, info.st_size,
                                                   category_for(path), info.st_mtime_ns))
            except OSError as error:
                if not recursive:
                    raise OrganizerError(f"无法读取源文件夹：{error}") from error
                issues.append(ScanIssue(directory, error.strerror or str(error)))
            for name in reversed(sorted(children, key=str.casefold)):
                pending.append((directory / name, relative / name))

        files.sort(key=lambda item: (str(item.relative).casefold(), str(item.relative)))
        manifests = {}
        if extract and not cancelled:
            try:
                for entry in files:
                    check_cancel(cancel_event)
                    if archive_candidate(entry.source):
                        manifests[entry.source] = inspect_archive(
                            entry.source, archive_tool, seven_zip, cancel_event, archives.depth, password, verify,
                            archives.ignore_junk)
            except TransferCancelled:
                cancelled = True
        key = (archive_tool, seven_zip, archives.depth, bool(password), archives.ignore_junk) if extract else None
        return ScanResult(source_path, tuple(files), tuple(issues), cancelled, manifests,
                          key, (source_path,), tuple(directories))

    def build_plan(
        self,
        scan: ScanResult,
        destination: str | os.PathLike[str],
        *,
        categorized: bool = True,
        selected_categories: Iterable[str] | None = None,
        extract: bool = False,
        archive_tool: str = "auto",
        seven_zip: str = "",
        archives: ArchiveOptions = ArchiveOptions(),
        password: bytes | None = None,
        rules: Rules | None = None,
        media: Media | None = None,
        media_progress: Callable | None = None,
        filter_flat: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> Plan:
        """Plan outputs, reusing any matching archive inventories from the scan."""

        rules = rules or Rules()
        if not str(destination).strip():
            raise OrganizerError("请选择输出文件夹。")
        destination_path = resolve_path(destination)
        if archive_tool not in TOOL_LABELS:
            raise OrganizerError(f"未知的解压工具：{archive_tool}")
        if destination_path in (scan.roots or (scan.source,)):
            raise OrganizerError("输出文件夹不能与源文件夹相同，请选择其他位置。")

        if selected_categories is None:
            selected = {category.key for category in CATEGORIES}
        else:
            selected = set(selected_categories)
            unknown = selected - set(CATEGORY_BY_KEY)
            if unknown:
                raise OrganizerError(f"未知的文件类型：{', '.join(sorted(unknown))}")

        def matches(entry, member=None):
            candidate = member or entry
            if (categorized or extract or filter_flat) and candidate.category.key not in selected:
                return False
            return rules.filters.matches(member.path if member else entry.source,
                                         candidate.size, entry.mtime_ns)

        candidates = []
        ordinary = []
        for entry in scan.files:
            check_cancel(cancel_event)
            if extract and archive_candidate(entry.source):
                candidates.append(entry)
            elif not (extract and archives.only) and matches(entry):
                candidates.append(entry)
                ordinary.append(entry)
        review = None
        if media:
            if extract:
                raise OrganizerError("请先提取压缩包，再对提取目录应用媒体规则。")
            review = inspect_media(media, ordinary, scan.files, cancel_event, media_progress)
            ordinary = [entry for entry in ordinary if review.selected(entry.source)
                        and not review.items[entry.source].owner]
            candidates = ordinary
        skipped = duplicates(ordinary, rules.deduplicate, cancel_event)
        index = 0

        def output_for(path, category, size, member=None):
            nonlocal index
            target = rules.target(destination_path, category.folder if categorized else "", path.name, index)
            index += 1
            return PlannedOutput(member, target, category, size)

        planned: list[PlannedFile] = []
        video_targets = {}
        for entry in candidates:
            check_cancel(cancel_event)
            if extract and archive_candidate(entry.source):
                key = archive_tool, seven_zip, archives.depth, bool(password), archives.ignore_junk
                if scan.archive_options == key and entry.source in scan.archives:
                    archive = scan.archives[entry.source]
                else:
                    archive = inspect_archive(entry.source, archive_tool, seven_zip, cancel_event,
                                              archives.depth, password, False, archives.ignore_junk)
                outputs = []
                for member in archive.members:
                    check_cancel(cancel_event)
                    if archives.matches(entry.source, member.path) and matches(entry, member):
                        outputs.append(output_for(member.path, member.category, member.size, member.path))
                planned.append(PlannedFile(entry, destination_path, tuple(outputs), archive))
            elif entry.source not in skipped:
                output = output_for(entry.source, entry.category, entry.size)
                if review:
                    info = review.items[entry.source]
                    target = output.target.parent / info.folder / output.target.name
                    if info.convert:
                        target = target.with_suffix("." + info.convert)
                    output = replace(output, target=target, convert=info.convert)
                    if info.kind == "videos":
                        video_targets[entry.source] = target
                planned.append(PlannedFile(entry, output.target.parent, (output,)))

        if review and media.companions:
            for entry in scan.files:
                check_cancel(cancel_event)
                info = review.items.get(entry.source)
                if not info or info.owner not in video_targets or not review.selected(entry.source):
                    continue
                video = video_targets[info.owner]
                suffix = entry.source.name[len(info.owner.stem):]
                target = video.with_name(video.stem + suffix)
                output = PlannedOutput(None, target, entry.category, entry.size)
                planned.append(PlannedFile(entry, video.parent, (output,)))

        output_dirs = set()
        if rules.folders or review:
            # A custom folder can itself be another file's name in flat mode.
            for item in planned:
                for output in item.outputs:
                    for parent in output.target.parents:
                        if parent == destination_path or parent in output_dirs:
                            break
                        output_dirs.add(parent)
        return Plan(
            source=scan.source,
            destination=destination_path,
            categorized=categorized,
            selected_categories=frozenset(selected),
            files=tuple(planned),
            protected_sources=scan.protected_sources,
            roots=scan.roots or (scan.source,),
            duplicates=skipped,
            media=review,
            output_dirs=frozenset(output_dirs),
        )

    def execute(
        self,
        plan: Plan,
        *,
        operation: Operation | str = Operation.COPY,
        delete_source: bool = False,
        conflict: ConflictPolicy | str = ConflictPolicy.RENAME,
        progress: Callable[[ProgressEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
        save_report: bool = True,
        password: bytes | None = None,
        reports_directory: str | os.PathLike[str] | None = None,
        journal=None,
    ) -> ExecutionResult:
        """Execute a plan. Only delete_source=True authorizes source removal."""

        try:
            Operation(operation)
        except ValueError as error:
            raise OrganizerError(f"未知的操作方式：{operation}") from error
        # Old callers and saved move preferences cannot authorize deletion.
        operation = Operation.MOVE if delete_source is True else Operation.COPY
        try:
            conflict = ConflictPolicy(conflict)
        except ValueError as error:
            raise OrganizerError(f"未知的重复文件处理方式：{conflict}") from error

        if plan.destination == plan.source:
            raise OrganizerError("输出文件夹不能与源文件夹相同。")
        try:
            _check_directory(plan.destination)
        except OSError as error:
            raise OrganizerError(_friendly_error(error)) from error

        started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        outcomes: list[FileOutcome] = []
        # The output may overlap files from an earlier scan, in either direction.
        targets = _Targets(plan.protected_sources, plan.overwrites, plan.output_dirs)
        cancelled = bool(cancel_event and cancel_event.is_set())

        try:
            # A failed inventory or an empty member selection has no output to stage.
            if not cancelled and any(item.outputs for item in plan.files):
                plan.destination.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise OrganizerError(f"无法创建输出文件夹：{error}") from error

        total = len(plan.files)
        for index, item in enumerate(plan.files):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break

            source = item.entry.source
            category = item.entry.category
            target = item.target
            members: list[MemberOutcome] = []
            deleted = False
            written = 0
            resolution = digest = ""
            target_stamp = ()
            try:
                before = source.lstat()
                item.entry.check_stat(before)
                if plan.source_stamps is not None and plan.source_stamps.get(source) != stamp(before):
                    raise OSError("源文件与预览不一致，请重新扫描")
                if source.resolve() != source:
                    raise OSError("源文件已改变或包含链接")
                if item.archive:
                    if operation is Operation.MOVE and item.outputs and source not in plan.retain:
                        digest = file_hash(source, cancel_event)
                    status, message, complete = _transfer_archive(item, conflict, targets, cancel_event, members,
                                                                 password, journal)
                else:
                    target, resolution, digest = _transfer_output(
                        item, item.outputs[0], source, conflict, targets, cancel_event)
                    complete = resolution not in {"skip", "in_place"}
                    written = int(complete)
                    status = "copied" if complete else "skipped"
                    message = {"skip": "按设置略过同名文件", "in_place": "文件已在目标位置",
                               "renamed": "目标已存在，已自动重命名", "overwrite": "已覆盖同名文件"}.get(resolution, "")
                    if complete and item.outputs[0].convert:
                        message = f"已转换为 {item.outputs[0].convert.upper()}。{message}"

                if operation is Operation.MOVE and complete and (plan.media or source in plan.retain):
                    message += " 预览时未计划删除，已保留原包。" if item.archive else " 预览时未计划删除，已保留原件。"
                elif operation is Operation.MOVE and complete:
                    check_cancel(cancel_event)
                    if digest != file_hash(source, cancel_event):
                        raise OSError("源文件内容发生变化，已保留原件")
                    if item.archive:
                        checked = [(m.target, verify_hash(m.target, m.sha256, cancel_event)) for m in members]
                    else:
                        target_stamp = verify_hash(target, digest, cancel_event)
                        checked = [(target, target_stamp)]
                    if journal:
                        journal.intent(source, target, digest, target_stamp, resolution == "overwrite")
                    check_cancel(cancel_event)
                    for path, expected in checked:
                        check_cancel(cancel_event)
                        if stamp(path.lstat()) != expected or path.resolve() != path:
                            raise OSError("目标文件发生变化，已保留原件")
                    # Never wait at a pause gate between the final identity check and unlink.
                    check_cancel(cancel_event)
                    if stamp(before) != stamp(source.lstat()) or source.resolve() != source:
                        raise OSError("目标已写入，源文件发生变化，已保留原件")
                    if target_stamp and stamp(target.lstat()) != target_stamp:
                        raise OSError("目标文件发生变化，已保留原件")
                    try:
                        source.unlink()
                        deleted = True
                    except OSError as error:
                        raise OSError(f"目标文件已写入，但删除源文件失败：{_friendly_error(error)}") from error
                    if item.archive:
                        message += " 已删除原包。"
                    else:
                        status = "moved"
                elif item.archive and complete:
                    message += " 未选择删除，已保留原包。"
            except TransferCancelled:
                cancelled = True
                status, message = "cancelled", "已取消，保留源文件"
            except (OSError, shutil.Error, RuntimeError) as error:
                status, message = "failed", _friendly_error(error)
                if item.archive:
                    message += "。已保留原包。"
            size = sum(output.size for output, result in zip(item.outputs, members)
                       if result.status == "extracted") if item.archive else item.entry.size
            if item.archive:
                written = sum(member.status == "extracted" for member in members)
            outcome = FileOutcome(source, target, category, size, status, message, tuple(members), deleted,
                                  written, digest, resolution == "overwrite", target_stamp)
            outcomes.append(outcome)
            if journal:
                journal.outcome(outcome)
            self._notify(progress, index + 1, total, outcome)
            if cancelled:
                break

        removed, issues = [], []
        if not cancelled and not any(item.status == "failed" for item in outcomes):
            for directory in plan.cleanup:
                if cancel_event and cancel_event.is_set():
                    cancelled = True
                    break
                try:
                    info = directory.lstat()
                    if (directory in plan.roots or not any(root in directory.parents for root in plan.roots)
                            or directory == plan.destination or plan.destination in directory.parents
                            or directory in plan.destination.parents or directory.resolve() != directory
                            or not stat.S_ISDIR(info.st_mode)
                            or (info.st_dev, info.st_ino) != plan.cleanup_ids.get(directory)):
                        raise OSError("目录受保护或已改变")
                    directory.rmdir()  # Never traverse or remove contents, even on a stale preview.
                    removed.append(directory)
                except (OSError, RuntimeError) as exc:
                    issues.append(ScanIssue(directory, _friendly_error(exc)))
                if journal:
                    done = bool(removed and removed[-1] == directory)
                    journal.append("directory", source=str(directory), status="removed" if done else "failed",
                                   message="" if done else issues[-1].message)
        finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
        result = ExecutionResult(
            operation=operation,
            conflict=conflict,
            destination=plan.destination,
            outcomes=tuple(outcomes),
            cancelled=cancelled,
            started_at=started_at,
            finished_at=finished_at,
            removed_dirs=tuple(removed),
            cleanup_issues=tuple(issues),
            run_id=journal.run_id if journal else "",
        )

        if save_report:
            report_path, report_error = self._write_report(
                plan,
                result,
                reports_directory=reports_directory,
            )
            result = replace(result, report_path=report_path, report_error=report_error)
        return result

    @staticmethod
    def _notify(
        callback: Callable[[ProgressEvent], None] | None,
        done: int,
        total: int,
        outcome: FileOutcome,
    ) -> None:
        if callback is None:
            return
        try:
            callback(ProgressEvent(done, total, outcome))
        except Exception:
            # A display callback must never be able to corrupt a file operation.
            pass

    @staticmethod
    def _write_report(
        plan: Plan,
        result: ExecutionResult,
        *,
        reports_directory: str | os.PathLike[str] | None,
    ) -> tuple[Path | None, str | None]:
        directory = Path(reports_directory) if reports_directory else reports_dir()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        report_path = directory / f"tidyfiles-report-{stamp}-{uuid.uuid4().hex[:4]}.json"
        payload = {
            "app": "TidyFiles",
            "report_version": 1,
            "run_id": result.run_id,
            "started_at": result.started_at,
            "finished_at": result.finished_at,
            "source": str(plan.source),
            "sources": [str(path) for path in plan.roots],
            "duplicates": [{"source": str(k), "kept": str(v)} for k, v in plan.duplicates.items()],
            "media_issues": [{"source": str(path), "code": code, "message": message}
                             for path, (code, message) in plan.media.issues.items()] if plan.media else [],
            "removed_dirs": [str(path) for path in result.removed_dirs],
            "cleanup_issues": [{"path": str(issue.path), "message": issue.message}
                               for issue in result.cleanup_issues],
            "destination": str(plan.destination),
            "operation": result.operation.value,
            "delete_source": result.operation is Operation.MOVE,
            "conflict_policy": result.conflict.value,
            "categorized": plan.categorized,
            "selected_categories": sorted(plan.selected_categories),
            "cancelled": result.cancelled,
            "summary": {
                "planned": len(plan.files),
                "completed": result.completed,
                "written": sum(item.written for item in result.outcomes),
                "extracted": result.extracted,
                "skipped": result.skipped,
                "failed": result.failed,
                "bytes": result.total_size,
            },
            "files": [
                {
                    "source": str(item.source),
                    "target": str(item.target),
                    "category": item.category.key,
                    "size": item.size,
                    "status": item.status,
                    "deleted": item.deleted,
                    "written": item.written,
                    "sha256": item.sha256 or None,
                    "overwritten": item.overwritten,
                    "message": item.message,
                    "members": [{"member": str(member.member), "target": str(member.target),
                                 "status": member.status, "message": member.message,
                                 "sha256": member.sha256 or None} for member in item.members],
                }
                for item in result.outcomes
            ],
        }
        try:
            directory.mkdir(parents=True, exist_ok=True)
            temporary = report_path.with_suffix(".json.tmp")
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(temporary, report_path)
            return report_path, None
        except OSError as error:
            return None, str(error)


def stamp(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def file_hash(path: Path, cancel=None) -> str:
    """Hash a single stable regular file without trusting a path through a link."""
    check_cancel(cancel)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or path.resolve() != path:
        raise OSError(f"校验对象不是普通文件或路径含链接：{path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise OSError("校验对象已被替换")
        while chunk := stream.read(1024 * 1024):
            check_cancel(cancel)
            digest.update(chunk)
    if stamp(info) != stamp(path.lstat()):
        raise OSError("校验期间文件发生变化")
    return digest.hexdigest()


def verify_hash(path, expected, cancel=None):
    before = stamp(path.lstat())
    if not expected or file_hash(path, cancel) != expected or stamp(path.lstat()) != before:
        raise OSError(f"SHA-256 内容校验失败：{path}")
    return before


def empty_candidates(scan: ScanResult, destination: Path, deleting: set[Path], cancel) -> tuple[Path, ...]:
    """Bottom-up preview. A single unselected child, link or new file protects its parents."""
    gone = set(deleting)
    candidates = []
    roots = set(scan.roots)
    for directory in reversed(scan.directories):
        check_cancel(cancel)
        if (directory in roots or directory == destination or directory in destination.parents
                or destination in directory.parents):
            continue
        try:
            if directory.resolve() != directory:
                continue
            with os.scandir(directory) as children:
                if any(Path(child.path) not in gone for child in children):
                    continue
        except (OSError, RuntimeError):
            continue
        gone.add(directory)
        candidates.append(directory)
    return tuple(candidates)


def _private_path(path, private):
    key = reservation_key(private)
    return reservation_key(path) == key or reservation_key(path).startswith(key + os.sep)


def _check_directory(directory: Path) -> bool:
    """Validate the output parent, returning False if it needs creation."""
    try:
        resolved = directory.resolve()
    except RuntimeError as error:
        raise OSError(f"输出目录包含循环链接：{directory}") from error
    private = history_dir()
    if _private_path(resolved, private):
        raise OSError("不能写入本机执行记录目录")
    if resolved != directory:
        raise OSError(f"输出目录包含链接或已更改：{directory}")
    try:
        info = directory.stat()
    except FileNotFoundError:
        if directory.parent != directory and not directory.parent.is_dir():
            _check_directory(directory.parent)
        return False
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(f"输出路径已被文件占用：{directory}")
    return True


def _transfer_output(
    item: PlannedFile, output: PlannedOutput, source: Path, conflict: ConflictPolicy,
    targets: _Targets, event: threading.Event | None, staged_digest: str = "",
) -> tuple[Path, str, str]:
    check_cancel(event)
    directory = output.target.parent
    if not _check_directory(directory):
        directory.mkdir(parents=True, exist_ok=True)
        _check_directory(directory)
    target, resolution = targets.choose(item, output, conflict, event)
    digest = ""
    if resolution not in {"skip", "in_place"}:
        expected = targets.overwrites.get(target) if targets.overwrites else None
        overwrite = resolution == "overwrite"
        if output.convert:
            temp = tempfile.NamedTemporaryFile(dir=directory, prefix=".tidyfiles-", suffix=".part", delete=False)
            partial = Path(temp.name)
            try:
                with temp as handle:
                    convert(source, handle, output.convert, event)
                digest = file_hash(partial, event)
                _atomic_copy(partial, target, event, overwrite=overwrite, expected=expected,
                             digest=digest, staged_size=partial.stat().st_size)
            finally:
                partial.unlink(missing_ok=True)
        else:
            digest = staged_digest or file_hash(source, event)
            _atomic_copy(source, target, event, overwrite=overwrite, expected=expected, digest=digest,
                         staged_size=output.size if output.member is not None else None)
        targets.reserve(target)
        verify_hash(target, digest, event)
    return target, resolution, digest


def _transfer_archive(
    item: PlannedFile, conflict: ConflictPolicy, targets: _Targets,
    event: threading.Event | None, members: list[MemberOutcome], password=None, journal=None,
) -> tuple[str, str, bool]:
    archive = item.archive
    if archive.error:
        raise OSError(archive.error)
    if not item.outputs:
        return "skipped", "没有匹配的成员，已保留原包", False
    if item.target_dir.resolve() != item.target_dir:
        raise OSError("输出目录包含链接或已更改")
    selected = {output.member for output in item.outputs}
    with tempfile.TemporaryDirectory(prefix=".tidyfiles-", dir=item.target_dir) as workspace:
        stage = Path(workspace) / "files"
        stage.mkdir()
        digests = {}
        extract_archive(item.entry.source, stage, archive, selected, event, password, digests)
        for output in item.outputs:
            try:
                staged = stage / output.member
                verify_hash(staged, digests.get(staged), event)
                target, resolution, digest = _transfer_output(
                    item, output, staged, conflict, targets, event, digests[staged])
            except OSError as error:
                members.append(MemberOutcome(output.member, output.target, "failed", _friendly_error(error)))
                raise OSError(f"{output.member} 写入失败：{_friendly_error(error)}") from error
            status = "skipped" if resolution == "skip" else "extracted"
            members.append(MemberOutcome(output.member, target, status, sha256=digest))
            if journal:
                journal.member(item.entry.source, members[-1])
        check_cancel(event)
    skipped = sum(member.status == "skipped" for member in members)
    written = len(members) - skipped
    omitted = len(archive.members) - len(members)
    complete = not (skipped or omitted or archive.empty_dirs or archive.empty_archives)
    message = f"{archive.backend} 已提取 {written} 个文件。"
    if not complete:
        message += (f" 已保留原包（未选 {omitted}，同名略过 {skipped}，空目录 {archive.empty_dirs}，"
                    f"空包 {archive.empty_archives}）。")
    return "extracted" if written else "skipped", message, complete


class _Targets:
    """Reservations last for one preview or execution, never across retries."""

    def __init__(self, sources: Iterable[Path], overwrites=None, directories=()):
        self.overwrites = overwrites
        self.reserved: set[str] = {reservation_key(path) for path in directories}
        self.next_number: dict[tuple[str, int], int] = {}
        parents: dict[Path, str] = {}
        for source in sources:
            parent = source.parent
            if parent not in parents:
                parents[parent] = os.path.realpath(parent)
            self.reserved.add(reservation_key(os.path.join(parents[parent], source.name)))

    def reserve(self, path: Path) -> None:
        # Output parents have already been checked against their real paths.
        self.reserved.add(reservation_key(path))

    def choose(
        self, item: PlannedFile, output: PlannedOutput, conflict: ConflictPolicy,
        event: threading.Event | None = None,
    ) -> tuple[Path, str]:
        target = output.target
        if (output.member is None and conflict is ConflictPolicy.OVERWRITE and target.exists()
                and item.entry.source.exists() and item.entry.source.samefile(target)):
            return target, "in_place"
        return self.choose_path(target, conflict, event)

    def choose_path(self, target, conflict, event=None):
        key = reservation_key(target)
        if key not in self.reserved:
            if not os.path.lexists(target):
                return target, "normal"
            if conflict is ConflictPolicy.OVERWRITE and not target.is_dir():
                if self.overwrites is not None and self.overwrites.get(target) != stamp(target.lstat()):
                    raise OSError("覆盖目标与预览不一致，请重新扫描")
                return target, "overwrite"
        if conflict is ConflictPolicy.SKIP:
            return target, "skip"

        # Jump only over runs of permanent reservations. Disk-only conflicts
        # can disappear, and a failed publication must leave its number free.
        stem, suffix = split_name(target.name)
        start = 1
        number = self.next_number.get((key, start), start)
        disk_hits = 0
        names: set[str] = set()
        while number < 100_000:
            check_cancel(event)
            name = f"{stem} ({number}){suffix}"
            if name in names:
                number += 1
                start = number
                continue
            candidate = target.with_name(name)
            if reservation_key(candidate) in self.reserved:
                number += 1
                continue
            if number > start:
                self.next_number[key, start] = number
            if not os.path.lexists(candidate):
                return candidate, "renamed"
            disk_hits += 1
            if disk_hits == 16:
                # Dense existing series: batch positive hits for this lookup
                # only. Bound work in unrelated huge directories and always
                # probe the chosen candidate (including case/alias matches).
                try:
                    with os.scandir(target.parent) as entries:
                        names = {entry.name for entry in islice(entries, 8192)}
                except OSError:
                    pass
            start = number + 1
            number = self.next_number.get((key, start), start)
        raise OSError(f"无法为文件生成可用的新名称：{target.name}")


def _publish(partial: Path, target: Path, overwrite: bool) -> None:
    if overwrite:
        os.replace(partial, target)
    elif os.name == "nt":
        # Windows rename fails if another run has just used this name.
        os.rename(partial, target)
    else:
        # Reserve the new pathname even on filesystems without hardlinks.
        with target.open("xb"):
            pass
        try:
            os.replace(partial, target)
        except OSError:
            target.unlink()
            raise


def _atomic_copy(
    source: Path, target: Path, cancel_event: threading.Event | None, *,
    overwrite: bool, staged_size: int | None = None, expected: tuple[int, ...] | None = None,
    digest: str = "",
) -> None:
    """Publish a verified staged member, or copy ordinary sources beside the target first."""

    def publish(path):
        check_cancel(cancel_event)
        if overwrite and expected is not None and stamp(target.lstat()) != expected:
            raise OSError("覆盖目标在传输时已改变，已保留原件")
        _publish(path, target, overwrite)

    if staged_size is not None:
        info = source.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != staged_size or source.resolve() != source:
            raise OSError("解压临时文件已改变或包含链接")
        try:
            publish(source)
            return
        except OSError as error:
            # A category folder can be a separate mounted filesystem.
            if error.errno != errno.EXDEV:
                raise

    fd, temporary = tempfile.mkstemp(prefix=".tidyfiles-", suffix=".part", dir=target.parent)
    os.close(fd)
    partial = Path(temporary)
    try:
        shutil.copy2(source, partial)
        if digest:
            verify_hash(partial, digest, cancel_event)
        publish(partial)
    except BaseException:
        try:
            partial.unlink()
        except OSError:
            pass
        raise


def _friendly_error(error: BaseException) -> str:
    if isinstance(error, PermissionError):
        return "权限不足，无法访问文件"
    if isinstance(error, FileNotFoundError):
        return "文件或文件夹不存在"
    if isinstance(error, IsADirectoryError):
        return str(error)
    text = str(error).strip()
    return text or error.__class__.__name__


__all__ = [
    "ConflictPolicy",
    "ExecutionResult",
    "FileEntry",
    "FileOutcome",
    "Operation",
    "Organizer",
    "OrganizerError",
    "Plan",
    "PlannedFile",
    "ProgressEvent",
    "ScanIssue",
    "ScanResult",
]
