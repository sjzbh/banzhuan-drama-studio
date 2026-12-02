"""姿势库：骨架的存储、渲染与出图。

三层职责：
    1. **库**   —— 读 vault/poses/library 下的 index.jsonl，对外给列表/详情
    2. **渲染** —— 坐标 → OpenPose BODY_18 控制图（PIL 画，无第三方依赖）
    3. **出图** —— 骨架 + 提示词 → 本地 ComfyUI（SDXL + ControlNet）→ 存回 vault

为什么单独拆一个模块：
    骨架不是"一次性中间产物"，而是可积累的资产。它和人物卡、场景卡平级，
    所以要有自己的库、自己的索引，而不是塞在流水线里。
"""

from __future__ import annotations

import json
import shutil
import time
import urllib.parse
import urllib.request
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from .config import Config
from .store import Library
from .utils import atomic_write_json, atomic_write_text, clip_text, now_iso

# OpenPose BODY_18 关节点（顺序必须和 ControlNet 预期一致）
JOINTS = [
    "nose", "neck",
    "Rshoulder", "Relbow", "Rwrist",
    "Lshoulder", "Lelbow", "Lwrist",
    "Rhip", "Rknee", "Rankle",
    "Lhip", "Lknee", "Lankle",
    "Reye", "Leye", "Rear", "Lear",
]

LIMBS = [
    (1, 2), (1, 5), (2, 3), (3, 4), (5, 6), (6, 7),
    (1, 8), (8, 9), (9, 10), (1, 11), (11, 12), (12, 13),
    (1, 0), (0, 14), (14, 16), (0, 15), (15, 17),
]

COLORS = [
    (255, 0, 0), (255, 85, 0), (255, 170, 0), (255, 255, 0), (170, 255, 0), (85, 255, 0),
    (0, 255, 0), (0, 255, 85), (0, 255, 170), (0, 255, 255), (0, 170, 255), (0, 85, 255),
    (0, 0, 255), (85, 0, 255), (170, 0, 255), (255, 0, 255), (255, 0, 170), (255, 0, 85),
]

STICK = 14      # 线宽。太细模型会无视骨架，实测 4px 基本不生效。
JOINT_R = 9


def render_image(pose: dict[str, list[float]], size: int = 1024) -> Image.Image:
    image = Image.new("RGB", (size, size), (0, 0, 0))
    draw = ImageDraw.Draw(image)
    points: dict[int, tuple[float, float]] = {}
    for index, name in enumerate(JOINTS):
        value = pose.get(name)
        if not value or len(value) < 2:
            continue
        points[index] = (float(value[0]) * size, float(value[1]) * size)
    for order, (a, b) in enumerate(LIMBS):
        if a in points and b in points:
            draw.line([points[a], points[b]], fill=COLORS[order % len(COLORS)], width=STICK)
    for point in points.values():
        draw.ellipse(
            [point[0] - JOINT_R, point[1] - JOINT_R, point[0] + JOINT_R, point[1] + JOINT_R],
            fill=(255, 255, 255),
        )
    return image


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text or ""))


def to_english_prompt(text: str, config: Config) -> str:
    """把中文提示词翻成 SDXL 认的英文。

    为什么必须做：SDXL 的 CLIP 只认英文。中文提示词不会报错，只会被
    **静默忽略**，然后出一张和描述完全无关的图——比报错难查得多。
    云端 Seedream 认中文，所以两段式里中文留给云端，英文给本地。
    """
    text = str(text or "").strip()
    if not text or not _has_cjk(text):
        return text
    try:
        from .providers import DeepSeekClient

        client = DeepSeekClient(config)
        settings = config.load_settings()
        data = client.chat_json(
            [
                {
                    "role": "system",
                    "content": (
                        "你是 Stable Diffusion 提示词工程师。把用户的中文画面描述"
                        "改写成一条英文 SDXL 提示词：逗号分隔的关键词短语，不要整句，"
                        "保留人物、服装、动作、场景、光线、风格。只输出 JSON。"
                    ),
                },
                {"role": "user", "content": text},
            ],
            model=str(settings.get("deepseek_model") or ""),
            temperature=0.2,
            max_tokens=400,
        )
        english = str(data.get("prompt") or data.get("english") or "").strip()
        if english:
            return english
    except Exception:  # noqa: BLE001 - 翻译失败不阻断出图，退回原文
        pass
    return text


