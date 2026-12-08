"""从原文自动推断世界文化基线，不改作者设定、不反问作者。

判断的是“世界文化”，不是“叙述语言”：
原文用中文写，不代表世界是中式；看音译名、政体、技术、组织、货币、建筑、服饰、食物、魔法体系。

用法：
    python tools/detect_world_culture.py --episode ep0008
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

SYSTEM = """你是改编流水线的「世界文化识别器」。只从小说原文推断世界文化基线，不反问作者、不替作者做审美选择。
注意：叙述语言是中文，不代表世界文化是中式。判断依据优先看：
- 人名/地名是音译西式、日式、中式还是现代；
- 政体/组织：君主立宪、协会、银行、公司、股票、报纸、电影、议会、宗门、官府、科举；
- 技术：魔导列车、炼金高炉、地脉塔、蒸汽、电力、飞空器、修仙法宝；
- 货币/食物/服饰/建筑/宗教/魔法体系。
如果证据混合，culture 用 mixed，confidence 降低；不确定时不要硬判。
只输出 JSON，不要 Markdown 代码块，不要解释。"""

USER = """请判断下面这部小说的世界文化基线，并给出招牌/实景文字策略。

输出 JSON：
{
  "culture": "western_fantasy_industrial | eastern_xianxia | chinese_historical | modern_urban | cyberpunk | mixed",
  "label": "一句话中文标签，例如 西幻·魔导工业革命",
  "confidence": 0.0,
  "evidence": ["原文依据 1", "原文依据 2"],
  "script": "latin_or_constructed | chinese | mixed | none",
  "architecture": "一句话建筑基线",
  "signage": {
    "policy": "画面内招牌应该用什么文字/图形；中文只进哪里",
    "examples": ["面包图形 + 两枚铜鹿币", "行会徽记", "拉丁/构造文字短牌"]
  },
  "forbidden": ["画面内中文长句", "现代黑体", "霓虹字", "..."],
  "notes": "给后续场景/招牌/道具提示词的简短锁"
}

【小说原文】
{text}
"""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", default="ep0008")
    parser.add_argument("--model", default="deepseek-chat")
    parser.add_argument("--out", default="docs/WORLD_CULTURE_奥斯尔洛.json")
    args = parser.parse_args(argv)

    config = Config()
    episode_path = config.episodes_dir / f"{args.episode}.json"
    if not episode_path.exists():
        print(f"找不到 {episode_path}", file=sys.stderr)
        return 1
    episode = json.loads(episode_path.read_text(encoding="utf-8"))
    text = str(episode.get("chapter") or "").strip()
    if not text:
        print("没有 chapter 原文", file=sys.stderr)
        return 1

    client = DeepSeekClient(config)
    result = client.chat_json(
        [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": USER.replace("{text}", text)},
        ],
        model=args.model,
        temperature=0.1,
        max_tokens=4000,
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
