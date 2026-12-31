# 历史、增长与清理复核

从技能根目录运行。以下 PowerShell 例子假定 `$h` 是本地私有历史目录，`$root` 是用户允许分析的目录。macOS 使用 `python3` 和 POSIX 路径。只想看合成样本时按[受控案例](../docs/controlled-case.md)运行。

## 一次扫描，一份记录

```powershell
$h = Join-Path $env:LOCALAPPDATA 'storage-analyzer\history'
$root = 'D:\Projects'
py -3 scripts\analyze.py --history "$h" --root "$root" --progress
py -3 scripts\analyze.py --history "$h" --list
py -3 scripts\analyze.py --history "$h" --inspect latest --compare previous
py -3 scripts\analyze.py --history "$h" --inspect latest --compare 7d --focus "$root\Video"
```

- `--root` 和 `--ai-root` 的并集是指定范围。后者同时标记自定义 AI 目录，不能用于添加范围外的提示。与 Windows `--all-drives` 互斥。没有指定目录时才使用平台默认热点。
- 扫描只读文件元数据。成功时 stdout 是 UTF-8 JSON，含 `snapshot_id`、`status`、`summary`、`warnings` 和各产物路径。进度、参数或输入错误写 stderr。退出码 2 表示参数或读写失败。成功生成报告仍可能只读到部分内容。
- `--list` 按时间倒序列清单，`invalid` 是名称符合格式但清单、文件或版本异常的记录数。选中作为对比输入时才校验原扫描及索引摘要。`--inspect latest` 或 `--inspect <ID>` 只重算已有数据，不新建扫描。默认仍选 `previous`，需要复现其他时段时再传 `--compare`。
- `--focus` 只能随 `--inspect` 使用，填历史中出现过的绝对目录名。它按两次目录索引向下重排，继承父目录的读取失败，保留历史原本没有上榜的小目录。范围不存在会报错。子树结果不附整盘、系统或 AI 分类数据。
- 不加 `--focus` 时，`--inspect` 还返回原来记录的 `measurements`、`reclaim` 和 `recorded_cleanup`。这些证据属于那次扫描，改变对比时段不会重新检查现有文件。
- 多个指定根或固定盘中有部分暂时不可读时，保留其余结果并列出 `coverage.omitted_roots`。一个有效根都没有时停止，不扩大扫描范围。参数指向不允许的链接或网络位置时会拒绝请求。
- Windows 先核对路径沿途没有链接，再把已有目录的 8.3 短名转成长路径。即使历史子目录尚未创建，也会按同一个父目录排除。请按报告里的长路径做 `--focus` 和操作核对。遇到挂载的其他卷时会说明遗漏，需要时以该挂载目录为根单独扫描。

## 怎样选择基准

比较同平台、扫描方式、规范化根目录、设备标识、显式 AI 根、历史排除范围和计量版本一致的更早记录。更换卷、改范围或从旧 `scan.py` 迁移后，先建立同口径基准。源目录列表不等于一次原子快照，持续写入的任务会影响结果。

| `--compare` 取值 | 选择方式 |
| --- | --- |
| `previous` | 默认。最近一次相容扫描。 |
| `cleanup` | 最近一次相容的清理后基准。没有标记时不会用普通扫描代替。 |
| `7d` 等 | 以本次扫描开始时间往前推 N × 24 小时，选该时点或之前最近的相容扫描。可能相隔更久，按实际时间解读。 |
| `scan-…` | 指定 `--list` 返回的完整 ID，不能是本次或更晚记录。 |

`changes.status` 有四种情况。`first_scan` 只看当前。`unavailable` 对应指定时段缺失、范围变化或无可用历史。`compared` 有可比较的结果。`partial` 有不可比部分，`net_bytes` 为 null，`known_delta_bytes` 只覆盖可比项。读取失败、跳过路径变化和硬链接关系变化都可能导致不可比。清单未写完或选中记录摘要不符时给出提示。自动选择允许退到更早的合格记录，显式 ID 不替换。报告中要注明真正采用的日期。

## 怎样读数字

- `system.disks` 按卷列总量、已用与可用。`changes.volumes` 只对相同设备的可用字节做后减前。无容量读数时留空。目录总量不能拿来倒推卷容量。
- `measurements.logical_bytes` 累计读到的文件条目长度。`independent_bytes` 只计单链接文件。共享硬链接按设备及文件标识去重，汇入 `shared_bytes`。两者之和 `unique_bytes` 仍是逻辑长度。标识无法确认的文件单列为 `unidentified_*`。`coverage` 记录失败、跳过链接、排除范围和各根读数，各组不能相加。
- `changes.growth` 与 `decrease` 只比较各层**直属文件**的独立长度，各最多 50 行。`growth_bytes`、`decrease_bytes` 是全部可比目录的正、负变化绝对量，净变化等于前者减后者。时间间隔不足 1 小时不显示日均。目录内新增与减少可能互相抵消，移动、改名也会改变两个路径的读数。
- `changes.branches` 从根的直属文件和每个一级目录看净增，最多 12 行，`driver` 指向贡献最大的直属文件层。`top5` 由同样的互斥区域按当前独立体量排列。`uncertain` 最多示例 12 条。被拒绝列举的目录遮住整棵子树，单项读取失败尽量保留已知兄弟目录。系统、AI 和分支都是辅助视角，不能再叠加。
- `workspaces` 识别常见 Codex、Claude Code、Cursor 布局以及指定 AI 项目的 `work`、`outputs`。工具主目录同一路径可能有多种角色，按文件分别归类。最多列 100 组，`omitted` 记录未展示组数。`totals.size_bytes` 不含共享条目，`shared_bytes` 单列且可能重复。只对两次都列出、同路径同角色且没有读取遗漏或共享的组计算变化。不能从榜单消失推断已删除。
- `artifacts` 是识别出的帧图、日志、临时文件等条目数。`artifact_bytes` 是各类非共享文件长度，已经包含在该行大小内。混合目录也能看到这些线索，不能按该行总量推算可清理空间。
- 修改时间超过或达到 30 天仅作复核线索。会话、配置、模型、当前环境和数据库保留。交付物及恢复副本先核对归档价值。源码、混合内容、时间异常、遗漏或共享会改变建议。分类不读取文件正文，不创建操作白名单。

