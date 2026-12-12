# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the GUI by default, or the CLI when arguments are supplied."""

from __future__ import annotations

import os
import sys


def main() -> int:
    if len(sys.argv) > 1:
        from .cli import main as cli_main

        return cli_main()
    from .cli import _configure_output

    _configure_output()
    if sys.platform.startswith("linux") and not any(os.environ.get(k) for k in ("DISPLAY", "WAYLAND_DISPLAY")):
        print("未检测到图形会话。", file=sys.stderr)
    else:
        from .desktop import main as desktop_main

        if desktop_main() == 0:
            return 0
    print(
        "无需桌面即可使用命令行。查询能力或从标准输入预览 UTF-8 JSON 任务：\n"
        "  tidyfiles capabilities --json\n"
        "  tidyfiles run --config - --json --preview\n"
        "从源码运行时可将 tidyfiles 换成 python3 -m tidyfiles。其他选项见 --help。",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
