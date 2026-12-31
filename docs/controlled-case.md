# 受控扫描与报告案例

## 追踪清理后再次增长

从仓库根目录启动。目标目录必须不存在。仅创建合成数据，不需要提权或桌面回收站。

```text
python scripts/demo_history.py work/history-demo
python scripts/analyze.py --history work/history-demo/history --list
python scripts/analyze.py --history work/history-demo/history --inspect latest --compare cleanup
python scripts/analyze.py --history work/history-demo/history --inspect latest --compare 7d
```

`demo_history.py` 调用真实扫描、对比、报告与本地 HTTP 操作处理器。它将服务的主目录限制在全新的合成树中，只给一个自建 `render.tmp` 文件直接删除权限，真实删除这一个文件后保存回执，再重新生成同名样本。日期与容量读数固定，分配空间由当前文件系统报告。1 MiB = 1,048,576 字节。

| 合成日期 | 读到的文件 | 模拟可用空间 | 应观察到的结果 |
| --- | ---: | ---: | --- |
| 12 月 1 日 | 18 MiB | 54 MiB | 首次扫描，没有增长结论 |
| 12 月 8 日 | 24 MiB | 44 MiB | 目标长度 8 MiB，独立估算分配空间 |
| 12 月 9 日 | 16 MiB | 50 MiB | 已完成，原路径不存在，操作窗口读数 +6 MiB，生成清理后基准 |
| 12 月 15 日 | 19 MiB | 46 MiB | 缓存路径重现，过程帧增长 |
| 12 月 30 日 | 27 MiB | 37 MiB | 相对 9 日增加 13 MiB、减少 2 MiB、净增 11 MiB，卷可用空间变化 −13 MiB |

最后一份报告对比清理后 21 天。`work/frames` 增加 7 MiB，工具缓存增加 3 MiB，下载和会话各增加 2 MiB 和 1 MiB，素材减少 2 MiB。`--compare 7d` 以 12 月 23 日为截止点，选中 15 日，实际相隔 15 天。对短片项目用 `--focus` 下钻，此时帧图增量是 5 MiB。

```powershell
$project = (Resolve-Path 'work/history-demo/synthetic/Documents/Codex/2026-10-01/短片剪辑').Path
py -3 scripts\analyze.py --history work/history-demo/history --inspect latest --compare 7d --focus "$project"
```

用桌面和窄屏打开 `work/history-demo/sample.html`。这是演示用的替换路径版本，其余原始文件留在本机。

1. 点击清理后时间柱，读数为 16 MiB。点击只查看该次读数，不改变对比基准。按上级查看增长来源，用 `剪辑 frames` 搜索，展开并复制完整示例路径。
2. 在 AI 工作区切换复核、归档和保留。核对旧日志、交付成果、会话和数据库的不同建议。帧图仍有近期修改，不宜自动清理。
3. 展开预计释放和上次操作复核。当前候选长度为 3 MiB，之前的目标长度为 8 MiB，操作时的卷变化为 +6 MiB。核对路径已重现。静态报告不出现删除按钮。

## 模拟交互、取消和部分完成

本案例只扫描脚本新建的合成目录。分析 JSON 是根据生成记录编写的固定案例解释，**不是自动分类器，也不是真实用户清理效果**。不读取个人目录、不调用 DISM、不提权、不修改 ACL。

在仓库根目录运行（目标目录必须不存在）：

```text
python scripts/demo_case.py work/demo-001
python scripts/build_report.py work/demo-001/analysis.json work/demo-001/rebuilt.html
```

输出包括 `synthetic-files/`、`scan.json`、`analysis.json` 和静态只读 `report.html`。同一目标再次运行会拒绝覆盖；复跑使用新的目录名。不要提交生成目录（其中含本机绝对路径）。

样本包含三个已知可丢弃文本、普通合成文档、空目录、中文/空格/`&` 路径，以及一个通过受控 `scandir` 异常模拟的权限失败目录。未修改真实权限。扫描应得到 4 个已读取文件、1 次读取失败，失败目录为 `partial`；不是空目录。分析保留原始覆盖信息，不给合成个人资料设置删除路径。所有大小是逻辑文件长度，不测量物理占用或净释放量。

交互验收使用新目录，且目标需位于当前 HOME 内（沿用真实服务的路径边界）：

```text
python scripts/demo_case.py work/demo-002 --serve
```

打开终端打印或 `work/demo-002/demo-url.txt` 中的本地地址。按 Ctrl+C 结束服务。

1. 展开“查看扫描目标与遗漏依据”，核对模拟读取失败的路径、错误和口径；展开黄色卡片核对依据与处理步骤。
2. 点击“全部移回收站”，核对页内确认框列出全部精确路径、目录递归影响和空间说明；默认焦点在“取消”。先取消：应显示“已取消，未发送操作”，样本保持原样。
3. 再次点击并确认：01 样本仅重命名到本案例 `simulated-trash/`（可移回），02 返回模拟取消，03 尚未执行。页面应只将 01 标为已处理，02 / 03 保留操作入口；批量结果不宣称全部成功。
4. 单独操作 03，返回模拟文件锁定失败，原文件保留。单独操作 02，返回模拟取消，原文件保留。
5. 对任一剩余目标打开确认框，按 Escape：应取消且不发送请求，焦点回到发起按钮。窄屏下目标路径完整换行、确认和取消按钮均可见。
6. 黄色卡片的“打开”调用正常文件管理器，页面只显示请求已提交；不会标为清理完成。静态报告没有删除按钮。

**交互演示没有调用系统回收站。** “直接删除”在演示服务中被禁用并返回错误。不要把此服务的模拟结果当作系统回收站验收。真实直接删除仅在回归测试自己的临时目录内执行。

回归检查：

```text
python -m unittest discover -s scripts -p "test_*.py" -v
```

测试覆盖逻辑大小、读取失败与文件消失、列表过滤、跳过链接、根目录拒绝、逐路径成功/取消/失败/未执行、重叠批次拒绝和报告嵌入。存在 Node 时，还会运行真实报告函数的最小 DOM 适配器测试（包括部分完成后保留目标），这属于模拟状态检查，不能代替浏览器视觉验收。同时检查确认、取消、不支持对话框时默认拒绝、路径转义和已知容量布局。没有 Node 时仅跳过这一可选检查，不安装依赖。

旧版 `scan.py` 在 macOS 上使用 `du`，没有与历史版等价的覆盖诊断。旧 analysis JSON 缺 `coverage` 或 `evidence` 时报告会提示未知。容量、分级和建议体量都是扫描时的记录，操作后要复扫才能看到新状态。目录操作中途失败可能已影响部分子项，服务只返回目标路径级结果。
