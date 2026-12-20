<p align="center">
  <img src="tidyfiles/assets/icon_256.png" width="96" alt="TidyFiles icon">
</p>

<h1 align="center">TidyFiles · 文件整理助手</h1>

<p align="center">
  选择文件夹，按类型归档；先预览，再复制或移动。
</p>

<p align="center">
  <a href="https://github.com/Artorias-Adon/tidyfiles/actions/workflows/tests.yml"><img src="https://github.com/Artorias-Adon/tidyfiles/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.10%2B-3776AB.svg" alt="Python 3.10+"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--or--later-22c55e.svg" alt="GPL-3.0-or-later"></a>
</p>

<p align="center">
  <img src="screenshots/gui-preview.png" width="920" alt="TidyFiles 界面预览">
  <br>
  <sub>界面截图使用演示路径与示例文件。</sub>
</p>

TidyFiles 是一个**完全本地运行**的桌面文件整理工具。选择一个下载文件夹、截图文件夹或任何杂乱的目录，它会扫描文件、按类型统计，并在你确认后把文件复制或移动到新的分类文件夹中。

基础整理只需 Python 标准库，界面使用 Tkinter。图片处理可选装 Pillow，视频功能按需调用本机 FFmpeg 工具。无需账号，运行时不上传文件。外部 Agent 可直接使用 [JSON 任务协议 v1](TASKS.md)，处理完一个任务或一组任务即退出。

平台指南提供 [macOS 桌面启动与快捷键](MACOS.md) 和 [树莓派 5 无桌面 Agent 部署与示例](RASPBERRY_PI.md)。

---

## 功能亮点

- **多来源整理**：合并重复或重叠的扫描范围，支持递归或分别只整理第一层。
- **筛选和内容查重**：按扩展名、字节数、修改日期、文件名关键词筛选，按 SHA-256 找出相同内容的普通文件。
- **批量改名与自定义分类**：支持前后缀、文本或正则替换、编号、指定相对子目录和平铺。
- **11 种文件类型**：图片、视频、音频、文档、表格数据、压缩包、代码、字体、安装包、设计素材、其他。
- **类型级筛选**：实时显示每种类型的文件数和体积，自由勾选要整理的类型。
- **可选择的分类方式**：按类型创建子文件夹，或关闭分类后全部放入同一层。
- **转移与源文件清理**：默认保留原件，可以主动勾选在成功写入后删除源文件。
- **压缩包工具**支持按层展开、勾选成员、按后缀筛选、完整性检测、分别压缩文件夹或合并为一个 ZIP。
- **先预览，后动手**：执行前展示数量、体积、输出路径与目标分类。
- **重复文件可选策略**：保留两者、略过新文件或覆盖旧文件，默认保留两者。
- **不会重复整理输出目录**：输出文件夹位于源目录内时会被自动排除。
- **原子复制**：先写临时文件再替换，降低中断导致半截文件的风险。
- **方案与队列**支持保存、加载、编辑同一份 v1 JSON，按顺序执行、暂停、继续和取消。
- **内容校验与恢复**会核对普通文件和提取成员的 SHA-256，可按本机执行记录重试失败项或预览撤销移动。
- **图片与视频**提供相似图片复核、高清推荐、分辨率与视频筛选、拍摄年月和方向归档、静态图片转换及同名字幕与封面归档。
- **中文界面 + CLI**：桌面使用简单，也方便批处理或接入自动化。
- **跨平台**：Windows、macOS、Linux；Windows 提供双击启动脚本。

## 快速开始

### 环境要求

- Python **3.10+**
- 使用桌面版需要 Tkinter。CLI 和 Agent 可在没有 Tk 和显示器的机器上运行。

### 方式一：直接运行源码

```bash
git clone https://github.com/Artorias-Adon/tidyfiles.git
cd tidyfiles
python main.py
```

Windows 用户也可以双击 **`start.bat`**，或在终端运行：

```powershell
.\start.bat
```

Linux 如果提示缺少 Tkinter：

```bash
sudo apt install python3-tk      # Debian / Ubuntu
sudo dnf install python3-tkinter # Fedora
```

macOS / Linux 还可以运行：

```bash
chmod +x start.sh
./start.sh
```

### 方式二：安装为命令

```bash
pip install .
tidyfiles          # 无参数时打开图形界面；有参数时进入 CLI
tidyfiles-gui      # 始终打开图形界面
tidyfiles-cli -h   # 始终使用命令行
```

