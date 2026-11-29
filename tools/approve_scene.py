"""人工确认镜头：以人为准，算法评级只留档。

    python tools/approve_scene.py ep0002 s3                 # 确认这一镜（你说的"这个更好"）
    python tools/approve_scene.py ep0002 s3 --note "空间交代得好"
    python tools/approve_scene.py ep0002 s3 --revoke        # 取消确认

确认后：
- 评分仍会算，但等级直接按 A 记录，并保留 computedGrade 供查；
- 自动选帧不再覆盖这一镜的首帧；
- 重跑器跳过这一镜，不会拿它去"修正"。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402
from darkroom.utils import now_iso  # noqa: E402


def _vault() -> Path:
    value = os.environ.get("PROMPT_DARKROOM_VAULT")
    if value:
        return Path(value)
    return Path(os.environ.get("LOCALAPPDATA", "")) / "PromptDarkroom" / "vault"


def main() -> int:
    args = [item for item in sys.argv[1:] if item.strip()]
    note = ""
    if "--note" in args:
        index = args.index("--note")
        if index + 1 < len(args):
            note = args[index + 1]
            args = args[:index] + args[index + 2:]
        else:
            args = args[:index]
    revoke = "--revoke" in args
    positional = [item for item in args if not item.startswith("--")]

    episode_id = positional[0] if positional else "ep0002"
    if len(positional) < 2:
        print("用法：python tools/approve_scene.py ep0002 s3 [--note 文字] [--revoke]")
        return 2
    scene_ids = positional[1:]

    config = Config(vault_dir=_vault())
    service = EpisodeService(config, Library(config))
    episode = service._load(episode_id)
    changed = []
    for scene_id in scene_ids:
        scene = next((s for s in episode.get("scenes") or [] if str(s.get("id")) == scene_id), None)
        if scene is None:
            print(f"找不到镜头 {scene_id}")
            continue
        if revoke:
            scene.pop("humanApproved", None)
            scene.pop("humanApprovedNote", None)
            scene.pop("humanApprovedAt", None)
            print(f"{scene_id} 已取消人工确认")
        else:
            scene["humanApproved"] = True
            scene["humanApprovedNote"] = note
            scene["humanApprovedAt"] = now_iso()
            print(f"{scene_id} 已确认（人工为准）{'：' + note if note else ''}")
        try:
            from darkroom.decisions import log_decision

            log_decision(
                config,
                {
                    "episode": episode_id,
                    "sceneId": scene_id,
                    "kind": "approve" if not revoke else "revoke",
                    "source": "human",
                    "chosen": str(scene.get("videoFile") or scene.get("firstFrameImageId") or ""),
                    "note": note,
                },
            )
        except Exception:
            pass
        changed.append(scene_id)
    if changed:
        episode["updated"] = now_iso()
        service._save(episode)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
