# SPDX-License-Identifier: GPL-3.0-or-later
"""Core scanning, planning and file-moving engine.

The engine is deliberately UI-free: the Tkinter app and the CLI both build on
top of the same tested functions.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import stat
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from itertools import islice
from pathlib import Path
from typing import Callable, Iterable, Iterator

from .archives import (
    TOOL_LABELS, ArchiveAction, Member, TransferCancelled, check_cancel, extract_archive, inspect_archive,
)
from .categories import CATEGORIES, CATEGORY_BY_KEY, Category, category_for
from .paths import reports_dir, resolve_path

_MULTI_SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst")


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


@dataclass(frozen=True, slots=True)
class ScanResult:
    source: Path
    files: tuple[FileEntry, ...]
    issues: tuple[ScanIssue, ...] = ()
    cancelled: bool = False
    archives: dict[Path, ArchiveAction] = field(default_factory=dict)
    archive_options: tuple[str, str] | None = None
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


@dataclass(frozen=True, slots=True)
class PlannedFile:
    entry: FileEntry
    target_dir: Path
    outputs: tuple[PlannedOutput, ...]
    archive: ArchiveAction | None = None

    @property
    def target(self) -> Path:
        return self.target_dir if self.archive else self.target_dir / self.entry.source.name


@dataclass(frozen=True, slots=True)
class Plan:
    source: Path
    destination: Path
    categorized: bool
    selected_categories: frozenset[str]
    files: tuple[PlannedFile, ...]
    protected_sources: frozenset[Path]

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
        targets = _Targets(self.protected_sources)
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
                elif omitted or item.archive.empty_dirs:
                    yield f"  {omitted} 个文件未选，{item.archive.empty_dirs} 个空目录，保留原包"


@dataclass(frozen=True, slots=True)
class MemberOutcome:
    member: Path
    target: Path
    status: str
    message: str = ""


@dataclass(frozen=True, slots=True)
class FileOutcome:
    source: Path
    target: Path
    category: Category
    size: int
    status: str
    message: str = ""
    members: tuple[MemberOutcome, ...] = ()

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

    def scan(
        self,
        source: str | os.PathLike[str],
        *,
        recursive: bool = True,
        exclude: Iterable[str | os.PathLike[str]] = (),
        extract: bool = False,
        archive_tool: str = "auto",
        seven_zip: str = "",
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

        excluded = {resolve_path(item) for item in exclude}
        files: list[FileEntry] = []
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
                if resolved in excluded or resolved != directory:
                    continue
            children = []
            try:
                with os.scandir(directory) as entries:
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
                        elif stat.S_ISREG(info.st_mode):
                            files.append(FileEntry(path, relative / entry.name, info.st_size, category_for(path)))
            except OSError as error:
                if not recursive:
                    raise OrganizerError(f"无法读取源文件夹：{error}") from error
                issues.append(ScanIssue(directory, error.strerror or str(error)))
            for name in reversed(sorted(children, key=str.casefold)):
                pending.append((directory / name, relative / name))

        files.sort(key=lambda item: str(item.relative).casefold())
        archives = {}
        if extract and not cancelled:
            try:
                for entry in files:
                    check_cancel(cancel_event)
                    if entry.category.key == "archives":
                        archives[entry.source] = inspect_archive(entry.source, archive_tool, seven_zip, cancel_event)
            except TransferCancelled:
                cancelled = True
        return ScanResult(source_path, tuple(files), tuple(issues), cancelled, archives,
                          (archive_tool, seven_zip) if extract else None)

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
    ) -> Plan:
        """Plan outputs, reusing any matching archive inventories from the scan."""

        if not str(destination).strip():
            raise OrganizerError("请选择输出文件夹。")
        destination_path = resolve_path(destination)
        if archive_tool not in TOOL_LABELS:
            raise OrganizerError(f"未知的解压工具：{archive_tool}")
        if destination_path == scan.source:
            raise OrganizerError("输出文件夹不能与源文件夹相同，请选择其他位置。")

        if selected_categories is None:
            selected = {category.key for category in CATEGORIES}
        else:
            selected = set(selected_categories)
            unknown = selected - set(CATEGORY_BY_KEY)
            if unknown:
                raise OrganizerError(f"未知的文件类型：{', '.join(sorted(unknown))}")

        directories = {
            category.key: destination_path / category.folder if categorized else destination_path
            for category in CATEGORIES
        }
        planned: list[PlannedFile] = []
        for entry in scan.files:
            if extract and entry.category.key == "archives":
                if scan.archive_options == (archive_tool, seven_zip) and entry.source in scan.archives:
                    archive = scan.archives[entry.source]
                else:
                    archive = inspect_archive(entry.source, archive_tool, seven_zip)
                outputs = []
                for member in archive.members:
                    category = member.category
                    if category.key in selected:
                        directory = directories[category.key]
                        outputs.append(PlannedOutput(member.path, directory / member.path.name, category, member.size))
                planned.append(PlannedFile(entry, destination_path, tuple(outputs), archive))
            elif not (categorized or extract) or entry.category.key in selected:
                directory = directories[entry.category.key]
                output = PlannedOutput(None, directory / entry.source.name, entry.category, entry.size)
                planned.append(PlannedFile(entry, directory, (output,)))

        return Plan(
            source=scan.source,
            destination=destination_path,
            categorized=categorized,
            selected_categories=frozenset(selected),
            files=tuple(planned),
            protected_sources=scan.protected_sources,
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
        reports_directory: str | os.PathLike[str] | None = None,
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
        targets = _Targets(plan.protected_sources)
        cancelled = False

        try:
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
            try:
                before = source.lstat()
                if not stat.S_ISREG(before.st_mode) or source.resolve() != source:
                    raise OSError("源文件已改变或包含链接")
                if item.archive:
                    status, message, complete = _transfer_archive(item, conflict, targets, cancel_event, members)
                else:
                    target, resolution = _transfer_output(item, item.outputs[0], source, conflict, targets, cancel_event)
                    complete = resolution not in {"skip", "in_place"}
                    status = "copied" if complete else "skipped"
                    message = {"skip": "按设置略过同名文件", "in_place": "文件已在目标位置",
                               "renamed": "目标已存在，已自动重命名", "overwrite": "已覆盖同名文件"}.get(resolution, "")

                if operation is Operation.MOVE and complete:
                    check_cancel(cancel_event)
                    after = source.lstat()
                    if (not os.path.samestat(before, after) or before.st_size != after.st_size
                            or before.st_mtime_ns != after.st_mtime_ns or source.resolve() != source):
                        raise OSError("目标已写入，源文件发生变化，已保留原件")
                    check_cancel(cancel_event)
                    try:
                        source.unlink()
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
            outcome = FileOutcome(source, target, category, size, status, message, tuple(members))
            outcomes.append(outcome)
            self._notify(progress, index + 1, total, outcome)
            if cancelled:
                break

        finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
        result = ExecutionResult(
            operation=operation,
            conflict=conflict,
            destination=plan.destination,
            outcomes=tuple(outcomes),
            cancelled=cancelled,
            started_at=started_at,
            finished_at=finished_at,
        )

        if save_report:
            report_path, report_error = self._write_report(
                plan,
                result,
                reports_directory=reports_directory,
            )
            result = ExecutionResult(
                operation=result.operation,
                conflict=result.conflict,
                destination=result.destination,
                outcomes=result.outcomes,
                cancelled=result.cancelled,
                report_path=report_path,
                report_error=report_error,
                started_at=result.started_at,
                finished_at=result.finished_at,
            )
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
            "started_at": result.started_at,
            "finished_at": result.finished_at,
            "source": str(plan.source),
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
                    "message": item.message,
                    "members": [{"member": str(member.member), "target": str(member.target),
                                 "status": member.status, "message": member.message} for member in item.members],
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


def _check_directory(directory: Path) -> bool:
    """Validate the output parent, returning False if it needs creation."""
    try:
        resolved = directory.resolve()
    except RuntimeError as error:
        raise OSError(f"输出目录包含循环链接：{directory}") from error
    if resolved != directory:
        raise OSError(f"输出目录包含链接或已更改：{directory}")
    try:
        info = directory.stat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(f"输出路径已被文件占用：{directory}")
    return True


def _transfer_output(
    item: PlannedFile, output: PlannedOutput, source: Path, conflict: ConflictPolicy,
    targets: _Targets, event: threading.Event | None,
) -> tuple[Path, str]:
    check_cancel(event)
    directory = output.target.parent
    if not _check_directory(directory):
        directory.mkdir(parents=True, exist_ok=True)
        _check_directory(directory)
    target, resolution = targets.choose(item, output, conflict, event)
    if resolution not in {"skip", "in_place"}:
        _atomic_copy(source, target, event, overwrite=resolution == "overwrite",
                     staged_size=output.size if output.member is not None else None)
        targets.reserve(target)
    return target, resolution


def _transfer_archive(
    item: PlannedFile, conflict: ConflictPolicy, targets: _Targets,
    event: threading.Event | None, members: list[MemberOutcome],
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
        extract_archive(item.entry.source, stage, archive, selected, event)
        for output in item.outputs:
            try:
                target, resolution = _transfer_output(item, output, stage / output.member, conflict, targets, event)
            except OSError as error:
                members.append(MemberOutcome(output.member, output.target, "failed", _friendly_error(error)))
                raise OSError(f"{output.member} 写入失败：{_friendly_error(error)}") from error
            status = "skipped" if resolution == "skip" else "extracted"
            members.append(MemberOutcome(output.member, target, status))
        check_cancel(event)
    skipped = sum(member.status == "skipped" for member in members)
    written = len(members) - skipped
    omitted = len(archive.members) - len(members)
    complete = not (skipped or omitted or archive.empty_dirs)
    message = f"{archive.backend} 已提取 {written} 个文件。"
    if not complete:
        message += f" 已保留原包（未选 {omitted}，同名略过 {skipped}，空目录 {archive.empty_dirs}）。"
    return "extracted" if written else "skipped", message, complete


class _Targets:
    """Reservations last for one preview or execution, never across retries."""

    def __init__(self, sources: Iterable[Path]):
        self.reserved: set[str] = set()
        self.next_number: dict[tuple[str, int], int] = {}
        parents: dict[Path, str] = {}
        for source in sources:
            parent = source.parent
            if parent not in parents:
                parents[parent] = os.path.realpath(parent)
            self.reserved.add(os.path.normcase(os.path.join(parents[parent], source.name)))

    def reserve(self, path: Path) -> None:
        # Output parents have already been checked against their real paths.
        self.reserved.add(os.path.normcase(path))

    def choose(
        self, item: PlannedFile, output: PlannedOutput, conflict: ConflictPolicy,
        event: threading.Event | None = None,
    ) -> tuple[Path, str]:
        target = output.target
        key = os.path.normcase(target)
        if (output.member is None and conflict is ConflictPolicy.OVERWRITE and target.exists()
                and item.entry.source.exists() and item.entry.source.samefile(target)):
            return target, "in_place"
        if key not in self.reserved:
            if not os.path.lexists(target):
                return target, "normal"
            if conflict is ConflictPolicy.OVERWRITE and not target.is_dir():
                return target, "overwrite"
        if conflict is ConflictPolicy.SKIP:
            return target, "skip"

        # Jump only over runs of permanent reservations. Disk-only conflicts
        # can disappear, and a failed publication must leave its number free.
        stem, suffix = _split_name(target.name)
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
            if os.path.normcase(candidate) in self.reserved:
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


def _split_name(name: str) -> tuple[str, str]:
    lowered = name.casefold()
    for suffix in _MULTI_SUFFIXES:
        if lowered.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)], name[-len(suffix) :]
    path = Path(name)
    return path.stem, path.suffix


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
    overwrite: bool, staged_size: int | None = None,
) -> None:
    """Publish a verified staged member, or copy ordinary sources beside the target first."""

    if staged_size is not None:
        info = source.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != staged_size or source.resolve() != source:
            raise OSError("解压临时文件已改变或包含链接")
        check_cancel(cancel_event)
        try:
            _publish(source, target, overwrite)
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
        check_cancel(cancel_event)
        _publish(partial, target, overwrite)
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