## 使用步骤

1. 点击「浏览」或按 `Ctrl + O` 选择源文件夹，也可以粘贴路径。程序会自动扫描，按 `F5` 可重新扫描。
2. 选择输出文件夹。留空时默认使用 `源文件夹/整理结果`。如果启动时提示上次的源文件夹或输出文件夹不可用，可以接回磁盘后重新扫描，也可以点击预览区的按钮重新选择。手动输入的新输出目录会在执行时创建。
3. 需要读取包内文件时，打开「批量解压」。点击「只选图片」即可同时筛选各包内的图片和普通图片，也可以勾选多种类型。
4. 在「整理方式」中选择同名策略。开启「按类型分文件夹」后，来自不同压缩包的同类文件会合并到同一目录。
5. 在「文件明细」中选中一行，核对来源、预计目标和原件去向。双击该行或点击「查看详情」可查看并复制完整路径。「同名」和「跳过与异常」可分别检查重名处理和未写入原因。
6. 确认底部显示的原件处理方式，点击「开始整理」或按 `Ctrl + Enter`，再确认执行。扫描和整理时均可按 `Esc` 取消，已完成的文件会保留。完成后会刷新预览，实际写入位置以「查看记录」为准。

### 多源与高级规则

主窗口保留「只选图片」和「开始整理」。点击顶部「多源与高级规则」，按需设置下列选项。应用后，预览上方会显示生效的规则，可以直接修改或清除。

1. **多个来源**。添加其他文件夹。递归时，父目录已覆盖的来源只扫描一次。所有明确选择的来源根目录都会保留。「清理空子目录」需要单独勾选，包含原有空目录及成功搬空的目录。确认前查看「空目录」清单。
2. **筛选与查重**。扩展名和文件名关键词各自用逗号分隔，各组条件同时生效。大小和日期范围包含两端。包内文件按成员名称、展开大小及原包修改日期筛选。左侧类型卡显示扫描数量，右侧显示实际选中数量。
3. **批量改名**。先替换原主文件名，再加前后缀和编号。扩展名保持不变。可用正则表达式和分组替换。在「文件明细」对照原名和预计输出，点击「同名」核对冲突。
4. **输出目录**。例如，统一子目录填 `交付`，自定义分类填 `jpg, png = 设计/配图`。这些图片会进入 `输出/交付/设计/配图`。未配置的文件按内置类型归类，或关闭「按类型分文件夹」平铺。桌面端平铺时仍能勾选类型。

<p align="center"><img src="screenshots/advanced.png" width="500" alt="筛选和查重设置"></p>

内容查重默认关闭，只比较选中的普通文件。按大小分组后计算 SHA-256，可选首个、最新或最早的一份导入。不会仅凭文件名、大小或相似度判断重复。点击「重复组」查看每组的选中项与副本。跳过的副本始终留在原处，即使勾选了删除源文件。查重不包含展开的包内成员和目标目录。

<p align="center"><img src="screenshots/duplicates.png" width="920" alt="重复组中选中项和副本的去向"></p>

高级规则和附加来源默认只在本次打开期间有效。需要重复使用时可另存为方案。勾选删除源文件或清理空目录后，执行完成会自动取消相应勾选。

### 图片与视频

