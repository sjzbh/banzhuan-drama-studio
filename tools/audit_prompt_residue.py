"""提示词遗留体检：在内存里把工坊会拼的每一处提示词都拼一遍，查「同一格有两个主人」。

只读、不花钱、不碰正式库：临时 vault + 一份合成人物卡/分镜，跑完即丢。

    python tools/audit_prompt_residue.py            # 打印报告
    python tools/audit_prompt_residue.py --strict   # 有命中就返回 1（可接 CI）

查四类东西（都是 2026-12-03 那一轮真实翻过的车）：

1. **空壳与叠标**：`画风：。`、`反向约束（画面不要出现）：。`、`。。`；
2. **标签叠两层**：`项目风格：项目风格：…`（style_bible 自己带前缀，调用方又加了一层）；
3. **反向重复 / 正反同词**：同一句里「水印」写两遍；正向要的东西又在反向被否掉；
4. **同一格两个说法**：背景、光、画幅各出现两种不同写法 —— 模型不会挑，它取中间值。

另外扫一遍项目专属词（老师/报名表/被抱走/抱起空气），它们是从上一个项目
写进通用条款的残留，任何一部新剧都会被这几句牵着走。
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402

FACE = (
    "青年，18–25 岁，男性，男性面部与身体结构，表情平静，嘴角自然不笑，正面，头部正对镜头，"
    "标准脸宽，标准脸长，下颌线柔和，脸颊自然，眉毛略粗，眉形平直，眼睛大小标准，杏眼，眼尾微长，"
    "黑色虹膜，鼻梁高挺，鼻头圆润，薄唇，裸粉色唇，自然白皮，几乎无腮红"
)
HAIR = "黑色头发，短发，空气刘海，自然披发，直发，发丝顺滑"
OUTFIT = "米白针织开衫，浅蓝衬衫，深色直筒长裤，旧帆布鞋"

SHELLS = ("：。", "；。", "。。", "，。", "、。", "：；", "；；")
DOUBLE_LABELS = ("项目风格：项目风格", "画风：画风", "反向约束（画面不要出现）：反向约束")
RESIDUE_WORDS = ("老师", "报名表", "被抱走", "抱起空气")

SLOTS: dict[str, tuple[str, ...]] = {
    "背景": (
        "干净的中性灰背景", "干净中性灰背景", "中性灰背景",
        "纯白色无缝背景", "浅灰色无缝背景", "浅米色无缝背景",
        "浅灰或奶油背景", "奶油背景", "白色背景",
    ),
    "光": (
        "柔和棚拍光", "柔和暖棚光", "柔和轮廓光", "柔和棚光",
        "柔和侧逆光", "自然窗光", "硬光",
    ),
    "画幅": ("半身像", "全身像", "七分身", "三分之四侧身"),
}


def build_cases() -> list[tuple[str, str]]:
    tmp = tempfile.TemporaryDirectory(prefix="prompt-audit-")
    config = Config(Path(tmp.name) / "vault")
    library = Library(config)
    service = EpisodeService(config, library)

    created = library.create_character(
        {
            "name": "审计用",
            "people": ["青年"],
            "tags": ["年龄:青年", "男性", "LAB性别:男", "男主"],
            "face": FACE,
            "hair": HAIR,
            "outfit": OUTFIT,
            "appearance": f"{HAIR}，{OUTFIT}，{FACE}",
            "styleKey": "semi",
        }
    )
    card = library.get_character(created["id"])
    if card is None:
        raise SystemExit("临时人物卡创建失败")

    scene = {
        "id": "s1",
        "setting": "内景·走廊·日",
        "videoPrompt": "中景，镜头缓缓推近。审计用站在窗边，回头看向门口。",
        "characters": ["审计用"],
        "dialogue": [{"speaker": "审计用", "line": "你来晚了。", "delivery": "低哑"}],
        "duration": 5,
    }
    episode = {
        "id": "epaudit1",
        "title": "审计用",
        "ratio": "16:9",
        "settings": {"styleKey": "semi"},
        "cast": [{"name": "审计用", "characterId": card.id}],
        "scenes": [scene],
        "beats": [{"id": "b1", "title": "走廊", "summary": "两人在走廊相遇。"}],
        "locations": [{"id": "L1", "name": "走廊", "description": "石墙、高窗、木地板"}],
        "props": [],
    }
    scene["beatId"] = "b1"

    cases: list[tuple[str, str]] = []

    def add(label: str, fn) -> None:
        try:
            cases.append((label, str(fn() or "")))
        except Exception as exc:  # noqa: BLE001
            cases.append((label, f"<<BUILD FAILED>> {type(exc).__name__}: {exc}"))

    for style in ("semi", "cgcine", "gag3d", "photo", "realistic", "ink"):
        add(f"人物定妆·文生图·{style}", lambda s=style: service._character_image_prompt(card, s))
        add(
            f"人物定妆·图生图·{style}",
            lambda s=style: service._character_reference_prompt(card, s, reference_count=2),
        )
    add("关键帧", lambda: service._keyframe_prompt(episode, scene, ["i0001"]))
    add(
        "关键帧·事件",
        lambda: service._keyframe_asset_prompt(episode, scene, {"event": "他推开门"}, ["i0001"]),
    )
    add(
        "场景空镜·semi",
        lambda: service._scene_asset_prompt(body="走廊", style_key="semi", episode=episode),
    )
    add(
        "场景空镜·cgcine",
        lambda: service._scene_asset_prompt(body="走廊", style_key="cgcine", episode=episode),
    )
    add("分镜·完整", lambda: service._scene_prompt(episode, scene, ["审计用"], lean=False))
    add("分镜·lean", lambda: service._scene_prompt(episode, scene, ["审计用"], lean=True))
    comedy = {**episode, "settings": {"styleKey": "gag3d", "gagEnabled": True}}
    add("分镜·开梗", lambda: service._scene_prompt(comedy, scene, ["审计用"], lean=False))
    return cases


def split_negative(prompt: str) -> tuple[str, str]:
    index = prompt.find("反向约束")
    if index < 0:
        return prompt, ""
    return prompt[:index], prompt[index:]


def terms(text: str) -> list[str]:
    return [chunk.strip(" 　。") for chunk in re.split(r"[；;，,、]", text) if chunk.strip(" 　。")]


def check(label: str, text: str) -> list[str]:
    issues: list[str] = []
    if text.startswith("<<BUILD FAILED>>"):
        return [text]
    for shell in SHELLS:
        if shell in text:
            issues.append(f"空壳/叠标点 `{shell}`×{text.count(shell)}")
    for bad in DOUBLE_LABELS:
        if bad in text:
            issues.append(f"标签叠两层：`{bad}`")
    body, negative = split_negative(text)
    if negative:
        chunks = terms(negative)
        dup = sorted({term for term in chunks if chunks.count(term) > 1})
        if dup:
            issues.append("反向重复：" + "、".join(dup[:6]))
        both = sorted({term for term in chunks if len(term) >= 3 and term in body})
        if both:
            issues.append("正反同词：" + "、".join(both[:6]))
    for slot, values in SLOTS.items():
        hits = [value for value in values if value in text]
        # 「半身像」与「全身像」同时出现才算冲突；同一族只留最长的一条
        distinct = {value for value in hits if not any(value != other and value in other for other in hits)}
        if len(distinct) > 1:
            issues.append(f"{slot}有两个说法：" + " / ".join(sorted(distinct)))
    residue = [word for word in RESIDUE_WORDS if word in text]
    if residue:
        issues.append("项目残留：" + "、".join(residue))
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description="提示词遗留体检")
    parser.add_argument("--strict", action="store_true", help="有命中时返回非零")
    args = parser.parse_args()

    cases = build_cases()
    total = 0
    for label, text in cases:
        issues = check(label, text)
        total += len(issues)
        mark = "✗" if issues else "✓"
        print(f"{mark} {label:16s} {len(text):5d} 字")
        for issue in issues:
            print(f"    - {issue}")
    print()
    print(f"共 {len(cases)} 条提示词，{total} 处命中。")
    if args.strict and total:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
