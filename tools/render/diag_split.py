"""逐行落盘的诊断版：搞清楚到底卡在哪一步。

每一步都写进 log 并 flush，这样即使进程卡死，也能看到最后停在哪儿。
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

LOG = Path(r"G:\harness\prompt-darkroom\tools\render\diag.log")
_T0 = time.time()


def log(text: str) -> None:
    line = f"[{time.time() - _T0:6.1f}s] {text}"
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
    print(line, flush=True)


def vram(note: str) -> None:
    import torch

    if torch.cuda.is_available():
        free, total = torch.cuda.mem_get_info()
        log(f"   VRAM {note}: 空闲 {free / 1024**3:.2f} / {total / 1024**3:.2f} GB")


def main() -> None:
    LOG.write_text("", encoding="utf-8")
    import torch
    from diffusers import AutoencoderKL, ControlNetModel, StableDiffusionXLControlNetPipeline
    from PIL import Image

    log("import 完成")
    log(f"torch {torch.__version__} cuda={torch.cuda.is_available()}")

    ckpt = r"G:\ComfyUI\ComfyUI\models\checkpoints\Juggernaut-XL_v9.safetensors"
    controlnet_path = r"G:\ComfyUI\ComfyUI\models\controlnet\controlnet-openpose-sdxl.safetensors"
    vae_path = r"G:\ComfyUI\ComfyUI\models\vae\sdxl-vae-fp16-fix.safetensors"
    pose_path = Path(r"G:\harness\prompt-darkroom\tools\render\test_pose.png")

    log("① 加载 ControlNet")
    controlnet = ControlNetModel.from_single_file(controlnet_path, torch_dtype=torch.float16)
    vram("ControlNet 就位")

    log("② 加载 SDXL 底模")
    pipe = StableDiffusionXLControlNetPipeline.from_single_file(
        ckpt, controlnet=controlnet, torch_dtype=torch.float16, use_safetensors=True
    )
    vram("底模就位(cpu)")

    log("③ 整体搬到 GPU")
    pipe.to("cuda")
    vram("整体上卡")
    log("   cuda 已就绪")

    pose = Image.open(pose_path).convert("RGB").resize((1024, 1024))
    log("④ 开始采样（25 步）")
    latents = pipe(
        prompt=(
            "a teenaged boy in a torn coarse hemp robe standing on mossy stone steps, "
            "harsh midday sun, ancient chinese mountain sect, xianxia, cinematic, full body"
        ),
        negative_prompt="lowres, blurry, bad anatomy, watermark, text",
        image=pose,
        num_inference_steps=25,
        guidance_scale=5.5,
        controlnet_conditioning_scale=1.0,
        width=1024,
        height=1024,
        output_type="latent",
    ).images
    log(f"⑤ 采样完成 latents={tuple(latents.shape)} {latents.dtype}")
    vram("采样后")

    # 显存此刻是 0 字节可用，.to("cpu") 连临时缓冲都申请不到会卡死。
    # 解码不需要 UNet/ControlNet/文本编码器 —— 直接删引用让它被回收。
    log("⑥ 删掉 UNet/ControlNet/文本编码器")
    import gc

    del pipe.unet
    del pipe.controlnet
    del pipe.text_encoder
    del pipe.text_encoder_2
    gc.collect()
    log("   引用已删，gc 完成")
    torch.cuda.empty_cache()
    vram("释放后")

    log("⑦ 把 VAE 挪进显存解码（复用 pipeline 自带的那份）")
    vae = pipe.vae
    vae.to(torch.float16)
    vae.to("cuda")
    vae.config.force_upcast = False
    vae.eval()
    vram("VAE 就位")
    with torch.no_grad():
        image = vae.decode(
            latents.to(torch.float16) / vae.config.scaling_factor, return_dict=False
        )[0]
    torch.cuda.synchronize()
    log(f"⑧ 解码完成 {tuple(image.shape)}")
    image = (image / 2 + 0.5).clamp(0, 1).cpu().permute(0, 2, 3, 1).numpy()[0]
    Image.fromarray((image * 255).round().astype("uint8")).save(
        r"G:\harness\prompt-darkroom\tools\render\test_out3.png"
    )
    log("⑨ 已保存 test_out3.png")
    log("=== 全部完成 ===")


if __name__ == "__main__":
    main()

