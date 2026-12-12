# SPDX-License-Identifier: GPL-3.0-or-later
"""Inspect archives and stage selected regular files for publication."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path, PureWindowsPath

from .categories import Category, category_for


TOOL_LABELS = {"auto": "自动选择", "builtin": "仅内置", "bsdtar": "bsdtar + 7-Zip"}
_TAR = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar", ".tgz", ".tbz2", ".txz")
_CHUNK = 1024 * 1024
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ArchiveError(OSError):
    pass


class TransferCancelled(Exception):
    pass


def check_cancel(event: threading.Event | None) -> None:
    if event is not None and event.is_set():
        raise TransferCancelled


@lru_cache(maxsize=1)
def find_bsdtar() -> str | None:
    for name in ("bsdtar", "tar"):
        path = shutil.which(name)
        if path:
            try:
                probe = subprocess.run(
                    [path, "--version"], stdin=subprocess.DEVNULL, capture_output=True, timeout=3,
                    creationflags=_HIDDEN, check=True,
                )
                if probe.stdout.lower().startswith(b"bsdtar "):
                    return path
            except (OSError, subprocess.SubprocessError):
                continue
    return None


@dataclass(frozen=True, slots=True)
class Member:
    path: Path
    size: int
    category: Category


@dataclass(frozen=True, slots=True)
class ArchiveAction:
    backend: str
    error: str = ""
    verifier: str = ""
    members: tuple[Member, ...] = ()
    empty_dirs: int = 0


@lru_cache(maxsize=8)
def find_7zip(custom: str = "") -> tuple[str, frozenset[str]]:
    """Return a detected 7-Zip CLI and the decoders advertised by this build."""
    candidates = [custom] if custom else [shutil.which(name) for name in ("7z", "7zz")]
    if not custom and os.name == "nt":
        candidates.append(str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "7-Zip/7z.exe"))
    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        candidate = str(Path(candidate).resolve())
        try:
            info = subprocess.run([candidate, "i"], stdin=subprocess.DEVNULL, capture_output=True, check=True,
                                  creationflags=_HIDDEN, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        formats = re.findall(rb"\s(7z|Rar5?)\s+(?:7z|rar)\s", info.stdout)
        if formats:
            return candidate, frozenset(fmt.decode().lower() for fmt in formats)
    return "", frozenset()


def plan_archive(source: Path, tool: str, verifier: str = "") -> ArchiveAction:
    name = source.name.lower()
    suffix = next((ext for ext in (*_TAR, ".zip", ".7z", ".rar") if name.endswith(ext)), "")
    if not suffix:
        return ArchiveAction("", f"不支持解压 {source.suffix} 格式")
    if suffix in _TAR or suffix == ".zip":
        if tool != "bsdtar":
            return ArchiveAction("ZIP" if suffix == ".zip" else "TAR")
        return ArchiveAction("", "请选择内置工具或自动选择")
    if tool == "builtin":
        return ArchiveAction("", f"{suffix} 需要 bsdtar")
    if not find_bsdtar():
        return ArchiveAction("", f"{suffix} 需要 bsdtar，本机未找到该工具")
    verifier, formats = find_7zip(verifier)
    if not verifier:
        return ArchiveAction("", "需要 7-Zip 校验原包，请选择 7z 或 7zz 程序")
    fmt = suffix[1:]
    if fmt == "rar":
        try:
            with source.open("rb") as archive:
                if archive.read(8) == b"Rar!\x1a\x07\x01\0":
                    fmt = "rar5"
        except OSError as error:
            return ArchiveAction("", str(error))
    if fmt not in formats:
        return ArchiveAction("", f"所选 7-Zip 缺少 {fmt.upper()} 解码器")
    return ArchiveAction("bsdtar + 7-Zip", verifier=verifier)


def _member_path(root: Path, name: str, directory: bool) -> Path:
    # Use the same portable rules on every OS, including Windows drive, UNC,
    # device, alternate-stream and trailing-dot interpretations.
    path = PureWindowsPath(name)
    if path.anchor or len(path.parts) > 128 or (not path.parts and not directory):
        raise ArchiveError(f"不安全的包内路径：{name!r}")
    for part in path.parts:
        if (part == ".." or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                or any(char in '<>:"|?*' or ord(char) < 32 for char in part)):
            raise ArchiveError(f"不安全的包内路径：{name!r}")
    return root.joinpath(*path.parts)


def _write_file(stream, target: Path, size: int, event: threading.Event | None) -> None:
    parent = target.parent
    if not parent.is_dir():
        parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as output:
        written = 0
        while True:
            check_cancel(event)
            data = stream.read(_CHUNK)
            if not data:
                break
            written += output.write(data)
        if written != size:
            raise ArchiveError("包内文件长度不符")


class _Inventory:
    def __init__(self):
        self.files: dict[Path, int] = {}
        self.directories: set[Path] = set()
        self.parents: set[Path] = set()

    def add(self, name: str, size: int, directory: bool) -> Path:
        path = _member_path(Path(), name, directory)
        if size < 0 or directory and size:
            raise ArchiveError(f"包内成员大小无效：{name}")
        if path in self.files or (not directory and path in self.directories):
            raise ArchiveError(f"包内路径重复或冲突：{name}")
        for parent in path.parents:
            if parent in self.parents:
                # This directory and all its ancestors are already recorded.
                break
            if parent in self.files:
                raise ArchiveError(f"包内文件与目录冲突：{name}")
            self.directories.add(parent)
            self.parents.add(parent)
        if directory:
            self.directories.add(path)
        else:
            self.files[path] = size
        return path

    def manifest(self) -> tuple[tuple[Member, ...], int]:
        files = tuple(Member(path, size, category_for(path)) for path, size in self.files.items())
        return files, len(self.directories - self.parents - {Path()})


def _read_builtin(source, backend, stage=None, selected=(), event=None):
    inventory = _Inventory()
    if backend == "ZIP":
        with zipfile.ZipFile(source) as archive:
            for info in archive.infolist():
                check_cancel(event)
                directory = info.is_dir()
                kind = stat.S_IFMT(info.external_attr >> 16)
                if (kind not in {0, stat.S_IFDIR if directory else stat.S_IFREG}
                        or info.external_attr & 0x400 or directory and info.file_size):
                    raise ArchiveError(f"包内含链接或特殊文件：{info.filename}")
                path = inventory.add(info.orig_filename, info.file_size, directory)
                if not directory and path in selected:
                    with archive.open(info) as stream:
                        _write_file(stream, stage / path, info.file_size, event)
    else:
        with tarfile.open(source, "r:*") as archive:
            _read_tar_entries(archive, inventory, stage, selected, event)
            archive.fileobj.seek(archive.offset)
            if archive.fileobj.read(1024) != bytes(1024):
                raise ArchiveError("TAR 结束标记缺失或包已损坏")
            while block := archive.fileobj.read(_CHUNK):
                check_cancel(event)
                if block.strip(b"\0"):
                    raise ArchiveError("TAR 结束标记后还有数据")
    return inventory.manifest()


def _read_tar_entries(archive, inventory, stage, selected, event):
    for info in archive:
        check_cancel(event)
        if not (info.isdir() and info.size == 0 or info.type in (tarfile.REGTYPE, tarfile.AREGTYPE)):
            raise ArchiveError(f"包内含链接或特殊文件：{info.name}")
        path = inventory.add(info.name, info.size, info.isdir())
        if not info.isdir() and path in selected:
            with archive.extractfile(info) as stream:
                _write_file(stream, stage / path, info.size, event)


def _list_external(source: Path, verifier: str, event: threading.Event | None):
    command = [verifier, "l", "-slt", "-ba", "-sccUTF-8", "--", str(source)]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, creationflags=_HIDDEN) as process:
        try:
            while True:
                check_cancel(event)
                try:
                    data, errors = process.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
    if process.returncode or errors.strip():
        raise ArchiveError("7-Zip 无法读取清单，压缩包可能损坏或加密")
    inventory = _Inventory()
    listing = data.decode("utf-8-sig").replace("\r\r\n", "\n").replace("\r\n", "\n")
    for record in listing.strip("\n").split("\n\n"):
        if not record:
            continue
        fields = {}
        for line in record.split("\n"):
            key, separator, value = line.partition(" = ")
            if not separator or key in fields:
                raise ArchiveError("7-Zip 清单含无法识别的成员名称或字段")
            fields[key] = value
        attributes = fields.get("Attributes", "")
        modes = [part[0] for part in attributes.split() if len(part) >= 10]
        directory = fields.get("Folder") == "+" or attributes.startswith("D") or "d" in modes
        if any(fields.get(key) for key in ("Symbolic Link", "Hard Link", "Copy Link")) or "l" in modes:
            raise ArchiveError("包内含链接")
        inventory.add(fields["Path"], int(fields["Size"]), directory)
    return inventory.manifest()


def inspect_archive(source: Path, tool: str, verifier: str = "", event=None) -> ArchiveAction:
    action = plan_archive(source, tool, verifier)
    if action.error:
        return action
    try:
        if action.verifier:
            members, empty_dirs = _list_external(source, action.verifier, event)
        else:
            members, empty_dirs = _read_builtin(source, action.backend, event=event)
        return replace(action, members=members, empty_dirs=empty_dirs)
    except TransferCancelled:
        raise
    except Exception as error:
        return replace(action, error=f"无法读取清单：{error}")


def _run_tool(command, output, errors, event) -> None:
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                          stderr=errors, creationflags=_HIDDEN) as process:
        try:
            while True:
                check_cancel(event)
                try:
                    process.wait(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
    errors.seek(0)
    detail = errors.read(1024).decode(errors="replace").strip()
    if process.returncode or detail:
        raise ArchiveError(f"{Path(command[0]).name} 读取或校验失败：{detail or process.returncode}")


def _stage_external(source, stage, verifier, selected, event):
    tool = find_bsdtar()
    if not tool:
        raise ArchiveError("未找到 bsdtar")
    with source.open("rb") as input_file:
        header = input_file.read(8)
    signature = b"7z\xbc\xaf\x27\x1c" if source.suffix.lower() == ".7z" else b"Rar!\x1a\x07"
    if not header.startswith(signature):
        raise ArchiveError("压缩包格式与扩展名不符")
    # Some bsdtar readers emit damaged stored members without reporting their
    # CRC mismatch. Test the original archive before conversion and publication.
    with tempfile.TemporaryFile(dir=stage.parent) as errors:
        _run_tool([verifier, "t", "-bd", "--", str(source)], subprocess.DEVNULL, errors, event)
        command = [tool, "-cPf", "-", "--format", "pax", "@" + str(source)]
        inventory = _Inventory()
        # Stream the converted TAR. Unselected payloads never become files,
        # even temporarily. The external reader never gets an output pathname.
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=errors, creationflags=_HIDDEN) as process:
            try:
                with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
                    _read_tar_entries(archive, inventory, stage, selected, event)
                while process.stdout.read(_CHUNK):
                    check_cancel(event)
                process.wait()
            finally:
                if process.poll() is None:
                    process.kill()
        errors.seek(0)
        detail = errors.read(1024).decode(errors="replace").strip()
        if process.returncode or detail:
            raise ArchiveError(f"bsdtar 无法完整读取此压缩包：{detail or process.returncode}")
    return inventory.manifest()


def extract_archive(source: Path, stage: Path, action: ArchiveAction, selected: set[Path], event) -> None:
    """Stage selected payloads. Reconcile the entire manifest before publication."""
    try:
        if action.verifier:
            members, empty_dirs = _stage_external(source, stage, action.verifier, selected, event)
        else:
            members, empty_dirs = _read_builtin(source, action.backend, stage, selected, event)
        if empty_dirs != action.empty_dirs or (members != action.members and set(members) != set(action.members)):
            raise ArchiveError("包内清单已改变，请重新扫描")
    except TransferCancelled:
        raise
    except Exception as error:
        raise ArchiveError(f"{action.backend} 解压失败：{error}") from error
