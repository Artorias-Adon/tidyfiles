# TidyFiles 本地 JSON 任务协议 v1

适合从 Agent、脚本或其他进程调用。Python 3.10+ 标准库即可运行，不导入 Tk，不弹窗、不等待确认输入、不启动服务。每次调用处理一个任务或一组有序任务，完成后退出。GUI 和 JSON 共用扫描、筛选、冲突规划、执行与清理逻辑。

## 先查能力，再预览

```console
python -m tidyfiles capabilities --json
python -m tidyfiles run --config task.json --json --preview --details
python -m tidyfiles run --config task.json --json --execute
```

第一条命令返回协议 `version`、软件 `app_version`、`operations`、单任务结构 `schema`、队列结构 `queue_schema`、记录结构 `record_schema`、恢复用法 `recovery`、分类及扩展名 `types`、本机解压后端 `backends`、输出上限 `limits`、`exit_codes` 和最小任务 `example`。后端探测取决于本进程的 PATH 和本机安装，列出的解码器不保证每个包都能成功读取。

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

## 压缩包任务

`capabilities --json` 的 `archive_examples` 给出各操作示例，`archive_operations` 描述后端限制、私密输入和资源上限。以下任务均可保存为 UTF-8 JSON，使用同一个 `run --config FILE --json` 入口。路径相对当前工作目录解析。

### 浏览清单与完整性检测

```json
{"version":1,"operation":"archive_list","sources":["素材"],"archives":{"depth":3}}
```

使用 `--details` 获取每个 `archive` 和对应的 `member` 行。成员的 `source` 是外层包绝对路径，`path` 是以斜线分隔的完整包内路径。若 `truncated` 为真，用 `--offset N` 跳过已读取的明细行数继续查询，核对各页的 `plan_id` 一致。翻页仅用于只读操作或预览，重复调用执行命令会再次执行任务。

```json
{"version":1,"operation":"archive_test","sources":["素材"],"archives":{"depth":3}}
```

预览只读清单。加 `--execute` 完整读取内容，查看 `summary.verified`、`summary.errors` 以及 `issues`。ZIP 校验 CRC，压缩 TAR 同时检查压缩流，普通 TAR 仅有头部校验和与结构检查。7z/RAR 需要 bsdtar 与相应 7-Zip 解码器。两种操作均不导出文件或删除原件。允许指定 `recursive`、`archive_tool`、`archives.depth`，可通过 `destination` 排除已有输出目录，不支持成员筛选。

### 指定成员与后缀

```json
{
  "version": 1, "operation": "organize", "sources": ["素材"], "destination": "交付",
  "extract": true, "conflict": "rename",
  "archives": {
    "depth": 3, "only": true, "ignore_junk": true, "suffixes": ["jpg", ".png"],
    "members": [
      {"source":"素材/A.zip","path":"照片/内层.tar.gz/精选/日出.jpg"},
      {"source":"素材/B.zip","path":"相机/日落.png"}
    ]
  }
}
```

可将清单中每个成员的 `source` 和 `path` 原样填入 `members`。省略 `members` 则按其他规则匹配所有包。成员、后缀、类型和高级筛选取交集。后缀忽略大小写，支持 `tar.gz` 等复合后缀。指定 `members` 或 `suffixes` 时 `only` 默认为真。需要一起整理普通文件时显式设为 `false`。系统杂项过滤适用于包内成员，排除 `__MACOSX`、`._*`、`.DS_Store`、`Thumbs.db`、`desktop.ini`。任何未提取成员、空目录或空内层包均会阻止删除该原包。

外层包算第 1 层，`depth` 默认为 1，上限为 8。到达上限时，剩余内层包可作为普通成员导出。每个外层包累计计算所有层的声明大小和项数，含内层包本身，最多 8 GiB、100,000 项、1,000 个内层包。超限或任何展开层报错时保留整个外层包。

压缩包清单与检测错误会在 `issues` 中给出可选的 `reason`。调用方可按 `password_required`、`decryption_failed`、`unsupported_encryption`、`split_volume`、`backend_unavailable`、`damaged_archive`、`unsupported_format`、`limit_exceeded` 分支处理。其他情况按通用错误处理。外部 7-Zip 文本清单上限为 32 MiB。

### 传入已知密码

