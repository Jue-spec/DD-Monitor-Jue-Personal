# 播放与解码诊断

## 选线路与持续播放

右键画面，打开「播放线路 / CDN」，可以查看本次取到的主机、协议、封装和编码，手选其中一条、循环尝试下一条，或重新获取地址。这里只展示接口实际返回的线路，不预设某家 CDN 一定更快。手选的流格式在本次房间会话内优先保留；出现故障仍会尝试其他格式和线路，暂停状态也会保留。

取流保留协议、封装、编码、`current_qn` 和 `accept_qn`，默认优先选择请求画质下的 AVC/FLV。标题提示显示实际画质与用户偏好，画质菜单采用服务端返回的可选档位。仅播声音时先发送带 WBI 签名的 `only_audio=1` 请求；仅在接口明确不支持或没有可播放地址时回退混合流，并关闭视频轨道。网络超时不触发这个回退。单次候选列表最多 32 条，完整取流过程超时为 12 秒。

播放器每秒观察播放时间戳与实际呈现的视频帧。初次加载最多等待 18 秒；无文件状态持续 3 秒、进度停滞 12 秒或原生 EOF/error 事件会进入同一个恢复定时器。视频帧计数排除重绘和重复帧，因此声音继续而视频停止出帧也能检出。暂停、隐藏的渲染窗口和仅播声音不做视频停帧判定；只有持续前进约 10 秒后才确认线路稳定。

网络错误降低该主机的优先级；编码、封装或视频停帧降低该流格式的优先级，不牵连同一主机的其他格式。HTTP 401/403/404/410 重新获取签名地址；未知故障只降低当前地址的优先级。三类失败记录分别最多 32 项，120 秒后过期。音视频输出设备初始化失败会停止自动重试并提示检查设备。单条 NAL 错误日志不直接重载视频。

最近获取的候选地址会优先尝试备用线路；候选列表超过一分钟后，故障恢复直接获取新地址。稳定播放时不定时强制重载视频。重试按约 2、4、8、16、30 秒退避，各窗口略作错峰，每次最多加载一条候选；旧线路在重试前恢复有效进度时取消重载。连续失败四轮后，只尝试比实际画质更低、且服务端提供的档位；没有更低档位就保持当前请求，不改保存的偏好、不自动改为仅播声音。

房间信息约每 30 秒更新一次。网络错误不等于下播，不会停止已有画面；确认下播后同时停止画面和声音，之后继续等候开播。用户暂停或布局暂时收起的播放位不会自动恢复。切房间、改画质、停止和退出都会使旧请求失效；原生结束事件还要匹配 `loadfile` 返回的播放条目 ID，迟到事件不能打断新流。

短房间号按接口提供的 `short_id` 与完整 `room_id` 明确匹配，不假设返回字典仍以短号为键。HTTP 的 User-Agent 与 Referer 使用 mpv 独立选项设置，避免浏览器标识中的逗号被当作请求头分隔符。

恢复逻辑可用本地 HTTP 源复现，不需要账号：

```powershell
python scripts/check_stream_recovery.py --output work/stream-recovery
python scripts/check_video_continuity.py --output work/video-continuity
```

第一个脚本仅以固定数据替代房间信息和取流接口；HTTP 请求、403 响应、H.264/AAC 解码、Qt 工作线程信号、播放检测和退避定时器均为实际路径。它检查地址重新获取、稳定后暂停 14 秒以及 EOF 后再次取流。第二个脚本生成 2 秒视频轨和 35 秒音频轨，检查音频继续时检出停帧、暂停取消待执行重试、继续后换封装播放，以及真正纯音频连续播放 14 秒不误报。结果均保存在 `result.json`，用于验证这些明确故障路径。

## PiliPlus 实现对照

