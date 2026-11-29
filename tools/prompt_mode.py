"""切换 prompt_mode（full / lean），并把两种模式的长度差打出来。

    python tools/prompt_mode.py          # 看当前模式 + 两种模式的平均长度
    python tools/prompt_mode.py lean     # 切成短提示词
    python tools/prompt_mode.py full     # 切回长提示词（默认）

lean 只影响生成视频时拼给 Seedance 的那段文本，不改分镜、不重新拆镜头。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.config import Config  # noqa: E402


def main() -> int:
    vault = os.environ.get("PROMPT_DARKROOM_VAULT")
    if not vault:
        local = os.environ.get("LOCALAPPDATA", "")
        vault = str(Path(local) / "PromptDarkroom" / "vault")
    config = Config(vault_dir=vault)
    wanted = (sys.argv[1] if len(sys.argv) > 1 else "").strip().lower()
    if wanted in {"full", "lean"}:
        config.save_settings({"prompt_mode": wanted})
        print(f"prompt_mode -> {wanted}")
    elif wanted:
        print("用法：python tools/prompt_mode.py [full|lean]")
        return 2
    print(json.dumps({"promptMode": config.load_settings()["prompt_mode"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
