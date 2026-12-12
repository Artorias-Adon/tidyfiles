# SPDX-License-Identifier: GPL-3.0-or-later
"""Command-line interface for TidyFiles."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .archives import TOOL_LABELS
from .categories import CATEGORIES, resolve_category
from .history import journal
from .recovery import snapshot
from .organizer import (
    ConflictPolicy,
    Organizer,
    OrganizerError,
)
from .paths import human_size


def _configure_output() -> None:
    """Keep Chinese output readable on legacy Windows code pages and CI pipes."""

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        if (getattr(stream, "encoding", "") or "").casefold().replace("-", "") == "utf8":
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tidyfiles",
        description="按文件类型扫描并整理文件夹。默认复制文件，不会改动原件。",
        epilog="JSON 任务：tidyfiles capabilities --json 或 tidyfiles run --config task.json --json",
    )
    parser.add_argument("-s", "--source", help="要整理的源文件夹")
    parser.add_argument(
        "-d",
        "--dest",
        help="输出文件夹（默认：源文件夹/整理结果）",
    )
    parser.add_argument(
        "--move",
        action="store_true",
        help="兼容旧脚本。单独使用保留源文件，删除须显式传入 --delete-source",
    )
    parser.add_argument("--delete-source", action="store_true",
                        help="成功写入目标后删除该源文件或已完整解压的原包（默认保留）")
    parser.add_argument("--extract", action="store_true",
                        help="按 --types 筛选包内文件，同类跨包合并（默认按普通文件转移）")
    parser.add_argument("--archive-tool", choices=TOOL_LABELS, default="auto",
                        help="配合 --extract：auto 自动选择，builtin 解 ZIP/TAR，bsdtar 配合 7-Zip 读 7z/RAR")
    parser.add_argument("--seven-zip", metavar="PATH", default="",
                        help="可选，指定用于校验 7z/RAR 的 7z 或 7zz 可执行文件")
    parser.add_argument(
        "--flat",
        action="store_true",
        help="不按类型建子文件夹，全部放入输出根目录",
    )
    parser.add_argument(
        "--no-recursive",
        action="store_true",
        help="只整理源文件夹第一层，不扫描子文件夹",
    )
    parser.add_argument(
        "--types",
        metavar="LIST",
        help="选择文件类型，如 images,文档；开启解压时也筛选包内成员，平铺时仍有效",
    )
    parser.add_argument(
        "--conflict",
        choices=[policy.value for policy in ConflictPolicy],
        default=ConflictPolicy.RENAME.value,
        help=(
            "重复文件处理：rename=保留两者，skip=略过新文件，"
            "overwrite=覆盖旧文件（默认：rename）"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只扫描并显示计划，不写入任何文件",
    )
    parser.add_argument(
        "--list-types",
        action="store_true",
        help="列出所有内置文件类型后退出",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _parse_types(value: str | None) -> set[str] | None:
    if not value:
        return None
    result: set[str] = set()
    try:
        for part in value.split(","):
            if part.strip():
                result.add(resolve_category(part).key)
    except KeyError as error:
        raise OrganizerError(f"未知的文件类型：{error.args[0]}") from error
    if not result:
        raise OrganizerError("--types 中没有有效的文件类型。")
    return result


def _print_types() -> None:
    print("可用类型：")
    for category in CATEGORIES:
        extensions = ", ".join(sorted(category.extensions)) or "无扩展名"
        print(f"  {category.key:<12} {category.folder:<6} {extensions}")


def _print_plan(plan, scan, conflict) -> None:
    print(f"源文件夹  {scan.source}")
    print(f"输出文件夹 {plan.destination}")
    print()
    if not plan.files:
        print("没有找到要整理的文件。")
        return
    counts = {category.key: 0 for category in CATEGORIES}
    sizes = dict.fromkeys(counts, 0)
    for item in plan.files:
        for output in item.outputs:
            key = output.category.key
            counts[key] += 1
            sizes[key] += output.size
    print(f"{'类型':<8}{'文件数':>8}{'大小':>12}")
    print("-" * 30)
    for category in CATEGORIES:
        count = counts[category.key]
        if not count:
            continue
        print(f"{category.folder:<8}{count:>8}{human_size(sizes[category.key]):>12}")
    print("-" * 30)
    print(f"{'合计':<8}{sum(counts.values()):>8}{human_size(sum(sizes.values())):>12}")
    if any(item.archive for item in plan.files):
        print("预计目标（执行时复查同名文件）")
        for line in plan.preview(conflict):
            print(line)
    if scan.issues:
        print(f"\n警告：有 {len(scan.issues)} 个项目无法读取或被跳过。")


def main(argv: list[str] | None = None) -> int:
    _configure_output()
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("run", "capabilities"):
        from .agent import main as agent_main
        return agent_main(argv)
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_types:
        _print_types()
        return 0
    if not args.source:
        parser.print_help()
        print("\n错误：请使用 --source 指定源文件夹。", file=sys.stderr)
        return 2

    try:
        selected = _parse_types(args.types)
        organizer = Organizer()
        destination = args.dest or Path(args.source).expanduser() / "整理结果"
        scan = organizer.scan(
            args.source, recursive=not args.no_recursive, exclude=[destination]
        )
        plan = organizer.build_plan(
            scan,
            destination,
            categorized=not args.flat,
            selected_categories=selected,
            extract=args.extract,
            archive_tool=args.archive_tool,
            seven_zip=args.seven_zip,
        )
    except OrganizerError as error:
        print(f"错误：{error}", file=sys.stderr)
        return 2

    conflict = ConflictPolicy(args.conflict)
    _print_plan(plan, scan, conflict)
    if args.move and not args.delete_source:
        print("旧参数 --move 单独使用会保留源文件。删除原件须显式传入 --delete-source。")
    print("源文件：成功写入后删除" if args.delete_source else "源文件：保留")
    if args.dry_run:
        print("\n[dry-run] 未写入任何文件。")
        return 0
    if not plan.files:
        return 0

    print(f"\n重复文件：{conflict.label}（{conflict.description}）")
    print(f"正在整理 {len(plan.files)} 个文件…")
    try:
        task = dict(version=1, sources=[str(plan.source)], destination=str(plan.destination),
                    recursive=not args.no_recursive, flat=args.flat, extract=args.extract,
                    conflict=args.conflict, delete_source=args.delete_source)
        if args.extract:
            task["archive_tool"] = args.archive_tool
        if selected and (not args.flat or args.extract):
            task["types"] = sorted(selected)
        with journal(create=True) as receipt:
            receipt.start([snapshot(task, plan=plan)])
            result = organizer.execute(plan, delete_source=args.delete_source, conflict=conflict, journal=receipt)
            receipt.append("task", status="failed" if result.failed else "ok", sync=True)
            print(f"本机记录编号：{receipt.run_id}")
    except (OrganizerError, OSError, ValueError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 2

    print(
        f"完成：成功 {result.completed}，略过 {result.skipped}，失败 {result.failed}。"
    )
    for outcome in result.outcomes:
        if outcome.members or "原包" in outcome.message:
            print(f"  {outcome.source.name} · {outcome.message}")
    if result.report_path:
        print(f"记录：{result.report_path}")
    if result.failed:
        for outcome in result.outcomes:
            if outcome.status == "failed":
                print(f"  失败 {outcome.source}：{outcome.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
