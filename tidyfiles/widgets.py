# SPDX-License-Identifier: GPL-3.0-or-later
"""Small, DPI-aware Tk controls for the desktop interface."""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont, ttk

BG = "#F2F5FA"
CARD = "#FFFFFF"
FIELD = "#F6F8FC"
BORDER = "#DCE3EF"
TEXT = "#172743"
MUTED = "#526480"
FAINT = "#74839A"
ACCENT = "#3655D6"
SOFT = "#ECF1FF"
SUCCESS = "#087761"
WARNING = "#A45809"
DANGER = "#BC323A"


def wheel_units(event, aqua):
    """Aqua delivers small trackpad deltas, Windows and X11 send wheel ticks."""
    if event.num in (4, 5):
        return -3 if event.num == 4 else 3
    if not event.delta:
        return 0
    if aqua:
        return max(-6, min(6, -event.delta))
    return -3 if event.delta > 0 else 3


def bind_return(widget, theme, command):
    widget.bind("<Return>", lambda _: command())
    # Let modified Return reach the window without activating the focused
    # button, opening row details or rescanning the source first.
    widget.bind("<Control-Return>", lambda _: None)
    if theme.aqua:
        widget.bind("<Command-Return>", lambda _: None)


class Theme:
    def __init__(self, root):
        self.aqua = root.tk.call("tk", "windowingsystem") == "aqua"
        # Tk on Retina already exposes logical points for canvas and window geometry.
        dpi_scale = 1.0 if self.aqua else max(1.0, round(root.winfo_fpixels("1i") / 96, 2))
        self.scale = min(dpi_scale, root.winfo_screenwidth() / 872, root.winfo_screenheight() / 604)
        families = set(tkfont.families(root))
        choices = ("PingFang SC", "Heiti SC") if self.aqua else (
            "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC")
        default = tkfont.nametofont("TkDefaultFont", root=root).actual("family")
        ui = next((name for name in choices if name in families), default)
        display = default if self.aqua else "Segoe UI" if "Segoe UI" in families else ui
        self.fonts = {
            name: tkfont.Font(root, family=family, size=-self(size), weight=weight)
            for name, family, size, weight in (
                ("ui", ui, 14, "normal"), ("small", ui, 13, "normal"),
                ("label", ui, 13, "bold"), ("section", ui, 16, "bold"),
                ("title", display, 21, "bold"), ("stat", display, 23, "bold"),
                ("compact", display, 17, "bold"),
                ("button", ui, 14, "bold"), ("number", display, 14, "normal"),
            )
        }

    def __call__(self, px: float) -> int:
        return round(self.scale * px)


def fit(text, font, width):
    """Keep both ends of long paths, measuring CJK and Latin glyphs in pixels."""
    text = text.replace("\n", " ").replace("\r", " ").replace("\t", " ")
    if width <= 1 or font.measure(text) <= width:
        return text
    low, high = 0, len(text)
    result = "…"
    while high - low > 1:
        length = (low + high) // 2
        left = (length+1)//2
        candidate = text[:left] + "…" + text[len(text)-(length-left):]
        if font.measure(candidate) <= width:
            low = length
            result = candidate
        else:
            high = length
    return result


def rounded(canvas, x, y, w, h, r, fill, outline=""):
    canvas.create_polygon(
        x+r, y, w-r, y, w, y, w, y+r, w, h-r, w, h, w-r, h,
        x+r, h, x, h, x, h-r, x, y+r, x, y,
        smooth=True, splinesteps=16, fill=fill, outline=outline,
    )