仅限内置 ZipCrypto ZIP，含嵌套包。每次调用提供一份已知密码。任务和命令行不接受密码值。使用 `--config FILE --password-stdin`，通过专用标准输入管道发送一行 1–4096 字节的 UTF-8 密码，关闭写入端。不可同时使用 `--config -`。缺少管道、终端输入、空值或编码无效会返回 `invalid`，不会弹窗或等待键盘输入。密码缺失、错误、AES ZIP、加密 7z/RAR 或缺卷查看逐包诊断。

```python
import json
import subprocess
import sys

def run_private(task_file, password_bytes):
    child = subprocess.run(
        [sys.executable, "-m", "tidyfiles", "run", "--config", str(task_file),
         "--json", "--execute", "--password-stdin"],
        input=password_bytes + b"\n", capture_output=True,
    )
    return child.returncode, json.loads(child.stdout)
```

调用方从自己的私密输入渠道取得 `password_bytes`。预览和执行是两个进程，两次都要提供密码。需要确认值的任务仍要先预览并传入 `--confirm`。

### 创建 ZIP

```json
{"version":1,"operation":"compress","sources":["素材"],"destination":"素材/输出","compression":{"mode":"per_folder"}}
```

```json
{"version":1,"operation":"compress","sources":["相机","手机"],"destination":"输出","archives":{"ignore_junk":true},"compression":{"mode":"merged","name":"旅拍.zip"},"conflict":"rename"}
```

默认 `per_folder` 为每个一级子文件夹分别创建 ZIP，根目录散文件不入包。`per_source` 为每个来源创建 ZIP。`merged` 将全部来源打入一包，默认文件名为「合并.zip」，多来源使用不同的顶层目录。源目录不能互相包含。压缩始终递归，保留相对路径和空目录，排除输出和配置文件。只支持 `archives.ignore_junk` 及 `conflict` 的 `skip`（默认）或 `rename`。不接收删除、覆盖、重命名规则等整理参数。每个 ZIP 使用相同的大小和项数上限。遇到扫描异常不生成不完整的备份。预览的 `archive` 行列出 ZIP 目标，`input` 行列出包内文件。执行成功的 ZIP 数量见 `summary.written`。

## 单任务字段约定

任务是一个 JSON 对象。只接受下列字段，未知字段、重复键、错误类型、空路径、空筛选列表和不合法的组合均报错。布尔值使用 `true` 或 `false`，数字字段为整数。可选字段不用时省略，不传 `null`。

| 字段 | 类型、取值与默认行为 |
| --- | --- |
| `version` | 必填，整数 `1`。协议版本独立于软件版本。 |
| `operation` | 默认 `organize`。另有 `archive_list`、`archive_test` 和 `compress`。 |
| `record` | 设为 `true` 后执行会保存本机签名记录，返回 `run_id`。队列、指定 `--run-id` 或预计删除原件时自动保存。 |
| `sources` | 必填，非空目录路径数组。路径相对调用进程的工作目录解析，支持 `~`。重复路径只扫描一次。递归时父目录覆盖已列出的后代来源，所有显式来源根目录均受保护。 |
| `destination` | 整理及压缩必填。可以放在来源内，扫描会排除整棵输出目录。不可等于来源或包含来源。 |
| `archives` / `compression` | 按操作选择适用字段，见上方压缩包任务。 |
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

## 有序队列和执行记录

下例保存为 `queue.json`。可在 GUI「方案与队列」中打开，也可使用同一个 JSON 入口。一次调用支持 1–100 项。每项都是完整的 v1 单任务。支持整理、列清单、检测和压缩，不允许嵌套队列或在方案中混入恢复指令。

```json
{
  "version": 1,
  "operation": "queue",
  "tasks": [
    {"version": 1, "sources": ["素材"], "destination": "照片", "types": ["images"]},
    {"version": 1, "sources": ["素材"], "operation": "archive_test"}
  ]
}
```

```console
python -m tidyfiles run --config queue.json --json --preview --details
python -m tidyfiles run --config queue.json --json --execute --progress --run-id bf038714f84a4e66b730b1a08a6f356a
```

