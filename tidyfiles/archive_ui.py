# SPDX-License-Identifier: GPL-3.0-or-later
"""Archive browser, integrity checks and ZIP creation. No I/O on the Tk thread."""
from __future__ import annotations

import queue
import re
import threading
import tkinter as tk
from dataclasses import dataclass, replace
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from .archive_jobs import MODES, compress, prepare
from .archives import MAX_DEPTH, ArchiveOptions, TransferCancelled, check_cancel, is_junk
from .gui_preview import ACTIONS, build_preview, scan
from .organizer import ConflictPolicy
from .paths import human_size
from .tasks import normalize_suffixes
from .widgets import (
    ACCENT, BG, BORDER, CARD, DANGER, FIELD, MUTED, SOFT, SUCCESS, TEXT, WARNING,
    Button, Check, FileTable, draw_icon, fit, icon, rounded,
)


@dataclass(slots=True)
class Row:
    source: Path
    cells: tuple[str, str, str, str]
    note: str
    target: str = ""
    member: Path | None = None
    checked: str = ""
    color: str = MUTED


class Members(FileTable):
    """Keep rendering proportional to visible rows, even for long manifests."""
    def __init__(self, parent, dialog):
        super().__init__(parent, dialog.p, dialog.details, dialog.toggle)
        self.toggle = dialog.toggle
        self.bind("<space>", lambda _: dialog.toggle())
        self.bind("<Double-Button-1>", lambda e: dialog.toggle() if e.y >= self.header and e.x > self.p(60) else None)
        self.headings = ()

    def _click(self, event):
        super()._click(event)
        if event.y >= self.header and self.rows and event.x <= self.p(60):
            index = self.first + int((event.y-self.header)/self.line)
            if index == self.index:
                self.toggle()

    def show(self, headings, rows):
        if self.headings != headings:
            self.first = self.index = 0
        self.headings = headings
        self.rows = rows
        self.index = min(self.index, max(0, len(rows)-1))
        self.on_select(rows[self.index] if rows else None)
        self._schedule()

    def _paint(self):
        self._paint_id = None
        self.delete("all")
        p, n = self.p, len(self.rows)
        self.first = max(0, min(self.first, n-self.capacity))
        w = self.winfo_width()
        if n > self.capacity:
            self.bar.place(relx=1, y=self.header, anchor="ne", relheight=1, height=-self.header)
            self.bar.set(self.first/n, (self.first+self.capacity)/n)
            w -= self.bar.winfo_reqwidth()
        else:
            self.bar.place_forget()
        self.create_rectangle(0, 0, w, self.header, fill=FIELD, outline="")
        starts = (p(14), int(w*.39), int(w*.54), w-p(106), w)
        for left, label in zip(starts, self.headings):
            self.create_text(left, self.header/2, text=label, font=p.fonts["label"], fill=MUTED, anchor="w")
        for i in range(self.first, min(n, self.first+self.capacity)):
            row = self.rows[i]
            y = self.header + (i-self.first)*self.line
            cy = y + self.line/2
            group = row.member is None
            active = self.index == i
            bg = SOFT if active else "#F2F6FC" if group else CARD
            self.create_rectangle(0, y, w, y+self.line, fill=bg, outline="")
            if active:
                self.create_rectangle(0, y, p(3), y+self.line, fill=ACCENT, outline="")
            x = p(14 if group else 36)
            if row.checked:
                on = row.checked in ("yes", "some")
                rounded(self, x, cy-p(7), x+p(14), cy+p(7), p(3), ACCENT if on else CARD, ACCENT if on else "#8F9FB5")
                if on and row.checked == "yes":
                    self.create_line(x+p(3), cy, x+p(6), cy+p(3), x+p(11), cy-p(3),
                                     fill=CARD, width=p(2), joinstyle="round")
                elif on:
                    self.create_line(x+p(3), cy, x+p(11), cy, width=p(2), fill=CARD)
                x += p(22)
            glyph = "warning" if row.color == DANGER else "folder" if self.headings[0] == "文件夹" else "archive" if group else "file"
            draw_icon(self, glyph, x, cy-p(8), p(16), DANGER if row.color == DANGER else ACCENT if group else MUTED)
            for j, text in enumerate(row.cells):
                left = starts[j] if j else x+p(23)
                font = p.fonts["label" if group and not j else "small"]
                color = row.color if j == 3 or row.color == DANGER and j == 2 else TEXT if j in (0, 2) else MUTED
                self.create_text(left, cy, text=fit(text, font, starts[j+1]-left-p(9)),
                                 fill=color, anchor="w", font=font)
            self.create_line(p(14), y+self.line-1, w, y+self.line-1, fill=BORDER)


