# SPDX-License-Identifier: GPL-3.0-or-later
"""Tkinter desktop interface for TidyFiles."""

from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from collections import deque
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .advanced import Advanced, rule_summary
from .archives import ArchiveOptions, TOOL_LABELS, TransferCancelled, find_7zip, find_bsdtar
from .archive_ui import ArchiveDialog
from .categories import CATEGORIES
from .gui_preview import FileRow, Inventory, Options, Preview, build_preview, scan
from .history import journal
from .organizer import ConflictPolicy, ExecutionResult, Operation, Organizer, ProgressEvent
from .paths import human_size
from .rules import Rules
from .recovery import snapshot
from .tasks import task_from_options, task_options
from .settings import load_settings, save_settings
from .widgets import (
    ACCENT, BG, BORDER, CARD, DANGER, FIELD, MUTED, SOFT, SUCCESS, TEXT, WARNING,
    Button, Check, FileTable, ScrollPanel, Theme, bind_return, fit, icon,
)

REPO_URL = "https://github.com/Artorias-Adon/tidyfiles"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
POLICIES = {policy.label: policy for policy in ConflictPolicy}
TOOLS = {label: key for key, label in TOOL_LABELS.items()}


class TidyFilesApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.p = Theme(root)
        self.fonts = self.p.fonts
        self.refresh_key = "⌘R" if self.p.aqua else "F5"
        settings = load_settings()
        self.organizer = Organizer()
        self.rules = Rules()
        self.media = self.media_dialog = None
        self.extra_sources = ()
        self.source_var = tk.StringVar(value=settings["source"])
        self.destination_var = tk.StringVar(value=settings["destination"])
        self.restored_source = bool(settings["source"])
        self.restored_destination = bool(settings["destination"])
        self.recursive_var = tk.BooleanVar(value=settings["recursive"])
        self.categorize_var = tk.BooleanVar(value=settings["categorized"])
        self.delete_var = tk.BooleanVar(value=False)
        self.extract_var = tk.BooleanVar(value=False)
        self.tool_label = tk.StringVar(value=TOOL_LABELS["auto"])
        self.seven_zip = ""
        self.archives = ArchiveOptions()
        self.archive_dialog = self.password = None
        self.queue_dialog = self.scheme_path = self.edit_index = None
        self.tasks = []
        self.conflict_label_var = tk.StringVar(value=ConflictPolicy(settings["conflict"]).label)
        self.category_vars = {
            c.key: tk.BooleanVar(value=c.key in settings["selected_categories"]) for c in CATEGORIES
        }
        self.inventory: Inventory | None = None
        self.preview: Preview | None = None
        self.tab = "files"
        self.worker_queue = queue.SimpleQueue()
        self.latest_progress: deque[ProgressEvent] = deque(maxlen=1)
        self.generation = 0
        self.scan_cancel = threading.Event()
        self.scan_timer = None
        self.replan_after_scan = False
        self.detail_window = None
        self.probe_pending = False
        self.custom_probe = False
        self.tools_detected = False
        self.scanning = self.busy = self.closing = False
        self.cancel_event = threading.Event()
        self.last_output = self.last_report = None

        self._configure_window(settings.get("geometry", ""))
        self._build_header()
        self._build_body()
        self._build_footer()
        self._update_controls()
        self._delete_changed()
        self._idle()
        self.source_var.trace_add("write", self._source_changed)
        self.destination_var.trace_add("write", self._destination_changed)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.bind("<Control-o>", lambda e: self._browse(True))
        root.bind("<F5>", lambda e: self._start_scan())
        root.bind("<Control-Return>", lambda e: self._start_run())
        root.bind("<Escape>", lambda e: self._cancel())
        if self.p.aqua:
            root.bind("<Command-o>", lambda e: self._browse(True))
            root.bind("<Command-r>", lambda e: self._start_scan())
            root.bind("<Command-Return>", lambda e: self._start_run())
            root.bind("<Command-w>", lambda e: self._on_close())
            root.createcommand("::tk::mac::Quit", self._on_close)
        self.poll = root.after(50, self._drain_queue)
        if self.source_var.get().strip():
            self._schedule(delay=250)

    def _configure_window(self, geometry):
        root, p = self.root, self.p
        root.configure(bg=BG)
        root.title("TidyFiles · 文件整理助手")
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        max_w, max_h = max(640, sw-p(32)), max(400, sh-p(94))
        min_w, min_h = min(p(840), max_w), min(p(510), max_h)
        root.minsize(min_w, min_h)
        w, h = min(p(1140), max_w), min(p(820), max_h)
        x, y = (sw-w)//2, max(0, (sh-h)//2-p(24))
        match = re.fullmatch(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)", geometry)
        if match:
            width, height, left, top = map(int, match.groups())
            if min_w <= width <= sw and min_h <= height <= sh:
                w, h = min(width, max_w), min(height, max_h)
                x, y = max(0, min(left, sw-w)), max(0, min(top, sh-h-p(72)))
        root.geometry(f"{w}x{h}+{x}+{y}")
        try:
            self._logo = tk.PhotoImage(file=str(ASSETS_DIR / "icon_64.png"))
            root.iconphoto(True, self._logo)
            self._header_logo = (self._logo.subsample(2) if p.scale < 1.3 else
                                 tk.PhotoImage(file=str(ASSETS_DIR / "logo_48.png")))
        except tk.TclError:
            self._header_logo = None

        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("TCombobox", foreground=TEXT, fieldbackground=CARD, background=FIELD,
                        arrowcolor=MUTED, arrowsize=p(15), bordercolor="#C8D3E4",
                        darkcolor=CARD, lightcolor=CARD, padding=(p(7), p(4)))
        style.map("TCombobox", fieldbackground=[("disabled", FIELD), ("readonly", CARD)],
                  selectbackground=[("readonly", CARD)], selectforeground=[("readonly", TEXT)],
                  bordercolor=[("focus", ACCENT)])
        root.option_add("*TCombobox*Listbox.font", self.fonts["small"])
        style.configure("Vertical.TScrollbar", background="#C5D0E1", troughcolor=FIELD,
                        bordercolor=FIELD, darkcolor=FIELD, lightcolor=FIELD, arrowsize=p(13))
        style.configure("Horizontal.TProgressbar", troughcolor=BORDER, background=ACCENT,
                        borderwidth=0, thickness=p(4), lightcolor=ACCENT, darkcolor=ACCENT)
        root.grid_columnconfigure(0, weight=1)
        root.grid_rowconfigure(1, weight=1)

    def _label(self, parent, text="", font="small", color=TEXT, **kwargs):
        return tk.Label(parent, text=text, font=self.fonts[font], fg=color, bg=parent["bg"],
                        bd=0, padx=0, pady=0, anchor="w", **kwargs)

    def _build_header(self):
        p = self.p
        bar = tk.Frame(self.root, bg=CARD, padx=p(20), pady=p(9))
        bar.grid(row=0, column=0, sticky="ew")
        if self._header_logo:
            self._label(bar, image=self._header_logo).pack(side="left", padx=(0, p(9)))
        self._label(bar, "TidyFiles", "title").pack(side="left")
        tk.Frame(bar, bg=BORDER, width=1, height=p(18)).pack(side="left", padx=p(14))
        self.advanced_btn = Button(bar, p, "多源与高级规则", self._advanced, glyph="settings",
                                   kind="secondary", width=148, height=34, font="label")
        self.advanced_btn.pack(side="left")
        self.media_btn = Button(bar, p, "图片与视频", self._media_dialog, glyph="image",
                                kind="secondary", width=132, height=34, font="label")
        self.media_btn.pack(side="left", padx=p(10))
        self.queue_btn = Button(bar, p, "方案与队列", self._queue_dialog,
                                kind="secondary", width=124, height=34, font="label")
        self.queue_btn.pack(side="left")
        Button(bar, p, "GitHub", lambda: webbrowser.open(REPO_URL),
               glyph="external").pack(side="right")
        self._label(bar, f"v{__version__}", color=MUTED).pack(side="right", padx=p(12))

    def _build_body(self):
        p = self.p
        body = tk.Frame(self.root, bg=BG)
        body.grid(row=1, column=0, sticky="nsew", padx=p(16), pady=p(14))
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)
        self.sidebar = ScrollPanel(self.root, body, p)
        self.sidebar.grid(row=0, column=0, sticky="ns", padx=(0, p(14)))
        left = self.sidebar.inner
        self._build_paths(left)
        self._build_archive(left)
        self._build_categories(left)
        self._build_rules(left)
        panel = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        panel.grid(row=0, column=1, sticky="nsew")
        self._build_preview(panel)

    def _section(self, parent, glyph, title=None):
        p = self.p
        if parent.winfo_children():
            tk.Frame(parent, bg=BORDER, height=1).pack(fill="x", padx=p(16))
        frame = tk.Frame(parent, bg=CARD)
        self.sidebar.sections.append(frame)
        frame.pack(fill="x", padx=p(16), pady=self.sidebar.padding)
        header = tk.Frame(frame, bg=CARD)
        header.pack(fill="x")
        icon(header, p, glyph).pack(side="left", padx=(0, p(7)))
        if title:
            self._label(header, title, "section").pack(side="left")
        return frame, header

    def _build_paths(self, parent):
        p = self.p
        section, header = self._section(parent, "folder", "文件位置")
        self.rescan_btn = Button(header, p, f"重新扫描  {self.refresh_key}", self._start_scan)
        self.rescan_btn.pack(side="right")
        row = tk.Frame(section, bg=CARD)
        row.pack(fill="x", pady=(p(3), p(2)))
        self.source_label = self._label(row, "源文件夹", "label")
        self.source_label.pack(side="left")
        self.recursive_check = Check(row, p, "包含子文件夹", self.recursive_var, self._recursive_changed)
        self.recursive_check.pack(side="right")
        self.source_entry, self.source_browse = self._path_row(section, self.source_var, True)
        self._label(section, "输出文件夹", "label").pack(anchor="w", pady=(p(7), p(3)))
        self.destination_entry, self.destination_browse = self._path_row(
            section, self.destination_var, False
        )

    def _path_row(self, parent, variable, source):
        p = self.p
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x")
        button = Button(row, p, "浏览", lambda: self._browse(source), kind="secondary",
                        glyph="folder", width=73, height=34)
        shell = tk.Frame(row, bg=CARD, highlightthickness=1, highlightbackground="#C8D3E4")
        shell.pack(side="left", fill="both", expand=True, pady=1)
        button.pack(side="right", padx=(p(6), 0))
        entry = tk.Entry(shell, textvariable=variable, bg=CARD, fg=TEXT, width=1,
                         insertbackground=ACCENT, selectbackground=SOFT, selectforeground=TEXT,
                         relief="flat", highlightthickness=0, bd=0, font=self.fonts["small"])
        entry.pack(fill="both", expand=True, padx=p(8))
        placeholder = self._label(shell, "选择或粘贴文件夹路径" if source else "默认放入源目录下的「整理结果」",
                                  color=MUTED, cursor="xterm")

        def sync(*_args):
            focused = self.root.focus_get() is entry
            shell.configure(highlightbackground=ACCENT if focused else "#C8D3E4")
            if variable.get() or focused:
                placeholder.place_forget()
            else:
                placeholder.place(x=p(8), rely=.5, anchor="w")

        placeholder.bind("<Button-1>", lambda e: entry.focus_set())
        entry.bind("<FocusIn>", sync)
        entry.bind("<FocusOut>", sync)
        bind_return(entry, p, self._start_scan)
        variable.trace_add("write", sync)
        sync()
        return entry, button

    def _combo(self, row, variable, values, command):
        combo = ttk.Combobox(row, textvariable=variable, values=list(values), state="readonly",
                             width=10, font=self.fonts["small"])
        combo.bind("<<ComboboxSelected>>", lambda e: command())
        combo.bind("<MouseWheel>", self.sidebar._wheel)
        return combo

    def _build_archive(self, parent):
        p = self.p
        section, header = self._section(parent, "archive")
        self.extract_check = Check(header, p, "批量解压", self.extract_var,
                                   self._on_archive_changed, kind="switch", font="section", height=28)
        self.extract_check.pack(side="left")
        self.archive_btn = Button(header, p, "选成员 · 检测 · 压缩", self._archive_dialog,
                                  kind="secondary", width=150, height=30, font="label")
        self.archive_btn.pack(side="right")
        row = tk.Frame(section, bg=CARD)
        row.pack(fill="x", pady=(p(6), p(5)))
        self._label(row, "解压工具", color=MUTED).pack(side="left", padx=(0, p(12)))
        choices = (TOOL_LABELS["auto"], TOOL_LABELS["builtin"])
        self.tool_combo = self._combo(row, self.tool_label, choices, self._on_archive_changed)
        self.tool_combo.pack(side="left", fill="x", expand=True)
        self.tool_browse = Button(row, p, "选择 7-Zip…", self._choose_7zip)
        self.tool_browse.pack(side="right", padx=(p(6), 0))
        self.tool_hint = self._label(section, color=MUTED)
        self.tool_hint.pack(fill="x")

    def _build_categories(self, parent):
        p = self.p
        section, header = self._section(parent, "types", "文件类型")
        self.selection_buttons = {}
        for title, mode in (("清空", "none"), ("全选", "all"), ("只选图片", "images")):
            button = Button(header, p, title, lambda key=mode: self._select(key))
            button.pack(side="right")
            self.selection_buttons[mode] = button
        self.category_hint = self._label(section, color=MUTED)
        self.category_hint.pack(fill="x", pady=(p(1), p(7)))
        grid = tk.Frame(section, bg=CARD)
        grid.pack(fill="x")
        grid.columnconfigure((0, 1), weight=1, uniform="chips")
        self.chips = {}
        for i, c in enumerate(CATEGORIES):
            row, column = divmod(i, 2)
            chip = Check(grid, p, c.folder, self.category_vars[c.key], self._filter_changed,
                         kind="chip", height=30, width=1)
            chip.grid(row=row, column=column, sticky="ew", padx=(p(6)*column, 0),
                      pady=(p(3) if row else 0, 0))
            self.chips[c.key] = chip

    def _build_rules(self, parent):
        p = self.p
        section, header = self._section(parent, "settings", "整理方式")
        self.categorize_toggle = Check(header, p, "按类型分文件夹", self.categorize_var, self._filter_changed)
        self.categorize_toggle.pack(side="right")
        row = tk.Frame(section, bg=CARD)
        row.pack(fill="x", pady=(p(6), p(4)))
        self._label(row, "同名文件", color=MUTED).pack(side="left", padx=(0, p(12)))
        self.conflict_combo = self._combo(row, self.conflict_label_var, POLICIES, self._filter_changed)
        self.conflict_combo.pack(side="left", fill="x", expand=True)
        self.delete_check = Check(section, p, "转移成功后删除源文件", self.delete_var,
                                  self._toggle_delete, kind="delete")
        self.delete_check.pack(anchor="w")

    def _build_preview(self, panel):
        p = self.p
        header = tk.Frame(panel, bg=CARD)
        header.pack(fill="x", padx=p(18), pady=(p(14), p(12)))
        self._label(header, "整理预览", "section").pack(side="left")
        self.overview = self._label(header, color=MUTED)
        self.overview.pack(side="right", padx=(p(12), 0))
        self.compact = self.short = False
        panel.bind("<Configure>", self._resize_preview)
        self.rule_bar = tk.Frame(panel, bg=SOFT, padx=p(8), pady=p(3))
        self.clear_btn = Button(self.rule_bar, p, "清除", self._clear_rules)
        self.edit_btn = Button(self.rule_bar, p, "修改", lambda: self._media_dialog() if self.media
                               else self._advanced(), font="label")
        self.clear_btn.pack(side="right")
        self.edit_btn.pack(side="right")
        self.rule_text = self._label(self.rule_bar, color=ACCENT, width=1)
        self.rule_text.pack(fill="both", expand=True)
        self.rule_text.bind("<Configure>", lambda _: self._render_rules())
        stats = self.stats_box = tk.Frame(panel, bg=FIELD)
        stats.pack(fill="x", padx=p(16), pady=(0, p(8)))
        self.stats = []
        for i, text in enumerate(("已选文件", "其中包内", "已选大小", "预计写入")):
            stats.columnconfigure(i, weight=1, uniform="stats")
            box = tk.Frame(stats, bg=FIELD)
            box.grid(row=0, column=i, sticky="ew", pady=p(10))
            if i:
                tk.Frame(box, width=1, height=p(36), bg=BORDER).pack(side="left")
            caption = self._label(box, text, color=MUTED)
            caption.pack(anchor="w", padx=p(12))
            if i == 1:
                self.secondary_stat = caption
            stat = self._label(box, "—", "stat", ACCENT if i == 0 else TEXT)
            stat.pack(anchor="w", padx=p(12))
            self.stats.append(stat)

        tabs = self.tab_bar = tk.Frame(panel, bg=CARD)
        tabs.pack(fill="x", padx=p(10))
        self.tabs = {}
        for key, title in (("files", "文件明细"), ("duplicates", "重复组"), ("conflicts", "同名"), ("skipped", "跳过与异常"),
                           ("packages", "解压清单"), ("categories", "类型汇总"), ("cleanup", "空目录")):
            button = Button(tabs, p, title, lambda tab=key: self._show_tab(tab),
                            height=38, kind="tab", font="label")
            button.pack(side="left")
            self.tabs[key] = (button, title)
        tk.Frame(panel, bg=BORDER, height=1).pack(fill="x")

        self.details = tk.Frame(panel, bg=CARD)
        self.details.pack(side="bottom", fill="x")
        tk.Frame(self.details, bg=BORDER, height=1).pack(fill="x")
        inner = tk.Frame(self.details, bg=CARD)
        inner.pack(fill="x", padx=p(16), pady=p(10))
        self.full_btn = Button(inner, p, "查看详情", self._show_details, glyph="external")
        self.full_btn.pack(side="right", anchor="n", padx=(p(8), 0))
        data = tk.Frame(inner, bg=CARD)
        data.pack(fill="x", expand=True)
        data.columnconfigure(1, weight=1)
        self.detail_values = []
        for i, text in enumerate(("来源", "目标", "说明")):
            self._label(data, text, color=MUTED).grid(row=i, column=0, padx=(0, p(14)), pady=p(2))
            label = self._label(data, width=1)
            label.grid(row=i, column=1, sticky="ew")
            self.detail_values.append(label)
        self.detail_values[0].bind("<Configure>", lambda e: self._render_details())

        table = tk.Frame(panel, bg=CARD)
        table.pack(fill="both", expand=True)
        self.table = FileTable(table, p, self._select_row, self._show_details)
        self.table.pack(fill="both", expand=True)
        self.empty = tk.Frame(table, bg=CARD)
        self.empty_title = self._label(self.empty, font="button")
        self.empty_title.pack()
        self.empty_hint = self._label(self.empty, color=MUTED)
        self.empty_hint.pack(pady=(p(5), 0))
        self.empty_btn = Button(self.empty, p, "选择源文件夹", lambda: self._browse(True),
                                kind="primary", glyph="folder", height=36, width=146)
        self._select_row(None)

    def _build_footer(self):
        p = self.p
        footer = tk.Frame(self.root, bg=CARD)
        footer.grid(row=2, column=0, sticky="ew")
        track = tk.Frame(footer, height=p(4), bg=BORDER)
        track.pack(fill="x")
        self.progress = ttk.Progressbar(track, maximum=100)
        self.progress.place(relwidth=1, rely=.5, anchor="w")
        row = tk.Frame(footer, bg=CARD)
        row.pack(fill="x", padx=p(20), pady=p(11))
        self.start_btn = Button(row, p, "开始整理", self._start_run, width=136,
                                height=42, kind="primary", font="button", glyph="arrow")
        self.start_btn.pack(side="right")
        self.cancel_btn = Button(row, p, "取消", self._cancel, width=100, height=40, kind="secondary")
        self.safety = tk.Frame(row, bg=CARD)
        self.safety.pack(side="right", padx=p(18))
        self.shield = icon(self.safety, p, "shield", SUCCESS)
        self.warning = icon(self.safety, p, "warning", DANGER)
        self.safety_text = self._label(self.safety, font="label")
        self.safety_text.pack(side="right")
        self.open_btn = Button(row, p, "打开输出", lambda: self._open_path(self.last_output),
                               width=90, height=36, kind="secondary")
        self.report_btn = Button(row, p, "查看记录", lambda: self._open_path(self.last_report),
                                 width=90, height=36, kind="secondary")
        self.dot = tk.Canvas(row, width=p(10), height=p(10), highlightthickness=0, bg=CARD)
        self.dot.pack(side="left", padx=(0, p(10)))
        self.mark = self.dot.create_oval(1, 1, p(9), p(9), outline="")
        block = tk.Frame(row, bg=CARD)
        block.pack(side="left", fill="x", expand=True)
        self.status_label = self._label(block, font="button", width=1)
        self.status_label.pack(fill="x")
        self.detail_label = self._label(block, color=MUTED, width=1)
        self.detail_label.pack(fill="x", pady=(p(2), 0))
        self.detail_label.bind("<Configure>", lambda e: self._render_status())

    def _status(self, color, title, detail):
        self.dot.itemconfigure(self.mark, fill=color)
        self.status_label.configure(text=title, fg=color if color in (WARNING, DANGER) else TEXT)
        self.status_detail = detail
        self._render_status()

    def _render_status(self):
        self.detail_label.configure(text=fit(self.status_detail, self.fonts["small"],
                                             self.detail_label.winfo_width()-4))

    def _empty(self, title, hint, browse_source=None):
        self.empty_title.configure(text=title)
        self.empty_hint.configure(text=hint)
        if browse_source is not None:
            self.empty_btn.update_style(text="选择源文件夹" if browse_source else "选择输出文件夹",
                                        command=lambda: self._browse(browse_source))
            self.empty_btn.pack(pady=(self.p(16), 0))
        else:
            self.empty_btn.pack_forget()
        self.empty.place(relx=.5, rely=.5, anchor="center")

    def _idle(self):
        self._update_preview(None)
        self._empty("选择要整理的文件夹", "自动扫描并预览每个文件的去向", browse_source=True)
        key = "⌘O" if self.p.aqua else "Ctrl + O"
        self._status(MUTED, "准备就绪", f"选择源文件夹，或按 {key} 浏览")

    def _resize_preview(self, event):
        compact = event.width < self.p(565)
        short = event.height < self.p(460)
        if short != self.short:
            if short:
                self.stats_box.pack_forget()
            else:
                self.stats_box.pack(fill="x", padx=self.p(16), pady=(0, self.p(8)), before=self.tab_bar)
        if compact != self.compact or short != self.short:
            self.short = short
            self.compact = compact
            self._render_stats()
            self._tab_captions()

    def _render_stats(self):
        preview = self.preview
        if preview:
            media = preview.plan.media
            self.secondary_stat.configure(text="相似组" if media else "其中包内")
            stats = (f"{len(preview.files):,}", f"{media.groups if media else preview.packed:,}", human_size(preview.size),
                     f"{preview.writes:,}")
            overview = f"{len(preview.categories)} 种类型"
            if preview.packages:
                overview += f"    ·    {len(preview.packages):,} 个压缩包"
            if self.short:
                overview = f"已选 {stats[0]} 个  ·  {stats[2]}  ·  预计写入 {stats[3]} 个"
            elif not self.compact:
                overview += "    ·    执行时复查同名文件"
        else:
            stats = ("—",)*4
            overview = ""
        self.overview.configure(text=overview)
        for label, value in zip(self.stats, stats):
            small = self.compact or len(value) > 9
            label.configure(text=value, font=self.fonts["compact" if small else "stat"])
            label.pack_configure(padx=self.p(8 if self.compact else 12))

    def _update_preview(self, preview):
        self.preview = preview
        self._render_stats()
        if preview and not preview.files and preview.cleanup:
            self.tab = "cleanup"
        elif preview and not preview.files and preview.skipped and (
                preview.plan.media or not any(self.inventory.counts.values())):
            self.tab = "skipped"
        elif preview and not getattr(preview, self.tab):
            self.tab = "files"
        self._show_tab(self.tab)

    def _tab_captions(self):
        preview = self.preview
        compact = self.compact or (self.rules.cleanup_empty and preview and preview.groups)
        for key, (button, title) in self.tabs.items():
            count = len(getattr(preview, key)) if preview else 0
            if key == "duplicates":
                count = len(preview.groups) if preview else 0
            if ((key == "packages" and self.media) or (key == "cleanup" and not self.rules.cleanup_empty)
                    or (key == "duplicates" and not count)):
                button.pack_forget()
                continue
            if not button.winfo_manager():
                if key == "duplicates":
                    button.pack(side="left", after=self.tabs["files"][0])
                else:
                    button.pack(side="left")
            caption = f"{title}  {count:,}" if count and key in ("conflicts", "skipped", "cleanup", "duplicates") else title
            if compact:
                caption = {"files": "文件", "skipped": "跳过", "packages": "解压", "categories": "类型"}.get(key, title)
            button.configure(width=self.fonts["label"].measure(caption) + self.p(10 if compact else 18))
            button.update_style(text=caption, active=key == self.tab, enabled=bool(preview))

    def _show_tab(self, tab):
        self.tab = tab
        preview = self.preview
        self._tab_captions()
        self.table.display(preview, tab)
        if not preview:
            return
        if self.table.rows:
            self.empty.place_forget()
        elif tab == "packages":
            self._empty("没有压缩包清单", "开启「批量解压」可查看包内文件和解压工具" if not self.extract_var.get()
                        else "当前文件夹没有压缩包")
        elif tab == "conflicts":
            self._empty("没有同名文件", "已检查本批文件和目标位置")
        elif tab == "skipped":
            self._empty("没有跳过或异常项目", "当前预览未发现读取或目标异常")
        elif tab == "cleanup":
            self._empty("没有可清理的空目录", "保留所有源根目录和输出目录")
        elif not self.inventory.result.files:
            self._empty("没有找到文件", "更换源文件夹，或开启「包含子文件夹」")
        elif not self.extract_var.get() and self.inventory.counts["archives"]:
            self._empty("没有匹配的文件", "如需筛选压缩包内的文件，请开启「批量解压」")
        else:
            self._empty("没有匹配的文件", "在左侧选择文件类型，或点击「全选」")

    def _select_row(self, row):
        self._close_details()
        self.selected_row = row
        self.full_btn.update_style(enabled=row is not None)
        self._render_details()

    def _row_details(self):
        if not self.selected_row:
            return "—", str(self.preview.plan.destination) if self.preview else "—", "选中一行查看文件详情"
        row = self.selected_row
        source, target, note = row.details(self.preview.plan)
        retention = self.preview.disposition(row, self.delete_var.get())
        notes = [retention, note]
        if isinstance(row, FileRow):
            group = self.preview.groups.get(row.item.entry.source)
            if group:
                notes.append(f"重复组 {group} 已选此文件")
            if row.item.archive:
                notes.append(row.item.archive.backend)
                if row.item.entry.source in self.preview.retained:
                    notes.append("部分提取")
            notes.append(human_size(row.output.size))
        return source, target, "  ·  ".join(part for part in notes if part)

    def _render_details(self):
        for label, text in zip(self.detail_values, self._row_details()):
            label.configure(text=fit(text, self.fonts["small"], label.winfo_width()-4))
        deleting = self.selected_row and "删除" in self.preview.disposition(self.selected_row, self.delete_var.get())
        self.detail_values[2].configure(fg=DANGER if deleting else MUTED)

    def _close_details(self):
        if self.detail_window is not None and self.detail_window.winfo_exists():
            self.detail_window.destroy()
        self.detail_window = None

    def _show_details(self):
        if not self.selected_row:
            return
        self._close_details()
        window = self.detail_window = tk.Toplevel(self.root)
        window.title("文件详情")
        window.transient(self.root)
        window.bind("<Escape>", lambda e: window.destroy())
        if self.p.aqua:
            window.bind("<Command-w>", lambda e: window.destroy())
        text = tk.Text(window, wrap="char", width=66, height=14, padx=self.p(16), pady=self.p(12),
                       font=self.fonts["ui"], fg=TEXT, bg=CARD, bd=0)
        scroll = ttk.Scrollbar(window, command=text.yview)
        scroll.pack(side="right", fill="y")
        text.configure(yscrollcommand=scroll.set)
        text.pack(fill="both", expand=True)
        text.tag_configure("label", foreground=ACCENT, font=self.fonts["button"])
        for name, value in zip(("来源", "预计目标", "说明"), self._row_details()):
            text.insert("end", name+"\n", "label")
            text.insert("end", value+"\n\n")
        text.configure(state="disabled")

    def _advanced(self):
        if not self.busy:
            self.editor = Advanced(self)

    def _clear_rules(self):
        self.media = None
        self.apply_rules((), Rules())

    def _media_dialog(self):
        if self.busy:
            return
        if not self.source_var.get().strip():
            self.source_entry.focus_set()
            self._status(WARNING, "请先选择源文件夹", "选好来源后可对照图片、筛选视频或转换格式")
            return
        if self.media_dialog:
            self.media_dialog.lift()
        else:
            from .media_ui import MediaDialog
            self.media_dialog = MediaDialog(self)

    def apply_media(self, media):
        self.media = media
        if media:
            self.extract_var.set(False)
            self.password = None
            self.delete_var.set(False)
        self.tab = "files"
        self._rules_changed()
        self._schedule(delay=0)

    def apply_rules(self, sources, rules):
        self.extra_sources, self.rules = tuple(sources), rules
        self.delete_var.set(False)
        self._rules_changed()
        self._schedule(delay=0)

    def _rules_changed(self):
        self.source_label.configure(text=f"主来源  + {len(self.extra_sources)} 个" if self.extra_sources else "源文件夹")
        self.media_btn.update_style(active=bool(self.media))
        active = self.extra_sources or self.rules != Rules() or self.media
        if active:
            self.rule_bar.pack(fill="x", padx=self.p(16), pady=(0, self.p(6)),
                               before=self.tab_bar if self.short else self.stats_box)
            self._render_rules()
        else:
            self.rule_bar.pack_forget()
        self._delete_changed()

    def _render_rules(self):
        media = self.media.summary() if self.media else ""
        summary = " · ".join(filter(None, (media, rule_summary(self.extra_sources, self.rules))))
        font, width = self.fonts["small"], self.rule_text.winfo_width()-4
        if font.measure(summary) > width:
            summary = " · ".join(filter(None, (media, rule_summary(self.extra_sources, self.rules, compact=True))))
        self.rule_text.configure(text=fit(summary, font, width))

    def _recursive_changed(self):
        if not self.recursive_var.get():
            self.rules = replace(self.rules, cleanup_empty=False)
            self._rules_changed()
        self._start_scan()

    def _toggle_delete(self):
        self._delete_changed()
        if self.rules.cleanup_empty:
            self._schedule(delay=0)

    def _delete_changed(self):
        self._close_details()
        delete = self.delete_var.get()
        self.warning.pack_forget()
        self.shield.pack_forget()
        destructive = delete or self.rules.cleanup_empty
        (self.warning if destructive else self.shield).pack(side="left", padx=(0, self.p(6)))
        safety = "成功后删除原件" if delete else "保留原件"
        if self.rules.cleanup_empty:
            safety += " · 清理空目录"
        self.safety_text.configure(text=safety, fg=DANGER if destructive else SUCCESS)
        self.start_btn.update_style(kind="danger" if destructive else "primary")
        self._render_details()

    def _browse(self, source):
        if self.busy:
            return
        current = (self.source_var if source else self.destination_var).get()
        initial = Path.home()
        for value in (current, self.source_var.get()):
            value = value.strip().strip('"')
            if not value:
                continue
            try:
                candidate = Path(value).expanduser().absolute()
                if candidate.is_dir():
                    initial = candidate
                    break
            except (OSError, RuntimeError, ValueError):
                continue
        path = filedialog.askdirectory(parent=self.root, title="选择源文件夹" if source else "选择输出文件夹",
                                       initialdir=str(initial),
                                       mustexist=source)
        if path:
            (self.source_var if source else self.destination_var).set(str(Path(path)))
            self._schedule(delay=0)

    def _archive_dialog(self):
        if self.archive_dialog:
            self.archive_dialog.lift()
        elif self.source_var.get().strip():
            self.archive_dialog = ArchiveDialog(self)
        else:
            self.source_entry.focus_set()
            self._status(WARNING, "请先选择源文件夹", "选好源文件夹后可浏览压缩包、检测或压缩")

    def _queue_dialog(self):
        if not self.busy:
            from .queue_ui import QueueDialog
            if self.queue_dialog:
                self.queue_dialog.lift()
            else:
                self.queue_dialog = QueueDialog(self)

    def _edit_task(self, index):
        options = task_options(self.tasks[index])
        self.edit_index = index
        self.source_var.set(options.source)
        self.destination_var.set(options.destination)
        self.extra_sources, self.rules = options.extra_sources, replace(options.rules, cleanup_empty=False)
        self.recursive_var.set(options.recursive)
        self.categorize_var.set(options.categorized)
        self.conflict_label_var.set(options.conflict.label)
        for key, var in self.category_vars.items():
            var.set(key in options.selected)
        self.archives = options.archives
        self.media = options.media
        self.extract_var.set(options.extract)
        self.tool_label.set(TOOL_LABELS[options.tool])
        self.delete_var.set(False)
        self.password = None
        self.queue_btn.update_style(text=f"更新任务 {index + 1}")
        self._rules_changed()
        self._on_archive_changed()

    def _on_archive_changed(self):
        if self.extract_var.get() and self.media:
            self.media = None
            self._rules_changed()
        if not self.extract_var.get() or self.tool_label.get() == TOOL_LABELS["bsdtar"]:
            self.password = None
        if self.extract_var.get() and not self.tools_detected and not self.probe_pending:
            self._probe()
        self._start_scan()

    def _choose_7zip(self):
        path = filedialog.askopenfilename(parent=self.root, title="选择 7-Zip 命令行程序（7z 或 7zz）")
        if path:
            self._probe(path)

    def _probe(self, path=""):
        self.custom_probe = bool(path)
        self.probe_pending = True
        messages = self.worker_queue

        def work():
            tar = find_bsdtar()
            executable, _ = find_7zip(path)
            messages.put(("tools", tar, executable, path))

        threading.Thread(target=work, daemon=True, name="tidyfiles-tools").start()
        self._update_controls()

    def _tools_ready(self, tar, executable, path):
        self.probe_pending = False
        self.tools_detected = True
        if path and not executable:
            messagebox.showerror("工具不可用", "未检测到 7-Zip 的 7z/RAR 解码器。", parent=self.root)
        else:
            if path:
                self.seven_zip = executable
                if self.tool_label.get() == TOOL_LABELS["builtin"]:
                    self.tool_label.set(TOOL_LABELS["auto"])
            choices = [label for key, label in TOOL_LABELS.items() if key != "bsdtar" or tar and executable]
            self.tool_combo.configure(values=choices)
            self.external_hint = ("已检测到 bsdtar 和 7-Zip" if tar and executable else
                                  "7z / RAR 需要 7-Zip" if tar else "7z / RAR 缺少 bsdtar")
            if path and self.extract_var.get():
                self._start_scan()
        self._update_controls()

    def _select(self, mode):
        if self.busy:
            return
        for key, variable in self.category_vars.items():
            variable.set(mode in ("all", key))
        self.tab = "files"
        self._filter_changed()

    def _filter_changed(self):
        # Reading archive manifests is independent of category/target rules.
        # Keep the active scan and replan with the latest settings when ready.
        if self.scanning and self.scan_timer is None and self.inventory is None:
            self.replan_after_scan = True
            self._update_controls()
            return
        self._schedule()

    def _options(self):
        return Options(
            self.source_var.get().strip().strip('"'), self.destination_var.get().strip().strip('"'),
            self.recursive_var.get(), self.extract_var.get(), TOOLS[self.tool_label.get()],
            self.seven_zip, self.categorize_var.get(),
            frozenset(key for key, var in self.category_vars.items() if var.get()),
            POLICIES[self.conflict_label_var.get()],
            self.extra_sources, self.rules, self.delete_var.get(), filter_flat=True, archives=self.archives,
            config_path=self.scheme_path, media=self.media,
        )

    def _update_controls(self):
        enabled = not self.busy
        extracting = self.extract_var.get()
        for widget in (self.source_browse, self.destination_browse, self.recursive_check,
                       self.extract_check, self.categorize_toggle, self.delete_check, self.advanced_btn,
                       self.clear_btn, self.edit_btn, self.archive_btn, self.queue_btn, self.media_btn):
            widget.update_style(enabled=enabled)
        self.delete_check.update_style(enabled=enabled and not self.media)
        for entry in (self.source_entry, self.destination_entry):
            entry.configure(state="normal" if enabled else "disabled")
        self.rescan_btn.update_style(enabled=enabled and not self.scanning)
        self.conflict_combo.configure(state="readonly" if enabled else "disabled")
        self.tool_combo.configure(state="readonly" if enabled and extracting else "disabled")
        self.tool_browse.update_style(enabled=enabled and extracting and not self.probe_pending)
        if not extracting:
            tool_hint = "开启后可按类型提取多个压缩包中的文件"
        elif self.probe_pending:
            tool_hint = "正在检测 bsdtar 和 7-Zip…"
        elif self.tool_label.get() == TOOL_LABELS["builtin"]:
            tool_hint = "仅处理 ZIP 和 TAR 系列压缩包"
        elif self.tool_label.get() == TOOL_LABELS["bsdtar"]:
            tool_hint = "仅处理 7z 和 RAR 压缩包"
        else:
            tool_hint = "内置 ZIP / TAR   ·   " + getattr(self, "external_hint", "可选 7-Zip")
        if extracting and (self.archives != ArchiveOptions() or self.password):
            opts = self.archives
            parts = [f"展开 {opts.depth} 层", "仅包内" if opts.only else "含普通文件"]
            if opts.members is not None:
                parts.append("已指定成员")
            if opts.suffixes or opts.ignore_junk:
                parts.append("已筛选")
            if self.password:
                parts.append("已输密码")
            tool_hint = " · ".join(parts)
        self.tool_hint.configure(text=tool_hint)
        hint = "勾选要整理的文件类型"
        if extracting:
            hint = "包内与普通文件一起筛选" + ("，同类合并" if self.categorize_var.get() else "，全部放在同一层")
        elif not self.categorize_var.get():
            hint = "平铺输出，仍按勾选的类型筛选"
        if self.rules.folders:
            hint = "已启用自定义目录，仍按原文件类型筛选"
        if self.media:
            hint = "仅处理勾选类型中符合媒体规则的文件"
            tool_hint = "媒体模式保留原件，开启解压会退出媒体模式"
            self.tool_hint.configure(text=tool_hint)
        self.category_hint.configure(text=hint)
        for btn in self.selection_buttons.values():
            btn.update_style(enabled=enabled)
        for key, chip in self.chips.items():
            count = self.inventory.counts[key] if self.inventory else 0
            chip.update_style(count=count, enabled=enabled and count > 0)
        self.start_btn.update_style(enabled=bool(
            enabled and not self.scanning and self.preview and (self.preview.writes or self.preview.cleanup)
            and not (extracting and self.probe_pending and self.custom_probe)
        ))
        if self.busy or self.scanning:
            cancelling = self.busy and self.cancel_event.is_set()
            self.cancel_btn.update_style(text="取消中…" if cancelling else "取消整理" if self.busy else "取消扫描",
                                         enabled=not cancelling)
            self.cancel_btn.pack(side="right", padx=(0, self.p(8)), after=self.start_btn)
        else:
            self.cancel_btn.pack_forget()

    def _source_changed(self, *_args):
        self.restored_source = False
        self.media = None
        self.archives = ArchiveOptions()
        self.password = None
        self.delete_var.set(False)
        self.rules = replace(self.rules, cleanup_empty=False)
        self._rules_changed()
        self._schedule(delay=320, force=True)

    def _destination_changed(self, *_args):
        self.restored_destination = False
        self._schedule(delay=320)

    def _start_scan(self):
        self._schedule(delay=0, force=True)

    def _invalidate(self):
        self.generation += 1
        self.replan_after_scan = False
        self.scan_cancel.set()
        if self.scan_timer is not None:
            self.root.after_cancel(self.scan_timer)
            self.scan_timer = None
        self.scanning = False
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)

    def _schedule(self, delay=90, force=False, completion=None):
        if self.busy or self.closing:
            return
        self._invalidate()
        if force:
            self.inventory = None
        options = self._options()
        if not options.source:
            self._idle()
            self._update_controls()
            return
        self.scanning = True
        if not completion:
            self.open_btn.pack_forget()
            self.report_btn.pack_forget()
        if self.preview:
            self._update_preview(None)
        self._update_controls()
        title = "正在扫描文件夹" if self.inventory is None else "正在更新预览"
        detail = "读取普通文件和压缩包清单" if options.extract else "读取文件类型与大小"
        if self.inventory:
            detail = "核对目标位置和同名文件"
        if options.media:
            detail = "读取媒体信息，按 Esc 可取消"
        self._status(ACCENT, title, detail)
        self._empty(title, detail)
        self.progress.configure(mode="indeterminate", maximum=100)
        self.progress.start(15)
        self.scan_timer = self.root.after(delay, self._launch, options, completion)

    def _launch(self, options, completion):
        self.scan_timer = None
        self.scan_cancel = cancel = threading.Event()
        token, messages = self.generation, self.worker_queue
        cached, organizer = self.inventory, self.organizer
        password = self.password
        restored = ((self.restored_source, options.source, True),
                    (self.restored_destination, options.destination, False))

        def work():
            start = time.perf_counter()
            try:
                # A saved location may refer to a disconnected disk. New destinations
                # entered by the user can still be created when the plan runs.
                for saved, path, source in restored:
                    if saved and path and not Path(path).expanduser().is_dir():
                        messages.put(("missing", token, source, path))
                        return
                inventory, destination = scan(organizer, options, cached, cancel, password)
                if cancel.is_set():
                    return
                if inventory is not cached:
                    messages.put(("inventory", token, inventory))
                def media_progress(phase, done, total):
                    messages.put(("media", token, done, total))
                preview = build_preview(organizer, options, inventory, destination, cancel, password=password,
                                        media_progress=media_progress)
                if not cancel.is_set():
                    messages.put(("preview", token, preview, time.perf_counter()-start, completion))
            except TransferCancelled:
                return
            except Exception as error:
                messages.put(("error", token, str(error)))

        threading.Thread(target=work, daemon=False, name="tidyfiles-preview").start()

    def _ready(self, preview, elapsed, completion):
        self._invalidate()
        self._update_preview(preview)
        self._update_controls()
        count = sum(self.inventory.counts.values())
        if completion:
            self._status(*completion)
        elif preview.cleanup:
            self._status(WARNING, "请核对空目录清单",
                         f"预计清理 {len(preview.cleanup):,} 个空目录  ·  预计写入 {preview.writes:,} 个文件")
        elif preview.plan.media and preview.plan.media.issues:
            self._status(WARNING, "部分媒体无法处理", next(iter(preview.plan.media.issues.values()))[1])
        elif not preview.files and count:
            self._status(WARNING, "没有匹配的文件", "调整文件类型或重新选择文件夹")
        elif preview.groups and len(preview.skipped) == len(preview.plan.duplicates):
            self._status(SUCCESS, "预览已就绪",
                         f"共 {len(preview.groups)} 组重复文件  ·  保留原处的副本 {len(preview.skipped)} 个")
        elif preview.skipped:
            self._status(WARNING, "请核对跳过与异常",
                         f"共 {len(preview.skipped):,} 项  ·  预计写入 {preview.writes:,} 个文件")
        elif not preview.files:
            self._status(WARNING, "没有找到文件", "请重新选择文件夹")
        else:
            duration = f"{elapsed:.1f} 秒" if elapsed >= .1 else "不到 0.1 秒"
            self._status(SUCCESS, "预览已就绪",
                         f"共 {count:,} 个文件  ·  已选 {len(preview.files):,} 个  ·  预览用时{duration}")

    def _scan_error(self, message):
        self._invalidate()
        self._update_controls()
        self._empty("无法生成预览", f"检查文件夹路径或权限后，按 {self.refresh_key} 重试")
        self._status(DANGER, "无法生成预览", message)

    def _start_run(self):
        preview = self.preview
        if (self.busy or self.scanning or not preview or not self.start_btn.enabled
                or not (preview.writes or preview.cleanup)):
            return
        delete = self.delete_var.get()
        plan = preview.plan
        note = "保留全部源文件和原包。"
        if delete:
            note = "校验成功后删除对应源文件。未覆盖的普通移动可在执行记录中尝试撤销。"
            if preview.packages:
                note += "\n仅完整提取成功后删除原包。部分提取、跳过或失败的原包会保留。"
        conflict = preview.conflict
        if self.rules.cleanup_empty:
            note += f"\n将清理 {len(preview.cleanup):,} 个空目录（含原有空目录），保留所有来源根目录。"
        layout = "按类型分文件夹" if plan.categorized else "平铺"
        if self.rules.folders:
            layout += "，自定义分类优先"
        if plan.media:
            layout += " · " + plan.media.options.summary()
        message = (
            f"共 {len(plan.roots)} 个来源，已选 {len(preview.files):,} 个文件（{human_size(preview.size)}），"
            f"预计写入 {preview.writes:,} 个。\n\n{plan.destination}\n\n"
            f"{layout}\n"
            f"同名 {len(preview.conflicts):,} 项 · {conflict.description}\n"
            f"跳过与异常 {len(preview.skipped):,} 项 · 执行时复查目标\n\n{note}"
        )
        if messagebox.askokcancel("确认整理并删除原件" if delete else "确认开始整理",
                                  message, parent=self.root, default="cancel",
                                  icon="warning" if delete or self.rules.cleanup_empty
                                  or conflict is ConflictPolicy.OVERWRITE else "question"):
            if self.preview is preview and not self.busy:
                self._begin_run(preview, delete)

    def _begin_run(self, preview, delete):
        self.busy = True
        self.cancel_event = cancel = threading.Event()
        self.open_btn.pack_forget()
        self.report_btn.pack_forget()
        self.start_btn.update_style(text="正在整理")
        self._update_controls()
        total = len(preview.plan.files)
        self.progress.configure(mode="determinate", maximum=total, value=0)
        self._status(ACCENT, f"正在整理  0 / {total:,}", "按 Esc 可取消，已写入的文件会保留")
        messages, organizer = self.worker_queue, self.organizer
        password = self.password
        options = self._options()
        progress = self.latest_progress
        progress.clear()

        def work():
            try:
                with journal(create=True) as receipt:
                    receipt.start([snapshot(task_from_options(options), preview)])
                    result = organizer.execute(preview.plan, delete_source=delete, conflict=preview.conflict,
                                               progress=progress.append, cancel_event=cancel,
                                               password=password, journal=receipt)
                    media = preview.plan.media
                    receipt.append("task", status="cancelled" if result.cancelled else
                                   "failed" if result.failed else "partial" if media and media.issues else "ok", sync=True)
                messages.put(("done", result, summarize(result, media)))
            except Exception as error:
                messages.put(("failed", str(error)))

        threading.Thread(target=work, daemon=True, name="tidyfiles-run").start()

    def _finish_run(self, result, summary):
        self.password = None
        self.busy = False
        self.delete_var.set(False)
        self.rules = replace(self.rules, cleanup_empty=False)
        self._rules_changed()
        self.start_btn.update_style(text="开始整理", enabled=False)
        self.cancel_btn.pack_forget()
        self.progress.configure(value=self.progress["maximum"] if result and not result.cancelled else 0)
        if not result:
            status = (DANGER, "整理失败", summary)
            messagebox.showerror("整理失败", summary, parent=self.root)
        else:
            status, message = summary
            self.last_output, self.last_report = result.destination, result.report_path
            if result.destination.is_dir():
                self.open_btn.pack(side="right", padx=(0, self.p(6)))
            if self.last_report:
                self.report_btn.pack(side="right", padx=(0, self.p(6)))
            show = messagebox.showinfo if status[0] == SUCCESS else messagebox.showwarning
            show(status[1], message, parent=self.root)
        # Copies change target reservations too. Never rerun the old preview.
        self._schedule(delay=0, force=True, completion=status)

    def _cancel(self):
        if self.busy:
            self.cancel_event.set()
            self.cancel_btn.update_style(text="取消中…", enabled=False)
            self._status(WARNING, "正在取消整理", "等待临时文件清理，已写入的文件会保留")
        elif self.scanning:
            self._invalidate()
            self._update_controls()
            self._status(WARNING, "扫描已取消", f"按 {self.refresh_key} 重新扫描")
            self._empty("扫描已取消", "重新扫描后可继续整理")

    def _drain_queue(self):
        # A burst of transfers should cost one repaint, including its last item.
        if self.busy and self.latest_progress and not self.cancel_event.is_set():
            event = self.latest_progress.popleft()
            self.progress.configure(value=event.done)
            self._status(ACCENT, f"正在整理  {event.done:,} / {event.total:,} 项",
                         event.outcome.source.name)
        while not self.worker_queue.empty():
            kind, *args = self.worker_queue.get()
            if self.closing:
                if kind in ("done", "failed"):
                    self._finish_close()
                    return
                continue
            if kind == "tools":
                self._tools_ready(*args)
            elif kind == "done":
                self._finish_run(*args)
            elif kind == "failed":
                self._finish_run(None, args[0])
            elif args[0] == self.generation:
                if kind == "inventory":
                    self.inventory = args[1]
                    if self.replan_after_scan:
                        self._schedule(delay=0)
                        continue
                    self._update_controls()
                    self._status(ACCENT, "正在核对输出位置", "检查同名文件和预计写入数量")
                    self._empty("正在生成预览", "核对同名文件和输出位置")
                elif kind == "media":
                    self._status(ACCENT, "正在检查媒体", f"已检查 {args[1]:,} / {args[2]:,} 项")
                elif kind == "preview":
                    self._ready(*args[1:])
                elif kind == "missing":
                    _, source, path = args
                    self._invalidate()
                    self._update_controls()
                    title = "上次的源文件夹不可用" if source else "上次的输出文件夹不可用"
                    self._empty(title, "请检查磁盘连接，或重新选择文件夹", browse_source=source)
                    self._status(WARNING, title, path)
                elif kind == "error":
                    self._scan_error(args[1])
        self.poll = self.root.after(50, self._drain_queue)

    def _open_path(self, path):
        try:
            if sys.platform == "darwin":
                subprocess.run(["/usr/bin/open", str(Path(path).absolute())], check=True)
            elif os.name == "nt":
                os.startfile(str(path))
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except (OSError, subprocess.CalledProcessError) as error:
            messagebox.showerror("无法打开", str(error), parent=self.root)

    def _on_close(self):
        if self.media_dialog:
            self.media_dialog.close()
        if self.queue_dialog:
            self.queue_dialog.close()
            if self.queue_dialog:
                return
        if self.archive_dialog:
            self.archive_dialog.close()
            if self.archive_dialog:
                return
        if self.closing:
            return
        if self.busy:
            if not messagebox.askokcancel("正在整理", "确定取消整理并退出吗？临时文件清理完成后窗口将关闭。",
                                          parent=self.root, icon="warning", default="cancel"):
                return
            if self.busy:
                self._cancel()
                self.closing = True
                return
        self._finish_close()

    def _finish_close(self):
        self.closing = True
        self._invalidate()
        options = self._options()
        save_settings({
            "source": self.source_var.get().strip(), "destination": self.destination_var.get().strip(),
            "recursive": options.recursive, "conflict": options.conflict.value,
            "categorized": options.categorized, "selected_categories": sorted(options.selected),
            "geometry": self.root.geometry() if self.root.state() == "normal" else "",
        })
        self.root.destroy()


