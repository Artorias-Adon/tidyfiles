# 在 Mac 上使用 TidyFiles

适用于 Apple Silicon 和 Intel。桌面版需要 Python 3.10 或更高版本和 Tk。推荐使用 [Python 官网的 macOS 安装包](https://www.python.org/downloads/macos/)。已有环境可用 `python3 -m tkinter` 检查，出现测试窗口后关闭即可。

## 启动

保留解压后的整个项目文件夹。在 Finder 双击 **TidyFiles.command**。它通过终端启动桌面窗口，整理期间请保留终端窗口。首次使用请先确认源码可信。系统若拦截来自网络的文件，请按 macOS 的安全提示处理。

也可以直接在终端运行下面的命令。用实际项目路径替换示例路径，保留引号。

```sh
cd "$HOME/Downloads/tidyfiles-main"
sh start.sh
```

- 下载的 ZIP 若丢失执行权限，可在项目目录运行 `chmod +x TidyFiles.command start.sh`，再双击。用 `sh start.sh` 无需执行权限。
- 已有虚拟环境时可先激活，再运行 `python3 -m tidyfiles`。明确选择解释器可用 `TIDYFILES_PYTHON="/路径含 空格/bin/python3" sh start.sh`。参数是可执行文件路径。脚本会检查版本和 Tk，指定解释器不可用时会提示并退出。
- 自动查找会尝试 PATH 中的 python3、两个架构常用的 Homebrew 路径和 Python.org 框架路径。默认跳过系统的 `/usr/bin/python3`。Homebrew 用户请为所用 Python 次版本配套安装 Tk，例如 Python 3.12 对应 `python-tk@3.12`。
- 希望安装到独立环境时，在项目目录依次执行 `python3 -m venv .venv`、`.venv/bin/python -m pip install .`、`.venv/bin/tidyfiles-gui`。无需管理员权限。

## 整理与快捷键

1. 按 **⌘O** 选择来源。在「浏览」中选择输出文件夹，留空会在来源下创建「整理结果」。若系统请求文件访问权限，仅授权需要整理的目录。
2. 按 **⌘R** 刷新。用触控板或滚轮浏览左侧设置和文件列表，双击文件查看详情。
3. 按 **⌘Return** 打开确认框，核对同名处理和原件保留情况后执行。默认保留原件。按 **Esc** 取消，已完成的写入会保留。
4. 点击「打开输出」在 Finder 中查看目标，「查看记录」用默认程序打开报告。**⌘W** 关闭当前窗口，**⌘Q** 退出。整理期间退出需确认并等待临时文件清理。

设置保存在 `~/Library/Application Support/TidyFiles/settings.json`。桌面和常规 CLI 的整理记录在 `~/Library/Application Support/TidyFiles/reports/`。在 Finder 按 **⇧⌘G** 可粘贴目录路径。

同一批任务中，大小写不同或 Unicode 规范等价的输出名会按同名策略处理，例如 `Café.txt` 与 `CAFÉ.TXT`。即使选择覆盖，也会保护本次已写入的目标。对于区分大小写的卷，此保守处理可能额外改名或跳过文件。磁盘上已有的文件还会按实际文件系统检查。压缩包内部若包含无法在同一临时目录共存的路径，解压可能失败，原包会保留。

## 可选媒体组件

在项目目录使用 `.venv/bin/python -m pip install ".[media]"` 安装图片组件，并用同一解释器运行 `TIDYFILES_PYTHON="$PWD/.venv/bin/python" sh start.sh`。使用 Homebrew 时可按需安装 `brew install ffmpeg`，视频筛选调用 `ffprobe`，视频缩略图调用 `ffmpeg`。程序也会检查 `/opt/homebrew/bin` 和 `/usr/local/bin`。

在「图片与视频」中用触控板滚动对照，方向键定位，空格选择版本，⌘W 关闭。媒体功能无需额外的 GUI 库。命令行可用 `.venv/bin/python -m tidyfiles capabilities --json` 查看实际组件，示例见[媒体任务](TASKS.md#媒体任务)。

## 终端与 Agent

以下命令在项目目录运行，无需 Tk。第一条只预览，第二条输出 [JSON 任务协议](TASKS.md) 和可用能力。安装后也可在激活的环境里用 `tidyfiles` 替换 `python3 -m tidyfiles`。

```sh
python3 -m tidyfiles -s "$HOME/Downloads" -d "$HOME/Documents/整理 结果" --dry-run
python3 -m tidyfiles capabilities --json
```

## 验证范围

[macOS 工作流](.github/workflows/macos.yml) 在两种架构上检查安装、脚本、Aqua 窗口、临时文件整理、同名处理及命令行。Finder 双击和授权提示、原生选择器、实体触控板的手感、Retina 与外接显示器切换仍需在实体 Mac 上检查。本项目提供源码启动方式，不提供签名的 .app。
