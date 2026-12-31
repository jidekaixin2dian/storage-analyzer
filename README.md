# storage-analyzer

用自然语言查磁盘占用、追踪目录增长、辨认 AI 工作区里的过程文件，清理后再看空间变化。Windows 优先，兼容 macOS。Python 3.8+，运行只用标准库。

**默认只读。** 扫描写入你指定的本地历史目录，生成可离线打开的 HTML。报告不会自动获得删除权限。自然语言由加载 [SKILL.md](SKILL.md) 的 Agent 理解，扫描、对比、分类与报告也可以独立运行。

## 先看一个例子

> 明明清过了，怎么又快满了？这次先看哪里？

在[合成案例](docs/controlled-case.md)里，清理后到本次复扫，范围内从 16 MiB 增到 27 MiB。增加了 13 MiB，另有 2 MiB 减少。增长最多的是短片项目的 `work/frames`，增加 7 MiB。上次处理过的缓存路径又有 3 MiB。先确认短片是否交付、帧图能否重建，保留源工程和会话记录。

同一案例里，清理前目标长度 8 MiB，操作期间卷可用空间增加 6 MiB，后续可用空间又减少 13 MiB。**卷读数和时间是模拟的**，目录变化来自实际写入的合成文件。样本不会扫描个人目录或调用系统回收站。

```text
python scripts/demo_history.py work/history-demo
```

打开 `work/history-demo/sample.html`。点选时间柱查看每次读数，切换“增长 / 减少 / 按上级看”，搜索 `frames`，再看 AI 工作区和清理复核。复跑请使用新目录。

## 用自己的话提问

| 问法 | 助手会查什么 |
| --- | --- |
| C 盘现在谁占得最多？ | 看该盘容量、已扫描文件、占用排行和没读到的地方。 |
| 最近一周哪些目录增长最快？ | 用目标日期或之前最近的同范围扫描，找出增长分支和具体子目录，注明实际间隔。 |
| 上次清理之后，空间怎么又不够了？ | 从清理后基准查增长、同名路径是否重现，以及逐卷可用空间和系统项的变化。 |
| Codex 的文件哪些要留？ | 区分过程、交付、项目、会话、数据库、备份和运行环境。列出用途线索和下一步。 |
| 如果处理这几个缓存，能腾多少？ | 只估算指定目标。操作后按批次核对结果和同卷可用空间读数。 |

首次使用只能回答当前占用。没有历史、没有清理后记录、读不到目录或缺少容量读数时，报告会说明哪些结论暂时无法得出。工具不会安装常驻进程或定时任务。

## 安装与更新

把包含 `SKILL.md`、`scripts/`、`assets/`、`references/` 的整个仓库放进 Agent 的技能目录。例如 Codex 的 `~/.agents/skills/storage-analyzer`、Claude Code 的 `~/.claude/skills/storage-analyzer` 或 DSH 的 `<DSH_HOME>/skills/storage-analyzer`。只用命令行时，直接在仓库根目录运行。