- 先校验全队列配置，依序规划输入和目标，为同名输出预留位置，再依序执行。快照只包含开始时已有的输入。依赖上一步新产物时，请分两次调用。配置有误时整批拒绝，单个任务的扫描或执行失败会记入结果，后续任务继续。若任一任务涉及删除、清空目录或覆盖，整批须提交预览返回的 `--confirm PLAN_ID`。
- `results[]` 逐任务返回 `index`、`operation`、`status`、摘要或错误。索引从 0 起。全队列共用一份分页的 `details`，每行都有 `index`。取消后尚未执行的任务为 `pending`。执行后用 `history` 翻页，避免再次执行。
- 推荐调用方在每次新工作前生成并保存 `uuid.uuid4().hex`，通过 `--run-id` 传入 32 位小写十六进制编号。首次执行会独占创建记录，同一编号重发返回 `invalid / run_exists`，此时查询原编号。未指定编号时，队列、`record:true` 或预计删除原件的整理任务由程序生成编号，见 `run_id` 和进度事件 `record`。普通单次复制默认不保存签名记录。
- 可选 `--control FILE` 只在本次进程存活期间读取。提前在输入输出目录外创建短文本文件，写入 `resume`。执行时用 `pause` 暂停、`resume` 继续、`cancel` 取消。命令采用 UTF-8，建议原子替换。读取失败或非法指令触发取消。控制在安全检查点生效，大文件的一次系统复制可能需要等待。进程退出后没有监听器。也可使用 SIGINT。
- 队列使用私密输入时，传入配置文件和 `--password-stdin`。同一调用中的内置 ZIP 任务共用一行密码。重试需要重新提供密码，记录中不保存密码、可执行路径或命令行。

### 查进度、补写失败项和撤销

以下三行分别是一份独立任务，编号替换为执行结果中的 `run_id`。可用 `--config -` 传入其中一行，也可以各自保存为文件。

```jsonl
{"version":1,"operation":"history","run_id":"bf038714f84a4e66b730b1a08a6f356a"}
{"version":1,"operation":"retry","run_id":"bf038714f84a4e66b730b1a08a6f356a"}
{"version":1,"operation":"undo","run_id":"bf038714f84a4e66b730b1a08a6f356a"}
```

```console
python -m tidyfiles run --config history.json --json --details --offset 0
python -m tidyfiles run --config retry.json --json --preview --details
python -m tidyfiles run --config retry.json --json --execute --confirm PLAN_ID --progress
python -m tidyfiles run --config undo.json --json --preview --details
python -m tidyfiles run --config undo.json --json --execute --confirm PLAN_ID --progress
```

1. `history` 只读，查询成功表示记录可读。核对 `results`、`summary` 和逐行的 `status`、`written`、`deleted`、`retryable`、`undoable`、`undone`。任务缺少结束记录时为 `unfinished`。源项为 `pending` 时尚未确认完成。`unconfirmed` 表示曾准备清理原件，但进程在记录最终状态前中断，需人工检查两处文件。记录被占用、缺失或签名无效会返回 `invalid_record`。
2. `retry` 和 `undo` 均需先预览，再将各自的确认值传给执行命令。执行会更新同一编号的记录。不要沿用旧确认值。清理目录失败、源文件删除失败等已写入内容的操作不会自动重删。中断后若原目标已经存在，保留现有文件供核对。
3. `retry` 对已规划的整理任务只补写未完成项，核对源文件身份，沿用已规划的名字，跳过已提取的成员。禁用删除、覆盖和清理空目录。首轮根本无法扫描的任务会重新规划，压缩和只读检测按未完成的来源重试。先检查新预览。原件已变更或原目标被占用时请核对 `issues`。
4. `undo` 按相反顺序处理普通移动，包括移动时改名。预览动作有 `restore`、`occupied`、`changed`、`missing`、`unsafe_path`、`irreversible`、`already_undone`。只处理原路径空闲且目标身份和 SHA-256 一致的文件。先恢复并核验原件，再移除移动目标。不会还原覆盖前内容、删除复制品、重建压缩包或单独恢复已清理的空目录。部分冲突时可还原其余文件。
5. 本机用户数据目录的 `history/` 存放密钥和带 HMAC 签名链的日志，包含路径、规则与结果，未加密。请保护整个目录。仅接受本机记录编号，传统 JSON 报告仅供阅读。密钥遗失后无法用原记录恢复。该机制信任本机用户账户，无法阻止同账户进程同时篡改密钥与文件。跨卷恢复需要足够的剩余空间，避免在执行期间修改相关文件。

## 确认、重试与取消

