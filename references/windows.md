# Windows 数据布局与处置参考

先核对实际扫描范围和用户授权。路径只用于识别，不自动授予清理权限。

## 多盘符和统计

- `analyze.py --history <本地目录>` 默认查用户主目录、AppData、临时目录、Program Files 等热点和系统盘回收站。嵌套范围只遍历一次。指定 `--root` 或 `--ai-root` 时只扫给定范围，不做系统探测。
- 整机分析用 `--all-drives --progress` 遍历本地固定盘，跳过网络盘与重解析点。盘符出现只代表有读数，覆盖看 `coverage`、`measurements` 与 `scope.roots`。`scan.py --all-drives --progress --output <新文件>` 保留旧的分组输出。
- 目录名称可能超过传统路径长度，或含尾部空格和点。保留原名，不修剪后执行操作。扫描拒绝链接祖先，跳过目录联接与重解析点。遇到未读条目先解释遗漏。
- 热点、回收站、开发工具和系统专项可能互相覆盖。旧分组按条目累加逻辑长度。历史版用设备与文件标识对共享硬链接去重，独立目录变化单列。pnpm 存储、压缩或稀疏文件的长度不代表能归还的空间。[历史与复核](history.md) 解释具体字段。

## 先看哪些目录

| 位置 | 核对重点 |
| --- | --- |
| `%LOCALAPPDATA%`、`%APPDATA%` | 应用可能把账号、配置和项目放在缓存旁边。浏览器只看已核实的缓存子目录，保留个人资料和书签。 |
| `%TEMP%`、`%LOCALAPPDATA%\Temp` | 安装解包、.NET 运行组件、更新包、临时工程与未保存文档混在一起。先确认任务已结束且可以重建。 |
| `Downloads`、安装程序、`@<应用>-updater` | 检查是否已经完成安装、是否仍要离线使用，别删唯一副本。 |
| `.cache`、pip、npm、pnpm、Gradle、NuGet、uv、Playwright | 区分下载缓存、本地模型、工具环境和在用依赖。优先工具自带的管理入口。 |
| `%LOCALAPPDATA%\JetBrains\<产品>`、编辑器扩展 | 索引、缓存、日志和插件状态分开核对。UUID 名称不证明是废弃目录。 |
| `Documents\Codex\<日期>\<项目>\work` 与 `outputs` | 前者可能混有素材和代码。先检查任务、交付和复现条件。后者先考虑归档，验证副本再决定是否迁移。 |
| `.codex`、`.claude`、`.cursor`、`%APPDATA%\Cursor` | 会话、设置、项目、数据库与事务文件默认保留。旧备份先核对恢复需求，不能自动清理。 |
| `.cache\codex-runtimes`、`build`、`dist`、仓库副本 | 区分正在使用的版本、回退环境、未提交和未推送的工作。仅凭名字、日期或 Git 状态不能确认可删。 |
| Program Files、其他固定盘的应用 | 需要卸载时走应用卸载器或系统设置，只提供定位。 |
| 各盘 `$Recycle.Bin` | 先在资源管理器查看和还原要保留的内容。清空须单独确认。只给文字说明，不放入 `path` 或 `trash_paths`。 |

## 系统专项

`system_space` 是辅助证据。前后同卷、同路径且有有效读数时，`changes.system` 说明哪些已知系统项发生变化。未读、缺少设备标识或不存在的项不作零处理。系统项不写入分诊白名单。

- 逐盘查看 `pagefile.sys`、`swapfile.sys`、`hiberfil.sys`。可能与用户数据增长无关。保留系统管理。
- WinSxS、Installer、DriverStore 和恢复分区不能按目录大小判断收益。组件存储还会共享文件。参考 [Microsoft 组件存储大小说明](https://learn.microsoft.com/en-us/windows-hardware/manufacture/desktop/determine-the-actual-size-of-the-winsxs-folder)。
- 旧系统备份、更新缓存、传递优化、错误转储、系统日志和临时文件优先走“设置 → 系统 → 存储”。先核对回退和排错需求。
- `wsl_vhdx` 会查 `%LOCALAPPDATA%\wsl`、`Docker\wsl`、部分 `Packages\*\LocalState` 的虚拟磁盘。这里只能看到宿主文件长度。要核对内部使用情况，先确认所属环境和启动授权。保留磁盘原件，迁移和调整前另核授权与恢复备份。

## 管理员只读补扫

用户另行授权后才用 UAC 提升专用扫描子进程。先检查当前令牌，记录 `ctypes.windll.shell32.IsUserAnAdmin()`、开始和结束状态、实际退出码与输出。保留普通权限记录，另存结果。比较覆盖差异，不能把新增可读区域全部算作新增长。不要提升报告服务、接管所有权、改 ACL 或关闭防护。管理员仍可能读不到系统保护目录。

可选的 WinSxS 深入分析只在需要时使用。下面的路径是**新文件**和**历史目录之外另存的分析副本**。`--merge` 会替换指定副本，不要指向原记录。

```powershell
py -3 scripts\probe_system.py --elevate --json "$h\sys-probe-admin.json"
py -3 scripts\probe_system.py --merge "$h\reviewed.json" --with "$h\sys-probe-admin.json"
```

只读子进程运行 DISM 组件分析、`reagentc /info`、`vssadmin list shadowstorage` 和 `powercfg /a`。UAC 取消、超时或无法解析时报告未知。合并后重新生成报告或重启服务。可回收包数量不能换算成确定收益。

## 交互服务

`server.py` 调用 `SHFileOperationW` 请求移至回收站。先验证整批白名单、重叠、路径状态和主目录边界。其他本地固定盘的精确路径可按规则打开查看，这不会授予删除权限。Windows 打开请求通过 `open_state` 和 `focused` 反馈前台状态，窗口被遮挡时看任务栏。

服务按 [Microsoft 的 Shell 操作标志](https://learn.microsoft.com/en-us/windows/win32/api/shellapi/ns-shellapi-shfileopstructw) 请求回收，排除所选项之外的关联文件，并保留无法回收时的永久删除警告。如果系统提示永久删除，请取消。回收站是否可用取决于所在卷和系统设置。

新版报告还会复核估算时记录的目标及子项元数据。运行中的软件仍可能在核对后写入，服务无法冻结文件。递归操作失败可能已经处理了一部分，先检查现状。不要强解锁、强删或绕过拒绝。
