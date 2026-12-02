"""两进程架构：采样器一个进程，解码器另一个进程。

为什么要拆：
    单进程里 VRAM 一旦被榨到 0 字节，连 torch.cuda.empty_cache() 都会死锁
    （ROCm 驱动层）。把两件事分到两个进程后，各自只装自己需要的模型：
        sampler: UNet + ControlNet + 文本编码器   ~8 GB
        decoder: VAE                              ~0.3 GB
    两者加起来仍在 12 GB 内，而且互不干扰。

    latent 只有 128×128×4 个 fp16，128 KB，进程间用文件传递几乎无成本。

用法：
    python two_process.py            # 完整跑一遍
    python two_process.py --sampler  # 只当采样器
    python two_process.py --decoder  # 只当解码器
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ.setdefault("MIOPEN_FIND_MODE", "FAST")
os.environ.setdefault("MIOPEN_USER_DB_PATH", str(HERE / "miopen_db"))
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
sys.path.insert(0, str(HERE / "vendor"))

CKPT = r"G:\ComfyUI\ComfyUI\models\checkpoints\Juggernaut-XL_v9.safetensors"
CONTROLNET = r"G:\ComfyUI\ComfyUI\models\controlnet\controlnet-openpose-sdxl.safetensors"
VAE_PATH = r"G:\ComfyUI\ComfyUI\models\vae\sdxl-vae-fp16-fix.safetensors"
POSE = HERE / "test_pose.png"
LATENT = HERE / "latent.pt"
OUT = HERE / "test_out_final.png"
PY = r"G:\ComfyUI\python_embeded\python.exe"

PROMPT = (
    "a teenaged boy in a torn coarse hemp robe standing on mossy stone steps, "
    "harsh midday sun, ancient chinese mountain sect, xianxia, cinematic lighting, "
    "highly detailed, full body"
)
NEGATIVE = "lowres, blurry, bad anatomy, bad hands, extra limbs, watermark, text, cropped"


def sample() -> None:
    import torch
    from diffusers import ControlNetModel, StableDiffusionXLControlNetPipeline
    from PIL import Image

    started = time.time()
    controlnet = ControlNetModel.from_single_file(CONTROLNET, torch_dtype=torch.float16)
    pipe = StableDiffusionXLControlNetPipeline.from_single_file(
        CKPT, controlnet=controlnet, torch_dtype=torch.float16, use_safetensors=True
    )
    pipe.to("cuda")
    print(f"[sampler] 装载 {time.time() - started:.1f}s", flush=True)

    pose = Image.open(POSE).convert("RGB").resize((1024, 1024))
    started = time.time()
    latents = pipe(
        prompt=PROMPT,
        negative_prompt=NEGATIVE,
        image=pose,
        num_inference_steps=28,
        guidance_scale=5.5,
        controlnet_conditioning_scale=1.0,
        width=1024,
        height=1024,
        output_type="latent",
    ).images
    torch.cuda.synchronize()
    torch.save(latents.cpu(), LATENT)
    print(f"[sampler] 采样 {time.time() - started:.1f}s -> {LATENT.name}", flush=True)


def decode() -> None:
    import torch
    from diffusers import AutoencoderKL
    from PIL import Image

    started = time.time()
    vae = AutoencoderKL.from_single_file(VAE_PATH, torch_dtype=torch.float16).to("cuda")
    vae.config.force_upcast = False
    vae.eval()
    print(f"[decoder] VAE 装载 {time.time() - started:.1f}s", flush=True)

    latents = torch.load(LATENT, map_location="cuda").to(torch.float16)
    started = time.time()
    with torch.no_grad():
        image = vae.decode(latents / vae.config.scaling_factor, return_dict=False)[0]
    torch.cuda.synchronize()
    print(f"[decoder] 解码 {time.time() - started:.1f}s", flush=True)

    image = (image / 2 + 0.5).clamp(0, 1).cpu().permute(0, 2, 3, 1).numpy()[0]
    Image.fromarray((image * 255).round().astype("uint8")).save(OUT)
    print(f"[decoder] 已保存 {OUT}", flush=True)


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "--sampler":
        sample()
        return
    if mode == "--decoder":
        decode()
        return

    total = time.time()
    # 两个阶段要相反的 MIOpen 策略：
    #   采样：卷积重复几百次，要用"调优过的优算法" → 不能 FAST
    #   解码：只跑一遍，要用"立刻能拿到算法"的启发式 → FAST
    for stage, find_mode in (("--sampler", ""), ("--decoder", "FAST")):
        start = time.time()
        env = dict(os.environ)
        if find_mode:
            env["MIOPEN_FIND_MODE"] = find_mode
        else:
            env.pop("MIOPEN_FIND_MODE", None)   # 采样用驱动默认策略
        result = subprocess.run([PY, str(Path(__file__)), stage], cwd=str(HERE), env=env)
        print(f"  {stage}（{find_mode or chr(40664)+chr(35748)}）退出码 {result.returncode}，{time.time() - start:.1f}s", flush=True)
    print(f"=== 端到端 {time.time() - total:.1f}s ===", flush=True)


if __name__ == "__main__":
    main()


