"""分三步跑：采样 → 卸掉 UNet → 用轻量 VAE 解码。

pipeline 一次性干完采样+解码，但 12G 卡上 UNet 和 VAE 抢显存，
解码会被挤到共享内存（实测 576 秒）。分开就能让解码独占显存。
"""
from __future__ import annotations

import os

os.environ.setdefault("MIOPEN_FIND_MODE", "FAST")
os.environ.setdefault("MIOPEN_USER_DB_PATH", r"G:\harness\prompt-darkroom\tools\render\miopen_db")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

import sys
import time
from pathlib import Path

sys.path.insert(0, r"G:\harness\prompt-darkroom\tools\render\vendor")

import torch  # noqa: E402
from diffusers import AutoencoderKL, ControlNetModel, StableDiffusionXLControlNetPipeline  # noqa: E402
from PIL import Image  # noqa: E402

CKPT = r"G:\ComfyUI\ComfyUI\models\checkpoints\Juggernaut-XL_v9.safetensors"
CONTROLNET = r"G:\ComfyUI\ComfyUI\models\controlnet\controlnet-openpose-sdxl.safetensors"
VAE_PATH = r"G:\ComfyUI\ComfyUI\models\vae\sdxl-vae-fp16-fix.safetensors"
POSE = Path(r"G:\harness\prompt-darkroom\tools\render\test_pose.png")
OUT = Path(r"G:\harness\prompt-darkroom\tools\render\test_out2.png")

PROMPT = (
    "a teenaged boy in a torn coarse hemp robe standing on mossy stone steps, "
    "harsh midday sun, ancient chinese mountain sect, xianxia, cinematic lighting, "
    "highly detailed, full body"
)
NEGATIVE = "lowres, blurry, bad anatomy, bad hands, extra limbs, watermark, text, cropped"


def main() -> None:
    t0 = time.time()
    controlnet = ControlNetModel.from_single_file(CONTROLNET, torch_dtype=torch.float16)
    pipe = StableDiffusionXLControlNetPipeline.from_single_file(
        CKPT, controlnet=controlnet, torch_dtype=torch.float16, use_safetensors=True
    )
    pipe.to("cuda")
    print(f"装载 {time.time() - t0:.1f}s", flush=True)

    pose = Image.open(POSE).convert("RGB").resize((1024, 1024))

    # ---- ① 只采样，不解码 ----
    t = time.time()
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
    sampler_time = time.time() - t
    print(f"采样 {sampler_time:.1f}s  latent {tuple(latents.shape)}", flush=True)

    # ---- ② 把占显存的大件赶下去 ----
    pipe.unet.to("cpu")
    pipe.controlnet.to("cpu")
    pipe.text_encoder.to("cpu")
    pipe.text_encoder_2.to("cpu")
    del pipe
    torch.cuda.empty_cache()
    free = torch.cuda.mem_get_info()[0] / 1024**3
    print(f"卸载后空闲显存 {free:.2f} GB", flush=True)

    # ---- ③ 单独解码 ----
    vae = AutoencoderKL.from_single_file(VAE_PATH, torch_dtype=torch.float16).to("cuda")
    vae.config.force_upcast = False
    vae.eval()
    t = time.time()
    with torch.no_grad():
        image = vae.decode(latents.to(torch.float16) / vae.config.scaling_factor, return_dict=False)[0]
    torch.cuda.synchronize()
    decode_time = time.time() - t
    print(f"解码 {decode_time:.1f}s", flush=True)

    image = (image / 2 + 0.5).clamp(0, 1).cpu().permute(0, 2, 3, 1).numpy()[0]
    Image.fromarray((image * 255).round().astype("uint8")).save(OUT)
    print(f"已保存 {OUT}", flush=True)
    print(f"=== 采样 {sampler_time:.0f}s + 解码 {decode_time:.0f}s = {sampler_time + decode_time:.0f}s ===", flush=True)


if __name__ == "__main__":
    main()
