# DD Monitor

把想看的直播放在同一屏，让弹幕、声音和喜欢的主播都留在手边。DD Monitor 是一个面向 B 站的 Windows 桌面播放台，可以多开直播、整理布局，也可以为想保存的内容开启录制。

## 可以做些什么

- 最多 16 个播放位，可调整网格、画质、音量和声道。
- 线路失效或播放停滞时自动尝试备用 CDN、重新取流；也能在右键菜单中直接选择线路。
- libmpv 播放与视频上的 Qt 弹幕覆盖层分离；支持滚动、顶部和底部弹幕。
- 热门分区、VTB 名册、房间号和登录账号关注列表发现主播。
- B 站扫码登录、关注列表、直播中录制和等待开播录制。
- 控制台与主播卡片支持停靠、浮动和布局保存；弹出播放器与弹幕工作台可以隐藏复用。
- 主导航集中为播放台、直播间、布局与面板、设置、账号和帮助；设置合并为四组。
- 侧边弹幕工作台（弹幕姬）支持按内容排版、搜索、暂停跟随、未读提醒和全文查看；它展示的是可检索的消息流，与视频画面上的弹幕覆盖层分开。

![主界面](docs/screenshot-main.png)

## 先把播放台打开

Windows 用户可从 [GitHub Releases](https://github.com/BaoZiFly-233/DD_Monitor/releases) 下载对应版本，解压到可写目录后运行 `DDMonitor.exe`。发行包需要与架构匹配的 `libmpv-2.dll`。

从源码运行需要 Python 3.11、Windows x64 和 libmpv DLL：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python .\DD监控室.py
```

配置、缓存和日志分别位于 `resources/`、`cache/`、`logs/`。配置可能含登录会话，请留在本机；反馈时只附与问题相关、已移除个人信息的日志。

## 从一间直播开始

1. 点击「直播间」，输入房间号，或从分区、VTB 名册和关注列表中找到主播，再把卡片拖进一个空窗口。
2. 打开「布局与面板 → 布局方式」，通过预览选择画面数量与排列。仍在布局中的播放器保持播放；悬停控制条随窗口宽度收拢。
3. 在设置的「播放与缓存」「弹幕」「布局与外观」「快捷键与关于」中统一调整。硬解使用 mpv 的 `auto-copy`，不支持的设备或编码会回退到软解；关闭硬解使用 `no`。
4. 想留下片段时，在主播卡片中选择立即录制或等待开播。弹幕 JSONL 记录与视频录制分别保存。
5. 在侧边弹幕工作台中向上滚动可暂停跟随，点击「回到最新」恢复。长消息显示三行预览，双击或按 Enter 查看全文，Ctrl+C 复制正文；视频上的弹幕显示和过滤在设置的「弹幕」入口中调整。

![弹幕姬](docs/screenshot-danmaku.png)

「布局与外观 → 界面动画」同时控制菜单、设置页面、布局预览和播放器控制层的过渡。关闭后直接切换状态。

## 直播卡住时

可以先稍等一下：播放台会观察播放进度与实际视频帧，声音继续而画面停住时也会尝试恢复。网络故障尝试其他线路，编码或封装故障尝试其他流格式，失效地址会重新获取。连续失败的重试会逐渐放慢。临时获取不到房间信息时，正在播放的直播会继续；确认下播后则等待下一次开播。

如果想自己选，右键播放画面，打开「播放线路 / CDN」。这里会列出主机、协议、封装与编码，也可以选择「自动尝试下一条线路」或「重新获取可用线路」。本次房间会话会记住手选的流格式，并保留故障恢复。鼠标停在主播名上可以查看实际画质、画质偏好与连接状态。选择「仅播声音」会优先请求服务器提供的纯音频流。

暂停是你的选择：取流结果迟到、切换线路或恢复窗口布局，都不会擅自取消用户暂停。网络持续不稳定时，自动重试会尝试较低视频画质；你的画质偏好仍然保留，点击重新连接可重新尝试原来的选择。

OpenGL 是渲染路径，硬件解码是独立选项。排查步骤及离线色条测试见 [播放诊断](docs/playback.md)。

## 项目结构

```text
DD监控室.py       启动入口
app/core/         路径、房间号、配置与通用模型
app/services/     主播发现、房间信息轮询和账号刷新
app/media/        取流、弹幕连接、libmpv 适配和视频录制
app/danmaku/      事件、模型、过滤、轨道、文字缓存和 JSONL 记录
app/ui/           主窗口、播放位、弹幕和设置界面
blivedm/          B 站弹幕协议适配（保留上游许可证与来源）
qfluentwidgets_pro/  社区 Pro 组件及本地兼容扩展
resources/        默认配置和静态资源
scripts/          运行、构建与性能脚本
tests/            单元和集成测试
```

## 开发验证

```powershell
pip install -r requirements-dev.txt
python -m pytest -q
python -m ruff check app tests scripts DD监控室.py
python -m compileall -q app tests scripts DD监控室.py
python scripts/benchmark.py --output docs/benchmarks/refactored.json
python scripts/benchmark_chat.py --output docs/benchmarks/chat-ui.json
```

性能基准和消融记录见 [`docs/benchmarks/baseline.json`](docs/benchmarks/baseline.json) 及 [`docs/ablation.md`](docs/ablation.md)。基线只描述当前机器上的可复现实验。

有原生图形会话时，`python scripts/make_screenshots.py` 检查布局、停靠、全屏和设置入口；`python scripts/check_ui_playback.py --hwdec auto-copy --output work/ui-playback` 使用离线 H.264/AAC 检查四路播放、音画时序、控制层动画、缩放和弹幕。`python scripts/check_stream_recovery.py --output work/stream-recovery` 用本地 HTTP 源检查 403 恢复、暂停与 EOF 重新取流；`python scripts/check_video_continuity.py --output work/video-continuity` 检查音频继续时的视频停帧、暂停恢复与纯音频播放。它们使用临时配置或合成内容。

构建使用唯一的 `DDMonitor.spec`，平台入口见 `scripts/build_win.bat`、`scripts/build_linux.sh` 和 `scripts/build_macos.sh`。各平台仍需要对应的 libmpv 二进制和图形运行环境。

## 依赖与许可证

应用代码按仓库 [`LICENSE`](LICENSE) 发布。界面使用 [Fairy-Oracle-Sanctuary/PySide6-Fluent-Widgets-Pro](https://github.com/Fairy-Oracle-Sanctuary/PySide6-Fluent-Widgets-Pro) 的 vendored 社区 fork，并含本项目本地扩展；其许可证为 GPLv3/商业双许可，具体条款以该上游仓库为准。`blivedm/` 是 [xfgryujk/blivedm](https://github.com/xfgryujk/blivedm) v1.1.6 的 vendored 协议适配，保留其来源与许可证声明。其他第三方组件按各自许可证使用。

本项目不是哔哩哔哩官方客户端。使用录制功能前请遵守平台规则并取得必要授权。

## 反馈

遇到问题时，欢迎到 [GitHub Issues](https://github.com/BaoZiFly-233/DD_Monitor/issues) 留下复现步骤。说明当时的布局、画质，以及是否切换过线路，再附上相关的 `logs/log-YYYY-MM-DD.txt` 或崩溃日志，会更容易找到原因。发送前请先移除 Cookie、二维码结果、带签名的直播地址和个人路径。

项目最初由 [神君Channel](https://space.bilibili.com/637783) 开发，当前由 [BaoZi_Fly](https://space.bilibili.com/34094740) 维护。
