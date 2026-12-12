# SPDX-License-Identifier: GPL-3.0-or-later
"""Desktop-only entry point for main.py and the installed GUI launcher."""

import sys


def main() -> int:
    try:
        from .gui import main as start
    except ImportError as error:
        if error.name not in {"tkinter", "_tkinter"}:
            raise
        print("图形界面需要 Tkinter。请使用带 Tk 的 Python 3.10+，"
              "可运行 python3 -m tkinter 检查。", file=sys.stderr)
        return 1
    return start()
