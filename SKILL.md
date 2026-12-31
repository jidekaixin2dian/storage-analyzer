---
name: storage-analyzer
description: >
  Windows 和 macOS 的磁盘占用分析、增长追踪与清理复核。用户说 C 盘满了、硬盘空间又不够了、
  查最近增长最快的目录、检查 Codex 等 AI 工作区的过程文件、估算能清多少、复核清理效果、
  disk usage、storage analysis 或 disk cleanup 时使用。口语“内存满了”若指磁盘也适用。
  进程内存、RAM 占用不适用。默认只读，清理需要独立授权。
---

# Storage Analyzer

用已经授权的范围回答问题。先给结论和最值得核对的 1–3 项，再附上本地报告与数据缺口。脚本要求 Python 3.8+，仅用标准库。以下命令从技能目录运行。

## 按问题选入口

| 用户问法 | 做法 |
| --- | --- |
| “空间都去哪了？” | 扫描目标，先看 `measurements`、`top5` 和遗漏。未点名整机时用默认热点。 |
| “最近一周哪个目录长得最快？” | 加 `--compare 7d`。写出实际起止日、净变化和直接增长最大的子目录。 |
| “上次清了，怎么又满了？” | 加 `--compare cleanup`。分开看 `changes.growth`、`system`、各卷 `volumes` 和 `cleanup.receipts`。 |
| “这个目录里面呢？” | 优先 `--inspect <ID> --focus <完整目录>`，沿用之前的 `--compare`。不必重扫。 |
| “Codex 有哪些过程文件？” | 仅看指定位置用 `--root`。自定义项目可用 `--ai-root`。按 `workspaces` 分类回答。 |
| “处理这几个文件能腾多少？” | 同范围加一个或多个 `--estimate <路径>`。核对来源、共享关系和遗漏，只报告能确定的估算。 |
| “刚才到底清了多少？” | 使用操作回执和同范围复扫。无回执时只给已知变化，无法把卷的变化全部归因于清理。 |

## 只读扫描与历史

优先沿用该用户上次选择的持久历史目录。新的历史放在本机用户私有目录，避开临时目录、同步盘和仓库。告诉用户位置。扫描只读源数据，历史中会保存路径与文件元数据。不要把报告、路径、回执和服务地址外发。

**只查一次、不留长期历史**时，给 `analyze.py --history` 传本次新建的私有临时目录。限定范围就同时传 `--root` 或 `--ai-root`，按约定处置本次产物。例如 `py -3 scripts\analyze.py --history "<单次目录>" --root "<指定目录>"`。旧 `scan.py` 不支持指定目录，仅在用户允许其完整热点范围并需要旧分组时使用。

```powershell
$h = Join-Path $env:LOCALAPPDATA 'storage-analyzer\history'
py -3 scripts\analyze.py --history "$h" --list
py -3 scripts\analyze.py --history "$h" --progress
```

```bash
h="$HOME/Library/Application Support/storage-analyzer/history"
python3 scripts/analyze.py --history "$h" --list
python3 scripts/analyze.py --history "$h" --progress
```

- 若用户限定路径，给扫描命令加 `--root <目录>`，可重复。`--ai-root` 也会纳入扫描，单独使用时只扫指定位置。它们不会自动探测其他目录或 Windows 系统项。仅询问已有历史时只用 `--list` / `--inspect`。
- Windows 明确要求整机时用 `--all-drives --progress`，只遍历本地固定盘。默认热点和全盘附带只读系统探测，可用 `--no-system-probe` 关闭。macOS 默认用户主目录与应用程序目录。遇到权限遗漏先说明影响，未经另行授权不提权、不改权限。
- 读取成功时 stdout 的 `analysis` 和 `report` 指向本次 JSON 与离线 HTML，`scan` 另含原始分组。失败先看 stderr 和退出码。静态报告可以搜索、展开、筛选和复制路径，没有文件操作能力。
- 首扫、时间不足、范围变化或基准损坏时说明缺口。不能用旧榜单、当前文件修改时间或另一个卷代替基准。`--compare previous` 为默认。指定日期跨度会选该时点或之前最近的兼容记录。完整规则见 [历史与复核](references/history.md)。

