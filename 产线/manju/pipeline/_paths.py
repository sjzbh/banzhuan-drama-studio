"""产线脚本的相对根目录。

以前这些脚本里写死了 ``<workspace>\...`` 的绝对路径，换台机器就全失效。
现在统一从这里取：脚本按 ``python xxx.py`` 运行时，``_paths`` 就在同目录。
"""

from pathlib import Path

MANJU_ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = MANJU_ROOT / "work" / "pipeline_out" / "artifacts"

__all__ = ["MANJU_ROOT", "ARTIFACTS"]
