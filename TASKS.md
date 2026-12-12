# TidyFiles 本地 JSON 任务协议 v1

适合从 Agent、脚本或其他进程调用。Python 3.10+ 标准库即可运行，不导入 Tk，不弹窗、不等待确认输入、不启动服务。每次调用处理一个任务并退出。GUI 和 JSON 共用扫描、筛选、冲突规划、执行与清理逻辑。

## 先查能力，再预览

```console
python -m tidyfiles capabilities --json
python -m tidyfiles run --config task.json --json --preview --details
python -m tidyfiles run --config task.json --json --execute
```

第一条命令返回协议 `version`、软件 `app_version`、`operations`、字段结构 `schema`、分类及扩展名 `types`、本机解压后端 `backends`、输出上限 `limits`、`exit_codes` 和最小任务 `example`。后端探测取决于本进程的 PATH 和本机安装，列出的解码器不保证每个包都能成功读取。

把以下内容保存为 UTF-8 的 `task.json` 即可预览当前工作目录第一层。配置文件本身会从扫描中排除。执行会把选中的文件复制到当前目录的「整理结果」下。

```json
{"version":1,"sources":["."],"destination":"整理结果","recursive":false}
```

## 从标准输入跑通一次

在项目根目录执行以下 Python 示例。它只使用临时文件，先核对计划，再执行，最后重试一次验证同名保护。

```python
import json
import subprocess
import sys
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as folder:
    source = Path(folder) / "演示 素材"
    source.mkdir()
    (source / "原稿.txt").write_text("样例", encoding="utf-8")
    task = {"version": 1, "sources": [str(source)], "destination": str(source / "输出"),
            "types": ["documents"], "rename": {"prefix": "交付_", "start": 1}}
    data = json.dumps(task, ensure_ascii=False).encode("utf-8")

    def run(*flags):
        child = subprocess.run(
            [sys.executable, "-m", "tidyfiles", "run", "--config", "-", "--json", *flags],
            input=data, capture_output=True,
        )
        result = json.loads(child.stdout)
        if child.returncode:
            raise RuntimeError(result)
        return result

    preview = run("--preview", "--details")
    print(preview["details"])
    assert preview["summary"]["will_write"] == 1 and not (source / "输出").exists()
    result = run("--execute", "--confirm", preview["plan_id"])
    assert result["summary"]["written"] == 1
    assert (source / "输出/文档/交付_原稿_001.txt").is_file()
    assert run("--execute")["summary"]["skipped_sources"] == 1
```

## 组合任务

例如，从两个来源合并筛选图片，包含各 ZIP 和 TAR 中的图片。按原名筛选，正则替换后统一加前缀、后缀和编号。JPEG 与 PNG 放入指定子目录，其余图片平铺到「旅拍」。原包与原文件都保留。

```json
{
  "version": 1,
  "operation": "organize",
  "sources": ["相机导入", "手机备份"],
  "destination": "交付",
  "extract": true,
  "archive_tool": "builtin",
  "types": ["images"],
  "filters": {
    "extensions": ["jpg", "png", "webp"],
    "keywords": ["IMG_", "海边"],
    "min_bytes": 1024,
    "max_bytes": 52428800,
    "modified_from": "2026-01-01",
    "modified_to": "2026-12-31"
  },
  "deduplicate": "newest",
  "rename": {
    "find": "^IMG_(\\d+)", "replace": "照片_\\1", "regex": true,
    "prefix": "精选_", "suffix": "_成片", "start": 1, "width": 4
  },
  "flat": true,
  "subfolder": "旅拍",
  "folders": {"jpg": "相册", "png": "设计/配图"},
  "conflict": "skip"
}
```

## 字段约定

任务是一个 JSON 对象。只接受下列字段，未知字段、重复键、错误类型、空路径、空筛选列表和不合法的组合均报错。布尔值使用 `true` 或 `false`，数字字段为整数。可选字段不用时省略，不传 `null`。

| 字段 | 类型、取值与默认行为 |
| --- | --- |
| `version` | 必填，整数 `1`。协议版本独立于软件版本。 |
| `operation` | 当前仅有 `organize`，可省略。 |
| `sources` | 必填，非空目录路径数组。路径相对调用进程的工作目录解析，支持 `~`。重复路径只扫描一次。递归时父目录覆盖已列出的后代来源，所有显式来源根目录均受保护。 |
| `destination` | 必填，输出目录。可以放在来源内，扫描会排除整棵输出目录。不可等于来源或包含来源。 |
| `recursive` | 默认 `true`。关闭时分别扫描每个来源的第一层。 |
| `types` | 内置分类 key 数组，如 `["images","documents"]`。省略选全部。平铺时仍生效。 |
| `extract` / `archive_tool` | 解压默认关闭。开启后按成员类型跨包合并，普通文件一起整理。工具可选 `auto`（默认）、`builtin`、`bsdtar`，仅在开启解压时指定。JSON 不接受任意可执行文件路径。 |
| `filters.extensions` | 后缀数组，不区分大小写，可带前导点。按最后一个后缀判断，例如 `tar.gz` 用 `gz`。 |
| `filters.keywords` | 文件名子串数组，不区分大小写，含扩展名，不含目录。列表内任意一项匹配即可，不同筛选条件之间取交集。 |
| `filters.min_bytes` / `max_bytes` | 非负字节数，含边界，使用包内文件展开后的大小。 |
| `filters.modified_from` / `modified_to` | 本地修改日期 `YYYY-MM-DD`，含首尾两天。包内文件使用原包修改日期。 |
| `deduplicate` | 默认 `off`。先筛选，再按大小分组，候选普通文件计算 SHA-256。相同内容只导入 `first` 首个、`newest` 最新或 `oldest` 最早的一份。时间相同时取首个。跳过的副本永不删除。只比较这次选中的普通文件，不读取目标目录，不比较展开成员。查重读取异常会停止规划。 |
| `rename` | 只改变输出名。先在主文件名上用 `find` 和 `replace` 替换，省略后者表示替换为空。默认区分大小写、按字面替换。开启 `regex` 使用 Python 正则和替换分组。再加 `prefix`、`suffix`，最后可加下划线及编号。保留原扩展名及常见复合后缀。 |
| `rename.start` / `width` | 起始编号 0–999999999，省略则关闭。最少位数 1–9，默认 3。按合并后的来源顺序、相对路径排序、包内清单顺序统一编号，查重后编号，同名跳过可能留下空号。 |
| `flat` / `subfolder` / `folders` | 默认按内置类型建目录。`flat:true` 关闭默认分类。`subfolder` 为可选统一子目录。`folders` 是扩展名到相对子目录的映射，优先于内置分类及平铺。拒绝绝对路径、上级跳转、设备名、非法字符和改名产生的路径分隔符。 |
| `conflict` | JSON 默认 `skip`。另有 `rename` 自动加序号保留两者，`overwrite` 覆盖已有目标。批内新写入的文件不相互覆盖。 |
| `delete_source` | 默认 `false`。仅成功写入后才删除该源项。仅当整包所有文件均成功导出、无遗漏空目录时才删除原包。 |
| `cleanup_empty` | 默认 `false`。要求递归。仅尝试清理预览列出的已空或预计搬空的子目录，含原有空目录，保护来源根目录及输出目录。使用非递归的 `rmdir` 从内到外清理。文件转移失败或取消时不再清理。 |