取流参数、四层媒体信息与实际画质处理参考了 PiliPlus 固定提交 `47e94b33b9a3d4a7538b3e252e26056af3fe4f5a` 的 [请求实现](https://github.com/bggRGjQaUbCoE/PiliPlus/blob/47e94b33b9a3d4a7538b3e252e26056af3fe4f5a/lib/http/live.dart#L83-L113) 与 [直播控制器](https://github.com/bggRGjQaUbCoE/PiliPlus/blob/47e94b33b9a3d4a7538b3e252e26056af3fe4f5a/lib/pages/live_room/controller.dart#L230-L334)。DD Monitor 按 Qt/mpv 的线程边界实现结构化候选与恢复调度。

该版本的 [直播错误分支](https://github.com/bggRGjQaUbCoE/PiliPlus/blob/47e94b33b9a3d4a7538b3e252e26056af3fe4f5a/lib/plugin/pl_player/controller.dart#L964-L976) 会延迟重新打开当前媒体；[界面刷新](https://github.com/bggRGjQaUbCoE/PiliPlus/blob/47e94b33b9a3d4a7538b3e252e26056af3fe4f5a/lib/pages/live_room/view.dart#L230-L281) 则重新调用取流接口。DD Monitor 将这两类动作集中调度，保留暂停、去重、退避与地址过期判断。上游曾 [回退通用 lavf 重连参数和点播 NAL 刷新](https://github.com/bggRGjQaUbCoE/PiliPlus/commit/2c3cc3b)，因此这里不增加第二条由日志无条件重开的路径；该回退并不表示上游移除了直播重连。

## 区分渲染与解码

OpenGL 负责将画面绘制到 Qt 播放窗口，`hwdec` 决定视频由 CPU 还是硬件解码。软解同样可以使用原生 OpenGL 渲染。`QT_OPENGL=software` 改的是 Qt 图形后端，不能用它判断视频硬解是否生效。

## 解码设置

- 开启硬解：请求 `auto-copy`；由 mpv 选择可用的硬件解码器，并将解码结果复制回系统内存。不支持的设备或编码自动回退。
- 关闭硬解：使用 `no`。
- 日志中的 `requested` 是设置，`active` 才是实际模式，例如 `d3d11va-copy` 或 `no`。切换选项会更新已创建的主窗口及弹出播放器。

Copy-back 不需要 GPU 解码纹理与 OpenGL 直接互操作，因此这里保持 `gpu-hwdec-interop=no`。这不等于禁用 copy-back 硬解。具体行为见 [mpv 硬解选项](https://mpv.io/manual/stable/#options-hwdec)。

## 已修复的故障路径

1. Windows 分支曾无条件覆盖硬解选项为 `no`；这会让界面设置与实际解码模式不一致。
2. 修改解码设置曾只改变 Python 字段，而复用的 mpv 核心没有收到更新。
3. `QOpenGLWidget.makeCurrent()` 返回 `None`，不能把它当作成功标志。渲染资源现在根据实际当前上下文判断，并在 Qt 替换上下文前释放；不丢弃尚未释放的 native handle。[Qt 生命周期约束](https://doc.qt.io/qt-6/qopenglwidget.html#resource-initialization-and-cleanup)、[mpv render API](https://github.com/mpv-player/mpv/blob/master/include/mpv/render.h)
4. 置顶主播卡片曾把 `QColor` 传给 SVG 属性接口，导致绘制异常；与 OpenGL 控件同时显示时可在 PySide 绑定中触发访问冲突。改用颜色字符串并保证结束绘制，不需要替换 Pro 组件库或强制软件 OpenGL。
5. python-mpv 1.0.8 的回调 setter 会先替换 ctypes 包装对象，再通知 libmpv。释放渲染上下文时保留旧包装对象，直到原生释放完成，避免回调仍在执行时对象被回收。[对应版本实现](https://github.com/jaseg/python-mpv/blob/v1.0.8/mpv.py)
6. 默认视频调度会在 GUI 线程中的 render 调用里等待目标出帧时刻，使其他窗口和弹幕一起等待。当前同时设置 `video-timing-offset=0` 和 `block_for_target_time=False`，按 mpv 的建议保持音画时序并避免这段等待；无活跃弹幕时也跳过 QPainter 合成。[mpv render 时序约束](https://github.com/mpv-player/mpv/blob/master/include/mpv/render.h)
7. python-mpv 1.0.8 的结构化 render getter 无法构造 `next_frame_info` 输出参数。兼容函数显式分配并保活该结构，再调用绑定已有的 `mpv_render_context_get_info`；只将 `PRESENT` 且非 `REDRAW/REPEAT` 的成功渲染计为新帧。升级绑定时应复查此适配。[对应版本绑定](https://github.com/jaseg/python-mpv/blob/v1.0.8/mpv.py)、[mpv 帧信息约定](https://github.com/mpv-player/mpv/blob/v0.41.0/include/mpv/render.h)

## 离线复现

需要桌面图形会话、Python 运行环境、libmpv 和 PATH 中的 ffmpeg。脚本生成 H.264 色条，不读取账号、直播地址或应用配置。

```powershell
python scripts/check_playback.py --hwdec no --windows 4 --output work/playback-soft
python scripts/check_playback.py --hwdec auto-copy --windows 4 --output work/playback-hardware
```

每个命令独立初始化 Qt，输出 `result.json` 和每个窗口的帧截图。检查实际解码模式、视频格式、帧交换、掉帧计数、图像和退出码。图形后端可用 `--opengl software` 单独对照。

2026-09-12 的 Windows 检查使用 Qt/PySide6 6.11.1、libmpv `v0.41.0-744-g304426c39`，每轮四路 640×360、30 fps H.264 色条，播放采样四秒：

| 请求 | 四个窗口实际模式 | 解码掉帧 / 渲染掉帧 | 帧图像 | 退出 |
| --- | --- | --- | --- | --- |
| `no` | `no` | 均为 0 / 0 | 色条正常 | 0 |
| `auto-copy` | `d3d11va-copy` | 均为 0 / 0 | 色条正常，与软解一致 | 0 |

该结果验证了本机 H.264、copy-back 和多窗口嵌入路径，不涵盖所有显卡、HEVC/AV1、直播 CDN 或长时间负载。实际直播异常应同时记录编码格式、`active` 模式与发生时的操作，以区分解码、渲染和网络问题。

## 界面与音频

`python scripts/make_screenshots.py` 使用临时配置，检查 20 套播放布局的扩容/收缩、停靠布局保存恢复、设置入口、弹幕工作台及退出，生成 README 截图。它不证明真实直播网络可用。

`python scripts/check_ui_playback.py --hwdec auto-copy --output work/ui-playback` 则创建四个完整的 VideoWidget，播放合成 H.264/AAC，同时执行控制层动画反转、窗口缩放和中文弹幕。结果包含实际硬解模式、帧交换、活跃弹幕数量、掉帧计数、四秒后的音画时差采样和帧截图；所有播放器按停止播放、释放渲染上下文、终止核心的顺序关闭。可用 `--hwdec no` 对照软解。启动与首次字形准备期间可能出现渲染掉帧，结果中的累计计数保留这些开销；稳定阶段时序采样不覆盖冷启动。

文字尺寸和轨道使用逻辑像素，纹理按屏幕 DPR 生成；滚动与固定弹幕也会互相避让。相同的密度设置重复应用时保留已有弹幕，窗口隐藏时停止弹幕刷新定时器。

声道设置提供“跟随系统”和“立体声”，分别映射到 mpv `audio-channels=auto-safe` 与 `stereo`。旧配置中的数值 `5` 对应立体声；旧“杜比”标签没有接入编码或音效处理，不能作为环绕音效能力。[mpv 音频声道](https://mpv.io/manual/stable/#options-audio-channels)