## 解释证据

1. 分开报卷的已用与可用、范围内读到的去重逻辑字节、可比目录的增长、预计可释放和操作期间可用空间实测净变化。单位用 B、KiB、MiB、GiB。保留路径原文。未知值留空或写明未知，负值照报。
2. `changes.status=partial` 时只报 `known_delta_bytes` 并举出遗漏，不能把看不到的目录算作消失。先看一级分支，再找 `growth` 中直接文件的增量。父子榜、系统专项和 AI 分类互有重叠，不能相加。改名或移动会让一处减少、另一处增加。
3. AI 分类来自路径、类型、数量和修改时间。`review` 先查任务已结束、源文件和成品完好、中间产物能重建。`archive` 先校验副本与可恢复性。`keep` 保留。`inspect` 补证据。不得据此扫读会话、数据库、凭据或模型内容，不能从目录名称或天数自动推导删除权限。
4. 结合 [Windows](references/windows.md) 或 [macOS](references/macos.md) 说明最该先核对什么、为什么以及下一步。区分大但要保留、增长快、预计可释放多。避免用所有缓存合计表示收益。看不到准确菜单时不要编造。

## 仅在用户要求清理或交互处理时

1. 明确允许的操作方式、路径和保留项。只分析、做计划、生成报告、估算均不授权清理。已明确授权的同一范围不要反复询问。检查真实路径、用途、是否仍在运行、未提交修改和备份需求。疑似链接、越界、父子重叠、锁定或用途不明时保留。
2. 先用 `--estimate` 采集确认过的具体目标，记下清理前 `snapshot_id`。将 `analysis.json` 复制到历史记录文件夹外的新 `reviewed.json`，保留原字段。在副本上按 [报告字段](scripts/build_report.py) 添加已核实的条目、`evidence` 和 `next_step`。新版报告只允许处理同时具备估算记录中的元数据摘要和单独授权的精确路径。操作前发现目标或子项发生变化时停止复核。禁止直接改写历史或把自动分类批量转成白名单。
   - 绿灯仅限确认可再生且无用户数据的精确目标。`trash_paths` 中的绝对路径允许移入回收站或直接删除。只允许移入回收站时用黄灯。
   - 黄灯先给内容、风险和处理方法。`path` 可供打开查看，确认可移回收站的具体子项才加 `trash_paths`。应用托管数据优先用应用自身入口。
   - 红灯应用用 `app_paths` 定位，给正规卸载方法。系统项、回收站本身、虚拟磁盘不上删除清单。不要把整个 Temp、下载、工作区、备份、依赖或工具主目录列为绿灯。
3. 需要交互操作才启动 `py -3 scripts\server.py "<reviewed.json>" --receipts "$h\receipts"`。macOS 换用 `python3` 和 `/`。服务仅绑定回环地址，页面逐次确认。`rm` 和 `trash` 只允许主目录下的白名单目标，不能删除主目录本身。`open` 额外允许受支持的应用位置。保密本地地址与会话数据。用完 Ctrl+C 结束，不提升服务权限。
4. 对照 `results` 分清完成、原本不存在、取消、失败和未执行。失败可能已改变部分子项。断线或回执写入失败先核实现状，不重放请求。回收站仍可能占空间。不要为兑现估算擅自清空回收站。
5. 复用原扫描范围，加 `--compare <清理前ID> --receipt <回执文件>` 复扫，多批次逐个提供同一基准的回执。用户在其他工具完成清理时可用 `--after-cleanup` 记录清理后基准。两种方式都不执行清理。下次用 `--compare cleanup` 查看再次增长。相同路径重新出现只能说明现在存在，不能断言内容相同。

## 来源与维护声明

基于卡兹克 storage-analyzer 的 Windows 特化优化版。原版由数字生命卡兹克（Khazix）创作，收录于 [KKKKhazix/khazix-skills](https://github.com/KKKKhazix/khazix-skills)。沿用原作者的三级分诊、安全模型和交互设计。本分支由 [jidekaixin2dian/storage-analyzer](https://github.com/jidekaixin2dian/storage-analyzer) 维护。分发时保留原作者署名、本声明和 [MIT 许可](LICENSE)，不得以原创名义发布。
