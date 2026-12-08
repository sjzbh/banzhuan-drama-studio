"""生成奥斯尔洛世界母版（1 张 4K），并复制到 docs/ 便于查看。

用法：
    python tools/gen_world_master.py
    python tools/gen_world_master.py --size 2048x1152   # 省钱试跑
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.providers import ImageGenerationService, ProviderError  # noqa: E402
from darkroom.store import Library  # noqa: E402

PROMPT = """3D 国漫三渲二卡通渲染，次世代建模，木石结构 + 黄铜/铸铁的魔导工业小镇。
3/4 高机位广角俯视，画面是一条连续的南北向长街：前景南段是集市长街，木板摊、麻袋、人群、牲口挤在暖金硬光里，面包摊在长街左侧；中景石板主街向北延伸，两侧鳞次栉比的木石房屋与黄铜铸铁细节；远景道路尽头是魔女协会的铜环塔，石质塔身、铜环反光；北部偏西有工业园区的圆柱形炼金高炉和环形地脉塔剪影，天空偶有彩色魔力辉光。
正午，太阳在西南、高角度，暖金强光，阴影向东北，空气中有浮尘与热浪；暖金 / 土黄 / 旧木 / 麻布色板，低饱和但高光温暖。
人物只作为远景/中景的市井点缀，不出现主角正脸；画面内不要字幕、文字、水印、UI。
不要赛博霓虹、不要玻璃幕墙、不要未来都市、不要现代建筑、不要换建筑风格。"""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", default="4096x2304")
    parser.add_argument("--model", default="")
    args = parser.parse_args(argv)

    config = Config()
    library = Library(config)
    settings = config.load_settings()
    model = args.model or str(settings.get("image_model") or "")
    if not model:
        print("没有配置 image_model", file=sys.stderr)
        return 1

    service = ImageGenerationService(library, config)
    try:
        result = service.generate(
            prompt=PROMPT,
            prompt_id=None,
            model=model,
            size=args.size,
            watermark=False,
            extra_tags=["世界母版", "ep0008", "奥斯尔洛", "布局裁切"],
            title_override="奥斯尔洛 · 世界母版",
            style_key="",
        )
    except ProviderError as exc:
        print(f"生成失败：{exc.message}", file=sys.stderr)
        if exc.detail:
            print(str(exc.detail)[:800], file=sys.stderr)
        return 1

    images = result.get("images") or []
    if not images:
        print("没有返回图片", file=sys.stderr)
        return 1
    image = images[0]
    image_id = str(image.get("id") or "")
    asset = library.images.get(image_id)
    if asset is None:
        library.reload(force=True)
        asset = library.images.get(image_id)
    if asset is None:
        print(f"图片已生成但库里找不到：{image_id}", file=sys.stderr)
        return 1
    src = config.images_dir / asset.file
    out = ROOT / "docs" / "world_master_奥斯尔洛.png"
    shutil.copy2(src, out)
    payload = {
        "id": image_id,
        "file": str(src),
        "copy": str(out),
        "prompt": PROMPT,
        "model": result.get("model"),
        "provider": result.get("provider"),
        "size": args.size,
    }
    (ROOT / "docs" / "world_master_奥斯尔洛.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
