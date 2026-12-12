# SPDX-License-Identifier: GPL-3.0-or-later
"""Desktop editor and runner for the same versioned tasks used by headless clients."""
from __future__ import annotations

import json
import os
import queue
import tempfile
import threading
import tkinter as tk
from collections import deque
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from types import SimpleNamespace

from .advanced import rule_summary
from .agent import Control, _load_config, dispatch
from .archives import TransferCancelled
from .history import recent
from .organizer import _check_directory
from .paths import reports_dir
from .tasks import MAX_TASKS, QUEUE, task_from_options, task_options, validate
from .widgets import ACCENT, BG, BORDER, CARD, DANGER, FIELD, MUTED, SOFT, SUCCESS, TEXT, Button, fit

NAMES = {"organize": "整理", "archive_list": "浏览压缩包", "archive_test": "完整性检测", "compress": "压缩",
         "queue": "队列", "undo": "撤销", "retry": "重试", "history": "执行记录"}
LABELS = {
    "ok": "完成", "partial": "部分失败", "failed": "失败", "cancelled": "已取消", "pending": "未执行",
    "restore": "可以撤销", "irreversible": "不可撤销", "occupied": "原路径被占用", "changed": "目标已变化",
    "missing": "目标不存在", "unsafe_path": "路径不安全", "already_undone": "已撤销", "restored": "已还原",
    "copied": "已复制", "moved": "已移动", "renamed": "改名", "overwrite": "覆盖", "skip": "跳过",
    "skipped": "已跳过", "extracted": "已提取", "copy": "复制", "extract": "提取", "error": "异常",
    "blocked": "已阻止", "compressed": "已压缩", "compress": "压缩", "listed": "已列出", "verified": "已检测",
    "removed": "已清理空目录", "convert": "转换", "media_issue": "媒体异常",
    "unconfirmed": "中断 · 请人工核对", "remove_if_empty": "清理空目录", "in_place": "原位",
}


def safe_task(task):
    return {k: v for k, v in task.items() if k not in ("delete_source", "cleanup_empty")}


def read_tasks(path):
    data, _ = _load_config(path)
    if isinstance(data, dict) and data.get("operation") == "queue":
        validate(data, QUEUE)
        tasks = data["tasks"]
    else:
        tasks = [data]
    for task in tasks:
        task_options(task)
    return [safe_task(task) for task in tasks]


def save_tasks(path, tasks):
    clean = [safe_task(t) for t in tasks]
    data = clean[0] if len(clean) == 1 else dict(version=1, operation="queue", tasks=clean)
    path = Path(path).absolute()
    path = path.parent.resolve() / path.name
    _check_directory(path.parent)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def describe(task):
    opt = task_options(task)
    operation = task.get("operation", "organize")
    labels = [NAMES[operation]]
    if operation == "organize":
        labels.extend(["按类型" if opt.categorized else "平铺", opt.conflict.label])
        if task.get("types"):
            labels.append(f"{len(opt.selected)} 类")
        if opt.extract:
            labels.append(f"解压 {opt.archives.depth} 层")
        if opt.media:
            labels.append(opt.media.summary())
        labels.append(rule_summary(opt.extra_sources, opt.rules))
    if task.get("delete_source"):
        labels.append("校验后删除原件")
    return " · ".join(x for x in labels if x)


class QueueDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root, bg=BG)
        self.app = app
        self.p, self.fonts = p, f = app.p, app.fonts
        self.title("TidyFiles · 方案与队列")
        self.transient(app.root)
        w, h = min(p(1010), self.winfo_screenwidth()-p(30)), min(p(680), self.winfo_screenheight()-p(90))
        self.geometry(f"{w}x{h}+{(self.winfo_screenwidth()-w)//2}+{(self.winfo_screenheight()-h)//2}")
        self.minsize(p(780), p(455))
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _: self.cancel() if self.busy else self.close())
        self.busy = self.history = self.closing = False
        self.result = self.request = self.password = self.token = None
        self.messages = queue.SimpleQueue()
        self.last = deque(maxlen=1)
        self.actions = []
        self.files = []
        self.tasks = app.tasks
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        bar = tk.Frame(self, bg=CARD, padx=p(18), pady=p(10))
        bar.grid(row=0, sticky="ew")
        self.label(bar, "任务中心", "section").pack(side="left", padx=(0, p(24)))
        self.tabs = [self.button(bar, title, lambda n=i: self.show(n), 104, "tab")
                     for i, title in enumerate(("方案与队列", "执行记录"))]
        self.badge = self.label(bar, "保留原件", "label", SUCCESS)
        self.badge.pack(side="right")
        self.toolbar = tk.Frame(self, bg=BG)
        self.toolbar.grid(row=1, sticky="ew", padx=p(14), pady=p(10))
        body = tk.Frame(self, bg=BG)
        body.grid(row=2, sticky="nsew", padx=p(14))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = tk.Frame(body, bg=CARD, padx=p(12), pady=p(10), width=p(306))
        left.grid(row=0, column=0, sticky="nsew", padx=(0, p(12)))
        left.grid_propagate(False)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        self.caption = self.label(left, "", "label")
        self.caption.grid(row=0, sticky="ew", pady=(0, p(8)))
        style = ttk.Style(self)
        style.configure("Jobs.Treeview", rowheight=p(43), background=CARD, fieldbackground=CARD,
                        foreground=TEXT, borderwidth=0, bordercolor=CARD, font=f["ui"])
        style.map("Jobs.Treeview", background=[("selected", SOFT)], foreground=[("selected", ACCENT)])
        self.listing = ttk.Treeview(left, columns=("name", "state"), style="Jobs.Treeview",
                                    show="", selectmode="browse", height=3)
        self.listing.column("name", width=p(166), minwidth=p(98))
        self.listing.column("state", width=p(92), minwidth=p(68), anchor="center", stretch=False)
        self.listing.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(left, command=self.listing.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.listing.configure(yscrollcommand=scroll.set)
        self.listing.tag_configure("error", foreground=DANGER)
        self.listing.tag_configure("ok", foreground=SUCCESS)
        self.listing.bind("<<TreeviewSelect>>", self.selected)
        self.listing.bind("<Double-1>", lambda _: self.edit() if not self.history and not self.busy else None)
        self.tools = tk.Frame(left, bg=CARD)
        self.tools.grid(row=2, columnspan=2, sticky="ew", pady=(p(8), 0))
        panel = tk.Frame(body, bg=CARD, padx=p(16), pady=p(12))
        panel.grid(row=0, column=1, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(2, weight=1)
        self.heading = self.label(panel, "", "section")
        self.heading.grid(row=0, sticky="ew")
        self.note = self.label(panel, "", "small", MUTED)
        self.note.grid(row=1, sticky="ew", pady=(p(5), p(10)))
        self.info = tk.Text(panel, width=1, height=1, padx=p(12), pady=p(10), font=f["small"],
                            wrap="char", bg=FIELD, fg=TEXT, bd=0, highlightthickness=0,
                            spacing3=p(6), relief="flat", state="disabled")
        self.info.grid(row=2, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(panel, command=self.info.yview)
        scroll.grid(row=2, column=1, sticky="ns")
        self.info.configure(yscrollcommand=scroll.set)
        for tag, color in (("title", ACCENT), ("ok", SUCCESS), ("danger", DANGER), ("dim", MUTED)):
            self.info.tag_configure(tag, foreground=color, font=f["small" if tag == "dim" else "label"])
        self.progress = progress = tk.Frame(self, bg=BG)
        progress.grid(row=3, sticky="ew", padx=p(18), pady=p(10))
        self.bars = []
        for i, text in enumerate(("整体进度", "当前任务")):
            progress.columnconfigure(i, weight=1, uniform="equal")
            label = self.label(progress, text, "small", MUTED)
            label.grid(row=0, column=i, sticky="ew", padx=p(6))
            bar = ttk.Progressbar(progress, maximum=1)
            bar.grid(row=1, column=i, sticky="ew", padx=p(6), pady=(p(5), 0))
            self.bars.append((label, bar))
        self.stats = tk.Frame(self, bg=CARD, padx=p(8), pady=p(7))
        self.stats.grid(row=3, sticky="ew", padx=p(14), pady=p(10))
        self.metrics = []
        for i in range(4):
            self.stats.columnconfigure(i, weight=1, uniform="stats")
            cell = tk.Frame(self.stats, bg=CARD)
            cell.grid(row=0, column=i, sticky="ew", padx=p(8))
            if i:
                tk.Frame(cell, width=1, height=p(25), bg=BORDER).pack(side="left", padx=(0, p(14)))
            name = self.label(cell, "指标", "small", MUTED)
            value = self.label(cell, "0", "compact", ACCENT)
            name.pack(side="left")
            value.pack(side="left", padx=p(10))
            self.metrics.append((name, value))
        foot = tk.Frame(self, bg=CARD, padx=p(14), pady=p(10))
        foot.grid(row=4, sticky="ew")
        self.run_btn = self.button(foot, "执行队列", self.execute, 112, "primary", "right")
        self.preview_btn = self.button(foot, "预览队列", self.preview, 96, "secondary", "right")
        self.cancel_btn = self.button(foot, "取消", self.cancel, 62, "link", "right")
        self.pause_btn = self.button(foot, "暂停", self.pause, 64, "secondary", "right")
        self.status = self.label(foot, "", "small", MUTED)
        self.status.pack(side="left", fill="x", expand=True)
        self.show(0)
        self.grab_set()
        self.timer = self.after(45, self.poll)

    def metrics_for(self, op, summary):
        pairs = {
            "history": (("来源项", "sources"), ("已完成", "completed"), ("可重试", "retryable"),
                        ("可检查撤销", "undoable")),
            "undo": (("可还原", "will_restore"), ("有冲突", "blocked"), ("不可撤销", "irreversible"),
                     ("本次还原", "restored")),
        }
        ordinary = (("已写入", "written"), ("已校验", "verified"), ("已删除", "deleted"), ("异常", "errors"))
        if "written" not in summary:
            ordinary = (("预计写入", "will_write"), ("预计跳过", "will_skip"),
                        ("预计删除", "will_delete"), ("异常", "errors"))
        for (caption, key), (label, number) in zip(pairs.get(op, ordinary), self.metrics):
            value = summary.get(key, 0)
            color = DANGER if value and key in ("deleted", "will_delete", "errors", "blocked", "retryable") else ACCENT
            label.configure(text=caption)
            number.configure(text=f"{value:,}" if summary else "—", fg=color)

    def label(self, parent, text, font="small", color=TEXT):
        return tk.Label(parent, text=text, font=self.fonts[font], fg=color, bg=parent["bg"],
                        anchor="w", width=1 if not text else 0, padx=0, pady=0, bd=0)

    def button(self, frame, text, command, width, kind="secondary", side="left"):
        b = Button(frame, self.p, text, command, kind=kind, width=width, height=34, font="label")
        b.pack(side=side, padx=(0, self.p(6)))
        return b

    def show(self, index):
        self.history = bool(index)
        self.result = self.token = self.request = None
        self.run_btn.update_style(text="确认执行" if self.history else "执行队列", kind="primary")
        for i, tab in enumerate(self.tabs):
            tab.update_style(active=i == index)
        for panel in (self.toolbar, self.tools):
            for widget in panel.winfo_children():
                widget.destroy()
        self.actions = []
        if self.history:
            self.files = recent()
            self.action("刷新记录", lambda: self.show(1))
            self.action("查看旧报告", self.old_report, 110)
            self.retry = self.action("预览重试", lambda: self.recover("retry"), 102, self.tools)
            self.undo = self.action("预览撤销", lambda: self.recover("undo"), 102, self.tools)
            self.action("本次密码", self.secret)
            self.label(self.toolbar, "仅本机签名记录可重试或撤销", color=MUTED).pack(side="right")
        else:
            self.add_btn = self.action("加入当前任务", self.add, 120)
            self.archive_btn = self.action("加入压缩任务", self.archive_menu, 120)
            self.update_btn = self.action("更新所选", lambda: self.add(True))
            self.action("打开方案", self.load)
            self.save_btn = self.action("保存方案", self.save)
            self.action("本次密码", self.secret)
            self.edit_btn = self.action("编辑", self.edit, 60, self.tools)
            self.up = self.action("上移", lambda: self.move(-1), 60, self.tools)
            self.down = self.action("下移", lambda: self.move(1), 60, self.tools)
            self.remove_btn = self.action("移除", self.remove, 60, self.tools)
        self.redraw(self.app.edit_index or 0 if not self.history else 0)

    def action(self, text, command, width=92, parent=None):
        widget = self.button(parent or self.toolbar, text, command, width)
        self.actions.append(widget)
        return widget

    def write(self, lines):
        self.info.configure(state="normal")
        self.info.delete("1.0", "end")
        for text, tag in lines:
            self.info.insert("end", text + "\n", tag)
        self.info.configure(state="disabled")

    def redraw(self, index=0):
        self.token = self.request = self.result = None
        self.listing.delete(*self.listing.get_children())
        rows = self.files if self.history else self.tasks
        self.caption.configure(text=("本机记录" if self.history else "按顺序执行") + f"   ·   {len(rows)}")
        for n, item in enumerate(rows):
            if self.history:
                name = datetime.fromtimestamp(item.stat().st_mtime).strftime("%m-%d    %H:%M:%S")
                label = item.stem[:7]
            else:
                title = Path(item["sources"][0]).name or item["sources"][0]
                name = f"{n + 1:02}    {title}"
                label = NAMES[item.get("operation", "organize")]
            self.listing.insert("", "end", str(n), values=(fit(name, self.fonts["ui"], self.p(159)), label))
        self.meter(0, 0, len(rows) if not self.history else 0)
        self.meter(1, 0, 0)
        self.metrics_for("history" if self.history else "queue", {})
        if rows:
            iid = str(min(index, len(rows)-1))
            self.listing.selection_set(iid)
            # A new or withdrawn transient has no scrollable viewport yet.
            if self.listing.winfo_ismapped():
                self.listing.see(iid)
        else:
            self.heading.configure(text="还没有执行记录" if self.history else "队列为空")
            self.note.configure(text="这里会显示执行结果和可恢复的操作。" if self.history else
                                "从主窗口加入任务，或打开一份 JSON 方案。")
            self.write([("先预览，再决定是否执行", "title"),
                        ("整理完成后会核对 SHA-256。默认保留原文件，加载方案时会清除删除授权。", ""),
                        ("撤销范围", "title"),
                        ("可还原未覆盖的移动和移动时改名。复制、覆盖、解压及清理空目录无法撤销。", "")])
        hint = "选中任务，在主窗口修改后点「更新所选」" if self.app.edit_index is not None else "方案不保存删除授权和密码"
        self.status.configure(text="选择一条记录查看详情" if self.history else hint)
        self.controls()

    def index(self):
        selection = self.listing.selection()
        return int(selection[0]) if selection else None

    def selected(self, event=None):
        i = self.index()
        if self.busy or i is None:
            return
        if self.history:
            if not self.result or self.result.get("run_id") != self.files[i].stem:
                self.start(dict(version=1, operation="history", run_id=self.files[i].stem))
        else:
            self.render()
        self.controls()

    def controls(self):
        i = self.index()
        idle = not self.busy
        if self.busy:
            self.stats.grid_remove()
            self.progress.grid()
        else:
            self.progress.grid_remove()
            self.stats.grid()
        for widget in self.tabs + self.actions:
            widget.update_style(enabled=idle)
        if self.history:
            data = self.result or {}
            summary = data.get("summary", {}) if data.get("operation") == "history" else data.get("history", {})
            self.retry.update_style(enabled=idle and bool(summary.get("retryable")))
            self.undo.update_style(enabled=idle and bool(summary.get("undoable")))
            self.badge.configure(text="本机执行记录", fg=ACCENT)
        else:
            has = idle and i is not None
            self.edit_btn.update_style(enabled=has and self.tasks[i].get("operation", "organize") == "organize")
            self.update_btn.update_style(enabled=has)
            self.remove_btn.update_style(enabled=has)
            self.up.update_style(enabled=has and i > 0)
            self.down.update_style(enabled=has and i+1 < len(self.tasks))
            self.add_btn.update_style(enabled=idle and len(self.tasks) < MAX_TASKS)
            self.archive_btn.update_style(enabled=idle and len(self.tasks) < MAX_TASKS)
            self.save_btn.update_style(enabled=idle and bool(self.tasks))
            risk = sum(bool(t.get("delete_source") or t.get("cleanup_empty")) for t in self.tasks)
            self.badge.configure(text=f"{risk} 个任务允许清理" if risk else "保留原件  ·  SHA-256 校验",
                                 fg=DANGER if risk else SUCCESS)
        self.run_btn.update_style(enabled=idle and bool(self.token))
        self.preview_btn.update_style(enabled=idle and bool(self.files if self.history else self.tasks),
                                      text="查看记录" if self.history else "预览队列")
        self.pause_btn.update_style(enabled=self.busy, text="暂停")
        self.cancel_btn.update_style(enabled=self.busy)

    def edit(self):
        index = self.index()
        if index is not None and self.tasks[index].get("operation", "organize") == "organize":
            self.close()
            self.app._edit_task(index)

    def reset_edit(self):
        self.app.edit_index = None
        self.app.queue_btn.update_style(text="方案与队列")

    def archive_menu(self):
        menu = tk.Menu(self.archive_btn, tearoff=False, font=self.fonts["ui"])
        menu.bind("<Unmap>", lambda _: self.after_idle(self.grab_set))
        for operation, title in (("archive_list", "浏览压缩包"), ("archive_test", "检测完整性"),
                                 ("per_folder", "按子文件夹压缩"), ("per_source", "按来源压缩"),
                                 ("merged", "合并压缩")):
            menu.add_command(label=title, command=lambda op=operation: self.add_archive(op))
        menu.tk_popup(self.archive_btn.winfo_rootx(),
                      self.archive_btn.winfo_rooty() + self.archive_btn.winfo_height())

    def add_archive(self, operation):
        opt = self.app._options()
        if not opt.source:
            messagebox.showwarning("无法加入任务", "请先在主窗口选择源文件夹。", parent=self)
            return
        task = dict(version=1, sources=[opt.source, *opt.extra_sources],
                    destination=opt.destination or str(Path(opt.source) / "整理结果"))
        if operation in ("archive_test", "archive_list"):
            task.update(operation=operation, archives={"depth": opt.archives.depth},
                        recursive=opt.recursive, archive_tool=opt.tool)
        else:
            task.update(operation="compress", compression={"mode": operation},
                        conflict="rename" if opt.conflict.value == "rename" else "skip")
        self.tasks.append(task)
        self.reset_edit()
        self.redraw(len(self.tasks)-1)

    def add(self, update=False):
        try:
            task = task_from_options(self.app._options())
        except ValueError as exc:
            messagebox.showwarning("无法加入任务", str(exc), parent=self)
            return
        index = self.index() if update else len(self.tasks)
        if update:
            self.tasks[index] = task
        else:
            self.tasks.append(task)
        self.reset_edit()
        self.redraw(index)

    def move(self, direction):
        i = self.index()
        j = i + direction
        self.tasks[i], self.tasks[j] = self.tasks[j], self.tasks[i]
        self.reset_edit()
        self.redraw(j)

    def remove(self):
        i = self.index()
        self.tasks.pop(i)
        self.reset_edit()
        self.redraw(i)

    def load(self):
        path = filedialog.askopenfilename(parent=self, title="打开方案", filetypes=[("JSON 任务", "*.json")])
        if path:
            try:
                tasks = read_tasks(path)
            except (OSError, ValueError, RuntimeError) as exc:
                messagebox.showerror("无法打开方案", str(exc), parent=self)
                return
            self.tasks[:] = tasks
            self.app.scheme_path = Path(path).resolve()
            self.app.delete_var.set(False)
            self.app._source_changed()
            self.password = None
            self.reset_edit()
            self.redraw()
            self.status.configure(text="已加载方案 · 删除原件和清理空目录均已关闭")

    def save(self):
        path = filedialog.asksaveasfilename(parent=self, title="保存方案", defaultextension=".json",
                                           filetypes=[("JSON 任务", "*.json")])
        if path:
            try:
                save_tasks(path, self.tasks)
            except (OSError, ValueError) as exc:
                messagebox.showerror("无法保存方案", str(exc), parent=self)
                return
            self.app.scheme_path = Path(path).resolve()
            self.app._start_scan()
            self.token = None
            self.controls()
            self.status.configure(text="已保存 · 不含密码和删除授权")

    def secret(self):
        value = simpledialog.askstring("本次密码", "传统 ZIP 密码，仅用于本次队列，留空清除", show="•", parent=self)
        if value is not None:
            self.password = value.encode() if value else None
            self.token = None
            self.controls()
            self.status.configure(text="密码已设置，仅保留至执行结束或关闭窗口" if value else "已清除本次密码")

    def old_report(self):
        path = filedialog.askopenfilename(parent=self, title="只读查看整理报告", initialdir=reports_dir(),
                                          filetypes=[("整理报告", "*.json")])
        if not path:
            return
        try:
            report, _ = _load_config(path)
            if report.get("app") != "TidyFiles" or report.get("report_version") != 1:
                raise ValueError("请选择 TidyFiles 整理报告")
            lines = [(f"{row['source']} → {row['target']}   {row['status']}", "") for row in report["files"][:500]]
        except (ValueError, OSError, TypeError, AttributeError, KeyError) as exc:
            messagebox.showerror("无法查看报告", str(exc), parent=self)
            return
        self.request = self.result = self.token = None
        self.metrics_for("history", {})
        self.heading.configure(text="整理报告 · 只读")
        self.note.configure(text="外部报告不能用于撤销或重试，仅显示前 500 项。")
        self.write(lines)
        self.controls()

    def preview(self):
        if self.history:
            self.result = None
            self.selected()
        else:
            self.start(dict(version=1, operation="queue", tasks=list(self.tasks)))

    def recover(self, operation):
        self.start(dict(version=1, operation=operation, run_id=self.files[self.index()].stem))

    def execute(self):
        if not self.token or self.busy:
            return
        op = self.request["operation"]
        s = self.result["summary"]
        if op == "undo":
            text = f"将还原 {s['will_restore']} 项。校验通过后移除对应的移动目标，冲突项不处理。"
        else:
            text = (f"预计写入 {s['will_write']} 个文件，删除 {s['will_delete']} 个原件，"
                    f"尝试清理 {s['cleanup_candidates']} 个空目录。")
            if op == "queue":
                count = sum(t.get("conflict") == "overwrite" for t in self.tasks)
                if count:
                    text += f"\n有 {count} 个任务允许覆盖已有文件，覆盖内容无法恢复。"
            text += "\n仅在完整写入并通过校验后清理已授权的源文件。"
        if messagebox.askokcancel("确认" + NAMES[op], text, default="cancel", icon="warning", parent=self):
            self.start(self.request, True)

    def start(self, request, execute=False):
        if self.busy:
            return
        args = SimpleNamespace(execute=execute, confirm=self.token if execute else None, details=True,
                               limit=1000, offset=0, password_stdin=False, run_id=None, control=None, cli=False)
        self.request, self.token, self.result = request, None, None
        self.start_index = self.index()
        self.busy = True
        self.listing.state(["disabled"])
        self.cancel_event = cancel = Control()
        self.controls()
        self.last.clear()
        self.finished = 0
        count = len(request.get("tasks", ())) or 1
        self.meter(0, 0, count)
        self.meter(1, 0, 0)
        self.status.configure(text="正在执行" if execute else "正在核对计划")
        self.heading.configure(text=NAMES[request["operation"]] + (" · 执行中" if execute else " · 读取中"))
        self.note.configure(text="可暂停或取消，已写入的文件会保留。")
        self.write([])
        password, path = self.password, self.app.scheme_path

        def progress(phase, **data):
            if phase in ("transfer", "media"):
                if phase == "media":
                    data["name"] = "检查媒体"
                self.last.append(data)
            else:
                self.messages.put((phase, data))
        cancel.notify = progress

        def work():
            try:
                result = dispatch(request, args, path, cancel, progress, password)
            except TransferCancelled:
                result = dict(status="cancelled")
            except Exception as exc:
                result = dict(status="failed", error={"message": str(exc)})
            self.messages.put(("done", result))

        threading.Thread(target=work, name="tidyfiles-queue", daemon=True).start()

    def pause(self):
        if self.cancel_event.paused.is_set():
            self.cancel_event.paused.clear()
            self.pause_btn.update_style(text="暂停")
            self.status.configure(text="已继续")
        else:
            self.cancel_event.paused.set()
            self.pause_btn.update_style(text="继续")
            self.status.configure(text="已请求暂停，等待当前读写结束")

    def cancel(self):
        self.cancel_event.set()
        self.status.configure(text="正在取消，已完成项不会回滚")
        self.pause_btn.update_style(enabled=False)
        self.cancel_btn.update_style(enabled=False)

    def meter(self, which, value, total, text=""):
        label, bar = self.bars[which]
        name = "整体进度" if which == 0 else "当前任务"
        value = min(value, total)
        label.configure(text=f"{name}    {value} / {total}    {text}")
        bar.configure(maximum=max(1, total), value=value)

    def poll(self):
        while not self.messages.empty():
            phase, data = self.messages.get()
            if not self.history and phase in ("scan", "plan", "execute", "paused", "resumed"):
                if "index" in data:
                    self.active = str(data["index"])
                if hasattr(self, "active") and self.listing.exists(self.active):
                    text = {"scan": "扫描中", "plan": "已就绪", "execute": "执行中",
                            "paused": "已暂停", "resumed": "执行中"}[phase]
                    self.listing.set(self.active, "state", text)
            if phase == "done":
                self.finish(data)
                if self.closing:
                    self.close()
                    return
            elif phase == "task_done":
                self.finished += 1
                self.meter(0, self.finished, data["tasks"])
                if not self.history:
                    index = str(data["index"])
                    name = self.listing.item(index, "values")[0]
                    self.listing.item(index, values=(name, LABELS.get(data["status"], data["status"])))
            elif phase == "paused":
                self.heading.configure(text="已暂停 · 等待继续")
                self.status.configure(text="已暂停，可继续或取消")
            elif phase == "resumed":
                self.heading.configure(text="已继续 · 正在执行")
            elif phase in ("scan", "execute"):
                self.meter(1, 0, data.get("total", 0), f"第 {data['index']+1} 项")
                self.status.configure(text="正在扫描" if phase == "scan" else "正在执行 · SHA-256 内容校验")
                if not self.history:
                    index = str(data["index"])
                    task = self.tasks[data["index"]]
                    self.listing.selection_set(index)
                    self.listing.see(index)
                    self.write([("当前任务", "title"), (describe(task), ""), ("来源", "title"),
                                ("\n".join(task["sources"]), ""), ("输出", "title"),
                                (task.get("destination", "只读检查"), ""),
                                ("已完成的文件会保留。取消后可从执行记录重试未完成项。", "dim")])
        if self.last:
            data = self.last.popleft()
            self.meter(1, data["done"], data["total"], data.get("name", "源项"))
        self.timer = self.after(45, self.poll)

    def finish(self, result):
        self.busy = False
        self.listing.state(["!disabled"])
        self.result = result
        status = result["status"]
        op = self.request["operation"]
        self.metrics_for(op, result.get("summary", {}))
        preview = result.get("mode") == "preview"
        if preview and op != "history" and status not in ("cancelled", "invalid"):
            self.token = result.get("plan_id")
            if op == "undo" and not result["summary"]["will_restore"]:
                self.token = None
        if not preview and op != "history":
            self.password = None
            self.app.delete_var.set(False)
            self.app.rules = replace(self.app.rules, cleanup_empty=False)
            self.app._rules_changed()
            self.app._start_scan()
            self.tasks[:] = [safe_task(t) for t in self.tasks]
        if op == "queue":
            if self.start_index is not None:
                self.listing.selection_set(str(self.start_index))
                self.listing.see(str(self.start_index))
            for item in result.get("results", []):
                idx, state = item["index"], item["status"]
                label = ("待执行" if preview else "已完成") if state == "ok" else LABELS.get(state, state)
                name = self.listing.item(str(idx), "values")[0]
                self.listing.item(str(idx), values=(name, label), tags=("ok" if state == "ok" else "error",))
        if op in ("history", "undo") and status != "cancelled":
            self.meter(0, 1, 1)
        action = "确认" + NAMES[op] if op in ("undo", "retry") else "确认执行" if self.history else "执行队列"
        self.run_btn.update_style(text=action,
                                  kind="danger" if op == "undo" or result.get("requires_confirmation") else "primary")
        self.status.configure(text=("预览 · " if preview and op != "history" else "") + LABELS.get(status, status)
                              + ("   ·   打开执行记录查看恢复选项" if op == "queue" and result.get("run_id") else ""),
                              fg=DANGER if status in ("partial", "failed", "invalid") else MUTED)
        self.controls()
        self.render()

    def render(self):
        data = self.result or {}
        s = data.get("summary", {})
        rows = data.get("details", ())
        lines = []
        if self.history:
            op = data.get("operation", "history")
            title = NAMES[op] + ("预览" if op != "history" and self.token else "")
            note = data.get("started", "")[:19].replace("T", "  ")
            if op == "history" and s:
                title = f"执行记录    ·    {s['tasks']} 个任务"
                note += "    ·    仅可撤销未覆盖的移动和移动时改名"
                rows = sorted(rows, key=lambda r: r.get("status") not in ("failed", "unconfirmed", "pending"))
                for r in data.get("results", ()):
                    if r.get("error"):
                        lines.append((r["error"]["message"], "danger"))
            elif op == "undo":
                note = "原路径被占用或目标已变化时保留两处文件。"
                priority = {"restore": 1, "already_undone": 2, "irreversible": 3}
                rows = sorted(rows, key=lambda r: priority.get(r["action"], 0))
            elif op == "retry":
                note = f"预计补写 {s['will_write']} 项 · 已完成项不重跑，保留原件，不覆盖"
        else:
            i = self.index()
            if i is None:
                return
            task = self.tasks[i]
            title = f"任务 {i+1:02}    {NAMES[task.get('operation', 'organize')]}"
            note = ("校验成功后删除原件" if task.get("delete_source") else "保留原件") + "   ·   "
            note += "含子目录" if task.get("recursive", True) else "仅第一层"
            if task.get("operation", "organize") == "organize":
                note += "   ·   " + ("整包成功后才可删除" if task.get("extract") else "写入后核验 SHA-256")
            if task.get("operation", "organize") == "organize":
                lines += [("整理规则", "title"), (describe(task).removeprefix("整理 · "), "")]
            lines += [("来源", "title"), ("\n".join(task["sources"]), "")]
            if task.get("destination"):
                lines.extend([("输出", "title"), (task["destination"], "")])
            results = data.get("results", [])
            if results:
                data = results[i]
                rows = [r for r in rows if r["index"] == i]
            elif not data:
                lines += [("编辑方案", "title"), ("选中整理任务后点「编辑」，在主窗口调整规则，再用「更新所选」保存修改。", "dim")]
        self.heading.configure(text=title)
        self.note.configure(text=note)
        if data.get("error"):
            lines.append((data["error"]["message"], "danger"))
        for issue in data.get("issues", ()):
            if not any(row.get("message") == issue["message"] for row in rows):
                lines.append((issue["message"], "danger"))
        if rows:
            lines.append(("逐项结果" if data.get("mode") == "execute" or data.get("operation") == "history" else "预览明细", "title"))
        for row in rows:
            action = row.get("status") or row.get("action") or ("media_issue" if row["kind"] == "media_issue" else "")
            label = "已撤销" if row.get("undone") else LABELS.get(action, action)
            color = "danger" if action in {"failed", "changed", "occupied", "missing", "unsafe_path", "error", "media_issue"} else ""
            name = row.get("member") or row.get("path") or row.get("source") or "—"
            if row.get("target"):
                name += "  →  " + row["target"]
            lines.append((f"{label}    {name}", color))
            if row.get("message"):
                lines.append((row["message"], color or "dim"))
        if self.result and self.result.get("truncated"):
            lines.append(("仅显示部分明细，执行记录可用 JSON history 和 --offset 分页查询。", "dim"))
        self.write(lines)

    def close(self):
        if self.busy:
            if messagebox.askokcancel("任务正在运行", "取消后关闭窗口？已完成的操作将保留。",
                                      default="cancel", parent=self):
                self.closing = True
                self.cancel()
            return
        self.after_cancel(self.timer)
        self.password = None
        self.app.queue_dialog = None
        self.grab_release()
        self.destroy()