def _members(options, view, search, event):
    selected = {(row.item.entry.source, row.output.member): row for row in view.files if row.output.member}
    rows, visible = [], set()
    for item, info in zip((i for i in view.plan.files if i.archive), view.packages):
        check_cancel(event)
        archive = item.archive
        source = item.entry.source
        count = len(item.outputs)
        status = view.disposition(info, options.delete_source)
        note = f"{info.note}  ·  {status}"
        children, checked = [], 0
        for m in archive.members:
            check_cancel(event)
            if search and search not in str(m.path).replace("\\", "/").casefold() and search not in source.name.casefold():
                continue
            key = source, m.path
            row = selected.get(key)
            eligible = (m.category.key in options.selected and options.rules.filters.matches(
                m.path, m.size, item.entry.mtime_ns) and (
                not options.archives.suffixes or m.path.name.casefold().endswith(options.archives.suffixes))
                and not (options.archives.ignore_junk and is_junk(m.path)))
            if eligible:
                visible.add(key)
            if row:
                checked += 1
                target = str(row.target.relative_to(view.plan.destination))
                action = ACTIONS[row.action]
                color = {"extract": SUCCESS, "error": DANGER, "overwrite": DANGER}.get(row.action, WARNING)
                message = row.error or note
            else:
                target = "—"
                action = "未勾选" if eligible else "已筛除"
                message = note if eligible else "被后缀、杂项、文件类型或高级规则筛除  ·  保留原包"
                color = MUTED
            children.append(Row(source, (m.path.as_posix(), human_size(m.size), target, action),
                                message, str(row.target) if row else "", m.path,
                                "yes" if row else "no" if eligible else "", color))
        if search and not children and search not in source.name.casefold():
            continue
        available = sum(bool(c.checked) for c in children)
        state = "some" if 0 < checked < len(children) else "yes" if checked else "no" if available else ""
        rows.append(Row(source, (str(item.entry.relative) if len(view.plan.roots) == 1 else str(source),
                                 f"{count} / {len(archive.members)}", info.note,
                                 "不可用" if archive.error else "保留原包" if "保留" in status else "成功后删除"),
                        note, str(view.plan.destination), checked=state,
                        color=DANGER if archive.error or "删除" in status else SUCCESS))
        rows.extend(children)
    summary = f"{len(view.packages)} 个包    已选 {len(selected):,} 项    普通文件 {len(view.files)-len(selected):,} 项"
    return rows, summary, visible


def _jobs(batch, packing):
    rows = []
    labels = {"failed": "失败", "verified": "检测通过", "listed": "待检测", "skip": "跳过",
              "compress": "待压缩", "renamed": "自动改名", "compressed": "已压缩"}
    for job in batch.jobs:
        status = labels[job.status]
        output = job.error or (job.target.name if packing else job.archive.backend)
        reason = "压缩保留原件" if packing else "只读检测，不写入输出目录"
        rows.append(Row(job.source, (job.source.name, f"{job.count} 项", output, status),
                        job.error or f"{status}  ·  {human_size(job.size)}  ·  {reason}",
                        str(job.target or ""), color=DANGER if job.error else SUCCESS
                        if job.status in {"verified", "compressed"} else WARNING if job.status == "skip" else ACCENT))
    for issue in batch.issues:
        rows.append(Row(issue.path, (issue.path.name, "—", issue.message, "跳过"), issue.message, color=DANGER))
    failures = sum(bool(j.error) for j in batch.jobs) + len(batch.issues)
    successes = sum(j.status in {"verified", "compressed"} for j in batch.jobs)
    summary = f"{len(batch.jobs)} 个包    {sum(j.count for j in batch.jobs):,} 个文件"
    if successes or failures:
        summary += f"    成功 {successes}    异常 {failures}"
    return rows, summary, set()


class ArchiveDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root, bg=BG)
        self.app, self.p = app, app.p
        p = self.p
        self.title("压缩包工具 · TidyFiles")
        self.transient(app.root)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(p(990), sw-p(36)), min(p(680), sh-p(90))
        self.geometry(f"{w}x{h}+{max(0,(sw-w)//2)}+{max(0,(sh-h)//2-p(24))}")
        self.minsize(min(w, p(810)), min(h, p(480)))
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _: self.close())
        if p.aqua:
            self.bind("<Command-w>", lambda _: self.close())
        self.base = replace(app._options(), media=None)
        opts = self.base.archives
        self.password = app.password
        self.cached = app.inventory
        self.last_view = None
        self.selected = opts.members
        self.visible = set()
        self.busy = self.running = self.closing = False
        self.event = threading.Event()
        self.messages = queue.SimpleQueue()
        self.token = 0
        self.timer = None
        self.tab = 0
        self.batch = None
        self.depth = tk.StringVar(value=str(opts.depth))
        self.suffixes = tk.StringVar(value=", ".join(opts.suffixes))
        self.junk = tk.BooleanVar(value=opts.ignore_junk)
        self.only = tk.BooleanVar(value=opts.only)
        self.search = tk.StringVar()
        self.mode = tk.StringVar(value=MODES["per_folder"])
        self.name = tk.StringVar(value="合并.zip")
        self.skip = tk.BooleanVar(value=self.base.conflict is ConflictPolicy.SKIP)
        self._build()
        for var in (self.depth, self.suffixes, self.name, self.search):
            var.trace_add("write", lambda *_: self.refresh())
        self.show(0)
        self.poll = self.after(40, self._poll)

    def _entry(self, parent, var, width=11):
        return tk.Entry(parent, textvariable=var, width=width, bg=CARD, fg=TEXT, relief="flat",
                        highlightbackground="#C8D3E4", highlightcolor=ACCENT, highlightthickness=1,
                        font=self.p.fonts["small"], bd=self.p(6))

    def _build(self):
        p, label = self.p, self.app._label
        bar = tk.Frame(self, bg=CARD, padx=p(18), pady=p(9))
        bar.pack(fill="x")
        icon(bar, p, "archive", size=21).pack(side="left", padx=(0, p(8)))
        label(bar, "压缩包工具", "section").pack(side="left", padx=(0, p(24)))
        self.tabs = []
        for i, text in enumerate(("浏览与提取", "完整性检测", "压缩文件夹")):
            button = Button(bar, p, text, lambda j=i: self.show(j), kind="tab", height=34, width=114, font="button")
            button.pack(side="left", padx=p(2))
            self.tabs.append(button)
        Button(bar, p, "刷新清单", lambda: self.refresh(force=True)).pack(side="right")
        foot = tk.Frame(self, bg=CARD, padx=p(18), pady=p(10))
        foot.pack(side="bottom", fill="x")
        self.action = Button(foot, p, "应用到整理", self.start, kind="primary", width=130, height=36, font="button")
        self.action.pack(side="right")
        self.cancel = Button(foot, p, "关闭", self.close, kind="secondary", width=92, height=36)
        self.cancel.pack(side="right", padx=p(10))
        self.summary = label(foot, "", "button", ACCENT)
        self.summary.pack(side="left", fill="x", expand=True)
        self.tools = tk.Frame(self, bg=CARD, padx=p(18), pady=p(9))
        self.tools.pack(fill="x", pady=(1, 0))
        self.read = tk.Frame(self.tools, bg=CARD)
        label(self.read, "展开层数", "label").pack(side="left", padx=(0, p(6)))
        ttk.Combobox(self.read, textvariable=self.depth, width=3, state="readonly", font=p.fonts["small"],
                     values=list(range(1, MAX_DEPTH+1))).pack(side="left")
        self.secret = Button(self.read, p, "ZIP 密码…", self._secret, kind="secondary", width=106, height=31)
        if self.base.tool != "bsdtar":
            self.secret.pack(side="right")
        self.filters = tk.Frame(self.read, bg=CARD)
        label(self.filters, "后缀", "label").pack(side="left", padx=(p(16), p(6)))
        self._entry(self.filters, self.suffixes, 13).pack(side="left")
        Check(self.filters, p, "过滤系统杂项", self.junk, self.refresh).pack(side="left", padx=p(14))
        Check(self.filters, p, "仅提取包内文件", self.only, self.refresh).pack(side="left")
        self.pack_tools = tk.Frame(self.tools, bg=CARD)
        combo = ttk.Combobox(self.pack_tools, textvariable=self.mode, values=list(MODES.values()), width=19,
                             font=p.fonts["small"], state="readonly")
        combo.pack(side="left")
        combo.bind("<<ComboboxSelected>>", lambda _: self._pack_mode())
        self.name_entry = self._entry(self.pack_tools, self.name, 17)
        Check(self.pack_tools, p, "跳过同名包", self.skip, self.refresh).pack(side="right")
        Check(self.pack_tools, p, "过滤系统杂项", self.junk, self.refresh).pack(side="right", padx=p(14))
        body = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        body.pack(fill="both", expand=True, padx=p(16), pady=p(12))
        self.find = tk.Frame(body, bg=CARD, padx=p(13), pady=p(7))
        label(self.find, "搜索包名或路径", "label").pack(side="left", padx=(0, p(9)))
        self._entry(self.find, self.search).pack(side="left", expand=True, fill="x")
        for text, callback in (("全选结果", lambda: self.select(True)), ("清空结果", lambda: self.select(False)),
                               ("重置筛选", self.reset)):
            Button(self.find, p, text, callback, width=78).pack(side="left", padx=(p(4), 0))
        self.hint = label(body, "", color=MUTED)
        self.panel = tk.Frame(body, bg=FIELD, padx=p(14), pady=p(8))
        self.panel.pack(side="bottom", fill="x")
        line = tk.Frame(self.panel, bg=FIELD)
        line.pack(fill="x")
        Button(line, p, "查看完整路径", self._details_window, glyph="external", height=24).pack(side="right")
        self.note = label(line, "", "label", TEXT)
        self.note.pack(fill="x", expand=True)
        self.fields = []
        for text in ("来源", "输出"):
            line = tk.Frame(self.panel, bg=FIELD)
            line.pack(fill="x")
            label(line, text, color=MUTED).pack(side="left", padx=(0, p(10)))
            var = tk.StringVar()
            field = tk.Entry(line, textvariable=var, state="readonly", readonlybackground=FIELD, fg=TEXT,
                             font=p.fonts["small"], relief="flat", bd=0, highlightthickness=0)
            field.pack(fill="x", expand=True)
            self.fields.append((field, var))
        container = tk.Frame(body, bg=CARD)
        container.pack(fill="both", expand=True, side="bottom")
        self.table = Members(container, self)
        self.table.pack(fill="both", expand=True)
        self.table.bind("<Configure>", lambda _: self.details(self.current()), add=True)

    def show(self, index):
        if self.running:
            return
        p = self.p
        self.tab = index
        for i, button in enumerate(self.tabs):
            button.update_style(active=i == index)
        for widget in (self.read, self.filters, self.find, self.hint, self.pack_tools):
            widget.pack_forget()
        self.table.show((), [])
        if index == 2:
            self.pack_tools.pack(fill="x")
            self._pack_mode()
        else:
            self.read.pack(fill="x")
            self.secret.update_style(text="修改密码…" if self.password else "ZIP 密码…")
            if index == 0:
                self.filters.pack(side="left")
                self.find.pack(fill="x", before=self.panel)
            else:
                self.hint.configure(text="检测所有成员，忽略提取筛选。ZIP 检查 CRC，TAR 检查结构、长度和压缩流。")
                self.hint.pack(fill="x", padx=p(14), pady=p(11), before=self.panel)
            self.refresh()

    def _pack_mode(self):
        mode = self.mode.get()
        self.name_entry.pack_forget()
        if mode == MODES["merged"]:
            self.name_entry.pack(side="left", padx=self.p(12))
        note = ("只压缩各一级子目录，根目录散文件不入包。" if mode == MODES["per_folder"] else
                "每个源文件夹生成一个 ZIP。" if mode == MODES["per_source"] else
                "所有源文件夹和散文件合入一个 ZIP。")
        self.hint.configure(text=note + " 递归包含子目录，排除输出位置。保留原件，同名默认改名。")
        self.hint.pack(fill="x", padx=self.p(14), pady=self.p(11), before=self.panel)
        self.refresh()

    def _secret(self):
        if self.running:
            return
        value = simpledialog.askstring("传统加密 ZIP", "输入本批已知的 ZipCrypto 密码。留空清除，不保存。",
                                       show="*", parent=self)
        if value is not None:
            self.password = value.encode() or None
            self.secret.update_style(text="修改密码…" if self.password else "ZIP 密码…")
            self.refresh(force=True)
        self.grab_set()

    def reset(self):
        self.selected = None
        self.only.set(False)
        self.junk.set(False)
        self.suffixes.set("")
        self.search.set("")
        self.refresh()

    def current(self):
        return self.table.rows[self.table.index] if self.table.rows else None

    def details(self, row):
        if row:
            source = str(row.source) + (f"   ›   {row.member}" if row.member else "")
            target, message, color = row.target, row.note, row.color
        else:
            source, target, message, color = self.base.source, self.base.destination, "请选择一行查看详情", MUTED
        self.note.configure(text=fit(message, self.p.fonts["label"], max(self.p(590), self.panel.winfo_width()-self.p(165))),
                            fg=color)
        self.full_details = f"{message}\n\n来源\n{source}\n\n输出\n{target or '—'}"
        for (entry, var), value in zip(self.fields, (source, target)):
            var.set(fit(value or "—", self.p.fonts["small"], max(self.p(670), self.panel.winfo_width()-self.p(78))))

    def _details_window(self):
        dialog = tk.Toplevel(self, bg=CARD)
        dialog.title("路径与处理说明")
        dialog.transient(self)
        body = tk.Text(dialog, font=self.p.fonts["ui"], fg=TEXT, wrap="char", width=62, height=12,
                       padx=self.p(16), pady=self.p(14), bd=0, highlightthickness=0)
        bar = ttk.Scrollbar(dialog, command=body.yview)
        bar.pack(side="right", fill="y")
        body.configure(yscrollcommand=bar.set)
        body.pack(fill="both", expand=True)
        body.insert("1.0", self.full_details)
        body.configure(state="disabled")
        body.focus_set()
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        dialog.grab_set()
        self.wait_window(dialog)
        if self.winfo_exists():
            self.grab_set()

    def toggle(self):
        row = self.current()
        if row and row.checked:
            keys = self._keys(row)
            self.select(self.selected is not None and not keys <= self.selected, row)

    def _keys(self, row):
        if not row:
            return self.visible
        if row.member:
            return {(row.source, row.member)}
        return {key for key in self.visible if key[0] == row.source}

    def select(self, include, row=None):
        if self.tab or self.running or self.cached is None:
            return
        keys = self._keys(row)
        if self.selected is None:
            self.selected = frozenset((source, member.path)
                                      for source, action in self.cached.result.archives.items()
                                      for member in action.members)
        self.selected = self.selected | keys if include else self.selected - keys
        self.refresh(delay=20)

    def options(self):
        if self.tab == 2:
            destination = self.base.destination or str(Path(self.base.source) / "整理结果")
            return replace(self.base, destination=destination, recursive=True, archives=ArchiveOptions(ignore_junk=self.junk.get()),
                           conflict=ConflictPolicy.SKIP if self.skip.get() else ConflictPolicy.RENAME)
        if self.tab == 1:
            destination = self.base.destination or str(Path(self.base.source) / "整理结果")
            return replace(self.base, destination=destination, archives=ArchiveOptions(int(self.depth.get())))
        opts = ArchiveOptions(int(self.depth.get()), normalize_suffixes(
            re.split(r"[,，;\s]+", self.suffixes.get().strip()) if self.suffixes.get().strip() and not self.tab else ()),
            self.selected, self.junk.get(), self.only.get())
        return replace(self.base, extract=True, archives=opts)

    def refresh(self, force=False, delay=110, execute=False):
        if self.running or self.closing:
            return
        if force:
            self.cached = None
        if self.timer:
            self.after_cancel(self.timer)
        self.token += 1
        self.event.set()
        self.busy = True
        self.running = execute
        self.summary.configure(text="正在处理…" if execute else "正在更新清单…", fg=MUTED)
        self.action.update_style(text=("应用到整理", "开始检测", "开始压缩")[self.tab], enabled=False)
        self.cancel.update_style(text="取消" if execute else "关闭")
        self.timer = self.after(0 if execute else delay, self._launch, execute)

    def _launch(self, execute):
        self.timer = None
        try:
            options = self.options()
        except ValueError as error:
            self._error(str(error))
            return
        self.event = event = threading.Event()
        token, messages, engine = self.token, self.messages, self.app.organizer
        tab, cached, password = self.tab, self.cached, self.password
        previous = self.last_view
        search = self.search.get().casefold().replace("\\", "/").strip()
        mode = next(k for k, v in MODES.items() if v == self.mode.get())
        name, batch = self.name.get(), self.batch

        def worker():
            try:
                reusable = None
                if tab == 0:
                    inventory, dest = scan(engine, options, cached, event, password)
                    if previous and inventory is previous[0] and options == previous[1]:
                        view = previous[2]
                    else:
                        view = build_preview(engine, options, inventory, dest, event, desktop=False, password=password)
                    reusable = inventory, options, view
                    data = _members(options, view, search, event)
                    result = None
                else:
                    inventory = cached
                    if execute and tab == 2:
                        result = compress(batch, event)
                    else:
                        result = prepare(engine, options, "compress" if tab == 2 else "archive_test", event,
                                         verify=execute, password=password, mode=mode, name=name)
                    data = _jobs(result, tab == 2)
                check_cancel(event)
                messages.put((token, inventory, result, data, reusable, ""))
            except TransferCancelled:
                messages.put((token, None, None, None, None, "已取消，保留原件"))
            except Exception as error:
                messages.put((token, None, None, None, None, str(error)))

        threading.Thread(target=worker, name="tidyfiles-archives", daemon=False).start()

    def _error(self, message):
        self.running = self.busy = False
        self.cancel.update_style(text="关闭")
        self.summary.configure(text=fit(message, self.p.fonts["button"], self.p(495)), fg=DANGER)
        self.table.show((), [])
        self.full_details = message
        self.note.configure(text=fit(message, self.p.fonts["label"], self.p(720)), fg=DANGER)

    def _poll(self):
        while not self.messages.empty():
            token, inventory, batch, data, reusable, error = self.messages.get()
            if token != self.token:
                continue
            if self.closing:
                self.running = False
                self.close()
                return
            if error:
                self._error(error)
                continue
            self.cached, self.batch = inventory, batch
            self.last_view = reusable
            executed = self.running
            self.busy = self.running = False
            rows, summary, self.visible = data
            headings = (("外层包 / 内部成员", "已选 / 大小", "预计输出 / 说明", "处理"),
                        ("压缩包", "文件数", "工具 / 诊断", "检测结果"),
                        ("文件夹", "文件数", "输出 ZIP", "处理"))[self.tab]
            self.table.show(headings, rows)
            if not rows:
                summary = ("没有匹配的包或成员", "没有可检测的压缩包", "没有可压缩的目录，请检查压缩方式")[self.tab]
            self.summary.configure(text=summary, fg=ACCENT if rows else MUTED)
            self.cancel.update_style(text="关闭")
            self.action.update_style(enabled=not self.tab or bool(batch.jobs) and (
                self.tab == 1 or not executed and any(j.status != "skip" for j in batch.jobs)))
            if self.tab == 2 and executed:
                self.app._start_scan()
        self.poll = self.after(40, self._poll)

    def start(self):
        if self.busy:
            return
        if self.tab == 0:
            app = self.app
            app.archives = self.options().archives
            app.password = self.password
            app.inventory = self.cached
            app.extract_var.set(True)
            app.media = None
            app._rules_changed()
            app.tab = "files"
            self.close()
            if not app.tools_detected and not app.probe_pending:
                app._probe()
            app._schedule(delay=0)
        elif self.tab == 1:
            self.refresh(execute=True)
        elif messagebox.askokcancel("确认压缩", f"将 ZIP 写入 {self.batch.destination}\n保留所有原件和已有压缩包。",
                                    parent=self, default="cancel"):
            self.refresh(execute=True)

    def close(self):
        self.event.set()
        if self.running:
            self.closing = True
            self.summary.configure(text="正在取消并清理临时文件…")
            return
        if self.timer:
            self.after_cancel(self.timer)
        self.after_cancel(self.poll)
        self.password = None
        self.app.archive_dialog = None
        self.destroy()
