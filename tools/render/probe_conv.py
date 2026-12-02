"""最小复现：单独跑一个 conv2d，看 MIOpen 到底卡在哪。

背景：p0_split.py 在 ControlNet 的 conv_in（4→320, 3×3, 128² 输入）上
       卡了约 8 分钟 CPU，最后抛 RuntimeError: miopenStatusInternalError。

用法：
    python probe_conv.py                          # fp16, 4→320, 128², 3 次
    python probe_conv.py --dtype fp32
    python probe_conv.py --db G:\\...\\miopen_db   # 指定 MIOpen user db
    python probe_conv.py --find FAST              # 强制启发式
    python probe_conv.py --log 3                  # MIOpen 日志级别
    python probe_conv.py --shape 1,4,128,128 --out 320
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "vendor"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dtype", choices=["fp16", "fp32"], default="fp16")
    ap.add_argument("--shape", default="1,4,128,128")
    ap.add_argument("--out", type=int, default=320)
    ap.add_argument("--kernel", type=int, default=3)
    ap.add_argument("--iters", type=int, default=3)
    ap.add_argument("--find", default="")
    ap.add_argument("--db", default="")
    ap.add_argument("--log", default="")
    ap.add_argument("--channels-last", action="store_true")
    args = ap.parse_args()

    if args.find:
        os.environ["MIOPEN_FIND_MODE"] = args.find
    if args.db:
        os.environ["MIOPEN_USER_DB_PATH"] = args.db
    if args.log:
        os.environ["MIOPEN_LOG_LEVEL"] = args.log

    import torch

    shape = [int(x) for x in args.shape.split(",")]
    dtype = torch.float16 if args.dtype == "fp16" else torch.float32
    pad = args.kernel // 2
    print(
        f"=== conv2d x{shape} w[{args.out},{shape[1]},{args.kernel},{args.kernel}] "
        f"dtype={args.dtype} find={args.find or '(默认)'} db={args.db or '(默认)'} "
        f"log={args.log or '-'} cl={args.channels_last} ===",
        flush=True,
    )
    torch.cuda.init()
    free, total = torch.cuda.mem_get_info()
    print(f"vram 空闲 {free / 2**30:.2f}/{total / 2**30:.2f} GB", flush=True)

    dev = "cuda"
    cargo = {"device": dev, "dtype": dtype}
    x = torch.randn(*shape, **cargo)
    w = torch.randn(args.out, shape[1], args.kernel, args.kernel, **cargo) * 0.05
    b = torch.randn(args.out, **cargo) * 0.05
    if args.channels_last:
        x, w = x.to(memory_format=torch.channels_last), w.to(memory_format=torch.channels_last)

    torch.cuda.synchronize()
    for i in range(args.iters):
        t0 = time.perf_counter()
        try:
            y = torch.nn.functional.conv2d(x, w, b, padding=pad)
            torch.cuda.synchronize()
            print(f"  第{i + 1}次 OK {time.perf_counter() - t0:8.2f}s  和 {float(y.float().sum()):.2f}", flush=True)
            del y
        except Exception as exc:  # noqa: BLE001
            print(f"  第{i + 1}次 失败 {time.perf_counter() - t0:8.2f}s  {type(exc).__name__}: {exc}", flush=True)
            break
    free, total = torch.cuda.mem_get_info()
    print(f"vram 空闲 {free / 2**30:.2f}/{total / 2**30:.2f} GB", flush=True)


if __name__ == "__main__":
    main()