## 估算、授权和复扫

1. 用 `--estimate` 指定互不重叠且在范围内的文件或目录。它只读数据块，不执行操作。Windows 读取 [FileStandardInfo 的 AllocationSize](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_standard_info)，macOS 用 `st_blocks × 512`。不会计算目录自身开销。快照、克隆、压缩、延迟回收和同期写入都能使实得空间不同。
2. `reclaim.items` 分列文件长度与 `estimated_bytes`。目标缺失、有链接、读取不全或分配量未知时，受影响的估算和总估算留空。`known_bytes` 只汇总有依据的部分。未指定任何目标时不提供收益数字。
3. 独立授权后按 [SKILL.md](../SKILL.md) 用清理前的 `analysis.json` 制作新 `reviewed.json`，保留 `snapshot_id` 和 `reclaim`。下例假定目标位于用户主目录内。别把历史目录放进处理清单。

对新版分析，服务只接收估算时已完整记录元数据、再由人工核实写入白名单的精确路径。`metadata_digest` 是按名称、设备、文件标识、类型、长度、修改时间和链接数计算的元数据摘要。操作时会重读这些元数据，目录包含子项，任何目标不匹配都会拦下整批。旧版分诊 JSON 没有这项扫描依据，仍按原有权限和启动时的目标状态检查。摘要不读取文件内容，不能发现保留全部元数据的改写，也无法阻止核对后的并发写入。操作前先让相关任务停止写入。

```powershell
$root = Join-Path $env:USERPROFILE 'Projects'
$target = Join-Path $root 'Video\work\render.tmp'
py -3 scripts\analyze.py --history "$h" --root "$root" --estimate "$target"
# 记下本次 ID，另存并人工核实 reviewed.json 后才启动服务
py -3 scripts\server.py "$h\reviewed.json" --receipts "$h\receipts"
```

服务响应含 `receipt`。选择 `--receipts` 时另存 `receipt-<ID>.json`，每个操作批次独立保存。`open` 不产生清理回执。原路径不存在、取消、失败、部分完成、未执行要分别看。写入回执失败不代表操作失败。不要重复提交。回执不含会话令牌，也不授予再操作权限。

交互页面会显示最近一批的可用空间变化，并把原来的预计收益标为需要复扫。同一服务刷新后仍保留该提示。扫描时的容量、目录榜和 AI 记录不会跟着修改。

```powershell
# 把两个占位符替换为同一轮清理前的扫描 ID 和实际回执文件名
py -3 scripts\analyze.py --history "$h" --root "$root" --compare "<清理前ID>" --receipt "$h\receipts\<回执文件名>"
# 以后再查看清理以来的变化
py -3 scripts\analyze.py --history "$h" --root "$root" --compare cleanup
```

同一清理前扫描的多个批次可重复传 `--receipt`。校验记录 ID、时序、格式和重复项。只有新增批次在本范围内存在已完成目标时才自动标记清理后基准。相同 ID 的回执或完成时间不晚于同范围最近清理后记录的回执只供复核，不重设基准。新旧批次混合导入时，下次清理对比只带入新批次。外部工具处理后可用 `--after-cleanup` 单独标记，无回执时无法还原操作期间读数。复核仅记录当前是否存在，同一路径可能已被重新创建。

`cleanup.receipts[].volumes` 按批次、设备给出操作前后可用字节，变化可正、可负、可为零或未知。多批次不自动合并。路径消失、移到回收站、永久删除、卷读数增加是不同事实。目标是否可恢复、空间变化归因均需另外确认。

## 保存与隐私

`--history` 下每次新建 `scan-<UTC时间>-<随机后缀>/`。`scan.json` 含原始分组和证据，`inventory.jsonl.gz` 是逐目录的压缩索引，`analysis.json` 是报告数据，`report.html` 可独立阅读。最后写 `manifest.json` 保存范围、摘要和状态。历史趋势最多显示最近 12 次，旧记录仍可指定。校验用于发现损坏，无法证明有人改写过整套历史或回执。只加载自己可信的本地文件。

历史本身若在范围内会从目录统计排除，但实际写入仍会占用卷空间。目录名、诊断样本、候选、回执和 HTML 都可能包含敏感路径。需要归档时保存整套记录和相关回执，先验证拷贝。工具不自动清理旧记录。