# Line icons on an 18px grid. No symbol font or platform-specific emoji needed.
_ICONS = {
    "folder": ((2, 5, 2, 3, 7, 3, 9, 5, 16, 5, 16, 15, 2, 15, 2, 5), (2, 7, 16, 7)),
    "archive": ((3, 3, 15, 3, 15, 16, 3, 16, 3, 3), (2, 3, 2, 1, 16, 1, 16, 3),
                (9, 4, 9, 5), (9, 7, 9, 8), (8, 10, 10, 10, 10, 12, 8, 12, 8, 10)),
    "types": tuple((x, y, x+5, y, x+5, y+5, x, y+5, x, y)
                   for x in (2, 11) for y in (2, 11)),
    "settings": ((2, 5, 5, 5), (10, 5, 16, 5), (5, 3, 9, 3, 9, 7, 5, 7, 5, 3),
                 (2, 13, 9, 13), (14, 13, 16, 13), (9, 11, 13, 11, 13, 15, 9, 15, 9, 11)),
    "shield": ((9, 1, 16, 4, 15, 11, 13, 14, 9, 17, 5, 14, 3, 11, 2, 4, 9, 1),
               (6, 9, 8, 11, 12, 7)),
    "warning": ((9, 1, 17, 16, 1, 16, 9, 1), (9, 6, 9, 10), (9, 13, 9, 13.2)),
    "file": ((4, 1, 11, 1, 15, 5, 15, 17, 4, 17, 4, 1), (10, 2, 10, 6, 14, 6),
             (7, 9, 12, 9), (7, 12, 11, 12)),
    "image": ((2, 2, 16, 2, 16, 16, 2, 16, 2, 2), (2, 13, 7, 8, 11, 12, 13, 10, 16, 13),
              (12, 6, 12, 6.5)),
    "arrow": ((3, 9, 15, 9), (10, 4, 15, 9, 10, 14)),
    "external": ((4, 14, 14, 4), (6, 4, 14, 4, 14, 12)),
}


def draw_icon(canvas, name, x, y, size, color):
    scale = size / 18
    for line in _ICONS[name]:
        canvas.create_line(
            *(v * scale + (y if i % 2 else x) for i, v in enumerate(line)),
            fill=color, width=max(1, 1.55 * scale), capstyle="round", joinstyle="round",
        )


def icon(parent, theme, name, color=ACCENT, size=18):
    s = theme(size)
    widget = tk.Canvas(parent, bg=parent["bg"], width=s, height=s, bd=0, highlightthickness=0)
    draw_icon(widget, name, 0, 0, s, color)
    return widget


class Button(tk.Canvas):
    """Keyboard accessible button, link, or tab with a visible focus ring."""

    def __init__(self, parent, theme, text, command, *, kind="link", width=None,
                 height=28, glyph=None, font="small"):
        self.p, self.text, self.command = theme, text, command
        self.kind, self.glyph, self.font = kind, glyph, theme.fonts[font]
        self.enabled, self.hover, self.active = True, False, False
        self.bg = parent["bg"]
        w = theme(width) if width else self.font.measure(text) + theme(12 + (21 if glyph else 0))
        super().__init__(parent, width=w, height=theme(height), bg=self.bg, takefocus=1,
                         cursor="hand2", bd=0, highlightthickness=0)
        self.bind("<Button-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<space>", lambda e: self.invoke())
        bind_return(self, theme, self.invoke)
        for event in ("<FocusIn>", "<FocusOut>", "<Configure>"):
            self.bind(event, self._paint)
        self.bind("<Enter>", lambda e: self.update_style(hover=True))
        self.bind("<Leave>", lambda e: self.update_style(hover=False))
        self.pressed = False

    def _press(self, event):
        if self.enabled:
            self.focus_set()
            self.pressed = True

    def _release(self, event):
        pressed, self.pressed = self.pressed, False
        if pressed and 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self.invoke()

    def invoke(self):
        if self.enabled:
            self.command()
        return "break"

    def update_style(self, **changes):
        if all(getattr(self, key) == value for key, value in changes.items()):
            return
        for key, value in changes.items():
            setattr(self, key, value)
        if "enabled" in changes:
            self.configure(takefocus=int(self.enabled), cursor="hand2" if self.enabled else "arrow")
        self._paint()

    def _paint(self, event=None):
        p, w, h = self.p, self.winfo_width(), self.winfo_height()
        self.delete("all")
        bg, fg, border = self.bg, ACCENT, ""
        if self.kind in ("primary", "danger"):
            bg, fg = (DANGER if self.kind == "danger" else ACCENT), CARD
            if self.hover:
                bg = "#9F252F" if self.kind == "danger" else "#2842B9"
            if not self.enabled:
                bg, fg = "#DFE6F2", MUTED
        else:
            if self.hover and self.enabled:
                bg = SOFT
            if self.kind == "secondary":
                fg, border = TEXT, "#CAD4E3"
            if self.kind == "tab":
                fg = ACCENT if self.active else MUTED
            if not self.enabled:
                fg = FAINT
        rounded(self, 1, 1, w-1, h-1, p(6), bg, border)
        if self.focus_get() is self and self.enabled:
            rounded(self, 2, 2, w-2, h-2, p(5), "", "#8199FF")
        if self.active:
            self.create_rectangle(p(6), h-p(3), w-p(6), h, outline="", fill=ACCENT)
        if self.glyph:
            draw_icon(self, self.glyph, (w-self.font.measure(self.text)-p(21))/2,
                      (h-p(16))/2, p(16), fg)
        self.create_text((w + (p(21) if self.glyph else 0))/2, h/2,
                         text=self.text, font=self.font, fill=fg)