## 确认、重试与取消

默认预览，只读，不创建目标、临时提取目录、设置或整理报告。只有 `--execute` 会执行。JSON 不读取 GUI 偏好，执行结果直接返回，不自动另存报告。需要记录时由调用方在源目录外保存结果。

当任务开启 `delete_source`、`cleanup_empty` 或选择 `overwrite`，必须先用**相同配置**预览，检查 `summary`、`issues` 和必要的明细，再提交 `--execute --confirm <plan_id>`。确认值绑定配置、来源、计划目标、冲突和相关文件元数据。计划变更时拒绝执行，返回 `stale_plan`。检查结果后重新预览，避免盲目重试。普通复制也可带确认值。

确认值是本地快照摘要，不能锁定文件系统，也不提供事务回滚。执行时会重新检查目标、源文件和空目录。默认同名跳过，显式 `rename` 重跑会继续生成编号副本。建议避免多个任务同时处理相同路径。发送 Ctrl+C（SIGINT）请求取消。已完成的写入和已批准且已完成的删除不会回滚，当前未完成项保留源文件。

## 输出与退出码

`run` 和 `capabilities` 默认输出 UTF-8 JSON，支持显式 `--json`。标准输出始终只有一份结果。配置接受 UTF-8，兼容 BOM。请提供普通文件，或使用 `--config -` 通过管道或重定向传入一份任务，写完关闭输入端。直接从交互终端读取会返回 `invalid_config`。打开 `--progress` 后，标准错误逐行输出 JSON 事件，`event` 包括 `scan`、`plan`、`execute`、`transfer`，最后一种有 `done`、`total` 和 `status`。进度按源项计算。

| status | 退出码 | 含义 |
| --- | --- | --- |
| `ok` | 0 | 成功，包括空计划、规则过滤、同名跳过、只选部分成员 |
| `failed` | 1 | 执行或读取失败，或出现异常且无可写入或已写入文件 |
| `invalid` | 2 | 参数、任务、路径配置或确认值无效 |
| `partial` | 3 | 有可写入或已写入文件，同时存在扫描、清单、转移或清理异常 |
| `cancelled` | 130 | 扫描、预览或执行被取消 |

- 每次响应都有 `version`、`status`。无法生成结果时，`error.code` 可取 `invalid_arguments`、`invalid_config`、`invalid_task`、`confirmation_required`、`stale_plan`、`execution_failed`、`io_error`、`cancelled`、`internal_error`。不要解析人类可读的 `message`。
- 预览或执行结果包含 `mode`、`destination`、`plan_id`、`requires_confirmation`、`summary` 和最多 10 条 `issues`。逐项问题码有 `scan_issue`、`archive_error`、`target_error`、`transfer_failed`、`cleanup_failed`。总问题数见 `summary.errors`。
- `scanned` 和 `planned_sources` 以源文件或原包计数。`selected`、`selected_bytes`、`conflicts`、`will_write`、`will_skip` 按输出文件计数。`duplicates` 为另计的查重副本数。`will_delete` 表示预计删除的源项数。`cleanup_candidates` 为候选空目录数。
- 执行另有 `written`、`copied`、`moved`、`extracted_archives`、`skipped_sources`、`skipped_members`、`failed_sources`、`deleted`、`removed_dirs`。`written` 计普通文件和包内实际写入成员。实际结果优先于预估。
- 默认无明细。使用 `--details` 获取 `details` 和 `truncated`，默认最多 100 行，`--limit N` 范围为 1–1000。明细数组的 UTF-8 编码最多 256 KiB。达到任一上限而省略记录时，`truncated` 为 `true`，只返回完整行，摘要统计仍覆盖全部项目。每行有 `kind` 和 `source`。预览的 `file` 行给出 `member`、`target`、`action`、`bytes`、`category`、`delete_if_complete`，另有 `archive` 汇总行。执行的 `source` 行包含 `status`、`target`、`deleted` 和说明，`member` 行给出实际成员路径与状态。两种模式都可有 `duplicate`（`kept` 为选中来源）和 `directory` 行。