默认预览，不改动源文件，不创建目标、设置或整理报告。读取嵌套包时会在系统临时目录暂存内层包，结束、失败或取消时清理。只有 `--execute` 会执行。JSON 不读取 GUI 偏好，结果直接返回。JSON 入口不另存传统报告，可按下文启用本机执行记录。

当任务开启 `delete_source`、`cleanup_empty` 或选择 `overwrite`，必须先用**相同配置**预览，检查 `summary`、`issues` 和必要的明细，再提交 `--execute --confirm <plan_id>`。确认值绑定配置、来源、计划目标、冲突和相关文件元数据。计划变更时拒绝执行，返回 `stale_plan`。检查结果后重新预览，避免盲目重试。普通复制也可带确认值。

确认值是本地快照摘要，不能锁定文件系统，也不提供事务回滚。执行时会重新检查目标、源文件和空目录。默认同名跳过，显式 `rename` 重跑会继续生成编号副本。建议避免多个任务同时处理相同路径。发送 Ctrl+C（SIGINT）请求取消。已完成的写入和已批准且已完成的删除不会回滚，当前未完成项保留源文件。

## 输出与退出码

`run` 和 `capabilities` 默认输出 UTF-8 JSON，支持显式 `--json`。标准输出始终只有一份结果。配置接受 UTF-8，兼容 BOM。请提供普通文件，或使用 `--config -` 通过管道或重定向传入一份任务，写完关闭输入端。直接从交互终端读取会返回 `invalid_config`。打开 `--progress` 后，标准错误逐行输出 JSON 事件，`event` 包括 `scan`、`plan`、`execute`、`transfer`，最后一种有 `done`、`total` 和 `status`。进度按源项计算。队列通过 `index`、`tasks`、`task_done` 标识任务进度。还可能收到 `record`、`paused` 和 `resumed`。

| status | 退出码 | 含义 |
| --- | --- | --- |
| `ok` | 0 | 成功，包括空计划、规则过滤、同名跳过、只选部分成员 |
| `failed` | 1 | 执行或读取失败，或出现异常且无可写入或已写入文件 |
| `invalid` | 2 | 参数、任务、路径配置或确认值无效 |
| `partial` | 3 | 有可写入或已写入文件，同时存在扫描、清单、转移或清理异常 |
| `cancelled` | 130 | 扫描、预览或执行被取消 |

- 每次响应都有 `version`、`status`。无法生成结果时，`error.code` 可取 `invalid_arguments`、`invalid_config`、`invalid_task`、`confirmation_required`、`stale_plan`、`execution_failed`、`io_error`、`cancelled`、`internal_error`、`planning_failed`、`run_exists`、`invalid_record`。不要解析人类可读的 `message`。
- 预览或执行结果包含 `mode`、`destination`、`plan_id`、`requires_confirmation`、`summary` 和最多 10 条 `issues`。逐项问题码有 `scan_issue`、`archive_error`、`target_error`、`transfer_failed`、`cleanup_failed`。总问题数见 `summary.errors`。
- `scanned` 和 `planned_sources` 以源文件或原包计数。`selected`、`selected_bytes`、`conflicts`、`will_write`、`will_skip` 按输出文件计数。`duplicates` 为另计的查重副本数。`will_delete` 表示预计删除的源项数。`cleanup_candidates` 为候选空目录数。
- 执行另有 `verified`（整理中通过 SHA-256 的输出数，检测中为通过完整性校验的包数）、`written`、`copied`、`moved`、`extracted_archives`、`skipped_sources`、`skipped_members`、`failed_sources`、`deleted`、`removed_dirs`。`written` 计普通文件和包内实际写入成员。实际结果优先于预估。
- 默认无明细。使用 `--details` 获取 `details` 和 `truncated`，默认最多 100 行，`--limit N` 范围为 1–1000。明细数组的 UTF-8 编码最多 256 KiB。达到任一上限而省略记录时，`truncated` 为 `true`，只返回完整行，摘要统计仍覆盖全部项目。每行有 `kind` 和 `source`。预览的 `file` 行给出 `member`、`target`、`action`、`bytes`、`category`、`delete_if_complete`，另有 `archive` 汇总行。执行的 `source` 行包含 `status`、`target`、`deleted` 、可用时的 `sha256` 和说明，`member` 行给出实际成员路径与状态。两种模式都可有 `duplicate`（`kept` 为选中来源）和 `directory` 行。