只需按后缀整理、批量解压提图时，无需安装媒体组件。要对照图片或转换格式，可在项目目录为启动程序使用的 Python 安装 `python -m pip install ".[media]"`。Windows 也可创建独立环境。已有 `.venv` 时跳过第一行，`start.bat` 优先使用其中带 Tk 的 Python 3.10+。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[media]"
.\start.bat
```

视频筛选需要本机 `ffprobe`，视频缩略图另需 `ffmpeg`。请将工具目录加入 PATH。窗口右上方显示组件状态，Agent 可查询 `capabilities --json` 中的 `backends`。媒体功能仅在本地读取文件。

1. 选择来源，勾选要处理的文件类型，打开顶部「图片与视频」。主窗口中的类型及高级筛选仍生效。包内素材请先提取，再把提取结果设为新来源。
2. **复核相似图片**。开启「查找相似图片并推荐高清版本」，点「相似组」对照缩略图、分辨率和文件大小。点击缩略图查看路径，点文件名或用方向键和空格切换选择。初始全部勾选，取消勾选只会排除该次输出。高清标记按像素数、文件大小排序，无法判断清晰度或内容价值。相似判断可能误报或漏报，永不据此删除。
3. **筛选与归档**。例如最短边填 1080，横竖图都能入选。可按拍摄年月、横屏/竖屏/方形建立子目录。没有可靠日期时放入「日期未知」。视频可按编码和秒数过滤。开启关联归档后，同名字幕、封面等会随视频归档。如果同一目录中同时选中 `日出.mp4` 和 `日出.mkv`，两段视频仍会归档，`日出.srt` 会留在原处。只选一个版本后，预览会显示对应的关联文件数。
4. **转换与输出**。选择原格式或 JPG、PNG、WebP，点「应用到整理预览」，核对目标和异常，再点「开始整理」。转换保留原件，校正方向，JPG 透明区填白。转换结果不保留原 EXIF 等元数据，跳过动画和多页文件。预览大小显示输入文件大小。点「停用媒体规则」可回到普通整理。

<p align="center"><img src="screenshots/media-review.png" width="920" alt="并排比较相似图片和选择输出版本"></p>

[小窗口与 150% 缩放](screenshots/media-small-150.png) · [转换与拍摄年月归档](screenshots/media-plan.png) · [视频筛选与关联归档](screenshots/media-video.png) · [媒体 JSON 示例与限制](TASKS.md#媒体任务)

### 方案与队列

1. 在主窗口选来源、类型与规则。点「方案与队列 → 加入当前任务」。也可以加入压缩、浏览或检测任务。选中整理任务点「编辑」，回主窗口调整后再点「更新所选」。
2. 用「上移」「下移」调整顺序。点「保存方案」即可得到 Agent 也可读取的单任务或队列 JSON。「打开方案」会替换当前队列。保存和打开方案均不会带入密码、删除原件或清理空目录的授权。覆盖规则仍需留意。相对路径从启动程序时的工作目录解析。
3. 点「预览队列」检查每项的输出、同名策略、删除数量和异常，再点「执行队列」。运行时会分别显示任务总进度和当前任务进度。暂停与取消在安全检查点生效，已完成项保留。程序不在后台监控文件夹。
4. 在「执行记录」选择本次记录。点「预览重试」检查缺失的输出，再确认补写。重试不删除源文件、不覆盖现有文件。按「预览撤销」可检查哪些移动能还原，原路径已占用或目标变化的项目会跳过。旧报告用「查看旧报告」只读打开。

[队列预览](screenshots/queue.png) · [暂停与进度](screenshots/queue-paused.png) · [执行记录与失败原因](screenshots/history.png) · [撤销冲突预览](screenshots/undo.png)

无桌面调用参见 [有序队列和执行记录](TASKS.md#有序队列和执行记录)。建议 Agent 事先指定唯一运行编号，进程中断后用编号查询进度，再决定是否重试。

### 批量解压

每次启动时「批量解压」和「转移成功后删除源文件」都默认关闭。关闭解压时，压缩包和其他文件一样整理。开启后，后台先读取各包清单。提取包内图片时无需勾选「压缩包」。

「已选文件」包含匹配的普通文件与包内文件。「预计写入」会扣除预计跳过或无法写入的文件。「解压清单」按包显示所用工具、选中数、总数和检查结果。「类型汇总」可查看每类的数量、包内数量和展开后的大小。

| 工具 | 可处理的格式 |
| --- | --- |
| 内置 | ZIP、TAR、TAR.GZ / TGZ、TAR.BZ2 / TBZ2、TAR.XZ / TXZ |
| bsdtar + 7-Zip | 7z、RAR（含 RAR5）。7-Zip 先检验整包，bsdtar 再读取内容；具体压缩方法取决于两者的解码器 |
| 自动选择 | ZIP 和 TAR 系列使用内置工具，7z 和 RAR 使用检测到的 bsdtar 与 7-Zip |

外部工具为可选项。程序会识别 PATH 中的 `bsdtar`（包括实际为 bsdtar 的 `tar`）、`7z` 或 `7zz`。若 7-Zip 未被找到，可在 GUI 点「选择 7-Zip…」，也可通过 CLI 的 `--seven-zip` 指定可执行文件。缺少工具、解码器或包校验失败时，清单或逐项结果会说明原因。

例如，源目录中有 `A.zip/a/p.jpg` 和 `B.zip/b/q.png`。开启「按类型分文件夹」并只选「图片」，结果为 `输出/图片/p.jpg` 和 `输出/图片/q.png`。再勾选「文档」，匹配的文档会进入 `输出/文档/`。关闭分类后仍可筛选，图片直接写入 `输出/p.jpg` 和 `输出/q.png`。

选择源文件夹后，点左侧 **「选成员 · 检测 · 压缩」**。

![压缩包浏览与提取，含部分勾选和重名预览](screenshots/archive-members.png)

1. 在「浏览与提取」选择展开层数。默认 1 层，只展开外层包。设为 2 时，`A.zip` 内的 `B.tar.gz` 会展开为 `B.tar.gz/相片.jpg` 等可选成员。最多 8 层。达到限制时，更深的包按普通成员处理。
2. 后缀可填 `jpg, png, tar.gz`。搜索只影响显示范围。「全选结果」「清空结果」和包名左侧的勾选框只作用于当前可见且符合规则的成员。可用空格切换勾选，点「查看完整路径」复制长路径。筛选还受主窗口的类型和高级规则约束。
3. 「过滤系统杂项」排除 `__MACOSX`、`._*`、`.DS_Store`、`Thumbs.db` 和 `desktop.ini`。「仅提取包内文件」排除普通文件。点「应用到整理」后在主窗口核对目标和原件处置，再开始整理。
4. 内置工具支持传统 ZipCrypto 加密 ZIP。点「ZIP 密码…」输入本批已知密码，留空可清除。密码不写入设置、任务、报告或命令行。AES ZIP、加密 7z/RAR 及分卷包目前无法直接处理。

预览嵌套包时，程序会在系统临时目录暂存内部包，完成、失败或取消时清理。每个外层包累计最多 8 GiB、10 万项和 1,000 个内层包。超限或任一展开层读取失败时，整包报错并保留。未选成员、过滤杂项和未导出的空包也会阻止原包删除。

包内文件与普通文件共用同名策略。例如两张都叫 `p.jpg` 的图片默认会保留为 `p.jpg` 和 `p (1).jpg`。执行时会复查目标，以处理预览后发生的变化。程序先把该包选中的文件读入独立临时目录，复核清单后逐文件写入最终位置。包内链接、危险路径和解码错误会使该包失败，其他包继续处理。执行中取消或写入失败时，已写入的成员保留，原包也保留，报告列出已处理成员的实际目标。

「转移成功后删除源文件」默认关闭，勾选仅对本批有效。原包中所有文件均已成功导出时，才会清理原包。部分提取、没有匹配、同名略过、存在未导出的空目录、失败、取消或预览都会保留相应原包。结果和报告会说明原因。

### 检测与压缩

- [完整性检测](screenshots/archive-test.png)按选定深度检查全部成员，不受提取筛选影响。ZIP 读取内容并校验 CRC，TAR 检查头、长度、结束标记与压缩流，普通 TAR 无逐文件内容校验和。外部格式使用 7-Zip 检测。检测不导出文件。
- [压缩文件夹](screenshots/archive-compress.png)保留原件，可将每个一级子文件夹单独打包、每个源目录各打一包或合并为一个 ZIP。第一种不包含根目录散文件。压缩递归保留相对路径和空目录，排除输出目录，只采用该页的杂项和同名设置。已有 ZIP 可跳过或自动改名，不覆盖。执行中取消时已完成的 ZIP 保留。

### 重复文件处理

当输出目录中已经存在同名文件时，可以在「整理方式」中选择一种策略：

| 策略 | 行为 |
| --- | --- |
| **保留两者**（默认） | 保留旧文件，新文件自动重命名为 `photo (1).jpg` 后导入 |
| **略过新文件** | 保留旧文件，不导入新文件；计入“略过”数量 |
| **覆盖旧文件** | 用新文件替换旧文件；请谨慎使用 |

同一批整理中出现多个同名文件时，程序也会自动避让，不会让后一个文件覆盖刚导入的前一个文件。

## 默认分类规则

| 分类 | 输出文件夹 | 常见扩展名 |
| --- | --- | --- |
| 图片 | `图片/` | jpg, jpeg, png, gif, webp, svg, heic, raw … |
| 视频 | `视频/` | mp4, mkv, avi, mov, webm, m4v, m2ts, mts … |
| 音频 | `音频/` | mp3, wav, flac, aac, ogg, m4a … |
| 文档 | `文档/` | pdf, docx, pptx, txt, md, epub … |
| 表格数据 | `表格数据/` | xlsx, csv, json, yaml, xml, sqlite … |
| 压缩包 | `压缩包/` | zip, rar, 7z, tar, gz, iso … |
| 代码 | `代码/` | py, js, ts, html, css, java, cpp, go, rs … |
| 字体 | `字体/` | ttf, otf, woff, woff2, ttc … |
| 安装包 | `安装包/` | exe, msi, apk, dmg, deb, rpm … |
| 设计素材 | `设计素材/` | psd, ai, fig, blend, stl, dwg, step … |
| 其他 | `其他/` | 未匹配到以上类型的文件 |

分类表位于 [`tidyfiles/categories.py`](tidyfiles/categories.py)，欢迎通过 PR 补充常见扩展名。

`.ts` 默认按 TypeScript 源码归入「代码」，`tsx` 和 `d.ts` 同样如此；现有表中的 `.mts`、`.m2ts` 仍归「视频」。原始 MPEG-TS 录像如果就叫 `.ts`，仅凭扩展名无法与 TypeScript 区分，默认仍按代码处理。需要放进视频目录时，可在「多源与高级规则 → 输出目录」或 JSON 的 `folders` 中设置 `ts = 视频`（JSON 为 `{"ts": "视频"}`）。自定义目录只改变输出位置，类型筛选和汇总仍把它算作代码，媒体规则也不会把它当作视频分析。

## Agent 无界面入口

[压缩包 JSON 示例](TASKS.md#压缩包任务)覆盖 `archive_list`、`archive_test`、`compress`、指定成员提取和私密输入。可通过 `capabilities` 返回的 `archive_examples` 获取示例任务。

```bash
python -m tidyfiles capabilities --json
python -m tidyfiles run --config task.json --json --preview --details
python -m tidyfiles run --config task.json --json --execute
```

最小 `task.json` 示例只扫描当前工作目录第一层。

```json
{"version":1,"sources":["."],"destination":"整理结果","recursive":false}
```

也可用 `--config -` 读取标准输入。JSON 默认预览、保留原件、跳过同名，仅输出一份 UTF-8 摘要。可选 `--progress` 将进度发到标准错误。删除源项、覆盖或清理空目录须先预览，再传入 `--execute --confirm <plan_id>`。详见[字段、退出码和可直接运行的 Python 示例](TASKS.md)。

## 传统命令行用法

```bash
# 只预览，不写入任何文件
python -m tidyfiles -s "D:\Downloads" --dry-run

