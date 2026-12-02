"""判定：diffusers 的 VAE 解码在这台机器上到底能不能跑。

分别用 64 / 128 / 256 / 512 / 1024 的输出尺寸试，每一步都落盘，
这样即使卡住也能看到卡在哪一档。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

VENDOR = Path(r"G:\harness\prompt-darkroom\tools\render\vendor")
sys.path.insert(0, str(VENDOR))

LOG = Path(r"G:\harness\prompt-darkroom\tools\render\vae_probe.log")


def log(text: str) -> None:
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(text + "\n")
        handle.flush()
    print(text, flush=True)


def main() -> None:
    import torch
    from diffusers import AutoencoderKL

    LOG.write_text("", encoding="utf-8")
    log(f"torch {torch.__version__}  cuda={torch.cuda.is_available()}")

    vae_path = Path(r"G:\ComfyUI\ComfyUI\models\vae\sdxl-vae-fp16-fix.safetensors")
    t = time.time()
    vae = AutoencoderKL.from_single_file(str(vae_path), torch_dtype=torch.float16)
    vae.config.force_upcast = False
    vae.to("cuda")
    vae.eval()
    log(f"VAE 载入 {time.time() - t:.1f}s  device={next(vae.parameters()).device}")

    # 潜在尺寸 → 输出 = 8 倍
    for latent in (8, 16, 32, 64, 128):
        log(f"--- latent {latent} -> 输出 {latent * 8} ---")
        try:
            z = torch.randn(1, 4, latent, latent, device="cuda", dtype=torch.float16)
            start = time.time()
            with torch.no_grad():
                out = vae.decode(z / vae.config.scaling_factor, return_dict=False)[0]
            torch.cuda.synchronize()
            log(f"    OK  输出 {tuple(out.shape)}  用时 {time.time() - start:.2f}s")
            del out
        except torch.OutOfMemoryError as exc:
            log(f"    OOM: {str(exc)[:100]}")
        except Exception as exc:  # noqa: BLE001
            log(f"    异常: {type(exc).__name__} {str(exc)[:120]}")
        torch.cuda.empty_cache()
    log("=== 结束 ===")


if __name__ == "__main__":
    main()
