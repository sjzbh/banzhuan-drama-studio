"""本地 ComfyUI 出图通道。

和方舟走完全相同的契约（见 ``provider_base.ImageProvider``），所以
``ImageGenerationService`` 不需要知道自己背后是云端还是本机。

三条设计原则
------------
1. **可控性集中在注入表里**：图用节点 id 拼，然后 ``INJECT`` 把语义参数
   （正向词 / 种子 / 尺寸 / 姿势 / ControlNet 强度 / LoRA）映射到
   ``(node_id, input_name)``。以后要换工作流（加 IPAdapter、换采样器），
   只改这张表和 ``build_sdxl_graph``，调用方一行不用动。
2. **失败要说人话**：没启动、缺模型、缺节点、显存炸、超时，各给各的话。
   统一成「出图失败」最耽误事。
3. **不装作有参考图能力**：SDXL base 没有视觉，``reference_image_paths``
   在没装 IPAdapter 之前**不参与生成**。这种情况下 meta 里明确写警告，
   而不是让用户以为人物被锁住了。
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from .config import Config
from .errors import ProviderError

LOG = logging.getLogger("darkroom")

# ComfyUI 是单实例的：会话里每次调用都会新建 ComfyClient，
# 所以拉起的互斥必须是模块级，不能挂在实例上，否则会连开好几个进程。
_LAUNCH_LOCK = threading.Lock()
_LAST_LAUNCH: dict[str, float] = {}
_LAUNCH_COOLDOWN = 30.0
# 最近一次拉起的进程/日志位置：wait_ready 要靠它判断"脚本已经退出了"
_LAST_PROCESS: Any = None
_LAST_LOG_PATH: Path | None = None
_LOG_TAIL_CHARS = 1200

# ----------------------------------------------------------------------
# 节点编号：集中定义，注入表才有意义
# ----------------------------------------------------------------------
N_CKPT = "1"
N_POS = "2"
N_NEG = "3"
N_CONTROL = "4"
N_CONTROL_IMG = "5"
N_CONTROL_APPLY = "6"
N_LATENT = "7"
N_SAMPLER = "8"
N_VAE = "9"
N_SAVE = "10"
N_LORA = "11"
# IP-Adapter（角色参考图）：CLIP 视觉编码器 → 参考图 → IPAdapter 权重 → 模型
N_CLIP_VISION = "12"
N_CLIP_ENCODE = "13"
N_IP_MODEL = "14"
N_IP_APPLY = "15"
N_IP_INPUT = "16"
N_IP_MASK_IMG = "17"
N_IP_MASK = "18"

# 语义参数 → (节点 id, 输入名)
INJECT: dict[str, tuple[str, str]] = {
    "positive": (N_POS, "text"),
    "negative": (N_NEG, "text"),
    "seed": (N_SAMPLER, "seed"),
    "steps": (N_SAMPLER, "steps"),
    "cfg": (N_SAMPLER, "cfg"),
    "width": (N_LATENT, "width"),
    "height": (N_LATENT, "height"),
    "ckpt": (N_CKPT, "ckpt_name"),
    "controlnet": (N_CONTROL, "control_net_name"),
    "control_image": (N_CONTROL_IMG, "image"),
    "control_strength": (N_CONTROL_APPLY, "strength"),
    "lora": (N_LORA, "lora_name"),
    "lora_weight": (N_LORA, "strength_model"),
}

REQUIRED_NODES = (
    "CheckpointLoaderSimple",
    "CLIPTextEncode",
    "KSampler",
    "EmptyLatentImage",
    "VAEDecode",
    "SaveImage",
)

# 单边像素上限：12GB 卡上 SDXL 再高就开始爆显存，超过没意义。
MIN_SIDE = 512
MAX_SIDE = 1536


def _parse_size(size: str, default: tuple[int, int] = (1024, 1024)) -> tuple[int, int]:
    """``"1344x768"`` → ``(1344, 768)``，并规整到 SDXL 友好的 64 倍数。"""
    match = re.match(r"^\s*(\d+)\s*[x×*]\s*(\d+)\s*$", str(size or ""))
    if not match:
        return default
    width, height = int(match.group(1)), int(match.group(2))
    width = max(MIN_SIDE, min(MAX_SIDE, width))
    height = max(MIN_SIDE, min(MAX_SIDE, height))
    return (width // 64) * 64, (height // 64) * 64


def _face_mask_png(width: int, height: int) -> bytes:
    """画一张「人脸区域」软边遮罩，尺寸与出图一致。

    IP-Adapter 的 ``attn_mask`` 作用在**生成图的空间**上，不是参考图空间，
    所以这里按画布比例画一个居中偏上的椭圆——特写/近景里脸大概就长在那儿。
    边缘做高斯羽化，硬边会在脖子和头发交界处留下明显的分界。
    """
    from PIL import Image, ImageDraw, ImageFilter

    mask = Image.new("L", (max(64, width), max(64, height)), 0)
    draw = ImageDraw.Draw(mask)
    box_width = width * 0.52
    box_height = height * 0.46
    left = (width - box_width) / 2
    top = height * 0.14
    draw.ellipse([left, top, left + box_width, top + box_height], fill=255)
    feather = max(8, int(width * 0.03))
    mask = mask.filter(ImageFilter.GaussianBlur(radius=feather))
    buffer = io.BytesIO()
    mask.save(buffer, format="PNG")
    return buffer.getvalue()


def _inject(graph: dict[str, Any], bindings: dict[str, Any]) -> dict[str, Any]:
    """把语义参数写进图的对应节点输入。

    键不存在（比如没有 LoRA 时 ``N_LORA`` 节点压根没建）就跳过，
    这样同一张注入表能同时服务带 ControlNet 和不带 ControlNet 的图。
    """
    for key, value in bindings.items():
        slot = INJECT.get(key)
        if not slot or value is None:
            continue
        node_id, field = slot
        node = graph.get(node_id)
        if not node:
            continue
        node["inputs"][field] = value
    return graph


class ComfyClient:
    """本机 ComfyUI 的 HTTP 客户端。"""

    name = "comfyui"

    def __init__(self, config: Config, timeout: int | None = None) -> None:
        self.config = config
        self._timeout = timeout
        self._object_info_cache: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # 连接与自检
    # ------------------------------------------------------------------
    def _settings(self) -> dict[str, Any]:
        return self.config.load_settings()

    def host(self) -> str:
        raw = str(self._settings().get("comfy_host") or "").strip().rstrip("/")
        if not raw:
            raise ProviderError(
                "还没配置 ComfyUI 地址（设置 → ComfyUI → 地址）。", status=503
            )
        return raw

    @property
    def timeout(self) -> int:
        if self._timeout:
            return int(self._timeout)
        try:
            return max(300, int(self._settings().get("request_timeout") or 300))
        except (TypeError, ValueError):
            return 600

    def _http(
        self,
        path: str,
        *,
        data: bytes | None = None,
        timeout: float = 15.0,
    ) -> bytes:
        url = f"{self.host()}{path}"
        request = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")[:400]
            except Exception:  # noqa: BLE001
                pass
            raise ProviderError(
                f"ComfyUI 返回 HTTP {exc.code}。",
                status=502,
                detail=body,
            ) from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            raise ProviderError(
                "连不上 ComfyUI。先双击 启动ComfyUI.bat，等它加载完再用本地出图。",
                status=503,
                detail=str(getattr(exc, "reason", exc))[:200],
            ) from exc

    def _json(self, path: str, *, data: bytes | None = None, timeout: float = 15.0) -> dict[str, Any]:
        raw = self._http(path, data=data, timeout=timeout)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("ComfyUI 返回的不是 JSON。", status=502) from exc
        return payload if isinstance(payload, dict) else {}

    def system_stats(self, timeout: float = 3.0) -> dict[str, Any]:
        return self._json("/system_stats", timeout=timeout)

    def health(self) -> dict[str, Any]:
        """不会抛异常的探活，给 UI 用。"""
        settings = self._settings()
        host = str(settings.get("comfy_host") or "").strip()
        if not host:
            return {"available": False, "host": "", "detail": "未配置 ComfyUI 地址"}
        try:
            stats = self.system_stats()
        except ProviderError as exc:
            return {"available": False, "host": host, "detail": exc.message}
        devices = stats.get("devices") or [{}]
        device = devices[0] if isinstance(devices[0], dict) else {}
        return {
            "available": True,
            "host": host,
            "device": device.get("name") or "",
            "vramFreeGb": round((device.get("vram_free") or 0) / 1024**3, 2),
        }

    def object_info(self, node: str) -> dict[str, Any]:
        key = str(node or "").strip()
        if not key:
            return {}
        if key in self._object_info_cache:
            return self._object_info_cache[key]
        try:
            # 端点形如 /object_info/CheckpointLoaderSimple
            payload = self._json(f"/object_info/{urllib.parse.quote(key)}", timeout=20)
        except ProviderError:
            payload = {}
        info = payload.get(key) if isinstance(payload, dict) else None
        if isinstance(info, dict):
            self._object_info_cache[key] = info
            return info
        return {}

    def checkpoint_names(self) -> list[str]:
        info = self.object_info("CheckpointLoaderSimple")
        try:
            return list(info["input"]["required"]["ckpt_name"][0])
        except (KeyError, IndexError, TypeError):
            return []

    def lora_names(self) -> list[str]:
        info = self.object_info("LoraLoader")
        try:
            return list(info["input"]["required"]["lora_name"][0])
        except (KeyError, IndexError, TypeError):
            return []

    def _require_nodes(self, class_types: tuple[str, ...]) -> None:
        if not self._object_info_cache and not self.object_info("KSampler"):
            # object_info 拿不到，通常在启动中；不在这里硬拦，交给后面的提交报错。
            return
        missing = [name for name in class_types if not self.object_info(name)]
        if missing:
            raise ProviderError(
                "ComfyUI 缺节点：" + "、".join(missing) + "（升级 ComfyUI 或装对应自定义节点）。",
                status=503,
            )

    def _input_dir(self) -> Path:
        raw = str(self._settings().get("comfy_input_dir") or "").strip()
        if not raw:
            raise ProviderError(
                "还没配置 ComfyUI 的 input 目录（设置 → ComfyUI → input 目录）。", status=503
            )
        path = Path(raw)
        if not path.is_dir():
            raise ProviderError(f"ComfyUI 的 input 目录不存在：{path}", status=503)
        return path

    def _stage_input(self, data: bytes, suffix: str = ".png") -> str:
        """把 ControlNet 输入图塞进 ComfyUI 的 input 目录，返回文件名。"""
        name = f"darkroom_{uuid.uuid4().hex[:12]}{suffix}"
        (self._input_dir() / name).write_bytes(data)
        return name

    # ------------------------------------------------------------------
    # 拉起 + 等待就绪
    # ------------------------------------------------------------------
    def launch_command(self) -> list[str]:
        """要执行的启动命令。

        默认走 ``comfy_launch_bat``——本机是 ``G:\\ComfyUI\\启动ComfyUI.bat``，
        它把 Dynamic VRAM 关掉了（那台机器上开着会静默产出损坏画面），
        所以别换成 run_amd_gpu_enable_dynamic_vram.bat。
        """
        settings = self._settings()
        raw = str(settings.get("comfy_launch_bat") or "").strip()
        if not raw:
            raise ProviderError(
                "没配置 ComfyUI 启动脚本（设置 → ComfyUI → 启动脚本）。", status=503
            )
        path = Path(raw)
        if not path.exists():
            raise ProviderError(f"ComfyUI 启动脚本不存在：{path}", status=503)
        return ["cmd.exe", "/c", str(path)]

    def launch(self) -> dict[str, Any]:
        """把 ComfyUI 拉起来（detached，不占住当前进程）。

        输出重定向到 ``vault/logs/comfy-launch.log``，崩了有据可查。
        """
        global _LAST_PROCESS, _LAST_LOG_PATH
        command = self.launch_command()
        log_path = self.config.logs_dir / "comfy-launch.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "ab") as sink:
                sink.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} launch: {command[-1]}\n".encode("utf-8"))
                sink.flush()
                process = subprocess.Popen(  # noqa: S603 - 路径来自本机设置
                    command,
                    cwd=str(Path(command[-1]).parent),
                    stdin=subprocess.DEVNULL,
                    stdout=sink,
                    stderr=subprocess.STDOUT,
                    close_fds=True,
                    creationflags=(
                        getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                f"拉起 ComfyUI 失败：{exc}", status=503, detail=str(log_path)
            ) from exc
        _LAST_PROCESS = process
        _LAST_LOG_PATH = log_path
        LOG.info("comfy 启动中 pid=%s 日志=%s", process.pid, log_path)
        return {"launched": True, "pid": process.pid, "command": command[-1], "log": str(log_path)}

    def _log_tail(self) -> str:
        path = _LAST_LOG_PATH
        if not path or not path.exists():
            return ""
        try:
            raw = path.read_bytes()
        except OSError:
            return ""
        text = raw.decode("utf-8", "replace")
        text = text[-_LOG_TAIL_CHARS:]
        # 启动脚本自己的横幅没信息量，去掉开头那堆等号
        return text.strip()

    def wait_ready(self, timeout: float = 120.0) -> dict[str, Any]:
        """轮询 /system_stats 直到就绪。

        加载模型慢，所以给的时间比超时宽松。但如果启动进程**已经退出**，
        就没必要再等——直接把退出码和日志尾巴报回去。
        """
        process = _LAST_PROCESS
        deadline = time.time() + max(10.0, float(timeout))
        while time.time() < deadline:
            if process is not None and process.poll() is not None:
                health = self.health()
                health["launchError"] = f"启动脚本已退出（exit {process.returncode}）"
                tail = self._log_tail()
                if tail:
                    health["logTail"] = tail
                return health
            health = self.health()
            if health.get("available"):
                return health
            time.sleep(2.0)
        return self.health()

    def ensure_running(self, *, launch: bool = True, timeout: float | None = None) -> dict[str, Any]:
        """探活；不在跑就拉起来并等就绪。返回 health 形状的字典。"""
        health = self.health()
        if health.get("available"):
            return health
        if not launch:
            return health

        settings = self._settings()
        limit = float(timeout or settings.get("comfy_launch_timeout") or 120)
        host_key = str(settings.get("comfy_host") or "")

        with _LAUNCH_LOCK:
            # 等锁期间可能已经有人拉起来了，再看一眼
            health = self.health()
            if health.get("available"):
                return health
            now = time.time()
            info: dict[str, Any] = {"launched": False}
            if now - _LAST_LAUNCH.get(host_key, 0.0) < _LAUNCH_COOLDOWN:
                info["skipped"] = "刚刚启动过，先等它就绪"
            else:
                try:
                    info = self.launch()
                except ProviderError as exc:
                    info = {"launched": False, "error": exc.message}
                _LAST_LAUNCH[host_key] = now
            if info.get("error"):
                # 命令都没起来（脚本路径错、权限不足），再等 120 秒纯属浪费。
                failed = self.health()
                failed["launch"] = info
                return failed
            ready = self.wait_ready(limit)
            ready["launch"] = info
            return ready

    # ------------------------------------------------------------------
    # 工作流
    # ------------------------------------------------------------------
    def build_sdxl_graph(
        self,
        *,
        positive: str,
        negative: str,
        width: int,
        height: int,
        seed: int,
        steps: int,
        cfg: float,
        ckpt: str,
        controlnet: str = "",
        control_image: str = "",
        control_strength: float = 1.0,
        lora: str = "",
        lora_weight: float = 1.0,
        ipadapter_model: str = "",
        ipadapter_image: str = "",
        ipadapter_weight: float = 0.8,
        ipadapter_weight_type: str = "linear",
        ipadapter_embeds: str = "V only",
        ipadapter_mask: str = "",
        clip_vision: str = "",
        filename_prefix: str = "darkroom",
    ) -> dict[str, Any]:
        """SDXL 主图。带 ControlNet / LoRA / IP-Adapter 时按需插节点。

        应用顺序：底模 → LoRA → IP-Adapter → 采样。
        IP-Adapter 放最后，它的 cross-attention 补丁就压在最外层，
        参考图对结果的影响更直接；调小 ``ipadapter_weight`` 可以减弱。
        """
        graph: dict[str, Any] = {
            N_CKPT: {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
            N_POS: {"class_type": "CLIPTextEncode", "inputs": {"text": positive, "clip": [N_CKPT, 1]}},
            N_NEG: {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": [N_CKPT, 1]}},
            N_LATENT: {
                "class_type": "EmptyLatentImage",
                "inputs": {"width": int(width), "height": int(height), "batch_size": 1},
            },
            N_VAE: {"class_type": "VAEDecode", "inputs": {"samples": [N_SAMPLER, 0], "vae": [N_CKPT, 2]}},
            N_SAVE: {
                "class_type": "SaveImage",
                "inputs": {"images": [N_VAE, 0], "filename_prefix": filename_prefix},
            },
        }

        model_ref: list[Any] = [N_CKPT, 0]
        clip_ref: list[Any] = [N_CKPT, 1]

        if lora:
            graph[N_LORA] = {
                "class_type": "LoraLoader",
                "inputs": {
                    "model": [N_CKPT, 0],
                    "clip": [N_CKPT, 1],
                    "lora_name": lora,
                    "strength_model": float(lora_weight),
                    "strength_clip": float(lora_weight),
                },
            }
            model_ref = [N_LORA, 0]
            clip_ref = [N_LORA, 1]
            graph[N_POS]["inputs"]["clip"] = clip_ref
            graph[N_NEG]["inputs"]["clip"] = clip_ref

        if ipadapter_image and ipadapter_model:
            graph[N_CLIP_VISION] = {
                "class_type": "CLIPVisionLoader",
                "inputs": {"clip_name": clip_vision},
            }
            graph[N_IP_INPUT] = {
                "class_type": "LoadImage",
                "inputs": {"image": ipadapter_image},
            }
            graph[N_IP_MODEL] = {
                "class_type": "IPAdapterModelLoader",
                "inputs": {"ipadapter_file": ipadapter_model},
            }
            # 参考图直接喂原始 IMAGE，编码器走可选的 clip_vision 输入。
            # 别把 CLIPVisionEncode 的输出接到 image 上：那个类型是
            # CLIP_VISION_OUTPUT，而这里声明的是 IMAGE，ComfyUI 会直接 400。
            apply_inputs: dict[str, Any] = {
                "model": model_ref,
                "ipadapter": [N_IP_MODEL, 0],
                "image": [N_IP_INPUT, 0],
                "clip_vision": [N_CLIP_VISION, 0],
                "weight": float(ipadapter_weight),
                "weight_type": str(ipadapter_weight_type or "linear"),
                "combine_embeds": "concat",
                "start_at": 0.0,
                "end_at": 1.0,
                "embeds_scaling": str(ipadapter_embeds or "V only"),
            }
            if ipadapter_mask:
                # 只让遮罩区域吃 IP-Adapter：参考图的背景色就不会再渗到整个画面。
                graph[N_IP_MASK_IMG] = {
                    "class_type": "LoadImage",
                    "inputs": {"image": ipadapter_mask},
                }
                graph[N_IP_MASK] = {
                    "class_type": "ImageToMask",
                    "inputs": {"image": [N_IP_MASK_IMG, 0], "channel": "red"},
                }
                apply_inputs["attn_mask"] = [N_IP_MASK, 0]
                apply_inputs["weight_type"] = str(ipadapter_weight_type or "linear")
            graph[N_IP_APPLY] = {
                "class_type": "IPAdapterAdvanced",
                "inputs": apply_inputs,
            }
            model_ref = [N_IP_APPLY, 0]

        positive_ref: list[Any] = [N_POS, 0]
        negative_ref: list[Any] = [N_NEG, 0]

        if control_image and controlnet:
            graph[N_CONTROL] = {
                "class_type": "ControlNetLoader",
                "inputs": {"control_net_name": controlnet},
            }
            graph[N_CONTROL_IMG] = {
                "class_type": "LoadImage",
                "inputs": {"image": control_image},
            }
            graph[N_CONTROL_APPLY] = {
                "class_type": "ControlNetApplyAdvanced",
                "inputs": {
                    "positive": positive_ref,
                    "negative": negative_ref,
                    "control_net": [N_CONTROL, 0],
                    "image": [N_CONTROL_IMG, 0],
                    "strength": float(control_strength),
                    "start_percent": 0.0,
                    "end_percent": 1.0,
                },
            }
            positive_ref = [N_CONTROL_APPLY, 0]
            negative_ref = [N_CONTROL_APPLY, 1]

        graph[N_SAMPLER] = {
            "class_type": "KSampler",
            "inputs": {
                "model": model_ref,
                "positive": positive_ref,
                "negative": negative_ref,
                "latent_image": [N_LATENT, 0],
                "seed": int(seed),
                "steps": int(steps),
                "cfg": float(cfg),
                "sampler_name": "dpmpp_2m",
                "scheduler": "karras",
                "denoise": 1.0,
            },
        }
        return graph

    # ------------------------------------------------------------------
    # 提交 / 轮询 / 取回
    # ------------------------------------------------------------------
    def queue(self, graph: dict[str, Any]) -> str:
        payload = json.dumps(
            {"prompt": graph, "client_id": uuid.uuid4().hex}, ensure_ascii=False
        ).encode("utf-8")
        body = self._json("/prompt", data=payload, timeout=30)
        prompt_id = str(body.get("prompt_id") or "").strip()
        if not prompt_id:
            raise ProviderError(
                "ComfyUI 没返回任务 id（通常是工作流里某个节点参数不合法）。",
                status=502,
                detail=json.dumps(body, ensure_ascii=False)[:400],
            )
        return prompt_id

    def wait(self, prompt_id: str, *, timeout: int | None = None) -> dict[str, Any]:
        limit = int(timeout or self.timeout)
        deadline = time.time() + limit
        last_error = ""
        while time.time() < deadline:
            time.sleep(1.5)
            try:
                history = self._json(
                    f"/history/{urllib.parse.quote(prompt_id)}", timeout=20
                )
            except ProviderError as exc:
                last_error = exc.message
                continue
            entry = history.get(prompt_id)
            if isinstance(entry, dict):
                status = entry.get("status") or {}
                if isinstance(status, dict) and str(status.get("status_str") or "") == "error":
                    raise ProviderError(
                        "ComfyUI 执行失败（多半是显存不够或模型文件对不上）。",
                        status=502,
                        detail=json.dumps(status, ensure_ascii=False)[:600],
                    )
                return entry
        hint = f"（最后一次错误：{last_error}）" if last_error else ""
        raise ProviderError(
            f"ComfyUI 等了 {limit} 秒还没出图{hint}。12GB 卡上 1536 边长会超时，"
            "试试把尺寸降到 1024 或 768x1344。",
            status=504,
        )

    def fetch_images(self, entry: dict[str, Any]) -> list[tuple[bytes, str]]:
        """从 /history 条目里把出图全部下载回来。"""
        results: list[tuple[bytes, str]] = []
        outputs = entry.get("outputs")
        if not isinstance(outputs, dict):
            return results
        for node_output in outputs.values():
            if not isinstance(node_output, dict):
                continue
            for item in node_output.get("images") or []:
                if not isinstance(item, dict) or not item.get("filename"):
                    continue
                filename = str(item["filename"])
                query = (
                    f"/view?filename={urllib.parse.quote(filename)}"
                    f"&subfolder={urllib.parse.quote(str(item.get('subfolder') or ''))}"
                    f"&type={urllib.parse.quote(str(item.get('type') or 'output'))}"
                )
                raw = self._http(query, timeout=180)
                if raw:
                    results.append((raw, filename))
        return results

    # ------------------------------------------------------------------
    # ImageProvider 实现
    # ------------------------------------------------------------------
    def generate_image(
        self,
        prompt: str,
        *,
        model: str,
        size: str,
        watermark: bool = False,
        reference_image_paths: list[Path] | None = None,
        **control: Any,
    ) -> list[dict[str, Any]]:
        prompt = str(prompt or "").strip()
        if not prompt:
            raise ProviderError("提示词不能为空。", status=400)

        settings = self._settings()
        ckpt = str(control.get("ckpt") or "").strip()
        model_name = str(model or "").strip()
        if not ckpt and model_name.lower().endswith((".safetensors", ".ckpt", ".pt")):
            # 调用方直接把底模文件名当 model 传进来时用它，省得改全局设置
            ckpt = model_name
        if not ckpt:
            ckpt = str(settings.get("comfy_ckpt") or "sd_xl_base_1.0.safetensors")
        # 重画时 model 可能是云端模型 ID（doubao-seedream-…），本地没有这个 checkpoint，
        # 直接当 ckpt_name 传给 ComfyUI 会 400。认不出就退回设置里的底模。
        if not ckpt.lower().endswith((".safetensors", ".ckpt", ".pt")):
            ckpt = str(settings.get("comfy_ckpt") or "sd_xl_base_1.0.safetensors")
        controlnet_name = str(
            control.get("controlnet") or settings.get("comfy_controlnet") or ""
        )
        width, height = _parse_size(size)
        seed = control.get("seed")
        seed = int(seed) if isinstance(seed, int) or (isinstance(seed, str) and seed.isdigit()) else int(time.time() * 1000) % 2**31
        steps = int(control.get("steps") or 28)
        cfg = float(control.get("cfg") or 6.5)
        negative = str(control.get("negative") or "")
        lora = str(control.get("lora_name") or "")
        lora_weight = float(control.get("lora_weight") or 1.0)
        strength = float(control.get("control_strength") or 1.0)

        # 服务器没起来就先拉一把。放在翻译之前，免得 ComfyUI 明明不在还白花一次文本 API。
        autostart = bool(settings.get("comfy_autostart", True))
        ready = self.ensure_running(launch=autostart)
        if not ready.get("available"):
            parts = [
                str(ready.get("detail") or "").strip(),
                str(ready.get("launchError") or "").strip(),
            ]
            tail = str(ready.get("logTail") or "").strip()
            message = "；".join(part for part in parts if part) or (
                "ComfyUI 没在跑，自动启动也没成功。先双击 启动ComfyUI.bat，等窗口加载完再试。"
            )
            if tail:
                message = f"{message}。日志末尾：{tail[-320:]}"
            raise ProviderError(message, status=503, detail=tail[:1500])

        # 本地 SDXL 的 CLIP 只认英文：中文会被静默忽略，出一张完全无关的图。
        from .poses import _has_cjk, to_english_prompt  # 延迟导入，避免循环

        translated = False
        if _has_cjk(prompt):
            prompt = to_english_prompt(prompt, self.config)
            translated = True

        # ControlNet 输入图：姿势点集现渲，或者直接用传进来的图片
        control_image_name = ""
        pose_rendered = False
        control_pose = control.get("control_pose")
        control_path = control.get("control_image")
        if isinstance(control_pose, dict) and control_pose:
            from .poses import render_image

            image = render_image(control_pose, size=1024)
            buffer = _png_bytes(image)
            control_image_name = self._stage_input(buffer)
            pose_rendered = True
        elif isinstance(control_path, (str, Path)) and Path(control_path).exists():
            suffix = Path(control_path).suffix or ".png"
            control_image_name = self._stage_input(Path(control_path).read_bytes(), suffix)

        nodes = list(REQUIRED_NODES)
        if control_image_name and controlnet_name:
            nodes += ["ControlNetLoader", "ControlNetApplyAdvanced", "LoadImage"]
        if lora:
            nodes += ["LoraLoader"]

        # 角色参考图：装了 IP-Adapter 就真的接进去用
        ip_model = str(control.get("ipadapter_model") or settings.get("comfy_ipadapter") or "").strip()
        clip_vision = str(control.get("clip_vision") or settings.get("comfy_clip_vision") or "").strip()
        ip_weight = float(
            control.get("ipadapter_weight") or settings.get("comfy_ipadapter_weight") or 0.8
        )
        ip_image_name = ""
        ip_source = control.get("ipadapter_image")
        if isinstance(ip_source, (str, Path)) and Path(ip_source).exists():
            ip_image_name = self._stage_input(
                Path(ip_source).read_bytes(), Path(ip_source).suffix or ".png"
            )
        elif reference_image_paths:
            first = next((p for p in reference_image_paths if Path(p).exists()), None)
            if first is not None:
                ip_image_name = self._stage_input(
                    Path(first).read_bytes(), Path(first).suffix or ".png"
                )
        if ip_image_name and ip_model:
            nodes += ["CLIPVisionLoader", "IPAdapterModelLoader", "IPAdapterAdvanced"]

        # 只锁脸：遮罩按出图画布尺寸生成，盖住脸大概所在的区域
        use_mask = control.get("ipadapter_mask")
        if use_mask is None:
            use_mask = bool(settings.get("comfy_ipadapter_mask", True))
        mask_name = ""
        if ip_image_name and ip_model and use_mask:
            mask_name = self._stage_input(_face_mask_png(width, height))
            nodes += ["ImageToMask"]

        self._require_nodes(tuple(nodes))

        warnings: list[str] = []
        if reference_image_paths and not (ip_image_name and ip_model):
            warnings.append(
                "参考图没有进入生成：没配 IP-Adapter 模型（设置 → ComfyUI → IPAdapter）"
            )
        if control_image_name and not controlnet_name:
            warnings.append("给了 ControlNet 输入图但没配 ControlNet 模型，已忽略")
            control_image_name = ""

        graph = self.build_sdxl_graph(
            positive=prompt,
            negative=negative,
            width=width,
            height=height,
            seed=seed,
            steps=steps,
            cfg=cfg,
            ckpt=ckpt,
            controlnet=controlnet_name if control_image_name else "",
            control_image=control_image_name,
            control_strength=strength,
            lora=lora,
            lora_weight=lora_weight,
            ipadapter_model=ip_model if ip_image_name else "",
            ipadapter_image=ip_image_name,
            ipadapter_weight=ip_weight,
            ipadapter_mask=mask_name if ip_image_name else "",
            clip_vision=clip_vision,
        )

        prompt_id = self.queue(graph)
        LOG.info("comfy 已排队 prompt_id=%s ckpt=%s %dx%d seed=%s", prompt_id, ckpt, width, height, seed)
        entry = self.wait(prompt_id)
        images = self.fetch_images(entry)
        if not images:
            raise ProviderError(
                "ComfyUI 跑完了但没有出图（检查工作流里有没有 SaveImage）。", status=502
            )

        results: list[dict[str, Any]] = []
        for index, (raw, filename) in enumerate(images):
            meta: dict[str, Any] = {
                "provider": "comfyui",
                "channel": "local",
                "requestedModel": ckpt,
                "returnedModel": ckpt,
                "size": f"{width}x{height}",
                "index": index,
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "promptId": prompt_id,
                "filename": filename,
                "translated": translated,
                "poseRendered": pose_rendered,
                "lora": lora,
                "controlStrength": strength if control_image_name else 0.0,
                "ipAdapter": ip_model if ip_image_name else "",
                "ipAdapterWeight": ip_weight if ip_image_name else 0.0,
                "ipAdapterMask": bool(mask_name),
                "usage": {},
            }
            if warnings:
                meta["warnings"] = list(warnings)
            results.append({"bytes": raw, "meta": meta})
        if warnings:
            LOG.warning("comfy 出图警告：%s", "；".join(warnings))
        return results

    # ------------------------------------------------------------------
    # VideoProvider（占位）
    # ------------------------------------------------------------------
    def create_video_task(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise ProviderError(
            "本地视频通道还没接上（LTX-Video 工作流待做）。视频请继续走方舟。",
            status=501,
        )

    def get_video_task(self, provider_task_id: str, *, channel: str = "") -> dict[str, Any]:
        raise ProviderError("本地视频通道还没接上。", status=501)

    def download_video(self, url: str) -> bytes:
        raise ProviderError("本地视频通道还没接上。", status=501)


def _png_bytes(image: Any) -> bytes:
    import io

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