- 离线 ZIP 解压到新目录，保留原来的副本和本地修改。确认 `scripts/analyze.py` 存在，运行上面的演示即可验收。ZIP 无 Git 历史。
- Git 安装可用 `git clone https://github.com/jidekaixin2dian/storage-analyzer.git`。默认检出主分支。需要固定版本时，可从 [Releases](https://github.com/jidekaixin2dian/storage-analyzer/releases) 下载对应版本的源码 ZIP。更新前先停掉报告服务，用 `git status --short` 核对本地改动。跟踪上游的干净分支可用 `git pull --ff-only --tags`，再用 `git describe --tags --always` 确认版本。
- Windows 使用 `py -3` 或 `python`。macOS 使用 `python3`。Node 只用于报告回归测试。无需安装 Python 包。

## 命令行速用

Windows PowerShell 示例。先把 `$root` 换成允许分析的文件夹。首次运行会新建历史，之后保留同一个历史目录和扫描范围。

```powershell
$h = Join-Path $env:LOCALAPPDATA 'storage-analyzer\history'
$root = 'D:\Projects'
py -3 scripts\analyze.py --history "$h" --root "$root" --progress
py -3 scripts\analyze.py --history "$h" --list
py -3 scripts\analyze.py --history "$h" --inspect latest --compare 7d
```

macOS 示例。在受隐私保护的目录下可能出现读取遗漏。

```bash
h="$HOME/Library/Application Support/storage-analyzer/history"
python3 scripts/analyze.py --history "$h" --root "$HOME/Projects" --progress
python3 scripts/analyze.py --history "$h" --inspect latest
```

扫描成功后终端给出 `report`、`analysis` 和 `scan` 路径。直接打开 `report.html` 即可。`--list` 和 `--inspect` 只读历史，不访问原目录。需要查某一层时加 `--focus <历史中的完整目录>`。

| 扫描选项 | 用途 |
| --- | --- |
| 不传扫描目录 | Windows 扫用户目录、临时目录、应用安装位置等热点，macOS 扫主目录和应用程序。 |
| `--root DIR`、`--ai-root DIR` | 只扫给定位置，可重复。后者同时按 AI 项目布局识别。嵌套根不重复遍历。 |
| `--all-drives --progress` | Windows 所有本地固定盘。全盘可能耗时较长，有权限限制的目录会单列。 |
| `--no-system-probe`、`--no-capacity` | 分别关闭 Windows 系统专项探测、各卷容量读取。指定目录时本就不做系统专项探测。 |
| `--compare previous / 7d / cleanup / 扫描ID` | 任选一个基准。默认上一次同范围记录。也适用于 `--inspect`。 |
| `--estimate PATH` | 一个或多个具体目标的只读估算，每个路径分别传一次。 |
| `--after-cleanup` 或 `--receipt FILE` | 复扫时记录外部清理后的基准，或复核已授权的服务操作。均不会删除文件。 |

只想查一个目录一次，可给 `--history` 传单独的临时目录并保留 `--root`，按需留存结果。旧接口 `python scripts/scan.py --output <新文件>` 和 `scripts/build_report.py <分析JSON> <新HTML>` 仍可用。旧扫描器不支持 `--root`，旧快照无逐目录索引，不能补算过去的增长。完整流程、字段和复核命令见 [历史与复核](references/history.md)。

## 读懂四个数

| 数字 | 依据 | 注意 |
| --- | --- | --- |
| 当前占用 | 卷的已用与可用，以及范围内已读文件去重后的逻辑长度 | 压缩、稀疏、共享块、未读区域会造成差异。 |
| 目录净变化 | 两次同范围独立文件的长度差 | 父子排行、AI 分类、系统专项是不同视角。出现遗漏时只列可比部分。 |
| 预计可释放 | 对指定目标读取文件已分配的数据块 | 仅供判断彻底移除的可能收益。硬链接、缺项或读数失败不猜。 |
| 操作时可用空间变化 | 各卷在操作前后的可用字节之差 | 可能为零或负数，同期写入也会影响读数。移到回收站后可能仍占空间。 |

## 清理单独授权

普通扫描没有清理按钮。需要处理时，先用 `--estimate` 记录精确目标的元数据，由 Agent 在单独的 `reviewed.json` 中写明已核实的路径、用途与依据。保留原始快照。新版报告只对同时具备扫描依据和独立授权的路径开放清理，操作前会再次核对目标及子项。可选择本地服务记录回执。

```powershell
py -3 scripts\server.py "$h\reviewed.json" --receipts "$h\receipts"
```

沿用三级分诊。绿灯允许已核实的直接删除或移到回收站。黄灯最多移到回收站。红灯只定位应用。服务只监听 `127.0.0.1`，每次操作前显示精确路径并确认。删除限主目录内的白名单目标。不同权限分开校验，会话令牌、Host、路径边界、分析文件变化及目标变化均参与检查。用完 Ctrl+C 停止。断线、部分完成或回执写入失败后先核对实际状态。

历史、回执和普通报告含绝对路径，建议只保存在本机私有目录。不会自动上传或自动清除历史。分享问题前先脱敏，别发本地服务地址或令牌。

## 验证与资料

```text
python -m unittest discover -s scripts -p "test_*.py" -v
node scripts/test_report_runtime.js assets/report_template.html
```

测试使用隔离的合成文件。CI 配置覆盖 Windows、macOS、Linux 和 Windows Python 3.8。真实桌面回收站行为需要另行验证。详见[受控案例](docs/controlled-case.md)、[Windows 参考](references/windows.md)、[macOS 参考](references/macos.md)和[以往版本](docs/previous-releases.md)。

## 来源与许可

基于数字生命卡兹克（Khazix）的 [storage-analyzer](https://github.com/KKKKhazix/khazix-skills) 开发的 Windows 特化优化版。沿用原作者的三级分诊、安全模型和交互设计，保留双方 [MIT 版权声明](LICENSE)。维护与反馈见[本仓库](https://github.com/jidekaixin2dian/storage-analyzer)、[Issues](https://github.com/jidekaixin2dian/storage-analyzer/issues) 和 [Releases](https://github.com/jidekaixin2dian/storage-analyzer/releases)。