# 复制图片和文档到指定目录
python -m tidyfiles -s "D:\Downloads" -d "D:\Sorted" --types images,documents

# 预览跨包提取图片和文档的最终位置（默认保留原包）
python -m tidyfiles -s "D:\Downloads" --extract --types images,documents --archive-tool auto --dry-run

# 成功转移后删除对应原件，略过同名文件，只处理第一层
python -m tidyfiles -s "D:\Downloads" --delete-source --conflict skip --no-recursive

# 不按类型建子文件夹
python -m tidyfiles -s "D:\Downloads" -d "D:\Sorted" --flat

# 查看所有类型 key / 文件夹名 / 扩展名
python -m tidyfiles --list-types

# 查看完整参数
python -m tidyfiles --help
```

安装后也可以使用 `tidyfiles-cli` 代替 `python -m tidyfiles`。

可用参数：

| 参数 | 说明 |
| --- | --- |
| `-s, --source` | 源文件夹（必填） |
| `-d, --dest` | 输出文件夹，默认 `源/整理结果` |
| `--delete-source` | 显式删除成功转移的源项，可与 `--extract` 合用 |
| `--move` | 兼容旧命令，单独使用会提示并保留原件。旧脚本需要清理时须显式指定 `--delete-source` |
| `--extract` | 读取包内清单，按 `--types` 筛选成员，与普通文件合并归类；平铺模式同样支持筛选 |
| `--archive-tool` | `auto`（默认）、`builtin` 或 `bsdtar`，配合 `--extract` |
| `--seven-zip PATH` | 手动指定 7-Zip 的命令行程序路径，用于外部压缩包的完整性校验 |
| `--flat` | 不创建类型子文件夹 |
| `--no-recursive` | 只处理第一层文件 |
| `--types` | 逗号分隔的类型 key 或中文名，如 `images,文档` |
| `--conflict` | `rename`=保留两者（默认）/ `skip`=略过新文件 / `overwrite`=覆盖旧文件 |
| `--dry-run` | 只输出计划，不写入 |
| `--list-types` | 列出内置分类 |

## 安全设计

TidyFiles 会尽量把“整理文件”这件事做得可预期：

- **默认复制**：不移动、不删除源文件。
- **开始前预览**：按需读取文件元数据、压缩包清单和查重内容，不改动用户文件。
- **输出目录排除**：输出目录如果在源目录中，扫描时会跳过它，避免把上次结果再次分类。
- **源目录保护**：输出目录不能与源目录完全相同。
- **原子复制**：先复制为同目录临时文件，再原子替换目标文件；失败时清理临时文件。
- **批处理不中断**：单个文件被占用或无权限时记录失败并继续处理其他文件。
- **同名保护**：默认保留两者，新文件按 `photo (1).jpg` 自动重命名；同一批里出现同名文件也不会互相覆盖。
- **内容校验**会比较普通文件或解压数据与实际输出。清理前再次核对源项和输出的 SHA-256，失败时保留原件。校验需要额外的本地读取时间。
- **操作记录**由主窗口整理、传统 CLI、队列以及请求记录或预计删除原件的 JSON 整理任务写入。JSON 任务还会直接返回结构化结果。

仅支持撤销本机记录的未覆盖普通文件移动，包含移动时改名。复制、覆盖、删除原包、压缩及清理空目录无法撤销。恢复原路径并核验内容后才移除移动目标。旧版保存的移动偏好不会启用源文件清理。

## 配置与整理记录

主窗口的基本设置会在关闭窗口时保存。桌面与传统 CLI 的整理报告写入本机用户数据目录。

| 系统 | 路径 |
| --- | --- |
| Windows | `%APPDATA%\TidyFiles\reports\` |
| macOS | `~/Library/Application Support/TidyFiles/reports/` |
| Linux | `${XDG_DATA_HOME:-~/.local/share}/TidyFiles/reports/` |

设置文件位于同一 `TidyFiles` 目录下的 `settings.json`。报告文件为 UTF-8 JSON，包含源路径、目标路径、执行方式、汇总信息和逐文件状态。

同级 `history/` 保存本机密钥和签名记录，包含路径、规则与文件摘要。记录不加密，勿公开上传。程序不会把外部 JSON 报告当作恢复指令。密钥丢失、记录被改写或缺少确认的清理操作需要人工核对。

## 项目结构

```text
tidyfiles/
├── main.py                  # 图形界面入口
├── tidyfiles/
│   ├── __main__.py          # 有参数走 CLI，无参数开 GUI
│   ├── categories.py        # 分类表与扩展名匹配
│   ├── archives.py          # 包内清单、解压工具与安全提取
│   ├── archive_jobs.py      # 检测与 ZIP 打包任务
│   ├── archive_ui.py        # 桌面成员浏览与压缩包工具
│   ├── media.py             # 图片与视频分析、相似候选、缩略图和格式转换
│   ├── media_ui.py          # 媒体筛选与缩略图复核窗口
│   ├── organizer.py         # 扫描、计划、复制/移动、报告
│   ├── gui.py               # Tkinter 桌面界面
│   ├── gui_preview.py       # 桌面和 JSON 共用的预览与冲突明细
│   ├── advanced.py          # 多来源和高级规则界面
│   ├── rules.py             # 筛选、内容查重、改名与输出路径
│   ├── tasks.py             # 版本化任务、能力声明和字段校验
│   ├── agent.py             # JSON 任务、队列、控制与结果
│   ├── history.py           # 签名执行记录与撤销
│   ├── recovery.py          # 预览快照与重试范围
│   ├── queue_ui.py          # 方案编辑、队列与执行记录
│   ├── widgets.py           # 自绘按钮、开关、类型卡片
│   ├── cli.py               # 命令行界面
│   ├── settings.py          # 设置持久化
│   ├── paths.py             # 平台路径与显示辅助
│   └── assets/              # 图标资源
├── tests/test_core.py       # 引擎、计划、冲突、报告与设置测试
├── screenshots/             # README 截图
├── .github/workflows/       # GitHub Actions
├── start.bat / start.sh
├── pyproject.toml
├── NOTICE                   # 版权与 GPL-3.0-or-later 声明
└── LICENSE                  # GNU GPL v3 完整条款
```

核心引擎不依赖 Tkinter，GUI 与 CLI 共用同一套扫描和执行逻辑。

## 开发与测试

```bash
python -m unittest discover -s tests -v
```

测试覆盖：

- 扩展名识别、大小写与无扩展名文件
- 递归 / 非递归扫描、输出目录排除、取消扫描
- 类型筛选与平铺计划
- 复制、移动、中文文件名
- 重复文件保留两者 / 略过新文件 / 覆盖旧文件
- 同一批同名文件保护
- 取消执行、源文件消失、无效输出路径
- JSON 报告、设置读写、UTF-8 BOM 兼容、路径截断
- 桌面端跨包筛选、预览与实际目标一致、过时结果丢弃、进度与取消。可用 `python -m unittest discover -s tests -p test_gui.py -v` 单独复验。窗口测试使用临时数据并隔离用户设置，缺少 Tk 图形环境时自动跳过。

GitHub Actions 在 Ubuntu 与 Windows 测试 Python 3.10 和 3.12，并在 macOS 两种架构和无桌面 Debian ARM64 上回归。媒体测试使用合成样本，缺少可选工具时跳过对应的真实编解码测试。ARM64 先检查无 Tk、无媒体组件的基础安装，再加装可选组件运行媒体测试。

### 打包 Windows 可执行文件（可选）

```powershell
pip install pyinstaller
pyinstaller --noconfirm --windowed --name TidyFiles `
  --icon "tidyfiles/assets/icon.ico" `
  --add-data "tidyfiles/assets;tidyfiles/assets" `
  main.py
```

