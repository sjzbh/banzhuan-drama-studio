"""把 pipeline 内部各段单独计时，找出那 480 秒到底花在哪。

怀疑对象：encode_prompt（两个 CLIP 编码器）。如果是它，就可以预计算缓存，
每次出图复用，不必重复付这个代价。
"""
from __future__ import annotations

import os

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

import sys
import time
from pathlib import Path

sys.path.insert(0, r"G:\harness\prompt-darkroom\tools\render\vendor")

LOG = Path(r"G:\harness\prompt-darkroom\tools\render\timing.log")
_T0 = time.time()


def log(text: str) -> None:
    line = f"[{time.time() - _T0:6.1f}s] {text}"
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    print(line, flush=True)


def main() -> None:
    LOG.write_text("", encoding="utf-8")
    import torch
    from diffusers import ControlNetModel, StableDiffusionXLControlNetPipeline
    from PIL import Image

    log("import 完成")
    cn = ControlNetModel.from_single_file(
        r"G:\ComfyUI\ComfyUI\models\controlnet\controlnet-openpose-sdxl.safetensors",
        torch_dtype=torch.float16,
    )
    pipe = StableDiffusionXLControlNetPipeline.from_single_file(
        r"G:\ComfyUI\ComfyUI\models\checkpoints\Juggernaut-XL_v9.safetensors",
        controlnet=cn,
        torch_dtype=torch.float16,
        use_safetensors=True,
    )
    t = time.time()
    pipe.to("cuda")
    log(f"上卡 {time.time() - t:.1f}s")

    prompt = "a boy in hemp robe on mossy stone steps, xianxia, cinematic, full body"
    negative = "lowres, blurry"

    for round_index in range(2):
        t = time.time()
        embeds, negative_embeds, pooled, negative_pooled = pipe.encode_prompt(
            prompt=prompt,
            negative_prompt=negative,
            device="cuda",
            num_images_per_prompt=1,
            do_classifier_free_guidance=True,
        )
        torch.cuda.synchronize()
        log(f"第{round_index + 1}轮 encode_prompt {time.time() - t:.1f}s")

    pose = Image.open(r"G:\harness\prompt-darkroom\tools\render\test_pose.png").convert("RGB").resize((1024, 1024))
    for round_index in range(2):
        t = time.time()
        latents = pipe(
            prompt=prompt,
            negative_prompt=negative,
            image=pose,
            num_inference_steps=28,
            guidance_scale=5.5,
            controlnet_conditioning_scale=1.0,
            width=1024,
            height=1024,
            output_type="latent",
        ).images
        torch.cuda.synchronize()
        log(f"第{round_index + 1}轮 完整 pipe() {time.time() - t:.1f}s")
    log("=== 结束 ===")


if __name__ == "__main__":
    main()
