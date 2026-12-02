"""P0：把「490 秒之谜」钉死，并确认 output_type="latent" 到底有没有跳过解码。

上一轮的矛盾（docs/RENDER_C.md §4.4）：
    进度条说去噪循环只花 3~22 秒，墙上时钟说整次 pipe() 花 460~535 秒。

三种可能，这个脚本一次分清：
    A. 解码被偷偷执行了        → monkeypatch vae.decode 计数
    B. GPU 真的在算，只是 host 提交快、tqdm 只记 host 时间
                               → 每步 synchronize，把 host / GPU 时间分开
    C. 是循环之外的某个固定开销  → 手动拆开逐段打点，看哪一段吞掉时间

用法：
    python p0_split.py                    # 手动拆开 4 步 + 单独量解码
    python p0_split.py --steps 28         # 28 步
    python p0_split.py --mode pipe        # 只走完整 pipe()（带每步 sync）
    python p0_split.py --mode manual      # 只手动拆
    python p0_split.py --benchmark        # 打开 cudnn/miopen benchmark
    python p0_split.py --find FAST        # 强制 MIOpen 启发式

日志双写：控制台 + p0.log（毫秒时间戳，进程启动为 0）。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
# MIOpen 默认内核缓存目录不可写（"拒绝访问"），SQLite 打不开 →
# 算子选择反复重试、CPU 空转几十到几百秒，甚至 miopenStatusInternalError。
# 指到一个可写目录后一切正常，而且缓存能跨进程复用。
os.environ.setdefault("MIOPEN_CUSTOM_CACHE_DIR", str(HERE / "miopen_kcache"))
os.environ.setdefault("MIOPEN_USER_DB_PATH", str(HERE / "miopen_db"))
Path(os.environ["MIOPEN_CUSTOM_CACHE_DIR"]).mkdir(parents=True, exist_ok=True)
Path(os.environ["MIOPEN_USER_DB_PATH"]).mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(HERE / "vendor"))

CKPT = r"G:\ComfyUI\ComfyUI\models\checkpoints\Juggernaut-XL_v9.safetensors"
CONTROLNET = r"G:\ComfyUI\ComfyUI\models\controlnet\controlnet-openpose-sdxl.safetensors"
VAE_PATH = r"G:\ComfyUI\ComfyUI\models\vae\sdxl-vae-fp16-fix.safetensors"
POSE = HERE / "test_pose.png"
LOG = HERE / "p0.log"

PROMPT = (
    "a teenaged boy in a torn coarse hemp robe standing on mossy stone steps, "
    "harsh midday sun, ancient chinese mountain sect, xianxia, cinematic lighting, "
    "highly detailed, full body"
)
NEGATIVE = "lowres, blurry, bad anatomy, bad hands, extra limbs, watermark, text, cropped"

_T0 = time.perf_counter()


def log(text: str) -> None:
    line = f"[{time.perf_counter() - _T0:7.2f}s] {text}"
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    print(line, flush=True)


def vram(tag: str) -> None:
    import torch

    if not torch.cuda.is_available():
        return
    free, total = torch.cuda.mem_get_info()
    allocated = torch.cuda.memory_allocated()
    log(f"  vram[{tag}] 空闲 {free / 2**30:.2f}/{total / 2**30:.2f} GB，已分配 {allocated / 2**30:.2f} GB")


def synced(fn, tag: str):
    """执行 fn 并返回 (结果, host 秒, GPU 真实秒)。"""
    import torch

    torch.cuda.synchronize()
    h0 = time.perf_counter()
    out = fn()
    h1 = time.perf_counter()          # host 提交完的时间
    torch.cuda.synchronize()          # 等 GPU 真的算完
    h2 = time.perf_counter()
    log(f"  {tag}: host {h1 - h0:7.2f}s | GPU {h2 - h1:7.2f}s | 合计 {h2 - h0:7.2f}s")
    return out


def load_pipe(args):
    import torch
    from diffusers import ControlNetModel, StableDiffusionXLControlNetPipeline

    if args.benchmark:
        torch.backends.cudnn.benchmark = True
    t = time.perf_counter()
    controlnet = ControlNetModel.from_single_file(CONTROLNET, torch_dtype=torch.float16)
    pipe = StableDiffusionXLControlNetPipeline.from_single_file(
        CKPT, controlnet=controlnet, torch_dtype=torch.float16, use_safetensors=True
    )
    log(f"装载 {time.perf_counter() - t:.1f}s")
    synced(lambda: pipe.to("cuda"), "上卡")
    vram("装载后")
    return pipe


class DecodeProbe:
    """记录 vae.decode 有没有被调用、被调用了几次、每次多久。"""

    def __init__(self, pipe) -> None:
        self.calls = 0
        self.seconds = 0.0
        self._orig = pipe.vae.decode

        def wrapper(*a, **kw):
            import torch

            self.calls += 1
            torch.cuda.synchronize()
            t = time.perf_counter()
            out = self._orig(*a, **kw)
            torch.cuda.synchronize()
            dt = time.perf_counter() - t
            self.seconds += dt
            log(f"  !! vae.decode 第 {self.calls} 次被调用，耗时 {dt:.2f}s")
            return out

        pipe.vae.decode = wrapper

    def restore(self) -> None:
        pass  # 进程结束，不用还原


def run_pipe(pipe, args, probe: DecodeProbe | None) -> None:
    import torch
    from PIL import Image

    pose = Image.open(POSE).convert("RGB").resize((1024, 1024))
    marks: list[tuple[float, float, str]] = []

    def on_step(p, i, t, kwargs):
        # 这里 synchronize：让每步的 GPU 时间变成真实的、不被队列吸收的
        torch.cuda.synchronize()
        marks.append((time.perf_counter(), time.process_time(), f"step {i:2d} 完成"))
        return {}

    log(f"=== pipe({args.steps} 步, output_type='latent') ===")
    wall0, cpu0 = time.perf_counter(), time.process_time()
    result = pipe(
        prompt=PROMPT,
        negative_prompt=NEGATIVE,
        image=pose,
        num_inference_steps=args.steps,
        guidance_scale=5.5,
        controlnet_conditioning_scale=1.0,
        width=1024,
        height=1024,
        output_type="latent",
        callback_on_step_end=on_step,
    )
    torch.cuda.synchronize()
    wall = time.perf_counter() - wall0
    cpu = time.process_time() - cpu0
    log(f"=== pipe() 全程 {wall:.2f}s，其中本进程 CPU 时间 {cpu:.2f}s（CPU/墙 = {cpu / wall:.0%}）===")
    log(f"=== 输出类型 {type(result.images).__name__} {tuple(result.images.shape)} ===")
    if probe is not None:
        log(f"=== vae.decode 调用 {probe.calls} 次，共 {probe.seconds:.2f}s ===")
    prev = (wall0, cpu0, "起点")
    for now, cpu_now, label in marks + [(time.perf_counter(), time.process_time(), "结束")]:
        log(
            f"    {prev[2]} → {label}: 墙 {now - prev[0]:7.2f}s  CPU {cpu_now - prev[1]:7.2f}s"
            f"（CPU {100 * (cpu_now - prev[1]) / max(now - prev[0], 1e-6):.0f}%）"
        )
        prev = (now, cpu_now, label)
    vram("pipe 后")


def run_manual(pipe, args) -> None:
    import torch
    from PIL import Image

    device = "cuda"
    pose = Image.open(POSE).convert("RGB").resize((1024, 1024))

    log("--- 1) 文本编码 ---")
    embeds = synced(
        lambda: pipe.encode_prompt(
            prompt=PROMPT,
            negative_prompt=NEGATIVE,
            device=device,
            num_images_per_prompt=1,
            do_classifier_free_guidance=True,
        ),
        "encode_prompt",
    )
    prompt_embeds, negative_prompt_embeds, pooled, negative_pooled = embeds
    prompt_embeds = torch.cat([negative_prompt_embeds, prompt_embeds], dim=0)
    add_text_embeds = torch.cat([negative_pooled, pooled], dim=0)
    add_time_ids = pipe._get_add_time_ids(
        (1024, 1024),
        (0, 0),
        (1024, 1024),
        dtype=prompt_embeds.dtype,
        text_encoder_projection_dim=int(pipe.text_encoder_2.config.projection_dim),
    ).to(device)
    add_time_ids = torch.cat([add_time_ids, add_time_ids], dim=0)
    del embeds

    log("--- 2) 控制图预处理 ---")
    control_image = synced(
        lambda: pipe.control_image_processor.preprocess(pose, height=1024, width=1024)
        .to(dtype=pipe.controlnet.dtype)
        .to(device),
        "prepare_image",
    )
    log(f"  control_image {tuple(control_image.shape)} {control_image.dtype}")

    log("--- 3) 时间步 + 初始 latent ---")
    pipe.scheduler.set_timesteps(args.steps, device=device)
    timesteps = pipe.scheduler.timesteps
    log(f"  scheduler={pipe.scheduler.__class__.__name__} timesteps={len(timesteps)} 首 {float(timesteps[0]):.1f} 末 {float(timesteps[-1]):.1f}")
    latents = synced(
        lambda: pipe.prepare_latents(
            1,
            4,
            1024,
            1024,
            prompt_embeds.dtype,
            device,
            None,
            None,
        ),
        "prepare_latents",
    )
    extra_step_kwargs = pipe.prepare_extra_step_kwargs(None, 0.0)
    added_cond_kwargs = {"text_embeds": add_text_embeds, "time_ids": add_time_ids}

    # 文本编码器用完就下卡：省 ~1.5 GB 显存，避免显存被榨到 0（§4.5 死锁）
    if args.free_te:
        synced(
            lambda: (pipe.text_encoder.to("cpu"), pipe.text_encoder_2.to("cpu"), torch.cuda.empty_cache()),
            "文本编码器下卡",
        )
        vram("下卡后")

    log(f"--- 4) 去噪 {args.steps} 步（逐步 sync，分开记 host / GPU）---")
    totals = {"controlnet": 0.0, "unet": 0.0, "scheduler": 0.0}
    loop_started = time.perf_counter()
    for i, t in enumerate(timesteps):
        latent_model_input = torch.cat([latents] * 2)
        latent_model_input = pipe.scheduler.scale_model_input(latent_model_input, t)

        down, mid = synced(
            lambda: pipe.controlnet(
                latent_model_input,
                t,
                encoder_hidden_states=prompt_embeds,
                controlnet_cond=control_image,
                conditioning_scale=1.0,
                guess_mode=False,
                added_cond_kwargs=added_cond_kwargs,
                return_dict=False,
            ),
            f"step{i:02d} controlnet",
        )
        noise_pred = synced(
            lambda: pipe.unet(
                latent_model_input,
                t,
                encoder_hidden_states=prompt_embeds,
                cross_attention_kwargs=None,
                down_block_additional_residuals=down,
                mid_block_additional_residual=mid,
                added_cond_kwargs=added_cond_kwargs,
                return_dict=False,
            )[0],
            f"step{i:02d} unet",
        )
        del down, mid

        noise_pred_uncond, noise_pred_text = noise_pred.chunk(2)
        noise_pred = noise_pred_uncond + 5.5 * (noise_pred_text - noise_pred_uncond)
        latents = synced(
            lambda: pipe.scheduler.step(noise_pred, t, latents, **extra_step_kwargs, return_dict=False)[0],
            f"step{i:02d} scheduler",
        )
        totals["unet"] += 0.0
    loop_wall = time.perf_counter() - loop_started
    log(f"=== 去噪循环全程 {loop_wall:.2f}s（{loop_wall / max(len(timesteps), 1):.2f}s/步）===")
    vram("循环后")

    log("--- 5) 单独量 VAE 解码 ---")
    vae = pipe.vae
    vae.config.force_upcast = False
    vae.to(torch.float16)
    scaled = latents / vae.config.scaling_factor
    with torch.no_grad():
        image = synced(lambda: vae.decode(scaled, return_dict=False)[0], "vae.decode")
    log(f"  image {tuple(image.shape)} {image.dtype} 均值 {float(image.mean()):.3f}")
    del image
    vram("解码后")


def mem_status() -> dict[str, float]:
    """用 GlobalMemoryStatusEx 读真实内存/提交余量（GB）。"""
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    gb = 2**30
    return {
        "ram_free": status.ullAvailPhys / gb,
        "ram_total": status.ullTotalPhys / gb,
        "commit_free": status.ullAvailPageFile / gb,
        "commit_total": status.ullTotalPageFile / gb,
    }


def preflight() -> None:
    """装模型前先算命：提交内存不够就直接退出，别浪费十分钟。

    §4.6：余量不足时 safetensors 报「页文件太小 os error 1455」，
    再被 diffusers 包成一句误导的 MemoryError。装 6.6 GB 的 SDXL 需要
    大约 13 GB 峰值（mmap + 转 fp16 各一份），所以门槛定 14 GB。
    """
    m = mem_status()
    log(
        f"内存：RAM 空闲 {m['ram_free']:.1f}/{m['ram_total']:.1f} GB，"
        f"提交余量 {m['commit_free']:.1f}/{m['commit_total']:.1f} GB"
    )
    if m["commit_free"] < 14:
        log("!! 提交内存余量 < 14 GB，装 6.6 GB 的模型会报 os error 1455（§4.6）。")
        log("!! 先重启（卡在驱动里的进程杀不掉），或关掉占内存的程序，再来。")
        raise SystemExit(2)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["pipe", "manual", "all"], default="all")
    parser.add_argument("--steps", type=int, default=4)
    parser.add_argument("--find", default="", help="FAST / NORMAL / 留空=驱动默认")
    parser.add_argument("--benchmark", action="store_true")
    parser.add_argument("--no-free-te", dest="free_te", action="store_false", help="别把文本编码器下卡")
    args = parser.parse_args()

    LOG.write_text("", encoding="utf-8")
    if args.find:
        os.environ["MIOPEN_FIND_MODE"] = args.find
    log(
        f"参数 mode={args.mode} steps={args.steps} find={args.find or '(默认)'} "
        f"benchmark={args.benchmark} find_mode_env={os.environ.get('MIOPEN_FIND_MODE')}"
    )
    log(f"kernel cache → {os.environ.get('MIOPEN_CUSTOM_CACHE_DIR')}")
    log(f"perf db      → {os.environ.get('MIOPEN_USER_DB_PATH')}")
    import torch

    log(f"torch {torch.__version__}，可用 {torch.cuda.is_available()}")
    vram("启动")
    preflight()

    pipe = load_pipe(args)

    if args.mode in ("pipe", "all"):
        probe = DecodeProbe(pipe)
        run_pipe(pipe, args, probe)
        log(f"决策：decode 调用次数 = {probe.calls} → {'没跳过解码' if probe.calls else '确实跳过了解码'}")

    if args.mode in ("manual", "all"):
        run_manual(pipe, args)

    log("=== 结束 ===")


if __name__ == "__main__":
    main()
