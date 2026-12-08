"""生成两张无人 clean plate：集市 / 主街，同一构图、同一光向，只去掉人群。

用法：
    python tools/gen_clean_plates.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.providers import ImageGenerationService, ProviderError  # noqa: E402
from darkroom.store import Library  # noqa: E402

COMMON = """同一场景、同一构图、同一镜头、同一光向的无人空镜。3D 国漫三渲二卡通渲染，次世代建模，木石结构 + 黄铜/铸铁的魔导工业小镇。
删除画面里所有人物：没有主角、没有路人、没有人群、没有商贩、没有报童、没有牲口与人；一个人都没有。
保留：建筑、木板摊、面包与麻袋、木箱、招牌、旗帜、价目牌、门牌、告示、路灯、黄铜管道、石板路、协会铜环塔、工业园高炉剪影；不要移动或新增摊位，不要重新构图。
牌面文字可以留空、做旧或模糊，但不要生成乱码/不可读的假字；不要字幕、水印、UI、标题。
正午西南高角度硬光，阴影向东北，暖金 / 土黄 / 旧木 / 麻布色板，浮尘与热浪。
不要赛博霓虹、玻璃幕墙、现代建筑、未来都市。"""

MARKET = COMMON + "\n这是集市长街南段：前景木板摊与面包摊，长街向北，远处协会塔尖。"
STREET = COMMON + "\n这是主街北段：从集市口向北看，石板路、两侧木石房屋，道路尽头协会铜环塔，北部偏西工业园远景。"

ITEMS = [
    ("集市", "docs/scene_集市_世界母版裁切.png", MARKET, "clean_集市_无人"),
    ("主街", "docs/scene_主街_世界母版裁切.png", STREET, "clean_主街_无人"),
]


def _copy_png(config: Config, library: Library, image: dict, out: Path) -> str:
    image_id = str(image.get("id") or "")
    asset = library.images.get(image_id)
    if asset is None:
        library.reload(force=True)
        asset = library.images.get(image_id)
    if asset is None:
        raise RuntimeError(f"图片已生成但库里找不到：{image_id}")
    src = config.images_dir / asset.file
    Image.open(src).convert("RGB").save(out, "PNG")
    return image_id


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", default="2048x1152")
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
    results = []
    for name, ref, prompt, stem in ITEMS:
        ref_path = ROOT / ref
        if not ref_path.exists():
            print(f"参考图不存在：{ref_path}", file=sys.stderr)
            return 1
        try:
            result = service.generate(
                prompt=prompt,
                prompt_id=None,
                model=model,
                size=args.size,
                watermark=False,
                reference_image_paths=[ref_path],
                extra_tags=["clean plate", "无人空镜", "ep0008", name],
                title_override=f"{name} · 无人 clean plate",
                style_key="",
            )
        except ProviderError as exc:
            print(f"{name} 生成失败：{exc.message}", file=sys.stderr)
            if exc.detail:
                print(str(exc.detail)[:800], file=sys.stderr)
            break
        images = result.get("images") or []
        if not images:
            print(f"{name} 没有返回图片", file=sys.stderr)
            break
        out = ROOT / "docs" / f"{stem}.png"
        image_id = _copy_png(config, library, images[0], out)
        item = {"name": name, "id": image_id, "copy": str(out), "reference": str(ref_path)}
        results.append(item)
        print(json.dumps(item, ensure_ascii=False, indent=2))

    (ROOT / "docs" / "clean_plates_奥斯尔洛.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0 if len(results) == len(ITEMS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