class Check(Button):
    """A checkbox, switch, or category row with the same input bindings."""

    def __init__(self, parent, theme, text, variable, command, *, kind="check",
                 height=26, font="small", width=None):
        self.variable, self.callback, self.count = variable, command, 0
        if width is None:
            width = theme.fonts[font].measure(text) / theme.scale + (47 if kind == "switch" else 27)
        super().__init__(parent, theme, text, self._toggle, kind=kind,
                         width=width, height=height, font=font)
        variable.trace_add("write", lambda *_: self._paint())

    def _toggle(self):
        self.variable.set(not self.variable.get())
        self.callback()

    def _paint(self, event=None):
        p, w, h = self.p, self.winfo_width(), self.winfo_height()
        chip = self.kind == "chip"
        on = (self.variable.get() or self.active) and (not chip or self.count > 0)
        color = DANGER if self.kind == "delete" and on else ACCENT
        fg = TEXT if self.enabled else FAINT
        bg = SOFT if chip and on else FIELD if self.hover and self.enabled else CARD
        self.delete("all")
        border = ACCENT if self.focus_get() is self and self.enabled else ""
        if chip and not border:
            border = "#BDCBFF" if on else BORDER
        rounded(self, 1, 1, w-1, h-1, p(5), bg, border)
        cy = h/2
        if self.kind == "switch":
            x = w - p(38)
            fill = color if on else "#8796AC"
            radius = p(10)
            for center in (x+p(10), x+p(26)):
                self.create_oval(center-radius, cy-radius, center+radius, cy+radius,
                                 fill=fill, outline="")
            self.create_rectangle(x+p(10), cy-radius, x+p(26), cy+radius, fill=fill, outline="")
            x += p(26 if on else 10)
            r = p(7)
            self.create_oval(x-r, cy-r, x+r, cy+r, fill=CARD, outline="")
            left = 2
        else:
            x, r = p(9 if chip else 3), p(7)
            line = "#8F9FB5" if self.enabled else "#C7D0DF"
            rounded(self, x, cy-r, x+2*r, cy+r, p(3), color if on else bg, color if on else line)
            if on:
                self.create_line(x+p(3), cy, x+p(6), cy+p(3), x+p(11), cy-p(3),
                                 fill=CARD, width=p(2), capstyle="round", joinstyle="round")
            left = x + p(21)
        if on and self.kind == "delete":
            fg = DANGER
        self.create_text(left, cy, text=self.text, font=self.font, fill=fg, anchor="w")
        if chip:
            self.create_text(w-p(10), cy, text=f"{self.count:,}", anchor="e",
                             font=p.fonts["number"], fill=color if on else MUTED if self.count else FAINT)


