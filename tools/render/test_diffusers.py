"""不依赖 ComfyUI 的最小推理验证：diffusers + SDXL + ControlNet。

只用三样东西：
    - 底模（sd_xl_base / Juggernaut 这类单文件 checkpoint）
    - ControlNet（openpose，单文件 safetensors）
    - 一张骨架图

跑通就说明工坊可以自己有出图能力，不用再起 ComfyUI。
"""
from __future__ import annotations

import os
# 必须在 import torch 之前设置：MIOpen 在 AMD 上默认会挑到很慢的卷积算法，
# decode 一步能从 0.5 秒变成 90 秒。FAST 走启发式，不调优、不卡启动。
os.environ.setdefault("MIOPEN_FIND_MODE", "FAST")
os.environ.setdefault("MIOPEN_USER_DB_PATH", r"G:\harness\prompt-darkroom\tools\render\miopen_db")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

import sys
import time
from pathlib import Path

VENDOR = Path(r"G:\harness\prompt-darkroom\tools\render\vendor")
sys.path.insert(0, str(VENDOR))

import torch  # noqa: E402
from diffusers import AutoencoderKL, ControlNetModel, StableDiffusionXLControlNetPipeline  # noqa: E402
from PIL import Image  # noqa: E402

CKPT = Path(r"G:\ComfyUI\ComfyUI\models\checkpoints\Juggernaut-XL_v9.safetensors")
CONTROLNET = Path(r"G:\ComfyUI\ComfyUI\models\controlnet\controlnet-openpose-sdxl.safetensors")
VAE = Path(r"G:\ComfyUI\ComfyUI\models\vae\sdxl-vae-fp16-fix.safetensors")
POSE = Path(r"G:\harness\prompt-darkroom\tools\render\test_pose.png")
OUT = Path(r"G:\harness\prompt-darkroom\tools\render\test_out.png")

PROMPT = (
    "a teenaged boy in a torn coarse hemp robe standing on mossy stone steps, "
    "harsh midday sun, ancient chinese mountain sect, xianxia, cinematic lighting, "
    "highly detailed, full body"
)
NEGATIVE = "lowres, blurry, bad anatomy, bad hands, extra limbs, watermark, text, cropped"


def main() -> None:
    if not POSE.exists():
        # 没有骨架就用白底黑线占位，只验证管线通不通
        Image.new("RGB", (1024, 1024), (0, 0, 0)).save(POSE)
        print(f"没找到骨架图，用空白图代替：{POSE}")

    print("加载 ControlNet …", flush=True)
    started = time.time()
    controlnet = ControlNetModel.from_single_file(
        str(CONTROLNET), torch_dtype=torch.float16
    )

    print("加载底模 …", flush=True)
    # 官方 SDXL VAE 在 fp16 下出 NaN，diffusers 因此强制 fp32 上采样；
    # ROCm 上那条路径慢到不可用。换成 fp16 安全版 VAE 就能全程 fp16。
    vae = AutoencoderKL.from_single_file(str(VAE), torch_dtype=torch.float16)
    pipe = StableDiffusionXLControlNetPipeline.from_single_file(
        str(CKPT),
        controlnet=controlnet,
        vae=vae,
        torch_dtype=torch.float16,
        use_safetensors=True,
    )
    print(f"  装载耗时 {time.time() - started:.0f}s", flush=True)

    pipe.set_progress_bar_config(disable=False)
    # SDXL 的 VAE 解码 1024² 一次要 9 GB，必须分块，否则必爆。
    pipe.vae.config.force_upcast = False
    try:
        pipe.to("cuda")
        print("  全部常驻显存（不开 offload）", flush=True)
    except (RuntimeError, torch.OutOfMemoryError):
        print("  显存不够，退回 cpu offload（会慢 3 倍）", flush=True)
        pipe.enable_model_cpu_offload()

    pose = Image.open(POSE).convert("RGB").resize((1024, 1024))
    print("开始出图 …", flush=True)
    gen_started = time.time()
    image = pipe(
        prompt=PROMPT,
        negative_prompt=NEGATIVE,
        image=pose,
        num_inference_steps=28,
        guidance_scale=5.5,
        controlnet_conditioning_scale=1.0,
        width=1024,
        height=1024,
    ).images[0]
    print(f"  出图耗时 {time.time() - gen_started:.0f}s", flush=True)
    image.save(OUT)
    print(f"已保存 {OUT}", flush=True)
    if torch.cuda.is_available():
        print(
            f"显存峰值 {torch.cuda.max_memory_allocated() / 1024**3:.2f} GB",
            flush=True,
        )


if __name__ == "__main__":
    main()





