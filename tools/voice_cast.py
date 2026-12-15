# -*- coding: utf-8 -*-
"""角色试音：给一个人物生成几版候选音色，选中后写进 cast 当参考音色。

    python tools/voice_cast.py --id ep0008 --character 莉娜            # 生成候选
    python tools/voice_cast.py --id ep0008 --character 莉娜 --use 2    # 第 2 版定为该角色音色

之后 synthesize_dialogue 会自动用这个参考音色，保证同一角色每句都是同一个声音。
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PROJECT = Path(r"<workspace>\prompt-darkroom")
VAULT = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault")
sys.path.insert(0, str(PROJECT))

from darkroom import speech  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.seed_audio import SeedAudioClient  # noqa: E402
from darkroom.store import Library  # noqa: E402

YUAN_PER_SECOND = 1.0 / 60.0

# 第一轮：往「贫、瘦、嘴硬」走，结果听起来偏撒娇/偏软 → 换成尖锐强势再试
CANDIDATES_SOFT = [
    ("01-清亮略沙", "十七八岁少女，清亮但略带沙哑，语速偏快，带一点笑意，不甜不奶"),
    ("02-偏低冷冽", "十七八岁少女，音色偏低、偏冷，带一点欠揍的机灵劲，语速快，句尾利落"),
    ("03-市中气足", "年轻女声，像街边吵架那样中气足、语速快、咬字清楚，不播音腔"),
    ("04-虚而带劲", "十七八岁少女，声音略干、有点虚，但一开口就有劲、带挑衅，句尾不拖"),
]

# 第二轮：尖锐 + 强势。莉娜是当街顶嘴、寸步不让，不是撒娇
CANDIDATES_SHARP = [
    ("01-尖而脆", "十七八岁少女，声音偏尖、偏亮、脆，语速快，咬字狠，句尾往上挑，气势足，一点不软"),
    ("02-不耐烦", "年轻女声，音高偏高、略带金属感，语气不耐烦、命令式，像被人挡了路，语速快"),
    ("03-市井泼辣", "年轻女声，市井泼辣，嗓门亮、音色尖，吵架不让人的劲儿，咬字重，不甜"),
    ("04-冷硬顶回去", "十七八岁少女，声音尖中带冷，句子短促、句尾砸下来，很有攻击性，不带笑意"),
]

# 第三轮：要"凶得起来"。之前偏尖偏软，是因为音色太薄、太亮；
# 凶的关键是：中低音、厚度、砂砾感、压着嗓子、句尾往下砸。
CANDIDATES_FIERCE = [
    ("01-中低有厚度", "十七八岁少女，音区偏低、有胸腔厚度，声音带一点砂砾感，压着嗓子发狠，不甜不飘"),
    ("02-硬带鼻音", "年轻女声，音色偏硬、略带回鼻音，语气冲、带攻击性，像刚被人惹到，语速快"),
    ("03-咬牙往下砸", "十七八岁少女，沙哑偏干，说话像咬着牙，句尾往下砸，不往上飘，很有压迫感"),
    ("04-厚而亮", "年轻女声，声音厚而亮、带一点破音的狠劲，市井气，吵架时嗓门压过对方，不撒娇"),
]

PRESETS = {
    "soft": CANDIDATES_SOFT,
    "sharp": CANDIDATES_SHARP,
    "fierce": CANDIDATES_FIERCE,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", default="ep0008")
    parser.add_argument("--character", default="莉娜")
    parser.add_argument("--use", type=int, default=0)
    parser.add_argument("--preset", default="soft", choices=sorted(PRESETS))
    parser.add_argument("--set-audio", default="")
    parser.add_argument("--text", default="两个？价格一模一样，却比隔壁镇子的小了一圈！")
    parser.add_argument("--rate", type=float, default=1.15)
    args = parser.parse_args()

    config = Config(VAULT)
    service = EpisodeService(config, Library(config))
    episode = service.get(args.id)
    cast = next(
        (item for item in (episode.get("cast") or []) if item.get("name") == args.character),
        None,
    )
    if cast is None:
        print(f"cast 里没有「{args.character}」")
        return 2

    out_dir = VAULT / "voices" / "cast" / args.character
    out_dir.mkdir(parents=True, exist_ok=True)

    presets = PRESETS[args.preset]
    if args.use or args.set_audio:
        if args.set_audio:
            source = Path(args.set_audio)
        else:
            prefix = "candidate" if args.preset == "soft" else f"{args.preset}"
            source = out_dir / f"{prefix}-{args.use:02d}.wav"
        if not source.exists():
            print(f"找不到音频：{source}")
            return 2
        target = out_dir / "ref.wav"
        shutil.copy2(source, target)
        with service.lock:
            fresh = service._load(args.id)
            member = next(
                (item for item in (fresh.get("cast") or []) if item.get("name") == args.character),
                None,
            )
            hint = ""
            if args.use and 0 < args.use <= len(presets):
                hint = presets[args.use - 1][1]
            member["voice"] = {
                "engine": "seed-audio",
                "refAudio": str(target.relative_to(config.vault_dir)).replace("\\", "/"),
                "hint": hint,
                "preset": args.preset if args.use else "custom",
                "model": "doubao-seed-audio-1-5-261128",
            }
            fresh["updated"] = fresh.get("updated")  # 保持时间戳改动由 _save 负责
            service._save(fresh)
        print(f"已把 candidate-{args.use:02d} 设为「{args.character}」的参考音色：{target}")
        return 0

    client = SeedAudioClient(config)
    total_seconds = 0.0
    prefix = "candidate" if args.preset == "soft" else args.preset
    for index, (name, hint) in enumerate(presets, start=1):
        target = out_dir / f"{prefix}-{index:02d}.wav"
        try:
            client.generate(
                args.text,
                target,
                speech_rate=service._speech_rate_for(args.rate),
                voice_hint=hint,
            )
        except Exception as exc:
            print(f"[{name}] 失败：{type(exc).__name__}: {exc}")
            continue
        seconds = service._wav_seconds(target)
        total_seconds += seconds
        print(f"[{index}] {name}  {seconds:.2f}s  {hint}")
        print(f"    {target}")
    print(f"\n合计约 ¥{total_seconds * YUAN_PER_SECOND:.2f}")
    print("听完用 --use N 把第 N 版定成这个角色的音色。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
