"""提示词体检：把「最终会送给 Seedance 的那段文本」逐镜拉出来量一遍。

只读，不生成、不花钱。用法：

    python tools/audit_prompts.py [episode_id]

同时量 full（现在的长提示词）和 lean（短提示词）两种模式，回答：
1. 每镜最终提示词多长，其中多少是每镜都一样的固定条款（稀释率）；
2. 有多少条硬约束（不许/不要/必须/只能）；
3. 每拍的镜头秒数合计 vs 计划预算（预算漂移）。
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.bible import CharacterBibleService  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402
from darkroom.style_bible import StyleBibleService  # noqa: E402

EMPTY_RE = re.compile(r"空椅|空座|空无一人|空荡|无人|一个人也没有")
AERIAL_RE = re.compile(r"航拍|无人机|高位俯[压下]|俯瞰|穿墙|穿门|隔墙|隔窗")
HARD_RE = re.compile(r"不许|不得|不要|禁止|必须|只能|绝对|务必")


def boilerplate_share(texts: list[str]) -> float:
    """所有镜头共有的 3-gram 覆盖了多少字符（近似的固定条款占比）。"""
    if len(texts) < 2:
        return 0.0
    grams = [set(text[i:i + 3] for i in range(len(text) - 2)) for text in texts]
    common = set.intersection(*grams) if grams else set()
    return round(len(common) / max(1, min(len(g) for g in grams)), 3)


def main() -> int:
    episode_id = sys.argv[1] if len(sys.argv) > 1 else "ep0002"
    vault = os.environ.get("PROMPT_DARKROOM_VAULT")
    if not vault:
        local = os.environ.get("LOCALAPPDATA", "")
        vault = str(Path(local) / "PromptDarkroom" / "vault")
    config = Config(vault_dir=vault)
    library = Library(config)
    service = EpisodeService(
        config,
        library,
        bibles=CharacterBibleService(config, library),
        style_bible=StyleBibleService(config),
    )
    episode = service._load(episode_id)
    beats = {str(b.get("id")): b for b in episode.get("beats") or []}
    settings = config.load_settings()

    rows = []
    full_texts: list[str] = []
    lean_texts: list[str] = []
    for scene in episode.get("scenes") or []:
        if not isinstance(scene, dict) or scene.get("trashed"):
            continue
        names = [str(n) for n in scene.get("characters") or []]
        bindings = [f"图片{i} 是角色「{name}」的参考组" for i, name in enumerate(names, 1)]
        full = service._scene_prompt(episode, scene, bindings, lean=False)
        lean = service._scene_prompt(episode, scene, bindings, lean=True)
        full_texts.append(full)
        lean_texts.append(lean)
        own = str(scene.get("videoPrompt") or scene.get("prompt") or "")
        beat = beats.get(str(scene.get("beatId"))) or {}
        rows.append(
            {
                "id": scene.get("id"),
                "beat": scene.get("beatIndex"),
                "seconds": scene.get("duration"),
                "fullChars": len(full),
                "leanChars": len(lean),
                "shotOwnChars": len(own),
                "fullHard": len(HARD_RE.findall(full)),
                "leanHard": len(HARD_RE.findall(lean)),
                "characterCount": len(names),
                "emptyWords": bool(EMPTY_RE.search(own)),
                "aerial": bool(AERIAL_RE.search(own)),
                "beatInterior": "内景" in str(beat.get("setting") or ""),
                "beatBudget": beat.get("targetDuration"),
            }
        )

    by_beat: dict[int, int] = {}
    for row in rows:
        by_beat[row["beat"]] = by_beat.get(row["beat"], 0) + int(row["seconds"] or 0)

    def avg(values: list[int]) -> int:
        return round(sum(values) / max(1, len(values)))

    payload = {
        "vault": vault,
        "episode": episode_id,
        "promptMode": settings.get("prompt_mode"),
        "scenes": len(rows),
        "full": {
            "avgChars": avg([r["fullChars"] for r in rows]),
            "avgHard": round(sum(r["fullHard"] for r in rows) / max(1, len(rows)), 1),
            "boilerplateShare": boilerplate_share(full_texts),
        },
        "lean": {
            "avgChars": avg([r["leanChars"] for r in rows]),
            "avgHard": round(sum(r["leanHard"] for r in rows) / max(1, len(rows)), 1),
            "boilerplateShare": boilerplate_share(lean_texts),
        },
        "avgShotOwnChars": avg([r["shotOwnChars"] for r in rows]),
        "budgetDrift": {
            str(beat): {
                "planned": next((r["beatBudget"] for r in rows if r["beat"] == beat), None),
                "actual": actual,
            }
            for beat, actual in sorted(by_beat.items())
        },
        "suspicious": [
            {
                "id": r["id"],
                "emptyInInterior": bool(
                    r["emptyWords"] and r["beatInterior"] and not r["characterCount"]
                ),
                "chars": r["fullChars"],
            }
            for r in rows
            if r["emptyWords"] and r["beatInterior"] and not r["characterCount"]
        ],
        "rows": rows,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
