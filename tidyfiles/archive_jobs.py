# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only archive operations and atomic ZIP creation for both entry points."""
from __future__ import annotations

import hashlib
import os
import tempfile
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path

from .archives import ArchiveAction, _Inventory, check_cancel, is_junk
from .organizer import FileEntry, OrganizerError, ScanIssue, _Targets, _check_directory, _publish
from .paths import reservation_key, resolve_path
from .rules import subpath

MODES = {"per_folder": "各子文件夹单独压缩", "per_source": "每个源文件夹一包", "merged": "合并压缩"}


@dataclass(frozen=True, slots=True)
class ArchiveJob:
    source: Path
    target: Path | None
    status: str
    error: str = ""
    archive: ArchiveAction | None = None
    files: tuple[tuple[Path, FileEntry | None], ...] = ()

    @property
    def count(self):
        return len(self.archive.members) if self.archive else sum(e is not None for _, e in self.files)

    @property
    def size(self):
        if self.archive:
            return sum(member.size for member in self.archive.members)
        return sum(e.size for _, e in self.files if e)


@dataclass(frozen=True, slots=True)
class Batch:
    jobs: tuple[ArchiveJob, ...]
    issues: tuple[ScanIssue, ...]
    scanned: int
    destination: Path | None = None

    def fingerprint(self, task, cancel):
        digest = hashlib.sha256(task)
        for job in self.jobs:
            check_cancel(cancel)
            digest.update(repr((str(job.source), str(job.target), job.status, job.error)).encode())
            if job.archive:
                info = job.source.lstat()
                digest.update(repr((info.st_size, info.st_mtime_ns)).encode())
            for name, entry in job.files:
                check_cancel(cancel)
                digest.update(repr((str(name), str(entry.source) if entry else None,
                                    entry and entry.size, entry and entry.mtime_ns)).encode())
        return digest.hexdigest()


def prepare(engine, options, operation, cancel, *, verify=False, password=None,
            mode="per_folder", name="合并.zip", reserved=()):
    roots = tuple(dict.fromkeys(resolve_path(path) for path in (options.source, *options.extra_sources)))
    destination = resolve_path(options.destination) if options.destination else None
    if destination:
        if any(destination == root or destination in root.parents for root in roots):
            raise OrganizerError("输出文件夹不能与源文件夹相同，也不能包含源文件夹")
        _check_directory(destination)
    excluded = tuple(path for path in (destination, options.config_path) if path)
    packing = operation == "compress"
    if packing:
        if not destination or mode not in MODES:
            raise OrganizerError("请指定压缩方式和输出文件夹")
        if mode == "merged" and (len(subpath(name).parts) != 1 or not name.lower().endswith(".zip")
                                 or len(name) <= 4):
            raise OrganizerError("合并包名称应为单个 ZIP 文件名")
        if any(parent in roots for root in roots for parent in root.parents):
            raise OrganizerError("压缩时请选择互不包含的源文件夹")
    scan = engine.scan_many(roots, recursive=options.recursive, exclude=excluded, extract=not packing,
                            archive_tool=options.tool, seven_zip=options.seven_zip,
                            archives=options.archives, verify=verify, cancel_event=cancel, password=password)
    check_cancel(cancel)
    if not packing:
        jobs = tuple(ArchiveJob(source, None, "failed" if action.error else "verified" if verify else "listed",
                                action.error, action) for source, action in scan.archives.items())
        return Batch(jobs, scan.issues, len(scan.files))
    # Don't publish partial backups when enumeration failed.
    if scan.issues:
        return Batch((), scan.issues, len(scan.files), destination)
    groups = _groups(scan, roots, destination, mode, options.archives.ignore_junk, cancel)
    targets = _Targets((*scan.protected_sources, *excluded, *reserved))
    jobs = []
    for source, members in groups.items():
        check_cancel(cancel)
        filename = name if mode == "merged" else (source.name or "文件") + ".zip"
        target, resolution = targets.choose_path(destination / filename, options.conflict, cancel)
        if resolution == "overwrite":
            raise OrganizerError("压缩仅支持保留两者或略过同名包")
        if resolution != "skip":
            targets.reserve(target)
        inventory = _Inventory()
        for path, entry in members:
            check_cancel(cancel)
            if inventory.add(path.as_posix(), entry.size if entry else 0, entry is None) != path:
                raise OrganizerError(f"压缩路径不可移植：{path}")
        jobs.append(ArchiveJob(source, target, "compress" if resolution == "normal" else resolution,
                               files=tuple(members)))
    return Batch(tuple(jobs), (), len(scan.files), destination)


