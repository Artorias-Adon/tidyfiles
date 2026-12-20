# SPDX-License-Identifier: GPL-3.0-or-later
"""Virtual thumbnail gallery and session-only media rules."""
from __future__ import annotations

import bisect
import queue
import threading
import tkinter as tk
from collections import Counter, OrderedDict
from dataclasses import replace
from tkinter import ttk

from .archives import TransferCancelled, check_cancel
from .gui_preview import build_preview, scan
from .media import FORMATS, KINDS, SHAPES, Media, backends, thumbnail
from .organizer import Organizer
from .paths import human_size
from .widgets import (ACCENT, BG, BORDER, CARD, DANGER, FIELD, MUTED, SOFT, SUCCESS, TEXT,
                      WARNING, Button, Check, ScrollPanel, fit, icon, rounded, wheel_units)


def _render(items, pixels, cancel, out):
    for info in items:
        try:
            check_cancel(cancel)
            data = thumbnail(info, pixels, cancel)
            error = ""
        except TransferCancelled:
            return
        except Exception as exc:
            data, error = None, str(exc)
        if not cancel.is_set():
            out.put(("tile", cancel, info.path, data, error))


def _analyze(options, inventory, cancel, out):
    try:
        engine = Organizer()
        cached, dest = scan(engine, options, inventory, cancel)
        def progress(phase, done, total):
            out.put(("progress", cancel, done, total))
        view = build_preview(engine, options, cached, dest, cancel, media_progress=progress)
        out.put(("review", cancel, cached, view, backends()))
    except TransferCancelled:
        pass
    except Exception as exc:
        out.put(("error", cancel, str(exc)))


