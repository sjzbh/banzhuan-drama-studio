"""用文本模型审核「世界布局图/母版裁切方案」和原文是否冲突。

用法：
    python tools/audit_layout_against_text.py --episode ep0008 \
        --layout docs/layout_奥斯尔洛_集市到主街.json

    # 只看 prompt，不调用模型
    python tools/audit_layout_against_text.py --episode ep0008 --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.providers import DeepSeekClient  # noqa: E402

PLAN = """布局方案（待审）：
- 俯视图：同一条南北向长街。南段是集市（SCN-0001），北段是主街（SCN-0002），北端道路尽头是魔女协会塔；不再画独立广场。
- 集市摊位沿长街两侧排列；面包摊在长街左侧中段；报童是流动叫卖，不设固定报摊。
- 西北/北部偏西画工业园区（高炉/地脉塔/彩色辉光），只做远景剪影；原文只写“小镇北部”，此处为北部偏西。
- 太阳定在西南、高度角约 55°，阴影向东北；原文未写方位，属于设计值。
- 主街右侧留魔导步行机通道（虚线），对应原文“魔导步行机从她身边走过”。
- 世界母版：3/4 高机位广角，前景集市、中景主街、远景协会塔。
- 场景卡：集市卡裁母版前景，主街卡裁母版中景/背景；不独立文生图。
- 协会塔的“铜环塔”造型、木石+黄铜建筑细节都是设计假设；城镇边界用两道示意线，不画具体城门。
"""

AUDIT_PROMPT = """你是改编统筹，负责审核「场景布局」是否与小说原文冲突。

只审地理/空间/光向/建筑/地标/动线；不评价文笔，不扩写剧情。
重要原则：原文没写 ≠ 不能有。漫剧要补全世界观，默认按“合理”补全；只有和原文明确矛盾才算冲突。
原文没写的地方请归入 assumptions（补全项），并判断补得是否合理，而不是要求删掉。

请把问题分成三类：
1. conflicts：布局和原文明确矛盾（给出原文依据）。
2. assumptions：原文没写、属于合理补全或设计假设（说明为什么是补全，建议保留/标注/需作者确认）。
3. ok：原文支持、可以保留的设定。

重点检查：
- 原文的集市是“长街”还是“广场”？现在布局改成“同一长街的南段”，还有没有冲突？
- 主街和集市是同一段长街延续，还是两个分开的空间？现在是一条连续长街，还有没有分界问题？
- 工业园区原文说“小镇北部”，布局画“北部偏西”是否仍冲突，还是应标为假设？
- 魔女协会原文只说“道路尽头”，布局画成“铜环塔”是否属于假设？
- 太阳方向、阴影方向原文有没有写？
- 报童：现在是流动叫卖，是否与原文一致？
- 城镇边界/城门：原文有没有写？
- 面包摊位置、集市摊位布局：原文有没有写？
- 魔导步行机：原文出现在哪里？现在主街右侧留了虚线通道，是否够？

只输出 JSON，不要 Markdown 代码块，不要解释：
{
  "conflicts": [{"severity": "high|medium|low", "原文依据": "...", "布局问题": "...", "建议": "..."}],
  "assumptions": [{"item": "...", "为什么是假设": "...", "建议": "保留|标注|需作者确认"}],
  "ok": ["..."]
}
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", default="ep0008")
    parser.add_argument("--layout", default="docs/layout_奥斯尔洛_集市到主街.json")
    parser.add_argument("--model", default="deepseek-chat")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", default="docs/LAYOUT_AUDIT_奥斯尔洛.json")
    args = parser.parse_args(argv)

    config = Config()
    episode_path = config.episodes_dir / f"{args.episode}.json"
    if not episode_path.exists():
        print(f"找不到 {episode_path}", file=sys.stderr)
        return 1
    episode = json.loads(episode_path.read_text(encoding="utf-8"))
    text = str(episode.get("chapter") or "").strip()
    if not text:
        print("这集没有 chapter 原文", file=sys.stderr)
        return 1

    layout_path = Path(args.layout)
    if not layout_path.is_absolute():
        layout_path = ROOT / layout_path
    layout = json.loads(layout_path.read_text(encoding="utf-8"))

    user = (
        f"【小说原文】\n{text}\n\n"
        f"【布局规格 JSON】\n{json.dumps(layout, ensure_ascii=False, indent=2)}\n\n"
        f"{PLAN}\n"
        "请按要求输出审核 JSON。"
    )
    if args.dry_run:
        print(AUDIT_PROMPT)
        print("\n--- user ---\n")
        print(user[:6000])
        return 0

    client = DeepSeekClient(config)
    result = client.chat_json(
        [
            {"role": "system", "content": AUDIT_PROMPT},
            {"role": "user", "content": user},
        ],
        model=args.model,
        temperature=0.1,
        max_tokens=6000,
    )
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written: {out_path}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
