# 以往版本

这些记录概括各次公开版本的改动。当前用法、验证方式与限制见 [README](../README.md)。

## [v1.7.0](https://github.com/jidekaixin2dian/storage-analyzer/releases/tag/v1.7.0)

Windows 报告服务从后台启动时，使用 `ShellExecuteW` 和窗口定位让资源管理器尽可能显示在前台。`/action` 返回 `open_state` 与 `focused`，页面提示窗口已置前、已在后台打开或已提交打开请求。后台窗口可能受系统前台锁影响，可点任务栏查看。

## [v1.6.0](https://github.com/jidekaixin2dian/storage-analyzer/releases/tag/v1.6.0)

- 操作路径严格按 UTF-8 往返。单卡、批量和打开按钮按操作区锁定，成功、失败或断线后恢复。
- 归并重复读取失败与链接诊断，保留逐卷已读逻辑字节、容量与异常。补充 JetBrains、WSL 和容量错误提示。
- 单实例复用同时核对分析文件修改时间与 SHA-256。文件变化后旧报告不能继续操作。同一服务进程拒绝同时处理重叠目标。

## [v1.5.0](https://github.com/jidekaixin2dian/storage-analyzer/releases/tag/v1.5.0)

- 分页、交换与休眠文件改为逐盘探测。加入 WSL / 容器虚拟磁盘、全盘模式回收站汇总、JetBrains 索引和 pnpm 缓存线索。
- 报告改为折叠清单。服务端拒绝父子路径重叠，识别 Windows 回收站和 Finder 的取消结果，操作后复查原路径并逐项返回状态。

更早的变化见 [v1.4.0](https://github.com/jidekaixin2dian/storage-analyzer/releases/tag/v1.4.0)。
