"""First-run onboarding marker for the packaged app."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import Config
from .utils import atomic_write_json, now_iso, read_json

STEPS = [
    {"id": "settings", "title": "配置模型", "body": "在设置里填方舟图片/视频 Key 和 DeepSeek 文本 Key；Key 只存在本机 vault。"},
    {"id": "source", "title": "导入原著", "body": "把章节放进原著文字库，或在漫剧页从章节建项目。"},
    {"id": "cast", "title": "准备角色", "body": "先确认角色卡和参考图；身份不稳时先跑角色 Bible。"},
    {"id": "shots", "title": "拆镜头 / 生成", "body": "节拍 → 导演计划 → 分镜 → 关键帧 → 视频；每一步都可人工停。"},
    {"id": "delivery", "title": "体检 / 交付", "body": "质量门禁通过后再合成；私用项目不要进交付 profile。"},
]


class OnboardingService:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.path = Path(config.vault_dir) / "onboarding.json"

    def summary(self) -> dict[str, Any]:
        raw = read_json(self.path, None)
        completed = bool(isinstance(raw, dict) and raw.get("completed"))
        return {
            "needed": not completed,
            "completed": completed,
            "steps": STEPS,
            "path": str(self.path),
        }

    def complete(self) -> dict[str, Any]:
        atomic_write_json(
            self.path,
            {"completed": True, "completedAt": now_iso()},
        )
        return self.summary()
