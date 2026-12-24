"""零成本 Animatic 预演：从分镜元数据生成逐镜卡片与整集预览。

    python tools/animatic.py --vault <vault> --episode ep0001
    python tools/animatic.py --vault <vault> --episode ep0001 --no-video
    python tools/animatic.py --vault <vault> --episode ep0001 --out <dir> --json

有 ffmpeg 时输出 preview.mp4，没有时自动回退为 preview.html 幻灯片。
只读本地分镜/图片库，不调用任何付费 API。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from darkroom.animatic import main  # noqa: E402


if __name__ == "__main__":
    sys.exit(main())
