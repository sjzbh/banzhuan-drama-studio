"""镜头审核：拿原文审一遍镜头语言，找矛盾 / 场景错 / 视角错。

    python tools/audit_beats.py ep0002          # 审核所有已拆镜的节拍
    python tools/audit_beats.py ep0002 2        # 只审第 2 拍

只调用文本模型（便宜），不生成图片/视频。结果写进 beat["audit"]。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.bible import CharacterBibleService  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402
from darkroom.style_bible import StyleBibleService  # noqa: E402

TYPE_LABEL = {
    "contradiction": "与原文矛盾",
    "scene": "场景错",
    "viewpoint": "视角错",
    "staging": "走位/人数错",
    "dialogue": "台词错",
    "timeline": "时间线错",
}


def _vault() -> Path:
    value = os.environ.get("PROMPT_DARKROOM_VAULT")
    if value:
        return Path(value)
    return Path(os.environ.get("LOCALAPPDATA", "")) / "PromptDarkroom" / "vault"


def main() -> int:
    args = [item for item in sys.argv[1:] if item.strip()]
    episode_id = args[0] if args else "ep0002"
    only = int(args[1]) if len(args) > 1 and args[1].isdigit() else None

    config = Config(vault_dir=_vault())
    library = Library(config)
    service = EpisodeService(
        config,
        library,
        bibles=CharacterBibleService(config, library),
        style_bible=StyleBibleService(config),
    )
    episode = service._load(episode_id)
    beats = [b for b in (episode.get("beats") or []) if b.get("sceneIds")]
    if only is not None:
        beats = [b for b in beats if int(b.get("index") or 0) == only]
    if not beats:
        print("没有已拆镜的节拍可审（先拆镜头）")
        return 0

    total_issues = 0
    for beat in beats:
        index = int(beat.get("index") or 0)
        print(f"== B{index} {beat.get('title')} ==")
        try:
            result = service.audit_beat(episode_id, index)
        except Exception as exc:
            print(f"  审核失败：{type(exc).__name__}: {str(exc)[:160]}")
            continue
        audit = result["audit"]
        issues = audit.get("issues") or []
        total_issues += len(issues)
        if not issues:
            print("  ok：未发现与原文不符")
            continue
        for issue in issues:
            kind = TYPE_LABEL.get(issue.get("type") or "", issue.get("type") or "")
            print(f"  [{kind}] {issue.get('shotId')}: {issue.get('detail')}")
            if issue.get("fix"):
                print(f"      → {issue['fix']}")
        if audit.get("summary"):
            print(f"  结论：{audit['summary']}")
    print(f"\n共 {len(beats)} 拍，{total_issues} 条问题")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
