"""把章节原文的 3D 世界白模预演导出为 MP4（场景 + 机位运动 + 路人 + 字幕）。

    python tools/previs_video.py --vault <vault> --episode ep0001 --out out/previs/ep0001.mp4
    python tools/previs_video.py --vault <vault> --episode ep0001 --out preview.mp4 --max-seconds 5

依赖 Playwright + 本机 Chrome/Chromium 逐帧截取舞台画面，Pillow 叠加标题字幕，
优先用 ffmpeg 编码，macOS 没有 ffmpeg 时自动用系统 AVFoundation（tools/previs_encode.swift）。
只访问本机 127.0.0.1 舞台，不调用付费 API。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from darkroom.previs_video import main  # noqa: E402


if __name__ == "__main__":
    sys.exit(main())
