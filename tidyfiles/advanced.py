# SPDX-License-Identifier: GPL-3.0-or-later
"""Session-only desktop editor for the shared file rules."""

from __future__ import annotations

import re
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .rules import DUPLICATES, Filters, Rename, Rules
from .widgets import ACCENT, BORDER, CARD, FIELD, MUTED, TEXT, Button, Check


def rule_summary(sources, rules, compact=False):
    parts = []
    if sources:
        parts.append(f"{len(sources)+1} 源" if compact else f"{len(sources)+1} 个来源")
    f = rules.filters
    if f != Filters() and compact:
        parts.append("筛选")
    elif f != Filters():
        if f.extensions:
            exts = sorted(f.extensions)
            parts.append("、".join(exts[:3]) + (" 等" if len(exts) > 3 else ""))
        if f.keywords:
            parts.append(f"含「{f.keywords[0]}」" + (" 等" if len(f.keywords) > 1 else ""))
        if f.min_bytes or f.max_bytes is not None:
            parts.append("大小筛选")
        if f.modified_from or f.modified_to:
            parts.append("日期筛选")
    if rules.deduplicate != "off":
        parts.append(DUPLICATES[rules.deduplicate].replace("保留", "留") if compact
                     else "查重" + DUPLICATES[rules.deduplicate])
    if rules.rename != Rename():
        r = rules.rename
        parts.append("改名" if compact else "批量改名" + ("及编号" if r.start is not None else ""))
    if rules.folders or rules.subfolder.parts:
        parts.append("分类" if compact else "自定义目录")
    if rules.cleanup_empty:
        parts.append("清理空目录")
    return (" · " if compact else "  ·  ").join(parts)


def _words(text):
    return [part.strip() for part in re.split("[,，]", text) if part.strip()]


def _integer(value, label):
    if not value.isdecimal():
        raise ValueError(f"{label}请填写非负整数")
    return int(value)


