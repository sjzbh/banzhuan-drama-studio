"""把世界母版/两张场景卡登记成 scene 资产，并回填 ep0008 的地点链接。

用法：
    python tools/register_world_assets.py --episode ep0008
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.assets import AssetService  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.utils import atomic_write_json  # noqa: E402

ASSETS = [
    {
        "key": "master",
        "name": "奥斯尔洛·世界母版",
        "summary": "3/4 高机位广角：集市南段→主街北段→协会铜环塔；北部偏西工业园；正午西南硬光。",
        "params": {"地点": "奥斯尔洛", "时间": "正午", "光线": "西南高角度硬光，阴影东北", "机位": "3/4 高机位广角"},
        "prompt": "世界母版：同一条长街的集市南段、主街北段、协会铜环塔、北部偏西工业园；暖金/土黄/旧木/麻布，木石+黄铜。",
        "tags": ["世界母版", "ep0008", "奥斯尔洛", "布局裁切"],
        "imageId": "i0334",
    },
    {
        "key": "market",
        "name": "奥斯尔洛集市街",
        "summary": "集市南段：木板摊、面包摊、人群、麻袋；长街向北，远处协会塔尖。",
        "params": {"地点": "奥斯尔洛集市街", "时间": "正午", "光线": "西南高角度硬光", "机位": "长街南段略高处"},
        "prompt": "集市长街南段，3D 国漫三渲二，木石+黄铜，暖金硬光，面包摊/木板摊/人群，远处协会塔尖。",
        "tags": ["场景卡", "世界母版裁切", "ep0008", "奥斯尔洛集市街"],
        "imageId": "i0335",
    },
    {
        "key": "street",
        "name": "奥斯尔洛主街",
        "summary": "主街北段：石板路向北，两侧木石房屋；道路尽头协会铜环塔，北部偏西工业园远景。",
        "params": {"地点": "奥斯尔洛主街", "时间": "正午", "光线": "西南高角度硬光", "机位": "集市口向北"},
        "prompt": "主街北段，石板路向北，木石房屋+黄铜管道，道路尽头协会铜环塔，北部偏西工业园远景。",
        "tags": ["场景卡", "世界母版裁切", "ep0008", "奥斯尔洛主街"],
        "imageId": "i0336",
    },
]


def _find_existing(service: AssetService, item: dict) -> dict | None:
    for asset in service.list("scene"):
        if str(asset.get("name") or "") != item["name"]:
            continue
        tags = [str(tag) for tag in (asset.get("tags") or [])]
        if "ep0008" in tags:
            return asset
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", default="ep0008")
    args = parser.parse_args(argv)

    config = Config()
    service = AssetService(config)
    codes: dict[str, str] = {}
    for item in ASSETS:
        existing = _find_existing(service, item)
        payload = {
            "category": "scene",
            "name": item["name"],
            "summary": item["summary"],
            "params": item["params"],
            "prompt": item["prompt"],
            "tags": item["tags"],
            "imageIds": [item["imageId"]],
        }
        if existing:
            asset = service.update(existing["id"], payload)
        else:
            asset = service.create(payload)
        codes[item["key"]] = str(asset["id"])
        print(f"{item['key']}: {asset['id']} {asset['name']} imageIds={asset.get('imageIds')}")

    # 回填 episode 的地点链接（直接改文件，先备份；重启后生效）
    episode_path = config.episodes_dir / f"{args.episode}.json"
    if not episode_path.exists():
        print(f"找不到 {episode_path}", file=sys.stderr)
        return 1
    backup = episode_path.with_name(episode_path.name + f".bak-world-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(episode_path, backup)
    episode = json.loads(episode_path.read_text(encoding="utf-8"))
    by_name = {str(loc.get("name") or ""): loc for loc in (episode.get("locations") or [])}
    links = {
        "奥斯尔洛集市街": (codes["market"], "i0335"),
        "奥斯尔洛主街": (codes["street"], "i0336"),
    }
    changed = []
    for name, (asset_id, image_id) in links.items():
        location = by_name.get(name)
        if not location:
            print(f"地点不存在：{name}", file=sys.stderr)
            continue
        location["assetId"] = asset_id
        location["imageIds"] = [image_id]
        location["imageId"] = image_id
        location["reuse"] = True
        changed.append(name)
    atomic_write_json(episode_path, episode)
    print("linked:", changed)
    print("backup:", backup)
    print("restart the app to see thumbnails/keyframes use these scene cards.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