def summarize(result: ExecutionResult, media=None):
    """Aggregate potentially large result sets outside the event loop."""
    converted = sum(i.written for i in result.outcomes if media and media.items[i.source].convert)
    counts = (("提取", result.extracted, "包"), ("复制", result.copied-converted, "个"),
              ("转换", converted, "个"), ("媒体异常", len(media.issues) if media else 0, "项"),
              ("移动", result.moved, "个"), ("跳过", result.skipped, "项"), ("失败", result.failed, "项"),
              ("清理", len(result.removed_dirs), "个空目录"))
    summary = "  ·  ".join(f"{label} {n:,} {unit}" for label, n, unit in counts if n) or "没有处理文件"
    color, title = SUCCESS, "整理完成"
    if result.cancelled:
        color, title = WARNING, "整理已取消"
    elif result.failed or media and media.issues:
        color, title = WARNING, "整理完成，部分文件失败"
    elif result.cleanup_issues:
        color, title = WARNING, "部分空目录未清理"
    elif result.report_error:
        color, title = WARNING, "整理完成，记录保存失败"
    lines = [summary, "", f"输出文件夹\n{result.destination}"]
    if result.run_id:
        lines.extend(["", "已校验写入内容，可在「方案与队列 → 执行记录」查看详情。"])
    if result.removed_dirs or result.cleanup_issues:
        lines.extend(["", f"已清理 {len(result.removed_dirs)} 个空目录，未清理 {len(result.cleanup_issues)} 个。"])
    if result.report_path:
        lines.extend(["", f"整理记录\n{result.report_path}"])
    if result.report_error:
        lines.extend(["", f"记录保存失败  {result.report_error}"])
    if result.operation is Operation.COPY:
        lines.extend(["", "已保留全部原件。"])
    else:
        deleted = sum("已删除原包" in item.message for item in result.outcomes)
        kept = [item for item in result.outcomes if "保留原包" in item.message]
        lines.extend(["", f"已删除 {result.moved:,} 个源文件、{deleted:,} 个原包。"])
        if kept:
            lines.extend([f"已保留 {len(kept)} 个原包", *(f"{item.source.name} · {item.message}" for item in kept[:4])])
    if result.failed:
        failures = [item for item in result.outcomes if item.status == "failed"]
        lines.extend(["", *(f"{item.source.name} · {item.message}" for item in failures[:4])])
    return (color, title, summary), "\n".join(lines)


def main() -> int:
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    try:
        root = tk.Tk()
    except tk.TclError as error:
        print(f"无法启动图形界面：{error}", file=sys.stderr)
        return 1
    TidyFilesApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
