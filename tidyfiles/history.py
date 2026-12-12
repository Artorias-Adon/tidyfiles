# SPDX-License-Identifier: GPL-3.0-or-later
"""Private, append-only local receipts. User-facing JSON reports are never replayed."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .archives import TransferCancelled, check_cancel
from .organizer import _atomic_copy, _check_directory, stamp, verify_hash
from .paths import history_dir


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{32}", value):
        raise ValueError("记录编号必须是 32 位小写十六进制字符串")
    return value


def _regular(path):
    if not stat.S_ISREG(path.lstat().st_mode) or path.resolve() != path:
        raise ValueError("执行记录不是本地普通文件")


def _key(directory, create):
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.resolve() != directory:
        raise ValueError("执行记录目录包含链接")
    path = directory / ".key"
    if create:
        try:
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(os.urandom(32))
                f.flush()
                os.fsync(f.fileno())
        except FileExistsError:
            pass
    _regular(path)
    key = path.read_bytes()
    if len(key) != 32:
        raise ValueError("本机执行记录密钥无效")
    return key


def recent():
    directory = history_dir()
    if directory.resolve() != directory:
        return []
    paths = [p for p in directory.glob("*.log") if re.fullmatch("[0-9a-f]{32}", p.stem)]
    return sorted(paths, key=lambda p: p.lstat().st_mtime_ns, reverse=True)


def _lock(file):
    # The OS releases this lock on abrupt exit. Never wait on another process.
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise OSError("该记录正在执行，请稍后重试") from None


@contextmanager
def journal(run_id=None, *, create=False, edit=False):
    directory = history_dir()
    run_id = identifier(uuid.uuid4().hex if run_id is None and create else run_id)
    path = directory / (run_id + ".log")
    key = _key(directory, create)
    if not create:
        _regular(path)
    with path.open("x+b" if create else "r+b" if edit else "rb") as file:
        if create or edit:
            _lock(file)
        record = Record(run_id, file, key)
        if not create:
            record.read(edit)
        yield record


class Record:
    def __init__(self, run_id, file, key):
        self.run_id, self.file, self.key = run_id, file, key
        self.chain = run_id.encode()
        self.header = {}
        self.index = 0
        self.items = {}
        self.members = {}
        self.results = {}
        self.directories = []
        self.undone = set()

    def _apply(self, event):
        kind = event["kind"]
        if kind == "start":
            self.header = event
            for i, job in enumerate(event["jobs"]):
                for row in job["inputs"]:
                    self.items[i, row["source"]] = dict(row, status="pending", index=i)
        elif kind == "plan":
            i = event["index"]
            self.header["jobs"][i]["inputs"] = event["inputs"]
            for row in event["inputs"]:
                self.items[i, row["source"]] = dict(row, status="pending", index=i)
        elif kind == "task":
            self.results[event["index"]] = event
        elif kind == "directory":
            self.directories.append(event)
        else:
            key = event["index"], event["source"]
            if kind == "member":
                self.members.setdefault(key, {})[event["member"]] = event
            elif kind == "undo":
                self.undone.add(key)
            else:
                self.items[key].update(event)

    def read(self, edit):
        for line in iter(self.file.readline, b""):
            if not line.endswith(b"\n"):
                # Only a torn *last* append can be discarded. Never promote it to success.
                if edit:
                    self.file.seek(-len(line), os.SEEK_CUR)
                    self.file.truncate()
                break
            signature, _, body = line[:-1].partition(b" ")
            expected = hmac.digest(self.key, self.chain + body, "sha256").hex().encode()
            if not hmac.compare_digest(signature, expected):
                raise ValueError("本机执行记录签名不匹配，拒绝使用")
            self.chain = signature
            self._apply(json.loads(body))
        if self.header.get("version") != 1:
            raise ValueError("记录不完整或版本不支持")

    def append(self, kind, *, sync=False, **values):
        event = dict(kind=kind, index=self.index, **values)
        body = json.dumps(event, separators=(",", ":")).encode("ascii")
        signature = hmac.digest(self.key, self.chain + body, "sha256").hex().encode()
        self.file.write(signature + b" " + body + b"\n")
        self.file.flush()
        if sync:
            os.fsync(self.file.fileno())
        self.chain = signature
        self._apply(event)

    def start(self, jobs):
        self.append("start", version=1, jobs=jobs, started=datetime.now().astimezone().isoformat(
            timespec="seconds"), sync=True)

    def intent(self, source, target, digest, target_stamp, overwritten):
        self.append("intent", source=str(source), target=str(target), sha256=digest,
                    target_stamp=target_stamp, overwritten=overwritten, status="unconfirmed", sync=True)

    def outcome(self, item):
        self.append("source", source=str(item.source), target=str(item.target), sha256=item.sha256,
                    status=item.status, deleted=item.deleted, written=item.written, message=item.message,
                    overwritten=item.overwritten, target_stamp=item.target_stamp, sync=item.deleted)
        for member in item.members:
            if member.status == "failed":
                self.member(item.source, member)

    def member(self, source, member):
        self.append("member", source=str(source), member=str(member.member), target=str(member.target),
                    status=member.status, sha256=member.sha256, message=member.message)

    def reversible(self, key):
        row = self.items[key]
        return (row["status"] == "moved" and row.get("deleted") and not row["overwritten"]
                and bool(row["sha256"] and row["target_stamp"]) and key not in self.undone)

    def pending(self, index):
        return {source: row for (i, source), row in self.items.items() if i == index and self.retryable(row)}

    @staticmethod
    def retryable(row):
        return row["status"] in {"failed", "pending", "cancelled"} and not (
            row.get("written") and not row.get("archive"))

    def rows(self):
        for key, row in self.items.items():
            yield {k: v for k, v in row.items() if k not in ("outputs", "stamp", "target_stamp", "kind")} | {
                "kind": "source", "undoable": self.reversible(key), "undone": key in self.undone,
                "retryable": self.retryable(row)}
            yield from self.members.get(key, {}).values()
        yield from self.directories

    def summary(self):
        return dict(tasks=len(self.header["jobs"]), sources=len(self.items),
                    completed=sum(r["status"] in {"copied", "moved", "extracted", "compressed", "listed",
                                                   "verified"} for r in self.items.values()),
                    retryable=sum(self.retryable(row) for row in self.items.values()) +
                              sum(not job["inputs"] and self.results.get(i, {}).get("status") != "ok"
                                  for i, job in enumerate(self.header["jobs"])),
                    undoable=sum(self.reversible(k) for k in self.items),
                    undone=len(self.undone), unconfirmed=sum(r["status"] == "unconfirmed" for r in self.items.values()))


def _available(row, cancel):
    original, current = Path(row["source"]), Path(row["target"])
    if os.path.lexists(original):
        return "occupied"
    if original.resolve() != original:
        return "unsafe_path"
    try:
        if (stamp(current.lstat()) != tuple(row["target_stamp"])
                or verify_hash(current, row["sha256"], cancel) != tuple(row["target_stamp"])):
            return "changed"
    except FileNotFoundError:
        return "missing"
    except (OSError, RuntimeError):
        return "changed"
    return "restore"


def _restore(row, cancel):
    original, current = Path(row["source"]), Path(row["target"])
    if _available(row, cancel) != "restore":
        raise OSError("源路径被占用或目标已改变")
    if not _check_directory(original.parent):
        original.parent.mkdir(parents=True, exist_ok=True)
        _check_directory(original.parent)
    # Cross-volume safe, no overwrite, never delete a copy to resolve an ambiguity.
    _atomic_copy(current, original, cancel, overwrite=False, digest=row["sha256"])
    restored = verify_hash(original, row["sha256"], cancel)
    expected = tuple(row["target_stamp"])
    verify_hash(current, row["sha256"], cancel)
    check_cancel(cancel)
    if (stamp(current.lstat()) != expected or current.resolve() != current
            or stamp(original.lstat()) != restored or original.resolve() != original):
        raise OSError("文件已变化，两处均保留")
    current.unlink()


def undo(record, cancel, execute, confirm, progress):
    rows = []
    for key, item in reversed(record.items.items()):
        check_cancel(cancel)
        action = "already_undone" if key in record.undone else "irreversible"
        if record.reversible(key):
            try:
                action = _available(item, cancel)
            except (OSError, RuntimeError):
                action = "unsafe_path"
        rows.append(dict(kind="undo", source=item.get("target"), target=item["source"],
                         index=key[0], action=action, previous=item["status"]))
    for event in record.directories:
        if event["status"] == "removed":
            rows.append(dict(kind="undo", source=None, target=event["source"], index=event["index"],
                             action="irreversible", previous="removed"))
    token = hashlib.sha256(record.chain + json.dumps(rows).encode()).hexdigest()
    if execute and token != confirm:
        raise ValueError("撤销计划已改变，请重新预览")
    cancelled = False
    for n, row in enumerate(rows if execute else (), 1):
        if cancel.is_set():
            cancelled = True
            break
        if row["action"] == "restore":
            record.index = row["index"]
            try:
                _restore(record.items[record.index, row["target"]], cancel)
                record.append("undo", source=row["target"], sync=True)
                row["status"] = "restored"
            except TransferCancelled:
                cancelled = True
                break
            except (OSError, RuntimeError) as exc:
                row.update(status="failed", message=str(exc))
        progress("transfer", done=n, total=len(rows), status=row.get("status", row["action"]))
    blocked = sum(row["action"] in {"occupied", "unsafe_path", "missing", "changed"}
                  or row.get("status") == "failed" for row in rows)
    ready = sum(row["action"] == "restore" for row in rows)
    done = sum(row.get("status") == "restored" for row in rows)
    status = "cancelled" if cancelled else "ok" if not blocked else "partial" if (done if execute else ready) else "failed"
    return dict(status=status, plan_id=token, requires_confirmation=True,
                summary=dict(will_restore=ready, restored=done, blocked=blocked,
                             irreversible=sum(row["action"] == "irreversible" for row in rows),
                             already_undone=sum(row["action"] == "already_undone" for row in rows))), rows
