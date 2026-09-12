"""Portable application paths; no UI imports."""

import os
import sys


def get_application_path() -> str:
    """返回程序根目录（frozen 打包后为可执行文件所在目录）。

    资源（resources/）与运行时配置均以它为基准定位。
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
