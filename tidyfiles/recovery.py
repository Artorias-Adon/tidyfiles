# SPDX-License-Identifier: GPL-3.0-or-later
"""Freeze planned names and restrict retries to previously unfinished inputs."""
from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

from .archives import check_cancel
from .organizer import ScanIssue, stamp
from .paths import resolve_path


def snapshot(task, view=None, batch=None, *, plan=None):
    # Persist absolute roots so a recovery from a different working directory
    # cannot apply these rules to someone else's similarly named tree.
    config = dict(task, sources=[str(resolve_path(s)) for s in task["sources"]])
    if "destination" in config:
        config["destination"] = str(resolve_path(config["destination"]))
    if "exclude" in task.get("media", {}):
        config["media"] = dict(task["media"], exclude=[str(resolve_path(p)) for p in task["media"]["exclude"]])
    if "members" in task.get("archives", {}):
        members = [dict(m, source=str(resolve_path(m["source"]))) for m in task["archives"]["members"]]
        config["archives"] = dict(task["archives"], members=members)
    inputs = []
    if view or plan:
        outputs = {}
        if view:
            plan = view.plan
            for row in view.files:
                outputs.setdefault(row.item.entry.source, []).append(
                    dict(member=str(row.output.member or ""), target=str(row.target), action=row.action))
        for item in plan.files:
            path = item.entry.source
            if not view:
                outputs[path] = [dict(member=str(o.member or ""), target=str(o.target), action="copy")
                                 for o in item.outputs]
            inputs.append(dict(source=str(path), stamp=stamp(path.lstat()), archive=bool(item.archive),
                               outputs=outputs.get(path, [])))
    elif batch:
        for job in batch.jobs:
            inputs.append(dict(source=str(job.source), target=str(job.target) if job.target else None))
    return dict(task=config, inputs=inputs)


def restrict(plan, record, index, pending, issues, cancel):
    """Re-use the exact original output names even after earlier moves changed numbering."""
    files = []
    seen = set()
    for item in plan.files:
        check_cancel(cancel)
        path = item.entry.source
        source = str(path)
        row = pending.get(source)
        if row is None:
            continue
        seen.add(source)
        if tuple(row["stamp"]) != stamp(path.lstat()):
            issues.append(ScanIssue(path, "源文件已变化，请新建任务"))
            continue
        names = {o["member"]: o for o in row["outputs"]}
        receipts = record.members.get((index, source), {})
        outputs = []
        for output in item.outputs:
            member = str(output.member or "")
            if receipts.get(member, {}).get("status") in {"extracted", "skipped"}:
                continue
            old = names.get(member)
            if old and old["action"] in {"skip", "in_place"}:
                continue
            if names and old is None:
                continue
            target = Path(old["target"]) if old else output.target
            if plan.destination not in target.parents or os.path.lexists(target):
                issues.append(ScanIssue(target, "原计划目标已存在或已变化，保留两处文件"))
                continue
            outputs.append(replace(output, target=target))
        if outputs or item.archive and item.archive.error:
            files.append(replace(item, outputs=tuple(outputs)))
    for source in pending.keys() - seen:
        issues.append(ScanIssue(Path(source), "源文件已不存在或不再匹配，请检查原记录"))
    return replace(plan, files=tuple(files), duplicates={}, cleanup=(), retain=plan.protected_sources)


def restrict_batch(batch, pending):
    jobs, issues = [], list(batch.issues)
    seen = set()
    for job in batch.jobs:
        source = str(job.source)
        if source not in pending:
            continue
        seen.add(source)
        target = pending[source].get("target")
        if target and (Path(target) != job.target or os.path.lexists(target)):
            issues.append(ScanIssue(Path(target), "压缩目标已被占用或发生变化"))
        else:
            jobs.append(job)
    for source in pending.keys() - seen:
        issues.append(ScanIssue(Path(source), "未找到待重试来源"))
    return replace(batch, jobs=tuple(jobs), issues=tuple(issues))
