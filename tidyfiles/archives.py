# SPDX-License-Identifier: GPL-3.0-or-later
"""Plan archive transfers and publish each completed tree as a single directory."""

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
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PureWindowsPath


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
                    [path, "--version"], capture_output=True, timeout=3,
                    creationflags=_HIDDEN, check=True,
                )
                if probe.stdout.lower().startswith(b"bsdtar "):
                    return path
            except (OSError, subprocess.SubprocessError):
                continue
    return None


@dataclass(frozen=True, slots=True)
class ArchiveAction:
    folder: str
    backend: str
    error: str = ""
    verifier: str = ""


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
            info = subprocess.run([candidate, "i"], capture_output=True, check=True,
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
    folder = source.name[:-len(suffix)] if suffix else source.stem
    if not folder or folder.endswith((" ", ".")) or PureWindowsPath(folder).is_reserved():
        folder = source.name + ".files"
    if not suffix:
        return ArchiveAction(folder, "", f"不支持解压 {source.suffix} 格式")
    if suffix in _TAR or suffix == ".zip":
        if tool != "bsdtar":
            return ArchiveAction(folder, "ZIP" if suffix == ".zip" else "TAR")
        return ArchiveAction(folder, "", "请选择内置工具或自动选择")
    if tool == "builtin":
        return ArchiveAction(folder, "", f"{suffix} 需要 bsdtar")
    if not find_bsdtar():
        return ArchiveAction(folder, "", f"{suffix} 需要 bsdtar，本机未找到该工具")
    verifier, formats = find_7zip(verifier)
    if not verifier:
        return ArchiveAction(folder, "", "需要 7-Zip 校验原包，请选择 7z 或 7zz 程序")
    fmt = suffix[1:]
    if fmt == "rar":
        try:
            with source.open("rb") as archive:
                if archive.read(8) == b"Rar!\x1a\x07\x01\0":
                    fmt = "rar5"
        except OSError as error:
            return ArchiveAction(folder, "", str(error))
    if fmt not in formats:
        return ArchiveAction(folder, "", f"所选 7-Zip 缺少 {fmt.upper()} 解码器")
    return ArchiveAction(folder, "bsdtar + 7-Zip", verifier=verifier)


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
    target.parent.mkdir(parents=True, exist_ok=True)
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


def _unzip(source: Path, root: Path, event: threading.Event | None) -> None:
    with zipfile.ZipFile(source) as archive:
        for info in archive.infolist():
            check_cancel(event)
            directory = info.is_dir()
            kind = stat.S_IFMT(info.external_attr >> 16)
            if (kind not in {0, stat.S_IFDIR if directory else stat.S_IFREG}
                    or info.external_attr & 0x400 or directory and info.file_size):
                raise ArchiveError(f"包内含链接或特殊文件：{info.filename}")
            target = _member_path(root, info.orig_filename, directory)
            with archive.open(info) as stream:
                if directory:
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    _write_file(stream, target, info.file_size, event)


def _untar(source: Path, root: Path, event: threading.Event | None) -> None:
    with tarfile.open(source, "r:*") as archive:
        for info in archive:
            check_cancel(event)
            target = _member_path(root, info.name, info.isdir())
            if info.isdir() and info.size == 0:
                target.mkdir(parents=True, exist_ok=True)
            elif info.type in (tarfile.REGTYPE, tarfile.AREGTYPE):
                with archive.extractfile(info) as stream:
                    _write_file(stream, target, info.size, event)
            else:
                raise ArchiveError(f"包内含链接或特殊文件：{info.name}")
        # tarfile stops at the first bad/zero header and may never read a
        # compressed stream's checksum. Verify the terminator and drain padding.
        archive.fileobj.seek(archive.offset)
        if archive.fileobj.read(1024) != bytes(1024):
            raise ArchiveError("TAR 结束标记缺失或包已损坏")
        while block := archive.fileobj.read(_CHUNK):
            check_cancel(event)
            if block.strip(b"\0"):
                raise ArchiveError("TAR 结束标记后还有数据")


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


def _convert_bsdtar(source: Path, spool: Path, verifier: str, event: threading.Event | None) -> None:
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
    with spool.open("xb") as output, tempfile.TemporaryFile(dir=spool.parent) as errors:
        _run_tool([verifier, "t", "-bd", "--", str(source)], subprocess.DEVNULL, errors, event)
        # The external reader writes TAR bytes only. All member paths are
        # subsequently validated by the same code as the built-in TAR reader.
        _run_tool([tool, "-cPf", "-", "--format", "pax", "@" + str(source)], output, errors, event)


def extract_archive(source: Path, target: Path, action: ArchiveAction, event: threading.Event | None) -> None:
    if action.error:
        raise ArchiveError(action.error)
    with tempfile.TemporaryDirectory(prefix=".tidyfiles-", dir=target.parent) as workspace:
        stage = Path(workspace) / "files"
        stage.mkdir()
        try:
            if action.backend == "ZIP":
                _unzip(source, stage, event)
            else:
                if action.verifier:
                    spool = Path(workspace) / "contents.tar"
                    _convert_bsdtar(source, spool, action.verifier, event)
                    source = spool
                _untar(source, stage, event)
        except TransferCancelled:
            raise
        except Exception as error:
            # Codec and parser exceptions vary by format and Python version.
            raise ArchiveError(f"{action.backend} 解压失败：{error}") from error
        check_cancel(event)
        if os.path.lexists(target):
            raise ArchiveError(f"解压目标已存在：{target.name}")
        stage.rename(target)
