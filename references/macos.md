# macOS 数据布局与处置参考

`python3 scripts/analyze.py --history "$HOME/Library/Application Support/storage-analyzer/history"` 默认查看主目录与应用程序。指定 `--root` 或 `--ai-root` 可缩小范围。使用真实的本地目录路径，扫描会检查链接祖先。系统中的 `/tmp`、`/var` 可能是链接，测试目录可先用 `pwd -P` 核对。

历史版按文件元数据采集逻辑长度、设备和链接信息，记录遗漏。旧版 `scan.py` 使用 `du`，没有同一份目录索引或等价的遗漏信息。不要跨两种口径求差。无权读取时保留诊断，不自动申请隐私权限。详见[历史与复核](history.md)。

| 位置 | 判断方式 |
| --- | --- |
| `~/Library/Caches`、`~/.cache`、`~/.npm`、`~/.cargo`、`~/.gradle`、`~/.m2` | 区分可再生缓存、已安装依赖、模型及离线资源。先用工具内的管理入口。 |
| `~/Library/Developer/Xcode/DerivedData`、`CoreSimulator` | 分开查看能重建的构建文件及可能含用户数据的模拟器，优先用 Xcode 管理。 |
| `~/Library/Containers`、`Group Containers`、`Application Support` | 结合目录结构、bundle ID 和应用自身存储设置辨认。保留登录信息、聊天、项目和离线内容。 |
| `~/Documents/Codex`、`~/.codex`、`~/.claude`、`~/Library/Application Support/Cursor` | 核对任务、成品、源项目及恢复需求。过程文件只供复核。保留会话、配置、模型、运行环境与数据库。 |
| `~/Downloads` 下的安装包 | 确认安装完成、可再次取得、没有离线保留需求后再判断。 |
| `/Applications/*.app` | 需要处理时给出应用自己的卸载方式。服务只允许定位。 |
| 系统文件、APFS 本地快照、可清除空间 | 单独说明，不提供删除按钮。快照或共享块可能影响实际释放。 |

`server.py` 使用 `osascript` 请求访达移入废纸篓。首次使用可能需要自动化授权，由用户决定。拒绝、取消或失败均须核对现状。废纸篓可能继续占空间。实际变化按卷的可用字节读数说明，不能从原路径是否存在推算。