class PoseService:
    def __init__(self, config: Config, library: Library) -> None:
        self.config = config
        self.library = library
        self.root = config.poses_dir
        self.library_dir = config.poses_library_dir
        self.index_file = self.library_dir / "index.jsonl"
        for path in (self.root, self.library_dir):
            path.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # 库
    # ------------------------------------------------------------------
    def _read_index(self) -> list[dict[str, Any]]:
        if not self.index_file.exists():
            return []
        items: list[dict[str, Any]] = []
        try:
            for line in self.index_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and record.get("id"):
                    items.append(record)
        except OSError:
            return []
        return items

    def _public(self, record: dict[str, Any]) -> dict[str, Any]:
        pose_id = str(record.get("id") or "")
        return {
            "id": pose_id,
            "people": record.get("people") or 1,
            "heightPct": record.get("heightPct") or 0,
            "signature": record.get("signature") or "",
            "source": record.get("source") or {},
            "tags": record.get("tags") or [],
            "name": record.get("name") or pose_id,
            "thumbUrl": f"/media/poses/{pose_id}.png",
            "created": record.get("created") or "",
        }

    def list(self, query: str = "", limit: int = 600) -> dict[str, Any]:
        needle = str(query or "").strip().casefold()
        items = self._read_index()
        public = [self._public(record) for record in items]
        if needle:
            public = [
                item
                for item in public
                if needle
                in " ".join(
                    [
                        item["id"],
                        item["name"],
                        " ".join(item["tags"]),
                        str(item["source"].get("bvid") or ""),
                    ]
                ).casefold()
            ]
        public.sort(key=lambda item: item["id"], reverse=True)
        total = len(public)
        public = public[: max(1, min(limit, 2000))]
        return {
            "items": public,
            "total": total,
            "stats": {
                "library": len(items),
                "sources": len({str(record.get("source", {}).get("bvid") or "") for record in items} - {""}),
            },
            "comfy": self.comfy_status(),
        }

    def get(self, pose_id: str) -> dict[str, Any] | None:
        for record in self._read_index():
            if str(record.get("id")) == str(pose_id):
                data = dict(record)
                data.update(self._public(record))
                data["png"] = str(self.library_dir / f"{pose_id}.png")
                return data
        return None

    def save(self, *, name: str, pose: dict[str, list[float]], tags: list[str] | None = None,
             source: dict[str, Any] | None = None) -> dict[str, Any]:
        cleaned: dict[str, list[float]] = {}
        for joint in JOINTS:
            value = pose.get(joint)
            if not value or len(value) < 2:
                continue
            try:
                cleaned[joint] = [round(float(value[0]), 5), round(float(value[1]), 5)]
            except (TypeError, ValueError):
                continue
        if len(cleaned) < 6:
            raise ValueError("关节太少，至少给 6 个点")
        existing = self._read_index()
        seq = len(existing) + 1
        pose_id = f"p{seq:04d}"
        while (self.library_dir / f"{pose_id}.png").exists():
            seq += 1
            pose_id = f"p{seq:04d}"
        record = {
            "id": pose_id,
            "name": clip_text(name or pose_id, 40),
            "tags": [str(tag).strip()[:20] for tag in (tags or []) if str(tag).strip()][:12],
            "source": source or {"platform": "manual"},
            "people": 1,
            "heightPct": 0,
            "signature": "",
            "created": now_iso(),
            "pose": cleaned,
        }
        render_image(cleaned).save(self.library_dir / f"{pose_id}.png")
        with self.index_file.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        atomic_write_json(self.library_dir / f"{pose_id}.json", record)
        return self._public(record)

    def delete(self, pose_id: str) -> None:
        records = self._read_index()
        keep = [record for record in records if str(record.get("id")) != str(pose_id)]
        if len(keep) == len(records):
            raise KeyError("姿势不存在")
        atomic_write_text(
            self.index_file,
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in keep),
        )
        for suffix in (".png", ".json"):
            path = self.library_dir / f"{pose_id}{suffix}"
            if path.exists():
                try:
                    path.unlink()
                except OSError:
                    pass

    def score(self, image_id: str, pose_id: str) -> dict[str, Any]:
        """给一张库里的图打姿态分：它离目标骨架有多近。"""
        from . import pose_vision

        record = self.get(pose_id)
        if not record:
            raise KeyError("姿势不存在")
        image = self.library.get_image(image_id)
        if not image:
            raise KeyError("影像不存在")
        path = self.config.images_dir / image.file
        pose = pose_vision.extract_pose(path, self.config.models_dir)
        result = pose_vision.similarity(record["pose"], pose or {})
        result["imageId"] = image_id
        result["poseId"] = pose_id
        return result

    def rank(self, image_ids: list[str], pose_id: str) -> list[dict[str, Any]]:
        rows = [self.score(image_id, pose_id) for image_id in image_ids]
        rows.sort(key=lambda row: row.get("score") or 0, reverse=True)
        return rows

    # ------------------------------------------------------------------
    # ComfyUI
    # ------------------------------------------------------------------
    def _settings(self) -> dict[str, Any]:
        return self.config.load_settings()

    def comfy_status(self) -> dict[str, Any]:
        settings = self._settings()
        host = str(settings.get("comfy_host") or "").strip()
        if not host:
            return {"available": False, "host": "", "detail": "未配置 ComfyUI 地址"}
        try:
            with urllib.request.urlopen(f"{host.rstrip('/')}/system_stats", timeout=3) as response:
                stats = json.loads(response.read().decode("utf-8"))
            devices = stats.get("devices") or [{}]
            return {
                "available": True,
                "host": host,
                "device": devices[0].get("name") or "",
                "vramFreeGb": round((devices[0].get("vram_free") or 0) / 1024**3, 2),
            }
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "host": host, "detail": str(exc)[:120]}

    def models(self) -> dict[str, Any]:
        """列出本机可用的底模。

        只把和 SDXL ControlNet 兼容的标成可用；视频模型、SD1.5 这些虽然也
        在 checkpoints 目录里，但挂上 SDXL 的 ControlNet 会直接报错。
        """
        settings = self._settings()
        host = str(settings.get("comfy_host") or "").strip().rstrip("/")
        current = str(settings.get("comfy_ckpt") or "")
        names: list[str] = []
        if host:
            try:
                with urllib.request.urlopen(f"{host}/object_info/CheckpointLoaderSimple", timeout=8) as response:
                    info = json.loads(response.read().decode("utf-8"))
                names = list(info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0])
            except Exception:  # noqa: BLE001
                names = []
        if not names:
            names = [current] if current else []
        # 明显不是图像底模的，标成不可用
        blocked = ("ltx-video", "v1-5", "svd", "hunyuan-video", "wan2")
        items = []
        for name in names:
            lower = name.lower()
            compatible = not any(token in lower for token in blocked)
            items.append({"name": name, "compatible": compatible, "current": name == current})
        items.sort(key=lambda item: (not item["current"], not item["compatible"], item["name"]))
        return {"models": items, "current": current}

    def _workflow(self, image_name: str, prompt: str, negative: str, seed: int, steps: int,
                  cfg: float, strength: float, ckpt: str = "") -> dict[str, Any]:
        settings = self._settings()
        checkpoint = ckpt or str(settings.get("comfy_ckpt") or "sd_xl_base_1.0.safetensors")
        control = str(settings.get("comfy_controlnet") or "controlnet-openpose-sdxl.safetensors")
        return {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
            "2": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["1", 1]}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["1", 1]}},
            "4": {"class_type": "ControlNetLoader", "inputs": {"control_net_name": control}},
            "5": {"class_type": "LoadImage", "inputs": {"image": image_name}},
            "6": {
                "class_type": "ControlNetApplyAdvanced",
                "inputs": {
                    "positive": ["2", 0], "negative": ["3", 0],
                    "control_net": ["4", 0], "image": ["5", 0],
                    "strength": float(strength), "start_percent": 0.0, "end_percent": 1.0,
                },
            },
            "7": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
            "8": {
                "class_type": "KSampler",
                "inputs": {
                    "model": ["1", 0], "positive": ["6", 0], "negative": ["6", 1],
                    "latent_image": ["7", 0], "seed": int(seed), "steps": int(steps), "cfg": float(cfg),
                    "sampler_name": "dpmpp_2m", "scheduler": "karras", "denoise": 1.0,
                },
            },
            "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["1", 2]}},
            "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": "pose"}},
        }

    def generate(
        self,
        *,
        pose_id: str,
        prompt: str,
        negative: str = "",
        seed: int = 0,
        steps: int = 28,
        cfg: float = 6.5,
        strength: float = 1.0,
        title: str = "姿势出图",
        timeout: int = 600,
        ckpt: str = "",
    ) -> dict[str, Any]:
        record = self.get(pose_id)
        if not record:
            raise KeyError("姿势不存在")
        prompt = str(prompt or "").strip()
        if not prompt:
            raise ValueError("提示词不能为空")
        # 本地 SDXL 不认中文：中文会被静默忽略，出一张无关的图。
        prompt_en = to_english_prompt(prompt, self.config)
        settings = self._settings()
        host = str(settings.get("comfy_host") or "").strip().rstrip("/")
        input_dir = Path(str(settings.get("comfy_input_dir") or "").strip() or ".")
        if not host:
            raise ValueError("还没配置 ComfyUI 地址（设置 → ComfyUI）")
        if not input_dir.is_dir():
            raise ValueError(f"ComfyUI 的 input 目录不存在：{input_dir}")

        # 骨架图重新渲染一遍（库里的 png 可能是 512 的旧版），保证线宽一致
        image = render_image(record["pose"])
        image_name = f"pose_{uuid.uuid4().hex[:10]}.png"
        image.save(input_dir / image_name)

        workflow = self._workflow(image_name, prompt_en, negative, seed or int(time.time()) % 100000,
                                  steps, cfg, strength, ckpt=ckpt)
        client_id = uuid.uuid4().hex
        payload = json.dumps({"prompt": workflow, "client_id": client_id}).encode("utf-8")
        request = urllib.request.Request(
            f"{host}/prompt", data=payload, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            prompt_id = json.loads(response.read().decode("utf-8")).get("prompt_id")
        if not prompt_id:
            raise ValueError("ComfyUI 没有返回任务 id")

        deadline = time.time() + timeout
        entry: dict[str, Any] = {}
        while time.time() < deadline:
            time.sleep(2.5)
            try:
                with urllib.request.urlopen(f"{host}/history/{prompt_id}", timeout=20) as response:
                    history = json.loads(response.read().decode("utf-8"))
            except Exception:
                continue
            if prompt_id in history:
                entry = history[prompt_id]
                break
        if not entry:
            raise ValueError("ComfyUI 超时，没有出图（可能是显存不够或被队列卡住）")

        saved: list[dict[str, Any]] = []
        for node_output in (entry.get("outputs") or {}).values():
            for item in node_output.get("images") or []:
                query = (
                    f"/view?filename={urllib.parse.quote(item['filename'])}"
                    f"&subfolder={urllib.parse.quote(item.get('subfolder') or '')}&type=output"
                )
                with urllib.request.urlopen(f"{host}{query}", timeout=120) as response:
                    raw = response.read()
                asset = self.library.add_image_bytes(
                    raw,
                    title=f"{title} · {pose_id}",
                    prompt_id=None,
                    categories={},
                    tags=["姿势出图", pose_id],
                    source="comfyui",
                    model=str(settings.get("comfy_ckpt") or "sdxl"),
                    provider_meta={
                        "provider": "comfyui",
                        "poseId": pose_id,
                        "seed": seed,
                        "steps": steps,
                        "cfg": cfg,
                        "strength": strength,
                    },
                )
                saved.append(asset)
        if not saved:
            raise ValueError("ComfyUI 没返回图片")
        return {"images": saved, "poseId": pose_id, "prompt": prompt, "promptEn": prompt_en}



