"""用世界母版裁切 + 参考，生成集市/主街两张场景卡（各 1 张 2K）。

用法：
    python tools/gen_world_scenes.py
    python tools/gen_world_scenes.py --master docs/world_master_奥斯尔洛.png
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.providers import ImageGenerationService, ProviderError  # noqa: E402
from darkroom.store import Library  # noqa: E402

MARKET_PROMPT = """同一座魔导工业小镇的集市长街南段，3D 国漫三渲二卡通渲染，次世代建模，木石结构 + 黄铜/铸铁细节。
视点站在长街南段略高处，向北平视/微俯：前景是木板摊与面包摊，麻袋、木箱、硬面包、人群与牲口挤在暖金强光里；中景长街向北延伸，两侧木石房屋；远景能看到协会铜环塔的塔尖和一点工业园高炉剪影。
正午西南高角度硬光，阴影向东北，暖金 / 土黄 / 旧木 / 麻布色板，空气中有浮尘与热浪。
人物只作为市井背景，不出现主角正脸；不要字幕、文字、水印、UI；不要赛博霓虹、玻璃幕墙、现代建筑、未来都市。"""

STREET_PROMPT = """同一座魔导工业小镇的主街北段，从集市口向北看，3D 国漫三渲二卡通渲染，次世代建模，木石结构 + 黄铜/铸铁细节。
石板主街向北延伸，两侧鳞次栉比的木石房屋与黄铜管道；道路尽头是魔女协会的铜环塔，石质塔身、铜环反光；北部偏西有工业园高炉与地脉塔的远景剪影，天空偶有彩色魔力辉光。
正午西南高角度硬光，阴影向东北，暖金 / 土黄 / 旧木 / 麻布色板，浮尘与热浪。
人物只作为市井背景，不出现主角正脸；不要字幕、文字、水印、UI；不要赛博霓虹、玻璃幕墙、现代建筑、未来都市。"""

# (x1, y1, x2, y2) in the 3840x2160 master
CROPS = {
    "集市": (0, 1008, 2048, 2160),
    "主街": (1000, 100, 3048, 1252),
}


def _save_copy(config: Config, library: Library, image: dict, out_path: Path) -> str:
    image_id = str(image.get("id") or "")
    asset = library.images.get(image_id)
    if asset is None:
        library.reload(force=True)
        asset = library.images.get(image_id)
    if asset is None:
        raise RuntimeError(f"图片已生成但库里找不到：{image_id}")
    src = config.images_dir / asset.file
    shutil.copy2(src, out_path)
    return image_id


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--master", default="docs/world_master_奥斯尔洛.png")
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

    master_path = Path(args.master)
    if not master_path.is_absolute():
        master_path = ROOT / master_path
    if not master_path.exists():
        print(f"母版不存在：{master_path}", file=sys.stderr)
        return 1
    master = Image.open(master_path).convert("RGB")
    print("master:", master.size)

    refs_dir = ROOT / "docs" / "refs"
    refs_dir.mkdir(parents=True, exist_ok=True)
    crops = {}
    for name, box in CROPS.items():
        crop = master.crop(box)
        path = refs_dir / f"ref_{name}_母版裁切.png"
        crop.save(path)
        crops[name] = path
        print("crop:", name, crop.size, path)

    service = ImageGenerationService(library, config)
    jobs = [
        ("集市", MARKET_PROMPT, crops["集市"]),
        ("主街", STREET_PROMPT, crops["主街"]),
    ]
    results = []
    for name, prompt, crop_path in jobs:
        try:
            result = service.generate(
                prompt=prompt,
                prompt_id=None,
                model=model,
                size=args.size,
                watermark=False,
                reference_image_paths=[master_path, crop_path],
                extra_tags=["场景卡", "世界母版裁切", "ep0008", name],
                title_override=f"{name} · 世界母版裁切",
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
        out = ROOT / "docs" / f"scene_{name}_世界母版裁切.png"
        image_id = _save_copy(config, library, images[0], out)
        item = {
            "name": name,
            "id": image_id,
            "copy": str(out),
            "references": [str(master_path), str(crop_path)],
            "model": result.get("model"),
            "provider": result.get("provider"),
        }
        results.append(item)
        print(json.dumps(item, ensure_ascii=False, indent=2))

    (ROOT / "docs" / "world_scenes_奥斯尔洛.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0 if len(results) == len(jobs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
