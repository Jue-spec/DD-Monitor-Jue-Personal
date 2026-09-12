# 工程边界

- 运行时入口是 `DD监控室.py`，架构边界见 `docs/architecture.md`。
- `app/core` 提供路径、配置和房间号规范；服务、媒体和 UI 不得各自复制事实源。
- 网络线程不得操作 QWidget；跨线程只传递结构化、可校验且有界的数据。
- 界面依赖仓库内 `qfluentwidgets_pro` 社区 fork；不要删除或替换其本地扩展，许可证与来源以目录文件为准。
- 发布前运行 pytest、ruff、compileall，并检查 spec 不会带入配置、缓存和日志。
