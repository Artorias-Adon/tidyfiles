# SPDX-License-Identifier: GPL-3.0-or-later
"""Non-interactive UTF-8 CLI. Only main writes stdout, once per invocation."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import signal
import sys
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path

from .archive_jobs import compress, prepare
from .archives import TransferCancelled, check_cancel
from .gui_preview import build_preview, scan
from .history import identifier, journal, undo
from .media import thumbnail
from .paths import history_dir
from .organizer import ConflictPolicy, Organizer, OrganizerError, stamp
from .recovery import restrict, restrict_batch, snapshot
from .tasks import (EXIT_CODES, MAX_DETAIL_BYTES, MAX_DETAIL_ROWS, MAX_ISSUES, QUEUE, RECORD,
                    VERSION, capabilities, task_options, validate)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def arguments(argv):
    parser = Parser(add_help=False, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    if argv[0] == "run":
        parser.add_argument("--config", action="append")
        modes = parser.add_mutually_exclusive_group()
        modes.add_argument("--execute", action="store_true")
        modes.add_argument("--preview", action="store_true")
        parser.add_argument("--confirm")
        parser.add_argument("--progress", action="store_true")
        parser.add_argument("--details", action="store_true")
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--offset", type=int, default=0)
        parser.add_argument("--password-stdin", action="store_true")
        parser.add_argument("--run-id", type=identifier)
        parser.add_argument("--control", type=Path)
    args = parser.parse_args(argv[1:])
    if argv[0] == "run" and not args.help:
        if not args.config or len(args.config) != 1:
            raise ValueError("Specify exactly one --config FILE or --config -")
        if not 1 <= args.limit <= MAX_DETAIL_ROWS:
            raise ValueError(f"--limit must be between 1 and {MAX_DETAIL_ROWS}")
        if args.confirm is not None and not args.execute:
            raise ValueError("--confirm requires --execute")
        if args.offset < 0 or args.offset > sys.maxsize:
            raise ValueError("Invalid --offset")
        if args.password_stdin and args.config[0] == "-":
            raise ValueError("--password-stdin requires --config FILE")
        if (args.run_id or args.control) and not args.execute:
            raise ValueError("--run-id and --control require --execute")
    return args


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError(f"Invalid JSON number: {value}")


def _load_config(path):
    config = None if path == "-" else Path(path).resolve()
    if config is None:
        if sys.stdin is None or sys.stdin.isatty():
            raise ValueError("Pipe a UTF-8 JSON task to --config - or use --config FILE")
        data = sys.stdin.buffer.read()
    else:
        if not config.is_file():
            raise ValueError("--config requires a regular file or - for stdin")
        data = config.read_bytes()
    task = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_invalid_constant)
    return task, config


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "backslashreplace")


def _emit(payload, stream):
    stream.buffer.write(_encode({"version": VERSION, **payload}) + b"\n")
    stream.buffer.flush()


def _error(status, code, message):
    return {"status": status, "error": {"code": code, "message": str(message)[:600]}}


def _plan_id(task, view, cancel):
    # Stream a canonical snapshot instead of constructing another unbounded manifest.
    digest = hashlib.sha256()

    def add(*fields):
        digest.update(json.dumps(fields, default=str, sort_keys=True).encode("ascii"))
        digest.update(b"\n")

    plan = view.plan
    add(VERSION, task, plan.roots, plan.destination)
    if plan.media:
        for path, issue in plan.media.issues.items():
            add(path, issue)
    for item in plan.files:
        check_cancel(cancel)
        entry = item.entry
        if plan.media:
            add(plan.media.items[entry.source].details())
        add(entry.source, entry.size, entry.mtime_ns, (plan.source_stamps or {}).get(entry.source),
            view.retained.get(entry.source), item.archive.backend if item.archive else None)
    for row in view.files:
        check_cancel(cancel)
        add(row.item.entry.source, row.output.member, row.output.size, row.target, row.action,
            plan.overwrites.get(row.target))
    for path in plan.cleanup:
        add(path, stamp(path.lstat()))
    return digest.hexdigest()


def _details(view, result, delete):
    plan = view.plan
    review = plan.media
    if review:
        for path, (code, message) in review.issues.items():
            yield dict(kind="media_issue", source=str(path), code=code, message=message[:500])
    for path, kept in plan.duplicates.items():
        yield {"kind": "duplicate", "source": str(path), "kept": str(kept)}
    if result is None:
        for row in view.files:
            source = row.item.entry.source
            extra = {}
            if review:
                info = review.items[source]
                extra["media"] = info.details()
                if review.options.thumbnails and not info.owner:
                    extra["_thumbnail"] = info
            yield {"kind": "file", "source": str(source),
                   "member": str(row.output.member) if row.output.member else None,
                   "target": str(row.target), "action": row.action, "bytes": row.output.size,
                   "category": row.output.category.key, "delete_if_complete": delete and source not in view.retained,
                   **extra}
        for row in view.packages:
            yield {"kind": "archive", "source": str(row.source), "action": row.action,
                   "backend": row.values[1], "message": row.note,
                   "delete_if_complete": delete and row.source not in view.retained}
        for path in plan.cleanup:
            yield {"kind": "directory", "source": str(path), "action": "remove_if_empty"}
    else:
        for item in result.outcomes:
            extra = {"media": review.items[item.source].details()} if review else {}
            yield {"kind": "source", "source": str(item.source), "target": str(item.target),
                   "status": item.status, "deleted": item.deleted, "written": item.written,
                   "sha256": item.sha256 or None, "overwritten": item.overwritten, "message": item.message[:500],
                   **extra}
            for member in item.members:
                yield {"kind": "member", "source": str(item.source), "member": str(member.member),
                       "target": str(member.target), "status": member.status, "sha256": member.sha256 or None,
                       "message": member.message}
        for path in result.removed_dirs:
            yield {"kind": "directory", "source": str(path), "status": "removed"}


def _issues(inventory, view, result):
    if view.plan.media:
        for path, (code, message) in view.plan.media.issues.items():
            yield code, path, message
    for issue in inventory.result.issues:
        yield "scan_issue", issue.path, issue.message
    if result is None:
        for row in view.files:
            if row.action == "error":
                yield "target_error", row.target, row.error
        for item in view.plan.files:
            if item.archive and item.archive.error:
                yield "archive_error", item.entry.source, item.archive.error
    else:
        for item in result.outcomes:
            if item.status == "failed":
                yield "transfer_failed", item.source, item.message
        for issue in result.cleanup_issues:
            yield "cleanup_failed", issue.path, issue.message


def _bounded_details(rows, limit, offset=0, cancel=None):
    # Keep whole rows, accounting for UTF-8, JSON escaping and array delimiters.
    details = []
    remaining = MAX_DETAIL_BYTES - 2
    for row in islice(rows, offset, None):
        if len(details) == limit:
            return details, True
        if info := row.pop("_thumbnail", None):
            try:
                png = thumbnail(info, 128, cancel)
                row["media"]["thumbnail_png"] = base64.b64encode(png).decode("ascii")
            except (OSError, ValueError, SyntaxError, KeyError, TypeError) as exc:
                row["media"]["thumbnail_error"] = str(exc)[:300]
        cost = len(_encode(row)) + (1 if details else 0)
        if cost > remaining:
            return details, True
        details.append(row)
        remaining -= cost
    return details, False


def _outcome(args, inventory, view, result, delete, plan_id, confirm):
    plan = view.plan
    summary = {
        "scanned": len(inventory.result.files), "planned_sources": len(plan.files),
        "selected": len(view.files), "selected_bytes": view.size, "archives": len(view.packages),
        "duplicates": len(plan.duplicates), "conflicts": len(view.conflicts),
        "will_write": view.writes, "will_skip": len(view.files) - view.writes,
        "will_delete": sum(delete and item.entry.source not in view.retained for item in plan.files),
        "cleanup_candidates": len(plan.cleanup), "errors": 0,
    }
    completed = view.writes
    if review := plan.media:
        summary.update(similar_groups=review.groups, media_filtered=review.filtered,
                       media_excluded=review.excluded_companions + sum(not review.selected(p) for p in review.items),
                       conversions=sum(bool(r.output.convert) for r in view.files))
    if result is not None:
        completed = sum(item.written for item in result.outcomes)
        if review:
            summary["converted"] = sum(item.written for item in result.outcomes
                                       if review.items[item.source].convert)
        summary.update(written=completed, copied=result.copied, moved=result.moved,
                       verified=sum(bool(item.sha256) and item.written for item in result.outcomes if not item.members)
                                + sum(bool(m.sha256) for item in result.outcomes for m in item.members),
                       extracted_archives=result.extracted, skipped_sources=result.skipped,
                       skipped_members=sum(m.status == "skipped" for item in result.outcomes for m in item.members),
                       failed_sources=result.failed, deleted=sum(item.deleted for item in result.outcomes),
                       removed_dirs=len(result.removed_dirs))
    issues = []
    for code, path, message in _issues(inventory, view, result):
        summary["errors"] += 1
        if len(issues) < MAX_ISSUES:
            issues.append({"code": code, "path": str(path), "message": message[:500]})
            action = inventory.result.archives.get(path)
            if action and action.reason:
                issues[-1]["reason"] = action.reason
    status = "ok"
    if result and result.cancelled:
        status = "cancelled"
    elif issues:
        status = "partial" if completed else "failed"
    payload = {"status": status, "mode": "execute" if result else "preview",
               "destination": str(plan.destination), "plan_id": plan_id,
               "requires_confirmation": confirm, "summary": summary, "issues": issues}
    if args.details and args.collect is not None:
        args.collect.append(_details(view, result, delete))
    elif args.details:
        payload["details"], payload["truncated"] = _bounded_details(
            _details(view, result, delete), args.limit, args.offset, args.cancel)
    return payload


def _password(options, operation):
    if not (options.extract or operation in {"archive_list", "archive_test"}) or options.tool == "bsdtar":
        raise ValueError("Private input is only supported for built-in ZIP extraction, listing and testing")
    if sys.stdin is None or sys.stdin.isatty():
        raise ValueError("Pipe a private UTF-8 line to stdin. Interactive prompts are disabled")
    try:
        value = sys.stdin.buffer.readline(4098).removesuffix(b"\n").removesuffix(b"\r")
        value.decode("utf-8")
    except (UnicodeError, OSError):
        raise ValueError("Private input must be a UTF-8 line") from None
    if not value or len(value) > 4096 or b"\0" in value:
        raise ValueError("Missing or invalid private input (1-4096 UTF-8 bytes)")
    return value


def _archive_rows(batch):
    for job in batch.jobs:
        yield {"kind": "archive", "source": str(job.source), "status": job.status,
               "target": str(job.target) if job.target else None, "message": job.error[:500],
               "backend": job.archive.backend if job.archive else "ZIP", "files": job.count, "bytes": job.size}
        if job.archive:
            for member in job.archive.members:
                yield {"kind": "member", "source": str(job.source), "path": member.path.as_posix(),
                       "bytes": member.size, "category": member.category.key}
        else:
            for path, entry in job.files:
                if entry:
                    yield {"kind": "input", "source": str(entry.source), "path": path.as_posix(),
                           "bytes": entry.size, "target": str(job.target)}


def _archive_run(args, work, password, cancel, progress, receipt):
    operation, options, batch = work.operation, work.options, work.batch
    jobs = batch.jobs
    summary = {"scanned": batch.scanned, "archives": len(jobs), "selected": sum(j.count for j in jobs),
               "selected_bytes": sum(j.size for j in jobs), "will_delete": 0,
               "will_write": sum(j.status in {"compress", "renamed"} for j in jobs),
               "will_skip": sum(j.status == "skip" for j in jobs)}
    if args.execute:
        progress("execute", total=len(jobs))
        if operation == "compress":
            batch = compress(batch, cancel, progress, receipt)
        elif operation == "archive_test":
            batch = prepare(Organizer(), options, operation, cancel, password=password, verify=True)
            if work.pending is not None:
                batch = restrict_batch(batch, work.pending)
        if receipt and operation != "compress":
            for job in batch.jobs:
                receipt.append("source", source=str(job.source), status=job.status, message=job.error)
        summary.update(written=sum(j.status == "compressed" for j in batch.jobs),
                       verified=sum(j.status == "verified" for j in batch.jobs), deleted=0)
    issues = []
    errors = 0
    for issue in batch.issues:
        errors += 1
        if len(issues) < MAX_ISSUES:
            issues.append({"code": "scan_issue", "path": str(issue.path), "message": issue.message[:500]})
    for job in batch.jobs:
        check_cancel(cancel)
        if job.error:
            errors += 1
            if len(issues) < MAX_ISSUES:
                issues.append({"code": "archive_error", "path": str(job.source), "message": job.error[:500]})
                if job.archive and job.archive.reason:
                    issues[-1]["reason"] = job.archive.reason
    summary["errors"] = errors
    ok = any(not job.error and job.status != "skip" for job in batch.jobs)
    payload = {"status": "ok" if not errors else "partial" if ok else "failed",
               "operation": operation, "mode": "execute" if args.execute else "preview",
               "plan_id": work.plan_id, "requires_confirmation": False, "summary": summary, "issues": issues,
               "destination": str(batch.destination) if batch.destination else None}
    if args.details and args.collect is not None:
        args.collect.append(_archive_rows(batch))
    elif args.details:
        payload["details"], payload["truncated"] = _bounded_details(_archive_rows(batch), args.limit, args.offset)
    return payload


class Control(threading.Event):
    """A cooperative gate shared by Tk and the one-shot CLI, no watcher thread."""
    def __init__(self, path=None, notify=None):
        super().__init__()
        self.path, self.notify = path, notify
        self.paused = threading.Event()
        self.next_read = 0

    def is_set(self):
        waiting = False
        while not super().is_set():
            if self.path and time.monotonic() >= self.next_read:
                self.next_read = time.monotonic() + .1
                try:
                    if not self.path.is_file() or self.path.stat().st_size > 32:
                        raise ValueError("控制文件应是短文本")
                    command = self.path.read_text(encoding="utf-8-sig").strip()
                    if command == "cancel":
                        self.set()
                    elif command == "pause":
                        self.paused.set()
                    elif command == "resume":
                        self.paused.clear()
                    elif command:
                        raise ValueError("未知队列命令")
                except (OSError, ValueError):
                    self.set()
            if not self.paused.is_set():
                break
            if not waiting and self.notify:
                self.notify("paused")
            waiting = True
            self.wait(.05)
        if waiting and self.notify and not super().is_set():
            self.notify("resumed")
        return super().is_set()


@dataclass
class Work:
    index: int
    task: dict
    options: object
    operation: str
    plan_id: str = ""
    confirm: bool = False
    inventory: object = None
    view: object = None
    batch: object = None
    pending: dict | None = None
    error: dict | None = None


def _prepare(work, cancel, password, progress, retry, reserved):
    engine, options, task = Organizer(), work.options, work.task
    progress("scan")
    if work.operation != "organize":
        batch = prepare(engine, options, work.operation, cancel, password=password, reserved=reserved,
                        **task.get("compression", {}))
        if work.pending is not None:
            batch = restrict_batch(batch, work.pending)
        work.batch = batch
        work.plan_id = batch.fingerprint(json.dumps(task, sort_keys=True).encode(), cancel)
        progress("plan", scanned=batch.scanned)
        return
    inventory, destination = scan(engine, options, None, cancel, password)
    progress("plan", scanned=len(inventory.result.files))
    recovery = None
    problems = []
    if work.pending is not None:
        def recovery(plan):
            return restrict(plan, retry, work.index, work.pending, problems, cancel)
    work.view = build_preview(engine, options, inventory, destination, cancel, desktop=False,
                              password=password, recovery=recovery, reserved=reserved, media_progress=progress)
    if problems:
        inventory.result = replace(inventory.result, issues=inventory.result.issues + tuple(problems))
    work.inventory = inventory
    work.plan_id = _plan_id(task, work.view, cancel)


def _finish(args, work, password, cancel, progress, receipt):
    if work.error:
        return work.error
    if work.operation != "organize":
        return _archive_run(args, work, password, cancel, progress, receipt)
    result = None
    options, view = work.options, work.view
    if args.execute:
        progress("execute", total=len(view.plan.files))

        def transfer(event):
            progress("transfer", done=event.done, total=event.total, status=event.outcome.status,
                     name=event.outcome.source.name)

        result = Organizer().execute(
            view.plan, delete_source=options.delete_source, conflict=options.conflict,
            cancel_event=cancel, save_report=False, password=password, journal=receipt, progress=transfer,
        )
    return _outcome(args, work.inventory, view, result, options.delete_source, work.plan_id, work.confirm)


def _combined(args, works, results, token, confirm, cancelled):
    counts = {key: sum(r.get("summary", {}).get(key, 0) for r in results)
              for key in ("will_write", "will_delete", "will_skip", "cleanup_candidates", "errors")}
    counts["errors"] += sum("error" in r for r in results)
    if args.execute:
        for key in ("written", "deleted", "verified", "removed_dirs"):
            counts[key] = sum(r.get("summary", {}).get(key, 0) for r in results)
    status = "ok"
    if cancelled:
        status = "cancelled"
    elif any(r["status"] != "ok" for r in results):
        status = "partial" if any(r["status"] in {"ok", "partial"} for r in results) else "failed"
    payload = dict(status=status, mode="execute" if args.execute else "preview", plan_id=token,
                   summary=counts, requires_confirmation=confirm, results=results)
    if args.details:
        def details():
            for work, items in zip(works, args.collect):
                for row in items:
                    yield dict(row, index=work.index)
        rows, more = _bounded_details(details(), args.limit, args.offset, args.cancel)
        payload.update(details=rows, truncated=more)
    return payload


def _check_confirmation(args, required, token):
    if args.execute and required and not args.confirm:
        return _error("invalid", "confirmation_required", "Preview first, then use --execute --confirm PLAN_ID")
    if args.confirm is not None and args.confirm != token:
        return _error("invalid", "stale_plan", "Plan changed. Review a new preview before execution.")


def _progress(callback, index, total):
    def emit(phase, **values):
        callback(phase, index=index, tasks=total, **values)
    return emit


def _queue(task, args, config, cancel, progress, password, stack, retry=None):
    many = task.get("operation") in {"queue", "retry"}
    args.collect = [] if many else None
    if retry:
        tasks = [j["task"] for j in retry.header["jobs"]]
    elif many:
        validate(task, QUEUE)
        tasks = task["tasks"]
    else:
        tasks = [task]
    works = []
    for i, child in enumerate(tasks):
        if retry:
            pending = retry.pending(i)
            if not pending and (retry.header["jobs"][i]["inputs"]
                                or retry.results.get(i, {}).get("status") == "ok"):
                continue
            child = dict(child)
            child.pop("delete_source", None)
            child.pop("cleanup_empty", None)
            if child.get("operation", "organize") in ("organize", "compress"):
                child["conflict"] = "skip"
        options = task_options(child, config)
        confirm = (options.delete_source or options.rules.cleanup_empty
                   or options.conflict is ConflictPolicy.OVERWRITE)
        work = Work(i, child, options, child.get("operation", "organize"), confirm=confirm)
        if retry and pending:
            work.pending = pending
            work.options = replace(options, rules=replace(options.rules, deduplicate="off"))
        works.append(work)
    confirm = bool(retry) or any(w.confirm for w in works)
    if args.execute and confirm and not args.confirm:
        return _check_confirmation(args, True, "")
    if args.password_stdin:
        eligible = next((w for w in works if w.options.extract or w.operation in ("archive_list", "archive_test")), None)
        if not eligible:
            raise ValueError("No ZIP task for private input")
        password = _password(eligible.options, eligible.operation)
    if args.control:
        for w in works:
            roots = list(w.task["sources"])
            if w.options.destination:
                roots.append(w.options.destination)
            if any(Path(root).expanduser().resolve() in args.control.resolve().parents for root in roots):
                raise ValueError("控制文件必须在来源和输出目录之外")
    if args.cli:
        signal.signal(signal.SIGINT, lambda *_: cancel.set())
    reserved = set()
    for work in works:
        check_cancel(cancel)
        try:
            _prepare(work, cancel, password, _progress(progress, work.index, len(tasks)), retry, reserved)
            if many and work.view:
                reserved.update(row.target for row in work.view.files
                                if row.action not in ("skip", "in_place", "blocked", "error"))
            elif many and work.batch:
                reserved.update(j.target for j in work.batch.jobs if j.target and j.status != "skip")
        except (OrganizerError, OSError, ValueError) as exc:
            if not many:
                raise
            work.error = _error("failed", "planning_failed", exc)
    check_cancel(cancel)
    if many:
        data = [task, retry.chain.decode() if retry else "", [(w.index, w.plan_id, w.error) for w in works]]
        token = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    else:
        token = works[0].plan_id
    error = _check_confirmation(args, confirm, token)
    if error:
        return error
    receipt = retry
    if args.execute and not retry and (many or args.run_id or task.get("record")
                                       or works[0].view and works[0].options.delete_source
                                       and any(item.entry.source not in works[0].view.retained
                                               for item in works[0].view.plan.files)):
        try:
            receipt = stack.enter_context(journal(args.run_id, create=True))
        except FileExistsError:
            return dict(_error("invalid", "run_exists", "Use history to read this run"), run_id=args.run_id)
        receipt.start([snapshot(w.task, w.view, w.batch) for w in works])
    if receipt and args.execute:
        progress("record", run_id=receipt.run_id)
        if retry:
            for w in works:
                if w.pending is None and not w.error:
                    receipt.index = w.index
                    receipt.append("plan", inputs=snapshot(w.task, w.view, w.batch)["inputs"], sync=True)
    results = []
    cancelled = False
    for work in works:
        emit = _progress(progress, work.index, len(tasks))
        if receipt:
            receipt.index = work.index
        if cancelled or cancel.is_set():
            cancelled = True
            result = {"status": "pending"}
        else:
            try:
                result = _finish(args, work, password, cancel, emit, receipt)
            except TransferCancelled:
                result = _error("cancelled", "cancelled", "Cancelled")
            except (OrganizerError, OSError, RuntimeError) as exc:
                result = _error("failed", "execution_failed", exc)
            cancelled = result["status"] == "cancelled"
            if args.execute and receipt:
                receipt.append("task", status=result["status"], summary=result.get("summary", {}),
                               error=result.get("error"), issues=result.get("issues", []), sync=True)
            emit("task_done", status=result["status"])
        result.update(operation=work.operation, index=work.index)
        results.append(result)
        if many and len(args.collect) < len(results):
            args.collect.append(())
    if many:
        payload = _combined(args, works, results, token, confirm, cancelled)
        payload["operation"] = task["operation"]
    else:
        payload = results[0]
    if receipt:
        payload.update(run_id=receipt.run_id, history=receipt.summary())
    return payload


def dispatch(task, args, config, cancel, progress, password=None):
    args.cancel = cancel
    if not isinstance(task, dict) or not isinstance(task.get("operation", ""), str):
        raise ValueError("Expected a JSON task object")
    operation = task.get("operation", "organize")
    with ExitStack() as stack:
        if operation not in ("history", "retry", "undo"):
            if args.run_id and (history_dir() / (identifier(args.run_id) + ".log")).exists():
                return dict(_error("invalid", "run_exists", "Use history to read this run"), run_id=args.run_id)
            return _queue(task, args, config, cancel, progress, password, stack)
        validate(task, RECORD)
        if args.run_id or args.password_stdin and operation != "retry":
            raise ValueError("Unexpected --run-id or --password-stdin")
        run_id = identifier(task["run_id"])
        if operation == "history" and args.execute:
            raise ValueError("history is read-only")
        try:
            receipt = stack.enter_context(journal(run_id, edit=args.execute))
        except (ValueError, OSError) as exc:
            return _error("failed", "invalid_record", exc)
        if operation == "retry":
            return _queue(task, args, config, cancel, progress, password, stack, receipt)
        if operation == "history":
            results = [dict(receipt.results.get(i, {"index": i, "status": "unfinished"}),
                            operation=j["task"].get("operation", "organize"))
                       for i, j in enumerate(receipt.header["jobs"])]
            payload = dict(status="ok", started=receipt.header["started"], summary=receipt.summary(),
                           results=results)
            rows = receipt.rows()
        else:
            if args.cli:
                signal.signal(signal.SIGINT, lambda *_: cancel.set())
            if args.execute and not args.confirm:
                return _check_confirmation(args, True, "")
            try:
                payload, rows = undo(receipt, cancel, args.execute, args.confirm, progress)
            except ValueError as exc:
                return _error("invalid", "stale_plan", exc)
        if args.details:
            payload["details"], payload["truncated"] = _bounded_details(rows, args.limit, args.offset)
        return dict(payload, operation=operation, run_id=run_id, mode="execute" if args.execute else "preview")


def run(args, cancel):
    def progress(phase, **values):
        if args.progress:
            _emit({"event": phase, **values}, sys.stderr)
    args.cli = True
    cancel.notify = progress
    if args.control:
        if not args.control.is_file():
            raise ValueError("--control requires an existing regular file")
        cancel.path = args.control
    try:
        task, config = _load_config(args.config[0])
    except (OSError, ValueError, RuntimeError) as error:
        return _error("invalid", "invalid_config", error)
    return dispatch(task, args, config, cancel, progress)


def main(argv):
    cancel = Control()
    # A flag alone cannot interrupt a blocking read on an open Unix pipe.
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        try:
            args = arguments(argv)
        except ValueError as error:
            payload = _error("invalid", "invalid_arguments", error)
        else:
            if argv[0] == "capabilities" or args.help:
                payload = {"status": "ok", **capabilities()}
            else:
                payload = run(args, cancel)
    except (TransferCancelled, KeyboardInterrupt):
        payload = _error("cancelled", "cancelled", "Cancelled")
    except (ValueError, OrganizerError, OverflowError, RecursionError) as error:
        payload = _error("invalid", "invalid_task", error)
    except OSError as error:
        payload = _error("failed", "io_error", error)
    except Exception as error:
        payload = _error("failed", "internal_error", error)
    finally:
        signal.signal(signal.SIGINT, previous)
    _emit(payload, sys.stdout)
    return EXIT_CODES[payload["status"]]
