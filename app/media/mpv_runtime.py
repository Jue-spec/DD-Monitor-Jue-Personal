"""Lazy libmpv discovery independent of Qt widgets."""

import os
import sys
import logging

_MPV_DLL_HANDLES = []
_MPV_MODULE = None

# 内置脚本由应用自身 UI 替代，关闭可避免多实例初始化 LuaJIT 竞态。
MPV_EMBEDDED_SCRIPT_OPTIONS = {
    "load_scripts": False,
    "load_stats_overlay": False,
    "load_console": False,
    "load_commands": False,
    "load_auto_profiles": False,
    "load_select": False,
    "load_context_menu": False,
    "load_positioning": False,
}


def prepare_mpv_runtime():
    candidate_dirs = []

    def add_candidate(path):
        if not path:
            return
        abs_path = os.path.abspath(path)
        if os.path.isdir(abs_path) and abs_path not in candidate_dirs:
            candidate_dirs.append(abs_path)

    module_dir = os.path.dirname(os.path.abspath(__file__))
    add_candidate(module_dir)
    add_candidate(os.path.dirname(module_dir))
    # 项目根目录：app/ui/video_widget.py → 上溯三级（libmpv-2.dll 位于根目录）
    add_candidate(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

    if getattr(sys, "frozen", False):
        add_candidate(os.path.dirname(sys.executable))

    add_candidate(getattr(sys, "_MEIPASS", None))

    for base_dir in tuple(candidate_dirs):
        add_candidate(os.path.join(base_dir, "mpv"))

    current_path = os.environ.get("PATH", "")
    path_entries = [entry for entry in current_path.split(os.pathsep) if entry]
    prepend_entries = [entry for entry in candidate_dirs if entry not in path_entries]
    if prepend_entries:
        os.environ["PATH"] = os.pathsep.join(prepend_entries + path_entries)

    if os.name == "nt" and hasattr(os, "add_dll_directory"):
        for candidate_dir in candidate_dirs:
            try:
                _MPV_DLL_HANDLES.append(os.add_dll_directory(candidate_dir))
            except (FileNotFoundError, OSError):
                continue

    return candidate_dirs


def load_mpv_module():
    global _MPV_MODULE
    if _MPV_MODULE is not None:
        return _MPV_MODULE

    prepare_mpv_runtime()
    try:
        import mpv as mpv_module
    except (ImportError, OSError):
        logging.warning("python-mpv 未安装或 libmpv 未找到，后续调用将重试")
        return None

    _MPV_MODULE = mpv_module
    return _MPV_MODULE


def read_video_frame_flags(render_context):
    """Read NEXT_FRAME_INFO flags around python-mpv 1.0.8 getter defect.

    The high-level ``next_frame_info`` getter constructs its ctypes structure
    with ``None`` and raises TypeError in 1.0.8; use the already bound native
    function while retaining the parameter/value objects for the call.
    """
    module = load_mpv_module()
    if module is None:
        raise RuntimeError("libmpv unavailable")
    param = module.MpvRenderParam("next_frame_info", {})
    module._mpv_render_context_get_info(render_context.handle, param)
    return int(param.value.flags)
