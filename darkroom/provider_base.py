"""出图/出视频通道的公共协议。

``ImageGenerationService`` 只依赖这里的 ``ImageProvider``，不关心背后是
火山方舟还是本机 ComfyUI。实现方：

* ``providers.ArkClient``  —— 云端，认中文，贵
* ``comfy.ComfyClient``    —— 本地 SDXL，只认英文，免费但慢

两边 ``generate_image`` 返回同一形状::

    [{"bytes": <png bytes>, "meta": {...}}, ...]

``meta`` 里至少要能读出 ``provider`` / ``returnedModel``，其余字段自由，
``ImageGenerationService`` 只透传进 provider_meta，不做语义依赖。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ImageProvider(Protocol):
    name: str

    def generate_image(
        self,
        prompt: str,
        *,
        model: str,
        size: str,
        watermark: bool = False,
        reference_image_paths: list[Path] | None = None,
        **control: Any,
    ) -> list[dict[str, Any]]: ...


@runtime_checkable
class VideoProvider(Protocol):
    name: str

    def create_video_task(
        self,
        prompt: str,
        *,
        model: str,
        image_path: Path | None = None,
        last_frame_path: Path | None = None,
        reference_image_paths: list[Path] | None = None,
        duration: int = 5,
        resolution: str = "720p",
        ratio: str = "adaptive",
        generate_audio: bool = False,
        watermark: bool = False,
    ) -> dict[str, Any]: ...

    def get_video_task(self, provider_task_id: str, *, channel: str = "") -> dict[str, Any]: ...

    def download_video(self, url: str) -> bytes: ...


# 本地通道额外吃这些语义参数（方舟通道收到会静默忽略）：
#
#   seed              int     复现同一张脸；None = 随机
#   steps / cfg       int/float 采样预算
#   negative          str     负向提示词
#   control_pose      dict    poses.py 的姿势点集 → 渲染成骨架图喂 ControlNet
#   control_image     Path    已渲好的骨架图/线稿，直接当 ControlNet 输入
#   control_strength  float   ControlNet 权重，0~2
#   lora_name         str     ComfyUI loras/ 下的文件名
#   lora_weight       float   LoRA 权重
CONTROL_KEYS = (
    "seed",
    "steps",
    "cfg",
    "negative",
    "control_pose",
    "control_image",
    "control_strength",
    "lora_name",
    "lora_weight",
    "ckpt",
    "controlnet",
)
