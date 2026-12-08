"""清理 extra_styles.json 里旧的「导演调色」画风包。

0.2.0 用 `darkroom/stylepack.py` 从导演 PDF 生成过一包预设，字段在 PDF
换行处被截断，而且和新的「导演风格库」职责重叠。这个脚本只删指定 pack
的条目，其他画风不动；写盘前先备份。

用法：
    python tools/migrate_director_pack.py --vault "%LOCALAPPDATA%\\BanzhuanStudio\\vault" --dry-run
    python tools/migrate_director_pack.py --vault "%LOCALAPPDATA%\\BanzhuanStudio\\vault"
"""

from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="删除 extra_styles.json 里旧的导演调色包")
    parser.add_argument("--vault", required=True, help="数据目录（含 styles/extra_styles.json）")
    parser.add_argument("--pack", default="导演调色", help="要删除的 pack 名，默认「导演调色」")
    parser.add_argument("--dry-run", action="store_true", help="只列出将删除的条目")
    args = parser.parse_args(argv)

    path = Path(args.vault) / "styles" / "extra_styles.json"
    if not path.exists():
        print(f"没有找到 {path}")
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"读不了 {path}：{exc}")
        return 1
    presets = data.get("presets") if isinstance(data.get("presets"), list) else []
    removed = [item for item in presets if str(item.get("pack") or "") == args.pack]
    kept = [item for item in presets if str(item.get("pack") or "") != args.pack]

    print(f"总条目：{len(presets)}；将删除 pack={args.pack}：{len(removed)}；保留：{len(kept)}")
    for item in removed:
        print(f"  - {item.get('key'):34} {item.get('label')}")
    if not removed:
        return 0
    if args.dry_run:
        print("dry-run：没有写盘")
        return 0

    backup = path.with_name(path.name + f".bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, backup)
    data["presets"] = kept
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入 {path}")
    print(f"备份：{backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