def _groups(scan, roots, destination, mode, ignore_junk, cancel):
    groups = {}
    aliases, used = {}, set()
    for root in roots:
        base = root.name or "文件"
        alias = base
        number = 0
        while reservation_key(alias) in used:
            number += 1
            alias = f"{base} ({number})"
        aliases[root] = alias
        used.add(reservation_key(alias))

    def add(path, entry, root):
        check_cancel(cancel)
        relative = path.relative_to(root)
        if ignore_junk and is_junk(relative):
            return
        if mode == "per_folder":
            if not relative.parts or len(relative.parts) == 1 and entry:
                return
            group = root / relative.parts[0]
            relative = path.relative_to(group)
        elif mode == "per_source":
            group = root
        else:
            group = roots[0]
            if len(roots) > 1:
                relative = Path(aliases[root]) / relative
        members = groups.setdefault(group, [])
        if relative.parts:
            members.append((relative, entry))

    root_set = set(roots)
    for folder in scan.directories:
        if folder in destination.parents and folder not in root_set:
            continue
        root = folder if folder in root_set else next(p for p in folder.parents if p in root_set)
        add(folder, None, root)
    for entry in scan.files:
        root = next(parent for parent in entry.source.parents if parent in root_set)
        add(entry.source, entry, root)
    return groups


def _pack(job, cancel):
    target = job.target
    if not _check_directory(target.parent):
        target.parent.mkdir(parents=True, exist_ok=True)
    _check_directory(target.parent)
    with tempfile.TemporaryDirectory(prefix=".tidyfiles-", dir=target.parent) as workspace:
        partial = Path(workspace) / "archive.zip"
        with zipfile.ZipFile(partial, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for path, entry in job.files:
                check_cancel(cancel)
                if entry is None:
                    archive.writestr(path.as_posix() + "/", b"")
                    continue
                source = entry.source
                before = source.lstat()
                entry.check_stat(before)
                if source.resolve() != source:
                    raise OSError("源文件路径包含链接")
                with source.open("rb") as src, archive.open(path.as_posix(), "w", force_zip64=True) as dst:
                    if not os.path.samestat(before, os.fstat(src.fileno())):
                        raise OSError("源文件已更换")
                    written = 0
                    while chunk := src.read(1024 * 1024):
                        check_cancel(cancel)
                        written += dst.write(chunk)
                        if written > entry.size:
                            raise OSError("源文件大小已改变")
                after = source.lstat()
                entry.check_stat(after)
                if written != entry.size or not os.path.samestat(before, after):
                    raise OSError("源文件已更换")
        check_cancel(cancel)
        _check_directory(target.parent)
        _publish(partial, target, overwrite=False)


def compress(batch, cancel, progress=None, receipt=None):
    results = []
    for job in batch.jobs:
        check_cancel(cancel)
        if job.status in {"compress", "renamed"}:
            try:
                _pack(job, cancel)
                job = replace(job, status="compressed")
            except (OSError, RuntimeError, zipfile.LargeZipFile) as error:
                job = replace(job, status="failed", error=str(error))
        results.append(job)
        if receipt:
            receipt.append("source", source=str(job.source), target=str(job.target),
                           status=job.status, message=job.error)
        if progress:
            progress("transfer", done=len(results), total=len(batch.jobs), status=job.status)
    return replace(batch, jobs=tuple(results))
