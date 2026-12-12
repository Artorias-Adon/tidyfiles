# SPDX-License-Identifier: GPL-3.0-or-later
"""Inspect archives and stage selected regular files for publication."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import zipfile
import zlib
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path, PureWindowsPath

from .categories import Category, category_for
from .paths import reservation_key


TOOL_LABELS = {"auto": "自动选择", "builtin": "仅内置", "bsdtar": "bsdtar + 7-Zip"}
_TAR = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar", ".tgz", ".tbz2", ".txz")
_FORMATS = (*_TAR, ".zip", ".7z", ".rar")
_VOLUME = re.compile(r"\.(?:7z\.\d+|zip\.\d+|[rz]\d\d|part\d+\.rar)$", re.I)
MAX_DEPTH = 8
MAX_BYTES = 8 * 1024 ** 3
MAX_MEMBERS = 100_000
MAX_NESTED = 1000
_CHUNK = 1024 * 1024
_LIST_LIMIT = 32 * _CHUNK
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ArchiveError(OSError):
    def __init__(self, message, reason="archive_error"):
        super().__init__(message)
        self.reason = reason


class TransferCancelled(Exception):
    pass


def check_cancel(event: threading.Event | None) -> None:
    if event is not None and event.is_set():
        raise TransferCancelled


def archive_candidate(path):
    return category_for(path).key == "archives" or bool(_VOLUME.search(path.name))


def is_junk(path: Path) -> bool:
    return (path.name.casefold() in {".ds_store", "thumbs.db", "desktop.ini"}
            or path.name.startswith("._") or any(p.casefold() == "__macosx" for p in path.parts))


@dataclass(frozen=True, slots=True)
class ArchiveOptions:
    depth: int = 1
    suffixes: tuple[str, ...] = ()
    members: frozenset[tuple[Path, Path]] | None = None
    ignore_junk: bool = False
    only: bool = False

    def __post_init__(self):
        if type(self.depth) is not int or not 1 <= self.depth <= MAX_DEPTH:
            raise ValueError(f"解压层数应为 1 至 {MAX_DEPTH}")

    def matches(self, source, path):
        return (not self.ignore_junk or not is_junk(path)) and (
            not self.suffixes or path.name.casefold().endswith(self.suffixes)
        ) and (self.members is None or (source, path) in self.members)


@dataclass(slots=True)
class _Budget:
    size: int = 0
    count: int = 0
    nested: int = 0

    def add(self, size):
        self.size += size
        self.count += 1
        if self.size > MAX_BYTES or self.count > MAX_MEMBERS:
            raise ArchiveError("压缩包累计展开量超限（8 GiB 或 10 万项），请拆分压缩包", "limit_exceeded")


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
    original: ArchiveAction | None = None
    children: tuple[tuple[Path, ArchiveAction], ...] = ()
    empty_archives: int = 0
    reason: str = ""


@lru_cache(maxsize=8)
def find_7zip(custom: str = "") -> tuple[str, frozenset[str]]:
    """Return a detected 7-Zip CLI and the decoders advertised by this build."""
    candidates = [custom] if custom else [shutil.which(name) for name in ("7z", "7zz")]
    if not custom and os.name == "nt":
        candidates.append(str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "7-Zip/7z.exe"))
    if not custom and os.name == "posix":
        candidates.extend(f"{base}/{name}" for base in ("/opt/homebrew/bin", "/usr/local/bin")
                          for name in ("7zz", "7z"))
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
    if _VOLUME.search(name):
        return ArchiveAction("", "分卷压缩包无法单独处理，请检查是否缺卷并先合并所有分卷", reason="split_volume")
    suffix = next((ext for ext in _FORMATS if name.endswith(ext)), "")
    if not suffix:
        return ArchiveAction("", f"不支持解压 {source.suffix} 格式", reason="unsupported_format")
    if suffix in _TAR or suffix == ".zip":
        if tool != "bsdtar":
            return ArchiveAction("ZIP" if suffix == ".zip" else "TAR")
        return ArchiveAction("", "请选择内置工具或自动选择", reason="backend_unavailable")
    if tool == "builtin":
        return ArchiveAction("", f"{suffix} 需要 bsdtar", reason="backend_unavailable")
    if not find_bsdtar():
        return ArchiveAction("", f"{suffix} 需要 bsdtar，本机未找到该工具", reason="backend_unavailable")
    verifier, formats = find_7zip(verifier)
    if not verifier:
        return ArchiveAction("", "需要 7-Zip 校验原包，请选择 7z 或 7zz 程序", reason="backend_unavailable")
    fmt = suffix[1:]
    if fmt == "rar":
        try:
            with source.open("rb") as archive:
                if archive.read(8) == b"Rar!\x1a\x07\x01\0":
                    fmt = "rar5"
        except OSError as error:
            return ArchiveAction("", str(error))
    if fmt not in formats:
        return ArchiveAction("", f"所选 7-Zip 缺少 {fmt.upper()} 解码器", reason="backend_unavailable")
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


def _write_file(stream, target: Path | None, size: int, event: threading.Event | None) -> str:
    """With no target, still drain and verify the complete payload."""
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with target.open("xb") if target else open(os.devnull, "wb") as output:
        written = 0
        while True:
            check_cancel(event)
            data = stream.read(_CHUNK)
            if not data:
                break
            if written + len(data) > size:
                raise ArchiveError("包内文件超过声明长度")
            digest.update(data)
            written += output.write(data)
        if written != size:
            raise ArchiveError("包内文件长度不符")
    return digest.hexdigest()


class _Inventory:
    def __init__(self, budget=None):
        self.budget = budget or _Budget()
        self.names = set()
        self.files: dict[Path, int] = {}
        self.directories: set[Path] = set()
        self.parents: set[Path] = set()

    def add(self, name: str, size: int, directory: bool) -> Path:
        path = _member_path(Path(), name, directory)
        if size < 0 or directory and size:
            raise ArchiveError(f"包内成员大小无效：{name}")
        self.budget.add(size)
        if not directory:
            key = reservation_key(path)
            if key in self.names:
                raise ArchiveError(f"包内路径重复或冲突：{name}")
            self.names.add(key)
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


def _read_builtin(source, backend, stage=None, selected=(), event=None, password=None,
                  verify=False, budget=None, digests=None):
    inventory = _Inventory(budget)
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
                encrypted = bool(info.flag_bits & 1)
                if info.volume:
                    raise ArchiveError("ZIP 分卷不完整，请检查缺卷并先合并", "split_volume")
                if info.compress_type == 99 or info.flag_bits & 0x40:
                    raise ArchiveError("不支持 AES 或强加密 ZIP，内置工具仅支持传统 ZipCrypto", "unsupported_encryption")
                if encrypted and not password:
                    raise ArchiveError("ZIP 已加密，请提供已知密码（ZipCrypto）", "password_required")
                if not directory and (path in selected or verify or encrypted):
                    try:
                        with archive.open(info, pwd=password if encrypted else None) as stream:
                            if verify or path in selected:
                                target = stage / path if path in selected else None
                                digest = _write_file(stream, target, info.file_size, event)
                                if digests is not None and target is not None:
                                    digests[target] = digest
                    except (RuntimeError, zipfile.BadZipFile, zlib.error):
                        if encrypted:
                            raise ArchiveError("ZIP 密码错误或加密数据损坏", "decryption_failed") from None
                        raise
    else:
        with tarfile.open(source, "r:*") as archive:
            _read_tar_entries(archive, inventory, stage, selected, event, verify, digests)
            archive.fileobj.seek(archive.offset)
            if archive.fileobj.read(1024) != bytes(1024):
                raise ArchiveError("TAR 结束标记缺失或包已损坏", "damaged_archive")
            padding = 0
            while block := archive.fileobj.read(_CHUNK):
                check_cancel(event)
                padding += len(block)
                if padding > 16 * _CHUNK:
                    raise ArchiveError("TAR 结束填充超限")
                if block.strip(b"\0"):
                    raise ArchiveError("TAR 结束标记后还有数据")
    return inventory.manifest()


def _read_tar_entries(archive, inventory, stage, selected, event, verify=False, digests=None):
    for info in archive:
        check_cancel(event)
        if not (info.isdir() and info.size == 0 or info.type in (tarfile.REGTYPE, tarfile.AREGTYPE)):
            raise ArchiveError(f"包内含链接或特殊文件：{info.name}")
        path = inventory.add(info.name, info.size, info.isdir())
        if not info.isdir() and (verify or path in selected):
            with archive.extractfile(info) as stream:
                target = stage / path if path in selected else None
                digest = _write_file(stream, target, info.size, event)
                if digests is not None and target is not None:
                    digests[target] = digest


def _external_error(detail):
    message = detail.lower()
    if b"volume" in message or b"unexpected end" in message:
        return ArchiveError("分卷缺失或压缩包被截断，请核对所有分卷", "split_volume")
    if b"password" in message or b"encrypt" in message:
        return ArchiveError("压缩包已加密，外部工具模式不支持密码输入", "unsupported_encryption")
    return ArchiveError("7-Zip 校验失败，压缩包损坏或格式不受支持", "damaged_archive")


def _list_external(source: Path, verifier: str, event: threading.Event | None, budget=None):
    _check_signature(source)
    command = [verifier, "l", "-slt", "-ba", "-sccUTF-8", "--", str(source)]
    with tempfile.TemporaryFile() as listing, tempfile.TemporaryFile() as errors:
        _run_tool(command, listing, errors, event)
        listing.seek(0)
        data = listing.read(_LIST_LIMIT + 1)
        if len(data) > _LIST_LIMIT:
            raise ArchiveError("7-Zip 清单超过 32 MiB 限制")
    inventory = _Inventory(budget)
    listing = data.decode("utf-8-sig").replace("\r\r\n", "\n").replace("\r\n", "\n")
    for record in listing.strip("\n").split("\n\n"):
        check_cancel(event)
        if not record:
            continue
        fields = {}
        for line in record.split("\n"):
            key, separator, value = line.partition(" = ")
            if not separator or key in fields:
                raise ArchiveError("7-Zip 清单含无法识别的成员名称或字段")
            fields[key] = value
        if fields.get("Encrypted") == "+":
            raise ArchiveError("压缩包已加密，外部工具模式不支持密码输入", "unsupported_encryption")
        attributes = fields.get("Attributes", "")
        modes = [part[0] for part in attributes.split() if len(part) >= 10]
        directory = fields.get("Folder") == "+" or attributes.startswith("D") or "d" in modes
        if any(fields.get(key) for key in ("Symbolic Link", "Hard Link", "Copy Link")) or "l" in modes:
            raise ArchiveError("包内含链接")
        inventory.add(fields["Path"], int(fields["Size"]), directory)
    return inventory.manifest()


def _diagnosis(error):
    if isinstance(error, zipfile.BadZipFile) and "multi" in str(error).lower():
        return ArchiveError("ZIP 缺卷或分卷格式，请先合并分卷", "split_volume")
    if isinstance(error, zipfile.BadZipFile) and "File is not a zip file" in str(error):
        return ArchiveError("ZIP 已损坏、被截断或格式不符", "damaged_archive")
    if isinstance(error, (zipfile.BadZipFile, tarfile.TarError, EOFError, zlib.error)):
        return ArchiveError(f"压缩包损坏或被截断（{str(error)[:150]}）", "damaged_archive")
    return error if isinstance(error, ArchiveError) else ArchiveError(str(error) or type(error).__name__)


def inspect_archive(source: Path, tool: str, verifier: str = "", event=None,
                    depth=1, password=None, verify=False, ignore_junk=False, budget=None) -> ArchiveAction:
    """List leaves under virtual member paths. Only nested containers need temporary storage."""
    if not 1 <= depth <= MAX_DEPTH:
        raise ValueError("解压层数超限")
    budget = budget or _Budget()
    check_cancel(event)
    action = plan_archive(source, tool, verifier)
    if action.error:
        return action
    try:
        if action.verifier:
            members, empty_dirs = _list_external(source, action.verifier, event, budget)
            if verify:
                with tempfile.TemporaryFile() as errors:
                    _run_tool([action.verifier, "t", "-bd", "--", str(source)],
                              subprocess.DEVNULL, errors, event)
        else:
            members, empty_dirs = _read_builtin(source, action.backend, event=event, password=password,
                                               verify=verify, budget=budget)
        original = replace(action, members=members, empty_dirs=empty_dirs)
        nested = {m.path for m in members if depth > 1 and not (ignore_junk and is_junk(m.path)) and (
            m.path.name.casefold().endswith(_FORMATS) or _VOLUME.search(m.path.name))}
        if not nested:
            return original
        budget.nested += len(nested)
        if budget.nested > MAX_NESTED:
            raise ArchiveError("嵌套压缩包超过数量上限", "limit_exceeded")
        leaves, children = [], []
        empty_archives = 0
        with tempfile.TemporaryDirectory(prefix="tidyfiles-inspect-") as folder:
            stage = Path(folder)
            extract_archive(source, stage, original, nested, event, password)
            for member in members:
                check_cancel(event)
                if member.path not in nested:
                    leaves.append(member)
                    continue
                child = inspect_archive(stage / member.path, tool, verifier, event, depth - 1,
                                        password, verify, ignore_junk, budget)
                if child.error:
                    raise ArchiveError(f"{member.path} › {child.error}", child.reason)
                children.append((member.path, child))
                empty_dirs += child.empty_dirs
                empty_archives += child.empty_archives + int(not child.members)
                for leaf in child.members:
                    check_cancel(event)
                    path = member.path / leaf.path
                    if len(path.parts) > 128:
                        raise ArchiveError("嵌套路径超过 128 层")
                    leaves.append(replace(leaf, path=path))
        return replace(action, original=original, children=tuple(children), members=tuple(leaves),
                       empty_dirs=empty_dirs, empty_archives=empty_archives)
    except TransferCancelled:
        raise
    except Exception as error:
        diagnosis = _diagnosis(error)
        return replace(action, error=("检测失败：" if verify else "无法读取清单：") + str(diagnosis),
                       reason=diagnosis.reason)


def _run_tool(command, output, errors, event) -> None:
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                          stderr=errors, creationflags=_HIDDEN) as process:
        try:
            while True:
                check_cancel(event)
                if output != subprocess.DEVNULL and os.fstat(output.fileno()).st_size > _LIST_LIMIT:
                    raise ArchiveError("7-Zip 清单超过 32 MiB 限制")
                try:
                    process.wait(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
    errors.seek(0)
    detail = errors.read(1024).strip()
    if process.returncode or detail:
        if output != subprocess.DEVNULL:
            output.seek(0)
            detail += output.read(1024)
        raise _external_error(detail)


def _stop_on_cancel(process, event, finished):
    # A blocking read on bsdtar's stdout may not reach the next chunk check.
    while not finished.wait(.1):
        if event.is_set():
            if process.poll() is None:
                process.kill()
            return


def _check_signature(source):
    with source.open("rb") as input_file:
        header = input_file.read(8)
    signature = b"7z\xbc\xaf\x27\x1c" if source.suffix.lower() == ".7z" else b"Rar!\x1a\x07"
    if not header.startswith(signature):
        raise ArchiveError("压缩包损坏或格式与扩展名不符", "damaged_archive")


def _stage_external(source, stage, verifier, selected, event, digests=None):
    tool = find_bsdtar()
    if not tool:
        raise ArchiveError("未找到 bsdtar", "backend_unavailable")
    _check_signature(source)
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
            finished = threading.Event()
            if event is not None:
                watcher = threading.Thread(target=_stop_on_cancel, args=(process, event, finished))
                watcher.start()
            try:
                with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
                    _read_tar_entries(archive, inventory, stage, selected, event, digests=digests)
                while process.stdout.read(_CHUNK):
                    check_cancel(event)
                process.wait()
            finally:
                finished.set()
                if event is not None:
                    watcher.join()
                if process.poll() is None:
                    process.kill()
                check_cancel(event)
        errors.seek(0)
        detail = errors.read(1024).decode(errors="replace").strip()
        if process.returncode or detail:
            raise ArchiveError(f"bsdtar 无法完整读取此压缩包：{detail or process.returncode}")
    return inventory.manifest()


def extract_archive(source: Path, stage: Path, action: ArchiveAction, selected: set[Path],
                    event, password=None, digests=None) -> None:
    """Stage selected payloads. Reconcile the entire manifest before publication."""
    try:
        check_cancel(event)
        original = action.original or action
        direct = selected
        inside = {path: set() for path, _ in action.children}
        if inside:
            direct = set(inside)
            for path in selected:
                check_cancel(event)
                for parent in path.parents:
                    if parent in inside:
                        inside[parent].add(path.relative_to(parent))
                        break
                else:
                    direct.add(path)
        if original.verifier:
            members, empty_dirs = _stage_external(source, stage, original.verifier, direct, event, digests)
        else:
            members, empty_dirs = _read_builtin(source, original.backend, stage, direct, event, password,
                                               digests=digests)
        if empty_dirs != original.empty_dirs or (members != original.members and set(members) != set(original.members)):
            raise ArchiveError("包内清单已改变，请重新扫描")
        for path, child in action.children:
            check_cancel(event)
            # A container becomes a directory only inside this private workspace.
            with tempfile.TemporaryDirectory(dir=stage.parent) as temp:
                container = Path(temp) / path.name
                (stage / path).rename(container)
                (stage / path).mkdir()
                extract_archive(container, stage / path, child, inside[path], event, password, digests)
    except TransferCancelled:
        raise
    except Exception as error:
        diagnosis = _diagnosis(error)
        raise ArchiveError(f"{action.backend} 解压失败：{diagnosis}", diagnosis.reason) from error