class Gallery(tk.Canvas):
    """Draw only visible rows. Decode off-thread after scrolling settles."""

    def __init__(self, parent, dialog):
        super().__init__(parent, bg=FIELD, bd=0, highlightthickness=0, takefocus=True, width=1, height=1)
        self.dialog = dialog
        self.p = p = dialog.p
        self.bar = ttk.Scrollbar(parent, command=self.scroll)
        self.bar.pack(side="right", fill="y")
        self.pack(fill="both", expand=True)
        self.rows, self.offsets, self.items, self.hits = [], [], [], []
        self.top = self.total = self.index = 0
        self.columns = 1
        self.cache = OrderedDict()
        self.event = threading.Event()
        self.timer = None
        self.pending = set()
        self.bind("<Configure>", lambda _: self.layout())
        self.bind("<Button-1>", self.click)
        self.bind("<MouseWheel>", lambda e: self.move(self.top + wheel_units(e, p.aqua)*p(30)))
        if not p.aqua:
            for event in ("<Button-4>", "<Button-5>"):
                self.bind(event, lambda e: self.move(self.top + wheel_units(e, False)*p(30)))
        for key in ("Left", "Right", "Up", "Down", "space", "Home", "End", "Next", "Prior"):
            self.bind("<" + key + ">", self.key)

    def stop(self):
        self.event.set()
        self.pending.clear()
        if self.timer:
            self.after_cancel(self.timer)
            self.timer = None

    def show(self, items):
        self.stop()
        self.items = items
        self.top = self.index = 0
        self.layout()
        self.detail()

    def layout(self):
        p = self.p
        self.columns = max(1, (self.winfo_width()-p(8)) // p(192))
        self.card_width = (self.winfo_width()-p(12)) // self.columns
        self.rows, self.offsets, self.positions = [], [], []
        y, previous, column = p(8), None, 0
        for index, item in enumerate(self.items):
            group = item.group
            if group != previous:
                previous, column = group, 0
                self.rows.append(("heading", group))
                self.offsets.append(y)
                y += p(32)
            if column == 0:
                self.rows.append(("cards", index))
                self.offsets.append(y)
                y += p(207)
            self.positions.append(y-p(207))
            column = (column+1) % self.columns
        self.total = y
        self.move(self.top)

    def scroll(self, action, value, unit=None):
        if action == "moveto":
            self.move(round(self.total*float(value)))
        else:
            self.move(self.top+int(value)*(self.p(45) if unit == "units" else self.winfo_height()))

    def move(self, top):
        self.top = min(max(0, top), max(0, self.total-self.winfo_height()))
        self.bar.set(self.top/self.total, min(1, (self.top+self.winfo_height())/self.total))
        self.paint()

    def paint(self):
        self.delete("all")
        self.hits.clear()
        p, fonts = self.p, self.p.fonts
        if not self.items:
            self.create_text(self.winfo_width()/2, self.winfo_height()/2, text=self.dialog.empty,
                             fill=MUTED, font=fonts["ui"], width=max(1, self.winfo_width()-p(52)), justify="center")
            return
        visible = {}
        first = max(0, bisect.bisect_right(self.offsets, self.top)-1)
        for i in range(first, len(self.rows)):
            y = self.offsets[i]-self.top
            if y > self.winfo_height():
                break
            kind, start = self.rows[i]
            if kind == "heading":
                title = (f"相似组 {start:02}    ·    {self.dialog.counts[start]} 张" if start else
                         "其他媒体" if self.dialog.counts.keys() - {0} else "媒体预览")
                self.create_text(p(15), y+p(14), text=title, font=fonts["label"], anchor="w", fill=TEXT)
                if start:
                    self.create_text(self.winfo_width()-p(16), y+p(14), text="按像素数推荐，保留版本由你选择",
                                     font=fonts["small"], anchor="e", fill=MUTED)
                continue
            for col, item in enumerate(self.items[start:start+self.columns]):
                if item.group != self.items[start].group:
                    break
                visible[item.path] = item
                self.card(start+col, item, p(11)+col*self.card_width, y, self.card_width-p(10))
        missing = visible.keys()-self.cache.keys()
        if self.pending - missing or missing - self.pending:
            self.stop()
            if missing:
                self.pending = set(missing)
                jobs = [item for path, item in visible.items() if path in missing]
                self.timer = self.after(80, self.load, jobs)

    def load(self, jobs):
        self.timer = None
        self.event = threading.Event()
        threading.Thread(target=_render, args=(jobs, (self.p(158), self.p(113)), self.event, self.dialog.out),
                         name="tidyfiles-thumbnails").start()

    def put(self, path, data, error):
        self.pending.discard(path)
        try:
            photo = tk.PhotoImage(master=self, data=data, format="png") if data else None
        except tk.TclError:
            photo, error = None, "缩略图解码失败"
        self.cache[path] = (photo, error)
        while len(self.cache) > 64:
            self.cache.popitem(last=False)

    def card(self, index, item, x, y, w):
        p, fonts = self.p, self.p.fonts
        selected = item.path not in self.dialog.excluded
        focus = index == self.index
        self.hits.append((x, y, w, index))
        rounded(self, x, y, x+w, y+p(196), p(8), CARD, ACCENT if focus else BORDER)
        box = (x+p(6), y+p(6), x+w-p(6), y+p(119))
        rounded(self, *box, p(6), "#E6EBF3")
        center = x+w//2, y+p(63)
        photo, error = self.cache.get(item.path, (None, ""))
        if photo:
            self.cache.move_to_end(item.path)
            self.create_image(*center, image=photo)
        else:
            self.create_text(*center, text="缩略图不可用" if error else "载入中…", font=fonts["small"], fill=MUTED)
        if item.recommended:
            rounded(self, x+p(10), y+p(10), x+p(85), y+p(33), p(5), SUCCESS)
            self.create_text(x+p(47), y+p(21), text="高清推荐", font=fonts["label"], fill=CARD)
        left, cy = x+p(11), y+p(137)
        rounded(self, left, cy-p(8), left+p(16), cy+p(8), p(4), ACCENT if selected else CARD,
                "" if selected else MUTED)
        if selected:
            self.create_line(left+p(3), cy, left+p(7), cy+p(4), left+p(13), cy-p(4), width=p(2), fill=CARD)
        name = fit(item.path.name, fonts["label"], w-p(46))
        self.create_text(x+p(34), cy, text=name, anchor="w", font=fonts["label"], fill=TEXT if selected else MUTED)
        meta = f"{item.width} × {item.height}   ·   {human_size(item.size)}"
        extra = [item.codec.upper(), item.captured or "日期未知"]
        if item.seconds is not None:
            extra[1] = f"{item.seconds:g} 秒"
        if count := self.dialog.links[item.path]:
            extra.append(f"关联 {count} 项")
        for dy, text in ((160, meta), (181, "  ·  ".join(extra))):
            self.create_text(left, y+p(dy), text=fit(text, fonts["small"], w-p(20)), anchor="w",
                             font=fonts["small"], fill=MUTED)

    def detail(self):
        if self.items:
            item = self.items[self.index]
            error = self.cache.get(item.path, (None, ""))[1]
            self.dialog.detail(error or str(item.path), WARNING if error else MUTED)

    def click(self, event):
        self.focus_set()
        for x, y, w, index in self.hits:
            if x <= event.x <= x+w and y <= event.y <= y+self.p(196):
                self.index = index
                if event.y > y+self.p(120):
                    self.dialog.toggle(self.items[index])
                self.detail()
                self.paint()
                break

    def key(self, event):
        if not self.items:
            return
        amount = {"Right": 1, "Left": -1, "Down": self.columns, "Up": -self.columns, "space": 0,
                  "Home": -len(self.items), "End": len(self.items), "Next": 2*self.columns, "Prior": -2*self.columns}
        self.index = min(len(self.items)-1, max(0, self.index+amount[event.keysym]))
        if event.keysym == "space":
            self.dialog.toggle(self.items[self.index])
        y = self.positions[self.index]
        self.move(min(y, max(self.top, y+self.p(200)-self.winfo_height())))
        self.detail()


class MediaDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root, bg=BG)
        self.app, self.p = app, app.p
        p = self.p
        self.title("TidyFiles · 图片与视频")
        self.transient(app.root)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(p(1080), sw-p(32)), min(p(724), sh-p(90))
        self.geometry(f"{w}x{h}+{(sw-w)//2}+{max(0, (sh-h)//2-p(22))}")
        self.minsize(min(w, p(790)), min(h, p(470)))
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _: self.close())
        if p.aqua:
            self.bind("<Command-w>", lambda _: self.close())
        self.base = app._options()
        self.inventory = app.inventory
        self.settings = self.base.media or Media(kind="videos" if "images" not in self.base.selected
                                                  and "videos" in self.base.selected else "images",
                                                 similar="images" in self.base.selected)
        self.excluded = set(self.settings.exclude)
        self.variables, self.choices = {}, {}
        self.event = threading.Event()
        self.out = queue.SimpleQueue()
        self.timer = self.view = None
        self.empty = "正在读取媒体信息…"
        self.counts, self.links = Counter(), Counter()
        self.busy = False
        self.group_only = False
        header = tk.Frame(self, bg=CARD, padx=p(18), pady=p(12))
        header.pack(fill="x")
        icon(header, p, "image", size=21).pack(side="left", padx=(0, p(8)))
        app._label(header, "图片与视频", "section").pack(side="left")
        hint = "应用后将退出解压模式" if self.base.extract else "仅处理普通文件"
        app._label(header, hint + "   ·   始终保留原件", color=MUTED).pack(side="left", padx=p(16))
        self.components = app._label(header, color=MUTED)
        self.components.pack(side="right")
        footer = tk.Frame(self, bg=CARD, padx=p(16), pady=p(10))
        footer.pack(side="bottom", fill="x")
        self.apply_btn = Button(footer, p, "应用到整理预览", self.apply, kind="primary",
                                width=152, height=36, font="button")
        self.apply_btn.pack(side="right")
        Button(footer, p, "取消", self.close, kind="secondary", width=76, height=36).pack(side="right", padx=p(10))
        if self.base.media:
            Button(footer, p, "停用媒体规则", self.clear).pack(side="left", padx=(0, p(12)))
        self.status = app._label(footer, width=1, font="label")
        self.status.pack(side="left", fill="x", expand=True)
        track = tk.Frame(self, height=p(4), bg=BORDER)
        track.pack(side="bottom", fill="x")
        self.progress = ttk.Progressbar(track, mode="indeterminate")
        body = tk.Frame(self, bg=BG)
        body.pack(expand=True, fill="both", padx=p(14), pady=p(12))
        panel = ScrollPanel(self, body, p)
        panel.canvas.configure(width=p(268))
        panel.pack(side="left", fill="y", padx=(0, p(12)))
        self._settings(panel.inner)
        content = tk.Frame(body, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        content.pack(fill="both", expand=True)
        tabs = tk.Frame(content, bg=CARD, padx=p(8), pady=p(6))
        tabs.pack(fill="x")
        self.tabs = []
        for group, title in ((False, "全部媒体"), (True, "相似组")):
            btn = Button(tabs, p, title, lambda g=group: self.show(g), kind="tab", font="label",
                         width=112, height=34)
            btn.pack(side="left")
            self.tabs.append(btn)
        self.restore_btn = Button(tabs, p, "恢复全选", self.restore)
        self.restore_btn.pack(side="right", padx=p(5))
        app._label(tabs, "勾选要输出的版本", color=MUTED).pack(side="right", padx=p(6))
        self.note = app._label(content, color=MUTED, width=1)
        self.note.pack(side="bottom", fill="x", padx=p(13), pady=p(10))
        self.note.bind("<Configure>", lambda _: self.detail(self.note_text, self.note["fg"]))
        holder = tk.Frame(content, bg=FIELD)
        holder.pack(fill="both", expand=True)
        self.gallery = Gallery(holder, self)
        self.note_text = ""
        for var in self.variables.values():
            var.trace_add("write", self.refresh)
        self.grab_set()
        self.poll = self.after(35, self.drain)
        self.refresh()

    def _settings(self, parent):
        p = self.p
        left = tk.Frame(parent, bg=CARD, padx=p(13), pady=p(10))
        left.pack(fill="x")

        def section(title):
            tk.Frame(left, bg=BORDER, height=1).pack(fill="x", pady=p(9))
            self.app._label(left, title, "label").pack(anchor="w", pady=(0, p(4)))

        def line():
            row = tk.Frame(left, bg=CARD)
            row.pack(fill="x", pady=p(3))
            return row

        def control(row, key, values=None):
            current = getattr(self.settings, key)
            if values:
                self.choices[key] = {v: k for k, v in values.items()}
                var = tk.StringVar(self, values[current])
                widget = ttk.Combobox(row, textvariable=var, values=list(values.values()), width=1,
                                      state="readonly", font=p.fonts["small"])
            else:
                value = ", ".join(current) if key == "codecs" else str(current or "")
                var = tk.StringVar(self, value)
                widget = tk.Entry(row, textvariable=var, width=1, font=p.fonts["small"], bd=0,
                                  bg=FIELD, fg=TEXT, highlightthickness=1, highlightbackground=BORDER,
                                  highlightcolor=ACCENT, justify="center")
            self.variables[key] = var
            widget.pack(side="left", fill="both", expand=True, ipady=0 if values else p(5))

        def field(label, key, values=None, end=None):
            row = line()
            self.app._label(row, label, color=MUTED, width=8).pack(side="left")
            control(row, key, values)
            if end:
                self.app._label(row, "至", color=MUTED).pack(side="left", padx=p(5))
                control(row, end)

        def check(key, text):
            var = self.variables[key] = tk.BooleanVar(self, getattr(self.settings, key))
            Check(left, p, text, var, lambda: None, width=230, height=28).pack(anchor="w")

        field("媒体类型", "kind", KINDS)
        section("画面筛选   ·   像素")
        field("最短边 ≥", "min_short_edge")
        field("宽度", "min_width", end="max_width")
        field("高度", "min_height", end="max_height")
        field("画面方向", "orientation", {"": "全部", **SHAPES})
        section("归档目录")
        check("by_date", "按拍摄年月归档")
        check("by_orientation", "按横屏、竖屏、方形分类")
        self.photos = tk.Frame(left, bg=CARD)
        self.videos = tk.Frame(left, bg=CARD)
        left = self.photos
        section("图片处理")
        check("similar", "查找相似图片并推荐高清版本")
        field("输出格式", "convert", {"": "原格式", **{k: k.upper() for k in FORMATS}})
        self.app._label(left, "转换为静态图，JPG 透明区填白", color=MUTED).pack(anchor="w", pady=p(2))
        left = self.videos
        section("视频筛选")
        field("时长（秒）", "min_seconds", end="max_seconds")
        field("视频编码", "codecs")
        self.app._label(left, "例  h264, hevc   ·   留空不限", color=MUTED).pack(anchor="w")
        check("companions", "带上同名字幕与封面等文件")

    def read(self):
        values = {}
        for name, var in self.variables.items():
            value = var.get()
            if name in self.choices:
                value = self.choices[name][value]
            elif name == "codecs":
                value = tuple(v.strip().casefold() for v in value.replace("，", ",").split(",") if v.strip())
            elif isinstance(value, str):
                value = value.strip() or "0"
                if not value.isdecimal() or len(value) > 9:
                    raise ValueError("尺寸和时长请填写非负整数，留空表示不限")
                value = int(value)
            values[name] = value
        if values["kind"] == "images":
            values.update(codecs=(), companions=False, min_seconds=0, max_seconds=0)
        if values["kind"] == "videos":
            values.update(convert="", similar=False)
        return Media(**values, thumbnails=self.settings.thumbnails, exclude=frozenset(self.excluded))

    def refresh(self, *_):
        self.event.set()
        if self.timer:
            self.after_cancel(self.timer)
        self.gallery.stop()
        self.view = None
        self.busy = True
        self.apply_btn.update_style(enabled=False)
        self.restore_btn.update_style(enabled=False)
        self.status.configure(text="正在分析媒体…", fg=ACCENT)
        self.progress.stop()
        self.progress.configure(mode="indeterminate", maximum=100, value=0)
        self.progress.place(relwidth=1, rely=.5, anchor="w")
        self.progress.start(18)
        self.timer = self.after(300, self.start)

    def start(self):
        self.timer = None
        try:
            opts = self.read()
        except ValueError as exc:
            self.finish_error(str(exc))
            return
        self.photos.pack_forget()
        self.videos.pack_forget()
        if opts.kind != "videos":
            self.photos.pack(fill="x")
        if opts.kind != "images":
            self.videos.pack(fill="x")
        options = replace(self.base, media=opts, extract=False, delete_source=False)
        self.event = threading.Event()
        threading.Thread(target=_analyze, args=(options, self.inventory, self.event, self.out),
                         name="tidyfiles-media").start()

    def finish_error(self, text):
        self.progress.stop()
        self.progress.place_forget()
        self.busy = False
        self.status.configure(text="无法生成预览，请检查设置", fg=DANGER)
        self.empty = text
        self.gallery.show([])
        self.detail(text, DANGER)

    def drain(self):
        paint = False
        for _ in range(12):
            try:
                kind, event, *args = self.out.get_nowait()
            except queue.Empty:
                break
            if event.is_set():
                continue
            if kind == "tile":
                self.gallery.put(*args)
                paint = True
            elif kind == "progress":
                done, total = args
                self.progress.stop()
                self.progress.configure(mode="determinate", maximum=max(total, 1), value=done)
                self.status.configure(text=f"正在检查媒体   {done:,} / {total:,}")
            elif kind == "error":
                self.finish_error(args[0])
            else:
                self.ready(*args)
        if paint:
            self.gallery.paint()
            self.gallery.detail()
        self.poll = self.after(35, self.drain)

    def ready(self, inventory, view, tools):
        self.progress.stop()
        self.progress.place_forget()
        self.busy = False
        self.inventory, self.view = inventory, view
        review = view.plan.media
        self.counts = Counter(i.group for i in review.items.values() if not i.owner)
        self.items = sorted((i for i in review.items.values() if not i.owner),
                            key=lambda i: (i.group or review.groups+1, not i.recommended, str(i.path)))
        missing = [key for key, data in tools.items() if not data["available"]]
        self.components.configure(text=("缺少 " + "、".join(missing)) if missing else "图片、视频和缩略图可用",
                                  fg=WARNING if missing else SUCCESS)
        self.tabs[0].update_style(text=f"全部媒体  {len(self.items):,}")
        self.tabs[1].update_style(text=f"相似组  {review.groups:,}", enabled=bool(review.groups))
        self.update_count()
        self.show(self.group_only and bool(review.groups))

    def show(self, grouped):
        if not self.view:
            return
        self.group_only = grouped
        for n, btn in enumerate(self.tabs):
            btn.update_style(active=n == grouped)
        review = self.view.plan.media
        self.empty = ("没有匹配的媒体文件\n请检查主窗口勾选的类型、高级规则和媒体筛选条件")
        if review.issues:
            self.empty = next(iter(review.issues.values()))[1]
        self.detail("点击图片查看路径，点击文件名切换选择")
        self.gallery.show([i for i in self.items if i.group] if grouped else self.items)

    def detail(self, text, color=MUTED):
        self.note_text = text
        self.note.configure(text=fit(text, self.p.fonts["small"], self.note.winfo_width()-2), fg=color)

    def update_count(self):
        review = self.view.plan.media
        selected = sum(i.path not in self.excluded for i in self.items)
        self.links.clear()
        ambiguous = 0
        for path in review.companions:
            owners = review.companion_owners(path, self.excluded)
            if len(owners) == 1:
                self.links[owners[0]] += 1
            elif owners:
                ambiguous += 1
        skipped = sum(code != "ambiguous_companion" for code, _ in review.issues.values())
        text = f"选中 {selected:,} / {len(self.items):,} 个媒体   ·   筛除 {review.filtered:,} 个"
        if ambiguous:
            text = f"已跳过 {ambiguous} 个关联文件，请只选一个同名视频   ·   {text}"
        if skipped:
            text += f"   ·   {skipped} 个异常，应用后查看"
        self.status.configure(text=text, fg=WARNING if skipped or ambiguous else TEXT)
        self.apply_btn.update_style(enabled=bool(selected))
        self.restore_btn.update_style(enabled=bool(self.excluded))

    def toggle(self, item):
        if not self.busy and self.view:
            self.excluded.symmetric_difference_update((item.path,))
            self.update_count()

    def restore(self):
        if not self.busy and self.view:
            self.excluded.clear()
            self.update_count()
            self.gallery.paint()

    def apply(self):
        if self.view and not self.busy:
            settings = self.read()
            self.app.inventory = self.inventory
            self.close()
            self.app.apply_media(settings)

    def clear(self):
        self.close()
        self.app.apply_media(None)

    def close(self):
        self.event.set()
        self.gallery.stop()
        if self.timer:
            self.after_cancel(self.timer)
        self.after_cancel(self.poll)
        self.app.media_dialog = None
        self.destroy()
