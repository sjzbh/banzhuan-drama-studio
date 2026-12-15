"""Helpers shared by route modules that need the local desktop."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def open_local_path(path: Path) -> None:
    """在系统文件管理器里打开一个目录（只由本机用户主动触发）。"""
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
        return
    subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_url(url: str) -> None:
    """用系统默认浏览器打开发布页；不要在应用窗口里塞一个投稿后台。"""
    if os.name == "nt":
        os.startfile(url)  # type: ignore[attr-defined]
        return
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