class Advanced(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root, bg=CARD)
        self.title("高级整理")
        self.transient(app.root)
        self.app = app
        self.p = p = app.p
        self.fields = {}
        self.pages, self.tabs = [], []
        self.bind("<Escape>", lambda _: self.destroy())
        if p.aqua:
            self.bind("<Command-w>", lambda _: self.destroy())
        self.label(self, "高级整理", "title", TEXT).pack(anchor="w", padx=p(24), pady=(p(16), 0))
        self.label(self, "设置仅在本次打开期间有效。应用后更新预览，确认整理时才写入。").pack(
            anchor="w", padx=p(24), pady=(p(4), p(10)))
        bar = tk.Frame(self, bg=CARD)
        bar.pack(fill="x", padx=p(16))
        tk.Frame(self, bg=BORDER, height=1).pack(fill="x")
        body = tk.Frame(self, bg=CARD)
        body.pack(fill="both", expand=True, padx=p(24), pady=p(16))
        rules = app.rules
        for index, title in enumerate(("多个来源", "筛选与查重", "批量改名", "输出目录")):
            button = Button(bar, p, title, lambda i=index: self.show(i), height=36, width=120,
                            kind="tab", font="button")
            button.pack(side="left")
            self.tabs.append(button)
            page = tk.Frame(body, bg=CARD)
            page.grid(row=0, column=0, sticky="nsew")
            self.pages.append(page)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self._sources(self.pages[0], app.extra_sources, rules)
        self._filters(self.pages[1], rules)
        self._rename(self.pages[2], rules)
        self._folders(self.pages[3], rules)
        footer = tk.Frame(self, bg=FIELD, padx=p(20), pady=p(12))
        footer.pack(fill="x", side="bottom")
        Button(footer, p, "恢复默认", self.reset).pack(side="left")
        self.apply_button = Button(footer, p, "应用并预览", self.apply, kind="primary",
                                   height=36, width=122, font="button")
        self.apply_button.pack(side="right")
        Button(footer, p, "取消", self.destroy, width=72).pack(side="right", padx=p(8))
        self.update_idletasks()
        w, h = max(p(560), self.winfo_reqwidth()), self.winfo_reqheight()
        x = app.root.winfo_rootx() + (app.root.winfo_width()-w)//2
        y = app.root.winfo_rooty() + (app.root.winfo_height()-h)//2
        self.geometry(f"{w}x{h}+{max(0, min(x, self.winfo_screenwidth()-w))}"
                      f"+{max(0, min(y, self.winfo_screenheight()-h-p(54)))}")
        self.resizable(False, False)
        self.show(0)
        self.grab_set()

    def label(self, parent, text, font="small", color=MUTED):
        return tk.Label(parent, text=text, font=self.p.fonts[font], fg=color, bg=parent["bg"],
                        padx=0, pady=0, bd=0, anchor="w", justify="left")

    def show(self, index):
        for i, button in enumerate(self.tabs):
            if i == index:
                self.pages[i].grid()
            else:
                self.pages[i].grid_remove()
            button.update_style(active=index == i)

    def field(self, parent, key, label, value, *, values=None):
        p = self.p
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=p(4))
        left = tk.Frame(row, bg=CARD, width=p(122), height=p(32))
        left.pack(side="left")
        self.label(left, label, "label", TEXT).place(rely=.5, anchor="w")
        var = self.fields[key] = tk.StringVar(self, value="" if value is None else str(value))
        if values:
            widget = ttk.Combobox(row, textvariable=var, values=values, state="readonly",
                                  font=p.fonts["small"])
            widget.pack(fill="both", expand=True)
        else:
            box = tk.Frame(row, bg=CARD, highlightbackground="#C8D3E4", highlightthickness=1)
            box.pack(fill="both", expand=True)
            widget = tk.Entry(box, textvariable=var, font=p.fonts["small"], fg=TEXT, bg=CARD,
                              insertbackground=ACCENT, bd=0)
            widget.pack(fill="both", expand=True, padx=p(8))
            widget.bind("<FocusIn>", lambda _: box.configure(highlightbackground=ACCENT))
            widget.bind("<FocusOut>", lambda _: box.configure(highlightbackground="#C8D3E4"))

    def _sources(self, page, sources, rules):
        p = self.p
        self.label(page, "附加源文件夹", "button", TEXT).pack(anchor="w")
        self.label(page, "主来源在主窗口修改。扫描会合并重叠范围，并自动排除输出目录。").pack(
            anchor="w", pady=(p(4), p(10)))
        box = tk.Frame(page, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        box.pack(fill="both", expand=True)
        self.sources = tk.Listbox(box, bd=0, font=p.fonts["small"], fg=TEXT, bg=CARD, height=5, width=1,
                                  selectmode="extended", activestyle="none", exportselection=False)
        for orient, side, fill, command, key in (
            ("vertical", "right", "y", self.sources.yview, "yscrollcommand"),
            ("horizontal", "bottom", "x", self.sources.xview, "xscrollcommand"),
        ):
            scrollbar = ttk.Scrollbar(box, orient=orient, command=command)
            scrollbar.pack(side=side, fill=fill)
            self.sources.configure(**{key: scrollbar.set})
        self.sources.pack(fill="both", expand=True, padx=p(6), pady=p(6))
        for source in sources:
            self.sources.insert("end", source)
        bar = tk.Frame(page, bg=CARD)
        bar.pack(fill="x", pady=p(8))
        Button(bar, p, "添加文件夹", self.add_source, kind="secondary", width=116,
               glyph="folder", height=32).pack(side="left")
        Button(bar, p, "移除选中", self.remove_sources).pack(side="left", padx=p(10))
        self.cleanup = tk.BooleanVar(self, rules.cleanup_empty)
        Check(page, p, "整理后清理空子目录（含原有空目录）", self.cleanup,
              lambda: None, kind="delete").pack(anchor="w")
        self.label(page, "需要开启「包含子文件夹」。保留所有来源根目录和输出目录。").pack(anchor="w")

    def add_source(self):
        path = filedialog.askdirectory(parent=self, title="添加源文件夹", mustexist=True)
        if path and str(Path(path)) not in self.sources.get(0, "end"):
            self.sources.insert("end", str(Path(path)))
            self.sources.see("end")

    def remove_sources(self):
        for index in reversed(self.sources.curselection()):
            self.sources.delete(index)

    def _filters(self, page, rules):
        p, f = self.p, rules.filters
        self.label(page, "留空不限。多个扩展名或关键词用逗号分隔，匹配任意一项即可。").pack(
            anchor="w", pady=(0, p(6)))
        self.field(page, "extensions", "扩展名", ", ".join(sorted(f.extensions)))
        self.field(page, "keywords", "文件名关键词", ", ".join(f.keywords))
        self.field(page, "min_bytes", "最小字节数", f.min_bytes or "")
        self.field(page, "max_bytes", "最大字节数", f.max_bytes)
        self.field(page, "modified_from", "修改日期从", f.modified_from)
        self.field(page, "modified_to", "修改日期至", f.modified_to)
        self.label(page, "日期格式 YYYY-MM-DD，含首尾两天。包内文件按原包修改日期。").pack(
            anchor="w", pady=p(4))
        self.field(page, "deduplicate", "相同内容", DUPLICATES[rules.deduplicate],
                   values=list(DUPLICATES.values()))
        self.label(page, "按 SHA-256 查重，仅比较普通文件。跳过的副本始终留在原处。").pack(
            anchor="w", pady=(p(4), 0))

    def _rename(self, page, rules):
        p, r = self.p, rules.rename
        self.label(page, "只改输出文件名，保留扩展名。顺序为替换、添加前后缀、追加编号。").pack(
            anchor="w", pady=(0, p(8)))
        for key, label in (("prefix", "前缀"), ("suffix", "后缀"), ("find", "查找"), ("replace", "替换为")):
            self.field(page, key, label, getattr(r, key))
        self.regex = tk.BooleanVar(self, r.regex)
        Check(page, p, r"使用正则表达式（替换中可用 \1 引用分组）", self.regex,
              lambda: None).pack(anchor="w", padx=p(120), pady=p(4))
        self.field(page, "start", "起始编号", r.start)
        self.field(page, "width", "编号位数", r.width)
        self.label(page, "起始编号留空时关闭编号。示例：起始 1、位数 3 → 照片_001.jpg").pack(
            anchor="w", pady=(p(8), 0))

    def _folders(self, page, rules):
        p = self.p
        self.field(page, "subfolder", "统一子目录", rules.subfolder.as_posix() if rules.subfolder.parts else "")
        self.label(page, "例如「项目/交付」。所有结果都放在输出文件夹内，不允许绝对路径或 ..").pack(
            anchor="w", pady=(p(4), p(20)))
        self.label(page, "按扩展名自定义分类", "button", TEXT).pack(anchor="w")
        self.label(page, "每行一条，例如 jpg, png = 设计/配图。右侧目录位于统一子目录下。").pack(
            anchor="w", pady=p(6))
        self.routes = tk.Text(page, height=6, width=1, font=p.fonts["ui"], fg=TEXT, bg=CARD,
                              insertbackground=ACCENT, bd=0,
                              highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
                              padx=p(8), pady=p(6), wrap="none")
        self.routes.pack(fill="both", expand=True)
        self.routes.insert("1.0", "\n".join(f"{k} = {v.as_posix()}" for k, v in rules.folders.items()))
        self.label(page, "自定义分类优先。未指定的文件遵循主窗口的分类或平铺设置。").pack(
            anchor="w", pady=(p(10), 0))

    def reset(self):
        for key, var in self.fields.items():
            var.set({"width": "3", "deduplicate": DUPLICATES["off"]}.get(key, ""))
        self.sources.delete(0, "end")
        self.routes.delete("1.0", "end")
        self.cleanup.set(False)
        self.regex.set(False)

    def read_rules(self):
        values = {key: var.get() for key, var in self.fields.items()}
        data = {"cleanup_empty": self.cleanup.get(), "folders": {}}
        if data["cleanup_empty"] and not self.app.recursive_var.get():
            raise ValueError("清理空目录前，请在主窗口开启「包含子文件夹」")
        filters = data["filters"] = {}
        for key in ("extensions", "keywords"):
            filters[key] = _words(values[key])
        for key, label in (("min_bytes", "最小字节数"), ("max_bytes", "最大字节数")):
            if value := values[key].strip():
                filters[key] = _integer(value, label)
        for key in ("modified_from", "modified_to"):
            if value := values[key].strip():
                filters[key] = value
        data["deduplicate"] = next(k for k, v in DUPLICATES.items() if v == values["deduplicate"])
        rename = data["rename"] = {k: values[k] for k in ("prefix", "suffix", "find", "replace")}
        rename["regex"] = self.regex.get()
        if values["start"].strip():
            rename["start"] = _integer(values["start"].strip(), "起始编号")
            rename["width"] = _integer(values["width"].strip() or "3", "编号位数")
        if value := values["subfolder"].strip():
            data["subfolder"] = value
        for line in self.routes.get("1.0", "end").splitlines():
            if not line.strip():
                continue
            keys, _, folder = line.partition("=")
            if not _words(keys) or not folder.strip():
                raise ValueError("自定义分类每行填写「扩展名 = 子目录」")
            for key in _words(keys):
                if key in data["folders"]:
                    raise ValueError(f"扩展名重复：{key}")
                data["folders"][key] = folder.strip()
        return Rules.parse(data)

    def apply(self):
        try:
            rules = self.read_rules()
        except ValueError as exc:
            messagebox.showerror("请检查高级设置", str(exc), parent=self)
            return
        sources = self.sources.get(0, "end")
        self.destroy()
        self.app.apply_rules(sources, rules)