class ScrollPanel(tk.Frame):
    """Keep the settings reachable even on a short work area."""

    def __init__(self, root, parent, theme):
        super().__init__(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        self.theme = theme
        self.sections = []
        self.padding = theme(9)
        self.canvas = tk.Canvas(self, width=theme(366), height=1, bg=CARD, bd=0,
                                highlightthickness=0, yscrollincrement=theme(16))
        self.bar = ttk.Scrollbar(self, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=CARD)
        self.window = self.canvas.create_window(0, 0, anchor="nw", window=self.inner)
        self.canvas.bind("<Configure>", self._resize)
        self.inner.bind("<Configure>", self._resize)
        root.bind("<MouseWheel>", self._wheel, add="+")
        if not theme.aqua:
            root.bind("<Button-4>", self._wheel, add="+")
            root.bind("<Button-5>", self._wheel, add="+")
        root.bind("<FocusIn>", self._reveal, add="+")

    def _resize(self, event):
        self.canvas.itemconfigure(self.window, width=self.canvas.winfo_width())
        height = self.inner.winfo_reqheight()
        # At fractional scaling a few extra pixels can hide just the last
        # control. Trade a little inter-section space before adding a bar.
        if self.sections and height > 1:
            content = sum(section.winfo_reqheight() for section in self.sections) + len(self.sections)-1
            padding = (self.canvas.winfo_height() - content) // (2*len(self.sections))
            if not self.theme(5) <= padding <= self.theme(9):
                padding = self.theme(9)
            if padding != self.padding:
                self.padding = padding
                for section in self.sections:
                    section.pack_configure(pady=padding)
        self.canvas.configure(scrollregion=(0, 0, self.canvas.winfo_width(), height))
        if height > self.canvas.winfo_height():
            if not self.bar.winfo_manager():
                self.bar.pack(side="right", fill="y", before=self.canvas)
        else:
            self.bar.pack_forget()
            self.canvas.yview_moveto(0)

    def _wheel(self, event):
        if str(event.widget).startswith(str(self) + "."):
            self.canvas.yview_scroll(wheel_units(event, self.theme.aqua), "units")
            return "break"

    def _reveal(self, event):
        widget = event.widget
        if not str(widget).startswith(str(self.inner) + "."):
            return
        y = widget.winfo_rooty() - self.canvas.winfo_rooty()
        overflow = y + widget.winfo_height() - self.canvas.winfo_height()
        if y < 0 or overflow > 0:
            margin = int(self.canvas["yscrollincrement"])
            offset = y-margin if y < 0 else overflow+margin
            self.canvas.yview_moveto((self.canvas.canvasy(0)+offset)/self.inner.winfo_height())


class FileTable(tk.Canvas):
    """A keyboard-navigable list that only lays out the visible rows."""

    def __init__(self, parent, theme, on_select, on_open):
        super().__init__(parent, bg=CARD, bd=0, highlightthickness=0, takefocus=1,
                         height=1, width=1)
        self.p, self.on_select = theme, on_select
        self.header = theme(34)
        self.bar = ttk.Scrollbar(parent, command=self._scroll)
        self.rows = []
        self.plan = None
        self.tab = "files"
        self.first = self.index = 0
        self._paint_id = None
        for event in ("<Configure>", "<FocusIn>", "<FocusOut>"):
            self.bind(event, self._schedule)
        self.bind("<Button-1>", self._click)
        self.bind("<Double-Button-1>", lambda e: on_open() if e.y >= self.header else None)
        bind_return(self, theme, on_open)
        self.bind("<MouseWheel>", self._wheel)
        if not theme.aqua:
            for event in ("<Button-4>", "<Button-5>"):
                self.bind(event, self._wheel)
        for key in ("Up", "Down", "Home", "End", "Prior", "Next"):
            self.bind("<" + key + ">", self._key)

    @property
    def capacity(self):
        return max(1, round((self.winfo_height() - self.header) / self.p(38)))

    @property
    def line(self):
        return max(1, self.winfo_height()-self.header) / self.capacity

    def display(self, preview, tab):
        self.tab = tab
        self.plan = preview.plan if preview else None
        self.rows = getattr(preview, tab) if preview else []
        self.first = self.index = 0
        self.on_select(self.rows[0] if self.rows else None)
        self._schedule()

    def _schedule(self, event=None):
        if self._paint_id is None:
            self._paint_id = self.after_idle(self._paint)

    def destroy(self):
        if self._paint_id is not None:
            self.after_cancel(self._paint_id)
            self._paint_id = None
        super().destroy()

    def _scroll(self, action, value, unit=None):
        if action == "moveto":
            target = round(float(value) * len(self.rows))
        else:
            target = self.first + int(value) * (self.capacity if unit == "pages" else 1)
        self.first = max(0, min(target, len(self.rows) - self.capacity))
        self._schedule()

    def _wheel(self, event):
        self._scroll("scroll", wheel_units(event, self.p.aqua))
        return "break"

    def _key(self, event):
        if self.rows:
            i = self.index
            target = {"Up": i-1, "Down": i+1, "Home": 0, "End": len(self.rows)-1,
                      "Prior": i-self.capacity, "Next": i+self.capacity}
            self._select(max(0, min(target[event.keysym], len(self.rows)-1)))
        return "break"

    def _click(self, event):
        self.focus_set()
        index = self.first + int((event.y-self.header)/self.line)
        if event.y >= self.header and index < len(self.rows):
            self._select(index)

    def _select(self, index):
        self.index = index
        self.first = min(index, max(self.first, index - self.capacity + 1))
        self.on_select(self.rows[index])
        self._schedule()

    def _columns(self, w):
        p = self.p
        if self.tab == "duplicates":
            if w < p(550):
                return ("重复组", "文件名", "所在目录", "处理"), (0.24, 0.30, 0.31, 0.15)
            return ("重复组", "文件名", "所在目录", "大小", "处理"), (0.19, 0.25, 0.32, 0.13, 0.11)
        if self.tab == "cleanup":
            return ("空目录", "位置", "清理条件", "处理"), (0.27, 0.24, 0.34, 0.15)
        if self.tab == "packages":
            return ("压缩包", "解压工具", "选中 / 全部", "检查结果"), (0.32, 0.22, 0.19, 0.27)
        if self.tab == "categories":
            return ("文件类型", "已选文件", "其中包内", "合计大小"), (0.34, 0.22, 0.22, 0.22)
        dest = "原因 / 预计位置" if self.tab == "skipped" else "预计输出"
        if w < p(550):
            if self.tab in ("files", "conflicts"):
                return ("原文件名", dest, "处理"), (0.37, 0.48, 0.15)
            return ("文件名", "来自", dest, "处理"), (0.28, 0.24, 0.32, 0.16)
        return ("原文件名", "来自", dest, "大小", "处理"), (0.25, 0.19, 0.32, 0.13, 0.11)

    def _paint(self):
        self._paint_id = None
        self.delete("all")
        p, n, visible = self.p, len(self.rows), self.capacity
        self.first = max(0, min(self.first, n-visible))
        if n > visible:
            self.bar.place(relx=1, y=self.header, anchor="ne", relheight=1, height=-self.header)
            self.bar.set(self.first/n, (self.first+visible)/n)
        else:
            self.bar.place_forget()
        if not n:
            return
        w = max(1, self.winfo_width() - (self.bar.winfo_reqwidth() if n > visible else 0))
        headings, shares = self._columns(w)
        self.create_rectangle(0, 0, self.winfo_width(), self.header, outline="", fill=FIELD)
        starts = [round(w * sum(shares[:i])) for i in range(len(shares)+1)]
        for i, title in enumerate(headings):
            x = starts[i] + p(14 if not i else 6)
            self.create_text(x, self.header/2, anchor="w", text=title,
                             font=p.fonts["label"], fill=MUTED)
        line = self.line
        for index in range(self.first, min(n, self.first+visible)):
            y = self.header + (index-self.first) * line
            row = self.rows[index]
            if self.index == index:
                self.create_rectangle(0, y, w, y+line, fill=SOFT, outline="")
                self.create_rectangle(0, y, p(3), y+line, fill=ACCENT, outline="")
                if self.focus_get() is self:
                    self.create_rectangle(1, y, w-1, y+line-1, outline="#98ADFC")
            self.create_line(p(14), y+line-1, w, y+line-1, fill="#ECF0F5")
            values = row.cells(self.plan)
            if len(shares) == 3:
                values = (values[0], values[2], values[-1])
            elif len(values) > len(shares):
                values = (*values[:3], values[-1])
            cy = y+line/2
            glyph, color = "file", MUTED
            if self.tab == "packages":
                glyph = "archive"
            elif self.tab in ("categories", "cleanup"):
                glyph = "folder"
            elif self.tab == "duplicates":
                color = SUCCESS if row.action == "kept" else FAINT
            elif getattr(row, "output", None) and row.output.category.key == "images":
                glyph, color = "image", ACCENT
            if row.action == "error":
                glyph, color = "warning", DANGER
            draw_icon(self, glyph, p(14), cy-p(8), p(16), color)
            for i, text in enumerate(values):
                x = starts[i] + p(37 if i == 0 else 6)
                color = TEXT if i in (0, 2) else MUTED
                if self.tab == "duplicates":
                    color = (SUCCESS if i == 0 else TEXT) if row.action == "kept" else MUTED
                if i == (1 if len(shares) == 3 else 2) and self.tab == "files" and row.target.name != values[0]:
                    color = ACCENT
                if i == len(values)-1 and row.action:
                    color = {"renamed": WARNING, "overwrite": DANGER, "error": DANGER,
                             "kept": SUCCESS, "copy": SUCCESS, "extract": SUCCESS}.get(row.action, MUTED)
                font = p.fonts["small"]
                self.create_text(x, cy, anchor="w", fill=color, font=font,
                                 text=fit(text, font, starts[i+1]-x-p(6)))
