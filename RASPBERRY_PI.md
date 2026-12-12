# 树莓派 5 上的无头 Agent

适用于 64 位 Raspberry Pi OS 或 Debian arm64，Python 3.10+。普通文件整理、查重和内置 ZIP/TAR 处理只用标准库。无需桌面、显示器、Tkinter、Pillow、FFmpeg 或后台服务。每次运行一个任务，返回结果后退出。

## 启动

在源码根目录直接运行 `python3 -m tidyfiles capabilities --json` 即可，无需安装。要从任意工作目录调用，可在源码根目录建立虚拟环境。构建时可能需要联网获取构建工具，运行时无需联网。

```sh
python3 -m venv .venv
.venv/bin/python3 -m pip install --no-deps .
.venv/bin/tidyfiles capabilities --json
```

Debian 上创建虚拟环境需要对应版本的 `python3-venv`。外部程序可直接使用虚拟环境中 `bin/tidyfiles`、`bin/tidyfiles-cli` 或 `bin/python3 -m tidyfiles` 的绝对路径。Agent 应始终传子命令。无参数时 `tidyfiles` 和模块入口在有桌面时启动 GUI，无桌面时向 stderr 提示用法并退出。

## 可直接交给 Agent 的示例

在源码根目录运行以下命令，或在任意目录用已安装该包的 Python 运行。示例只在临时目录生成一份中文样本，先查能力，再预览和执行同一份任务，最后验证重试不会产生副本。

```sh
python3 - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

def call(*args, data=b""):
    proc = subprocess.run([sys.executable, "-m", "tidyfiles", *args, "--json"],
                          input=data, capture_output=True, timeout=30)
    result = json.loads(proc.stdout.decode("utf-8"))
    if proc.returncode or result["status"] != "ok":
        raise SystemExit((proc.returncode, result))
    return result

info = call("capabilities")
if info["version"] != 1 or "organize" not in info["operations"]:
    raise SystemExit("不支持此任务")
with tempfile.TemporaryDirectory() as tmp:
    source, dest = Path(tmp) / "新 文件", Path(tmp) / "输出"
    source.mkdir()
    (source / "记录.txt").write_text("样本", encoding="utf-8")
    task = {"version": 1, "sources": [str(source)], "destination": str(dest), "flat": True}
    data = json.dumps(task, ensure_ascii=False).encode("utf-8")
    args = ("run", "--config", "-")
    plan = call(*args, "--preview", "--details", "--limit", "5", data=data)
    if (plan["requires_confirmation"] or plan["truncated"] or plan["summary"]["will_write"] != 1
            or Path(plan["details"][0]["target"]) != dest.resolve() / "记录.txt" or dest.exists()):
        raise SystemExit("计划与预期不符，停止执行")
    result = call(*args, "--execute", "--confirm", plan["plan_id"], data=data)
    print(result["summary"])
    retry = call(*args, "--execute", data=data)
    assert retry["summary"]["written"] == 0 and retry["summary"]["skipped_sources"] == 1
    assert (dest / "记录.txt").read_bytes() == (source / "记录.txt").read_bytes()
PY
```

## 按需启用媒体

先执行 `.venv/bin/tidyfiles capabilities --json`。图片处理看 `backends.pillow.available` 和 `formats`，视频元数据看 `backends.ffprobe.available`，视频缩略图另看 `backends.ffmpeg.available`。缺少组件时读取 `reason`。按需在虚拟环境执行 `.venv/bin/python3 -m pip install ".[media]"`，需要视频功能时安装系统包 `ffmpeg`。这些能力均可在没有 Tk 的环境运行。

```sh
printf '%s' '{"version":1,"sources":["素材"],"destination":"图片归档","media":{"min_short_edge":1080,"by_date":true,"similar":true}}' |
  .venv/bin/tidyfiles run --config - --json --preview --details --limit 20
```

默认只返回元数据。需要人工对照时才启用 `media.thumbnails`，通过分页控制返回大小。媒体处理逐文件进行，大量高分辨率图片可按目录分批，跨批不会比较相似度。组件不可用时可继续按文件类型复制原件。需要先从包中提图时，请先执行提取任务，再单独预览媒体任务。见[媒体任务](TASKS.md#媒体任务)。

## 调用约定

- `capabilities --json` 返回 `schema`、`operations`、`backends`、`limits` 和 `exit_codes`。普通文件无需解压工具。开启 `extract` 后，7z/RAR 需要 bsdtar 和带相应解码器的 7z 或 7zz。查看 `backends.bsdtar.available` 和 `decoders`，缺工具可选内置支持的格式，或关闭解压保留整个压缩包。
- `run --config - --json` 接收一份 UTF-8 JSON，写完关闭 stdin 发送 EOF。也可传入普通文件 `--config task.json`。相对路径按进程工作目录解释。建议使用绝对路径、固定工作目录和有必要读写权限的普通用户。根路径会解析到实际目录，递归扫描跳过符号链接并报告问题。区分大小写的文件系统上 `A.txt` 和 `a.txt` 可分别保留。
- 默认预览、复制、同名跳过。只在审核后加 `--execute`。删除原件、清理空目录或覆盖必须先预览，再用相同任务加 `--execute --confirm PLAN_ID`。确认值失效时重新预览。不要自动确认破坏性任务，避免并发操作相同目录。重试时显式 `rename` 会继续产生副本。
- stdout 只有一份 UTF-8 JSON。机器判断用 `status`、`error.code`、`issues[].code` 和 `summary`。默认只返回摘要和最多 10 条问题。可用 `--details --limit 20`，明细最多 1000 行、256 KiB，`truncated` 表示有省略。可选 `--progress` 向 stderr 输出逐行 JSON，调用方需同时读取两个管道。
- 大任务可按互不重叠的来源分批，分批会改变跨批查重和编号范围。JSON 入口不自动另存报告。要取消时向子进程发送 SIGINT 并等它退出。已完成的操作不会回滚，超时强杀可能拿不到结果，应先检查磁盘状态。

| 退出码 | status | Agent 后续处理 |
| --- | --- | --- |
| 0 | `ok` | 检查数量，空计划或全部同名跳过也可成功 |
| 1 | `failed` | 检查错误、工具和权限 |
| 2 | `invalid` | 修正参数或配置，遇到 `stale_plan` 重新预览 |
| 3 | `partial` | 存在可写入或已写入项及问题，核对结果再处理失败项 |
| 130 | `cancelled` | 保留已完成结果，重新扫描后决定是否继续 |

详见 [JSON 任务协议](TASKS.md)。[ARM64 工作流](.github/workflows/linux-arm64.yml) 在原生 ARM64 Linux 上用 Debian 精简容器、无 Tk 的 Python 和普通用户验证安装后的命令。该环境不覆盖实体树莓派的存储速度与外设。
