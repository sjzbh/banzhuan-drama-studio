# -*- coding: utf-8 -*-
"""Batch-convert a character-sheet collection into packs: build → verify → prune.

Each top-level folder becomes one pack.  Originals are only deleted after the
archive's entries pass a full CRC/length check and a sampled PSNR comparison
against the PNGs, and a ledger line is written for every folder.

    python tools/pack_all.py --root "<2800 大全>" --out "G:\\板砖漫剧工坊\\vault\\packs" --prune
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pack_tool  # noqa: E402


def log(message: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="批量打包人物素材")
    parser.add_argument("--root", required=True, help="源根目录（每个一级子目录一个包）")
    parser.add_argument("--out", required=True, help="pack 输出目录（通常 vault\\packs）")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--quality", type=int, default=90)
    parser.add_argument("--psnr-sample", type=int, default=24)
    parser.add_argument("--min-psnr", type=float, default=33.0)
    parser.add_argument("--prune", action="store_true", help="校验通过后删除原图")
    parser.add_argument("--only", default="", help="只处理名字包含该子串的目录")
    parser.add_argument("--skip-existing", action="store_true")
    args = parser.parse_args(argv)

    root = Path(args.root)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    ledger_path = out / "_build.jsonl"

    folders = [path for path in sorted(root.iterdir()) if path.is_dir() and any(path.rglob("*.png"))]
    if args.only:
        folders = [path for path in folders if args.only in path.name]
    if not folders:
        log("没有找到含 PNG 的子目录")
        return 1

    log(f"共 {len(folders)} 个目录，输出到 {out}")
    summary = []
    for index, folder in enumerate(folders, start=1):
        pngs = list(folder.rglob("*.png"))
        size = sum(path.stat().st_size for path in pngs)
        log(f"── ({index}/{len(folders)}) {folder.name} · {len(pngs)} 张 / {size / 1e9:.2f} GB")
        pack_id = pack_tool.slugify(folder.name, 48)
        target = out / f"{pack_id}.zip"
        record = {
            "folder": folder.name,
            "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "sourceFiles": len(pngs),
            "sourceBytes": size,
            "pack": str(target),
        }
        try:
            if args.skip_existing and target.is_file():
                log("   已存在，跳过打包")
            else:
                pack_tool.build(folder, out, args.quality, 720, args.workers)
            report = pack_tool.verify(target, folder, args.psnr_sample)
            problems = report["missing_entry"] + report["size_mismatch"] + report["decode_fail"]
            psnr_min = report.get("psnr_min", 99.0)
            ok = not problems and psnr_min >= args.min_psnr and not report["source_missing"]
            record.update(
                {
                    "items": report["items"],
                    "packBytes": target.stat().st_size,
                    "psnrMin": psnr_min,
                    "psnrMean": report.get("psnr_mean"),
                    "problems": problems[:10],
                    "ok": ok,
                }
            )
            log(
                f"   校验 {'通过' if ok else '未通过'} · 条目 {report['items']} · "
                f"包 {target.stat().st_size / 1e9:.2f} GB · PSNR min {psnr_min} / mean {report.get('psnr_mean')}"
            )
            if not ok:
                log(f"   问题 {problems[:5] or report['source_missing'][:5]}")
            elif args.prune:
                pack_tool.prune(target, folder, assume_yes=True)
                record["pruned"] = True
            else:
                log("   --prune 未开启，保留原图")
        except Exception as exc:  # noqa: BLE001
            record["ok"] = False
            record["error"] = repr(exc)
            log(f"   失败 {exc!r}")
            traceback.print_exc()
        record["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        summary.append(record)
        with ledger_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    ok_count = sum(1 for item in summary if item.get("ok"))
    log(f"完成 {ok_count}/{len(summary)}；账本 {ledger_path}")
    for item in summary:
        flag = "OK " if item.get("ok") else "FAIL"
        log(f"  {flag} {item['folder'][:34]:<36} {item.get('sourceFiles', 0):5d} 张 → "
            f"{item.get('packBytes', 0) / 1e9:5.2f} GB  PSNR {item.get('psnrMin')}")
    return 0 if ok_count == len(summary) else 2


if __name__ == "__main__":
    raise SystemExit(main())
