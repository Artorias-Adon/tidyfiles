# SPDX-License-Identifier: GPL-3.0-or-later
"""Non-interactive UTF-8 CLI. Only main writes stdout, once per invocation."""

from __future__ import annotations

import argparse
import hashlib
import json
import signal
import sys
import threading
from itertools import islice
from pathlib import Path

from .archive_jobs import compress, prepare
from .archives import TransferCancelled, check_cancel
from .gui_preview import build_preview, scan
from .organizer import ConflictPolicy, Organizer, OrganizerError, stamp
from .tasks import EXIT_CODES, MAX_DETAIL_BYTES, MAX_DETAIL_ROWS, MAX_ISSUES, VERSION, capabilities, task_options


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
    for item in plan.files:
        check_cancel(cancel)
        entry = item.entry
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
    for path, kept in plan.duplicates.items():
        yield {"kind": "duplicate", "source": str(path), "kept": str(kept)}
    if result is None:
        for row in view.files:
            source = row.item.entry.source
            yield {"kind": "file", "source": str(source),
                   "member": str(row.output.member) if row.output.member else None,
                   "target": str(row.target), "action": row.action, "bytes": row.output.size,
                   "category": row.output.category.key, "delete_if_complete": delete and source not in view.retained}
        for row in view.packages:
            yield {"kind": "archive", "source": str(row.source), "action": row.action,
                   "backend": row.values[1], "message": row.note,
                   "delete_if_complete": delete and row.source not in view.retained}
        for path in plan.cleanup:
            yield {"kind": "directory", "source": str(path), "action": "remove_if_empty"}
    else:
        for item in result.outcomes:
            yield {"kind": "source", "source": str(item.source), "target": str(item.target),
                   "status": item.status, "deleted": item.deleted, "written": item.written,
                   "message": item.message[:500]}
            for member in item.members:
                yield {"kind": "member", "source": str(item.source), "member": str(member.member),
                       "target": str(member.target), "status": member.status, "message": member.message}
        for path in result.removed_dirs:
            yield {"kind": "directory", "source": str(path), "status": "removed"}


def _issues(inventory, view, result):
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


def _bounded_details(rows, limit, offset=0):
    # Keep whole rows, accounting for UTF-8, JSON escaping and array delimiters.
    details = []
    remaining = MAX_DETAIL_BYTES - 2
    for row in islice(rows, offset, None):
        cost = len(_encode(row)) + (1 if details else 0)
        if len(details) == limit or cost > remaining:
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
    if result is not None:
        completed = sum(item.written for item in result.outcomes)
        summary.update(written=completed, copied=result.copied, moved=result.moved,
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
    if args.details:
        payload["details"], payload["truncated"] = _bounded_details(
            _details(view, result, delete), args.limit, args.offset)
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


def _archive_run(engine, args, task, options, password, cancel, progress):
    operation = task["operation"]
    progress("scan")
    batch = prepare(engine, options, operation, cancel, password=password, **task.get("compression", {}))
    plan_id = batch.fingerprint(json.dumps(task, sort_keys=True).encode(), cancel)
    if args.confirm is not None and args.confirm != plan_id:
        return _error("invalid", "stale_plan", "Plan changed. Review a new preview before execution.")
    jobs = batch.jobs
    summary = {"scanned": batch.scanned, "archives": len(jobs), "selected": sum(j.count for j in jobs),
               "selected_bytes": sum(j.size for j in jobs), "will_delete": 0,
               "will_write": sum(j.status in {"compress", "renamed"} for j in jobs),
               "will_skip": sum(j.status == "skip" for j in jobs)}
    progress("plan", scanned=batch.scanned)
    if args.execute:
        progress("execute", total=len(jobs))
        if operation == "compress":
            batch = compress(batch, cancel, progress)
        elif operation == "archive_test":
            batch = prepare(engine, options, operation, cancel, password=password, verify=True)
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
               "plan_id": plan_id, "requires_confirmation": False, "summary": summary, "issues": issues,
               "destination": str(batch.destination) if batch.destination else None}
    if args.details:
        payload["details"], payload["truncated"] = _bounded_details(_archive_rows(batch), args.limit, args.offset)
    return payload


def run(args, cancel):
    def progress(phase, **values):
        if args.progress:
            _emit({"event": phase, **values}, sys.stderr)

    def on_transfer(event):
        progress("transfer", done=event.done, total=event.total, status=event.outcome.status)

    try:
        task, config = _load_config(args.config[0])
    except (OSError, ValueError, RuntimeError) as error:
        return _error("invalid", "invalid_config", error)
    options = task_options(task, config)
    operation = task.get("operation", "organize")
    password = _password(options, operation) if args.password_stdin else None
    # Once reads are complete, cancel cooperatively at safe points in the engine.
    signal.signal(signal.SIGINT, lambda *_: cancel.set())
    if operation != "organize":
        return _archive_run(Organizer(), args, task, options, password, cancel, progress)
    confirm = options.delete_source or options.rules.cleanup_empty or options.conflict is ConflictPolicy.OVERWRITE
    if args.execute and confirm and not args.confirm:
        return _error("invalid", "confirmation_required", "Preview first, then use --execute --confirm PLAN_ID")
    engine = Organizer()
    progress("scan")
    inventory, destination = scan(engine, options, None, cancel, password)
    progress("plan", scanned=len(inventory.result.files))
    view = build_preview(engine, options, inventory, destination, cancel, desktop=False, password=password)
    plan_id = _plan_id(task, view, cancel)
    check_cancel(cancel)
    result = None
    if args.execute:
        if args.confirm is not None and args.confirm != plan_id:
            return _error("invalid", "stale_plan", "Plan changed. Review a new preview before execution.")
        progress("execute", total=len(view.plan.files))
        try:
            result = engine.execute(
                view.plan, delete_source=options.delete_source, conflict=options.conflict,
                cancel_event=cancel, save_report=False, password=password,
                progress=on_transfer if args.progress else None,
            )
        except OrganizerError as error:
            return _error("failed", "execution_failed", error)
    return _outcome(args, inventory, view, result, options.delete_source, plan_id, confirm)


def main(argv):
    cancel = threading.Event()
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
