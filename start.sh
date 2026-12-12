#!/bin/sh
set -eu
here=$(CDPATH= cd -P "$(dirname "$0")" && pwd)

platform=$(uname -s)
if [ "$platform" = Darwin ]; then
    PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
    export PATH
fi

# Test the selected interpreter itself. A working python3 may lack _tkinter.
if [ -n "${TIDYFILES_PYTHON:-}" ]; then
    set -- "$TIDYFILES_PYTHON"
elif [ "$platform" = Darwin ]; then
    preferred=$(command -v python3 || :)
    # The /usr/bin stub can start a developer-tools installation prompt.
    [ "$preferred" != /usr/bin/python3 ] || preferred=
    set -- "$preferred" /opt/homebrew/bin/python3 /usr/local/bin/python3 \
        /Library/Frameworks/Python.framework/Versions/Current/bin/python3
else
    set -- python3
fi
for python in "$@"; do
    [ -n "$python" ] && command -v "$python" >/dev/null 2>&1 || continue
    if "$python" -c 'import sys, tkinter; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        exec "$python" "$here/main.py"
    fi
done
echo "无法启动 TidyFiles。需要 Python 3.10+ 和 Tkinter。请用 python3 -m tkinter 检查。" >&2
echo "可设置 TIDYFILES_PYTHON 指向带 Tk 的 Python 可执行文件。macOS 请参阅 MACOS.md。" >&2
exit 1