生成的程序位于 `dist/TidyFiles/`。

## 常见问题

**会删除我的文件吗？**

默认保留原件。桌面须勾选「转移成功后删除源文件」并确认，传统命令须显式传入 `--delete-source`，JSON 任务须指定 `delete_source:true` 并确认计划。仅清理已完整成功转移的源项。

**输出目录可以放在源目录里面吗？**

可以。TidyFiles 会自动排除该目录，不会把整理结果再次整理。输出目录不能与源目录完全相同。

**为什么某些文件进了「其他」？**

该扩展名尚未加入分类表。可以在 [`tidyfiles/categories.py`](tidyfiles/categories.py) 中补充，或提交 Issue。

**支持自定义分类吗？**

支持。在「多源与高级规则 → 输出目录」按扩展名指定自定义目录，或在 JSON 任务中设置 `folders`。筛选和类型汇总仍按内置分类表计算。

**扫描很慢怎么办？**

关闭「包含子文件夹」，或先把目标缩小到具体目录。扫描在后台线程进行，界面不会卡死。

## English

**TidyFiles** is a local-first desktop folder organizer built with Python and
Tkinter. Pick a folder, preview files grouped by type, optionally filter the
types, then copy or move them into clean category folders. It ships with a GUI
and a scriptable CLI. Basic organization uses only the standard library.
Optional Pillow and FFmpeg tools enable local media review, conversion
and video filtering. See [JSON tasks](TASKS.md) for headless agent use.

Highlights: 11 file categories, live preview, copy/move modes, conflict
policies, atomic copies, JSON reports, Chinese UI, cross-platform support.

```bash
git clone https://github.com/Artorias-Adon/tidyfiles.git
cd tidyfiles
python main.py

python -m tidyfiles -s "/path/to/inbox" --dry-run
```

See the Chinese sections above for the full usage guide, safety notes, and
development instructions.

TidyFiles is licensed under the **GNU General Public License v3.0 or later**
(GPL-3.0-or-later).

## 贡献

欢迎提交 Issue 和 Pull Request。请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)，并在提交前运行测试。

如果 TidyFiles 对你有帮助，欢迎点一个 Star ⭐。

## License

TidyFiles 采用 [GNU General Public License v3.0 or later](LICENSE)
（**GPL-3.0-or-later**）授权，版权声明见 [NOTICE](NOTICE)。

你可以自由使用、修改和分发本软件；衍生作品需要继续以相同许可证开源。
本软件不提供任何担保，完整条款以 [LICENSE](LICENSE) 为准。

Copyright (C) 2026 Artorias-Adon
