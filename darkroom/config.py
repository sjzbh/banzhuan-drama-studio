"""Runtime paths and provider settings.

Secrets are deliberately kept in a separate file and are never returned by
the public settings API.  The browser only ever learns whether a key exists.
"""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .utils import atomic_write_json, read_json

VOICE_GENDERS = ("male", "female", "neutral", "unknown")
VOICE_AGE_BANDS = ("child", "teen", "adult", "middle", "elder", "")
COST_PRICE_KINDS = ("image", "video", "audio", "text")


def normalize_cost_prices(value: Any) -> dict[str, float]:
    """成本单价覆盖（元）：只收 image/video/audio/text 四类非负数。"""
    prices: dict[str, float] = {}
    if not isinstance(value, dict):
        return prices
    for kind in COST_PRICE_KINDS:
        if kind not in value or isinstance(value.get(kind), bool):
            continue
        try:
            number = float(value[kind])
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number >= 0:
            prices[kind] = round(number, 4)
    return prices


def normalize_voice_library(value: Any) -> list[dict[str, Any]]:
    """音色库：``[{id, label, gender, ageBand, default, note}]``。

    只做数据清洗，不做业务判断——「这个音色适不适合这个角色」在 voice.py 里判。
    """
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in value if isinstance(value, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        voice_id = str(item.get("id") or item.get("voice") or "").strip()
        if not voice_id or voice_id in seen:
            continue
        seen.add(voice_id)
        gender = str(item.get("gender") or "").strip().lower()
        if gender not in VOICE_GENDERS:
            gender = ""
        age = str(item.get("ageBand") or item.get("age") or "").strip().lower()
        if age not in VOICE_AGE_BANDS:
            age = ""
        items.append(
            {
                "id": voice_id[:120],
                "label": str(item.get("label") or "").strip()[:60],
                "gender": gender,
                "ageBand": age,
                "default": bool(item.get("default")),
                "note": str(item.get("note") or "").strip()[:160],
            }
        )
    return items[:80]

DEFAULT_SETTINGS: dict[str, Any] = {
    "base_url": "https://ark.cn-beijing.volces.com/api/v3",
    "plan_base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
    "prefer_plan": True,
    "plan_image_model": "doubao-seedream-5.5",
    "plan_video_model": "doubao-seedance-2.5",
    "image_model": "doubao-seedream-5-5-261028",
    "video_model": "doubao-seedance-2-5-260628",
    "text_provider": "deepseek",
    "text_model": "deepseek-v4-1-flash-261017",
    "deepseek_base_url": "https://api.deepseek.com",
    "deepseek_model": "deepseek-flash",
    "scan_model": "deepseek-chat",
    "default_image_size": "2048x2048",
    "default_video_resolution": "720p",
    "default_video_duration": 5,
    # LoRA 训练器：留空 = 没装（工作台只备数据集、导出训练包）。
    # 填一条可执行命令，{dataset} {output} {config} {name} 会被替换。
    "lora_trainer": "",
    # 训练底模，写进 train.toml 的 pretrained_model_name_or_path。
    "lora_base_model": "",
    # 生成完的 LoRA 顺手拷进 ComfyUI 的 loras 目录（留空 = 不拷）。
    "lora_comfy_dir": "",
    # 本地 ComfyUI：姿势出图走它（SDXL + ControlNet），而不是云端。
    "comfy_host": "http://127.0.0.1:8188",
    "comfy_input_dir": os.environ.get("COMFYUI_INPUT_DIR", ""),
    "comfy_ckpt": "sd_xl_base_1.0.safetensors",
    "comfy_controlnet": "controlnet-openpose-sdxl.safetensors",
    # 角色参考图走 IP-Adapter：装了之后人物卡的参考图才会真的进入生成。
    # 留空 = 不启用（出图时会提示"参考图没有进入生成"）。
    "comfy_ipadapter": "ip-adapter-plus-face_sdxl_vit-h.safetensors",
    "comfy_clip_vision": "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors",
    # SDXL 的 IP-Adapter 在 0.6~0.9 之间比较稳；到 1.0 容易把构图也拽过去。
    "comfy_ipadapter_weight": 0.8,
    # 只让脸吃 IP-Adapter：按画布生成一张居中的软边遮罩接到 attn_mask。
    # 关掉的话参考图的背景色会渗到整个画面（实测：绿背景参考会把所有场景压成绿调）。
    "comfy_ipadapter_mask": True,
    # 本地通道没起来时要不要自动拉起。脚本别换成 run_amd_gpu_enable_dynamic_vram.bat：
    # 那台机器上 Dynamic VRAM 会静默产出损坏画面，启动ComfyUI.bat 里已经写成注释了。
    "comfy_autostart": True,
    "comfy_launch_bat": os.environ.get("COMFYUI_LAUNCH_BAT", ""),
    # 拉起后等多久算就绪（秒）。模型加载慢，别调太小。
    "comfy_launch_timeout": 120,
    # 出图通道：ark = 云端 Seedream（认中文、按张计费）；comfy = 本机 SDXL（只认英文、免费但慢）。
    # 默认 ark，所以不配置时行为和以前完全一致。
    "image_provider": "ark",
    # 主备路由：主通道失败（额度/鉴权/超时/审核）时自动换到这里；空 = 不启用。
    "image_fallback_provider": "",
    # 出视频通道：目前只有 ark。comfy 的 LTX 通道接口留好了，工作流还没做。
    "video_provider": "ark",
    # 文本主备：text_provider 失败后自动换到这里；空 = 不启用。
    "text_fallback_provider": "",
    # Provider 层重试策略：仅重试超时/上游 5xx，配额/鉴权/内容审核快速失败。
    "retry_max_attempts": 3,
    "retry_base_delay": 0.8,
    "request_timeout": 300,
    "chapter_source_dir": "",
    # 空 = 每个上游请求都直连。Windows 上 Python 的 urllib 会读 IE/系统代理，
    # 代理没启动时会以 WinError 10061 拒绝连接，看起来像"方舟连不上"。
    # 确实需要经代理时填 http://127.0.0.1:7890 这种地址。
    "network_proxy": "",
    # full = 把导演知识库、场景卡、台词规范全塞进每镜的长提示词；
    # lean = 只留这一镜真正需要的东西。T1 实测（docs/T1_AB_RESULT.md）：
    # 同一首帧下 lean 的身份分数不输 full，字数少 73%，所以默认走 lean。
    "prompt_mode": "lean",
    # 同一拍的多个镜头是否自动按「连续拍」处理：上一镜末帧自动接下一镜首帧；
    # 换拍（新地点/新场次）自动重起新链。默认关，避免替作者决定剪辑方式。
    "continuityAutoChain": False,
    # 生成关键帧/视频前，要求先有“与当前分镜一致且已人工确认”的零成本 Animatic 预演。
    # 默认关；单集可在「06 预演」卡用 requireAnimaticConfirm 单独覆盖。
    "requireAnimaticConfirm": False,
    # 关键帧候选生成后自动按等级选一张设为首帧；人工在 UI 里点选后不再覆盖。
    "auto_pick_keyframe": True,
    # 自动选帧时是否再用视觉模型审一遍（人数/朝向/对坐）。需要 DeepSeek Key。
    "vision_audit": True,
    # 自动选帧全被否时，是否自动重出一轮（不等人）。2026-11-28：人只参与，不做审批。
    "auto_retry_keyframe": True,
    # 自动重试轮数，1 轮约等于多花 2 张图；上限 2。
    "auto_retry_rounds": 1,
    # 镜头级参考包预算：单镜累计候选图上限（0 表示不限图数）。
    "reference_max_images": 8,
    # 单镜定向重抽次数上限（0 表示关闭定向重抽，不是无限）。
    "reference_max_rerolls": 2,
    # 单镜累计花费上限（元；0 表示不按金额限制）。价格取成本卡 image 单价。
    "reference_budget_yuan": 0.0,
    # 配音层已接回流水线；voiceRoot 指向可选的本地 TTS 引擎/venv 目录。
    # 留空时用 doubao-api（Seed-Audio）或自动探测。
    "voiceRoot": "",
    "voiceWorkersDir": "",
    "voiceModelRoot": "",
    "voicePython": "",
    "voiceEngine": "fake",
    "voicePythons": {},
    "voiceTakes": 1,
    # 旧字段：曾用于整集配音切换 prompt/split。现已收敛为「整集只走常规模式，
    # split 仅由单句精修按钮显式触发」，保留字段只为兼容旧 settings.json。
    "voiceSegmentMode": "prompt",
    # 生成计划/定稿前，缺性别/缺声线的角色自动交给文本模型推断一次（不再人工查）。
    "autoVoiceCasting": True,
    # 台词数 >= 这个值算主要角色：独立设计音色；不够的进群演音色池复用。
    "voiceMajorLines": 8,
    # 群演音色池里一把音色最多给几个角色共用。
    "voicePoolReuse": 3,
    # 常驻 worker：模型只加载一次，之后逐句走同一进程（CPU 上从 ~35s/句降到 ~15s/句）。
    # 旧 worker 不认 --serve 时会自动退回「一句一进程」。
    "voiceServer": True,
    "voiceServerTimeout": 900,
    # 豆包音频（方舟 /contents/generations）：和出图共用 ARK Key，不占本机内存。
    "doubaoAudioModel": "doubao-seed-audio-1-5-261128",
    "doubaoBaseUrl": "",
    "doubaoVoice": "",
    # 音色库：id + 性别 + 年龄带，用于「按角色类型选音色」和性别校验。
    # 例：{"id": "zh_male_xxx", "label": "男中低·沉稳", "gender": "male", "ageBand": "middle", "default": false}
    "voiceLibrary": [],
    # 成本单价覆盖（元）：image=元/张，video=元/秒，audio=元/次，text=元/次。
    # 留空 = 用 darkroom/cost.py 内置默认价（仅估算/对账用，以真实账单为准）。
    "costPrices": {},
}

ALLOWED_SETTING_KEYS = set(DEFAULT_SETTINGS)

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # One-folder/one-file PyInstaller: web assets live in the bundle, while
    # user data stays next to the executable (never inside _MEIPASS).
    EXE_ROOT = Path(sys.executable).resolve().parent
    BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", EXE_ROOT)).resolve()
    PROJECT_ROOT = BUNDLE_ROOT
    DEFAULT_VAULT = EXE_ROOT / "vault"
    WEB_ROOT = BUNDLE_ROOT / "web"
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    DEFAULT_VAULT = PROJECT_ROOT / "vault"
    WEB_ROOT = PROJECT_ROOT / "web"


def local_data_root() -> Path:
    """本机数据根目录：``%LOCALAPPDATA%\\BanzhuanStudio``。

    老版本的目录叫 ``PromptDarkroom``；第一次运行时如果能改名就就地改过去，
    改不动（旧进程占用等）就继续用老目录，保证数据不丢。
    """
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    new = base / "BanzhuanStudio"
    legacy = base / "PromptDarkroom"
    if not new.exists() and legacy.is_dir():
        try:
            legacy.rename(new)
        except OSError:
            return legacy
    return new


class Config:
    def __init__(self, vault_dir: str | Path | None = None) -> None:
        self.project_root = PROJECT_ROOT
        self.web_root = WEB_ROOT
        self.vault_dir = Path(
            vault_dir
            or os.environ.get("BANZHUAN_VAULT")
            or os.environ.get("PROMPT_DARKROOM_VAULT")  # 旧变量名，保留到 0.3
            or DEFAULT_VAULT
        ).resolve()
        self.prompts_dir = self.vault_dir / "prompts"
        self.characters_dir = self.vault_dir / "characters"
        self.images_dir = self.vault_dir / "images"
        self.thumb_dir = self.vault_dir / "thumbs"
        self.videos_dir = self.vault_dir / "videos"
        self.tasks_dir = self.vault_dir / "tasks"
        self.episodes_dir = self.vault_dir / "episodes"
        self.shorts_dir = self.vault_dir / "shorts"
        self.chapters_dir = self.vault_dir / "chapters"
        self.voices_dir = self.vault_dir / "voices"
        self.logs_dir = self.vault_dir / "logs"
        self.loras_dir = self.vault_dir / "loras"
        self.lora_datasets_dir = self.vault_dir / "exports" / "lora"
        self.animatic_dir = self.vault_dir / "animatic"
        self.previs_dir = self.vault_dir / "previs"
        self.poses_dir = self.vault_dir / "poses"
        self.poses_library_dir = self.poses_dir / "library"
        self.models_dir = self.vault_dir / "models"
        self.taxonomy_file = self.vault_dir / "taxonomy.json"
        self.settings_file = self.vault_dir / "settings.json"
        self.secrets_file = self.vault_dir / ".secrets.json"
        for directory in (
            self.vault_dir,
            self.prompts_dir,
            self.characters_dir,
            self.images_dir,
            self.thumb_dir,
            self.videos_dir,
            self.tasks_dir,
            self.episodes_dir,
            self.shorts_dir,
            self.chapters_dir,
            self.voices_dir,
            self.logs_dir,
            self.loras_dir,
            self.lora_datasets_dir,
            self.animatic_dir,
            self.previs_dir,
            self.poses_dir,
            self.poses_library_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # settings
    # ------------------------------------------------------------------
    def load_settings(self) -> dict[str, Any]:
        raw = read_json(self.settings_file, {})
        if not isinstance(raw, dict):
            raw = {}
        settings = dict(DEFAULT_SETTINGS)
        for key in ALLOWED_SETTING_KEYS:
            if key in raw:
                settings[key] = raw[key]
        settings["base_url"] = str(settings.get("base_url") or DEFAULT_SETTINGS["base_url"]).rstrip("/")
        settings["plan_base_url"] = str(settings.get("plan_base_url") or DEFAULT_SETTINGS["plan_base_url"]).rstrip("/")
        settings["prefer_plan"] = bool(settings.get("prefer_plan", True))
        settings["plan_image_model"] = str(settings.get("plan_image_model") or DEFAULT_SETTINGS["plan_image_model"])
        settings["plan_video_model"] = str(settings.get("plan_video_model") or DEFAULT_SETTINGS["plan_video_model"])
        settings["image_model"] = str(settings.get("image_model") or DEFAULT_SETTINGS["image_model"])
        settings["video_model"] = str(settings.get("video_model") or DEFAULT_SETTINGS["video_model"])
        settings["text_provider"] = "ark" if str(settings.get("text_provider") or "").lower() == "ark" else "deepseek"
        settings["text_model"] = str(settings.get("text_model") or DEFAULT_SETTINGS["text_model"])
        settings["deepseek_base_url"] = str(settings.get("deepseek_base_url") or DEFAULT_SETTINGS["deepseek_base_url"]).rstrip("/")
        settings["deepseek_model"] = str(settings.get("deepseek_model") or DEFAULT_SETTINGS["deepseek_model"])
        try:
            settings["request_timeout"] = max(30, min(900, int(settings.get("request_timeout", 300))))
        except (TypeError, ValueError):
            settings["request_timeout"] = 300
        try:
            settings["default_video_duration"] = 10 if int(settings.get("default_video_duration", 5)) >= 10 else 5
        except (TypeError, ValueError):
            settings["default_video_duration"] = 5
        settings["chapter_source_dir"] = str(settings.get("chapter_source_dir") or "").strip()
        # 空 = 直连，不继承 Windows 的 IE/系统代理（Clash 之类的 127.0.0.1:7890 没开时，
        # 走系统代理会让所有上游请求在连接阶段被拒）。需要代理时填 http://host:port。
        settings["network_proxy"] = str(settings.get("network_proxy") or "").strip()
        settings["prompt_mode"] = (
            "lean" if str(settings.get("prompt_mode") or "").strip().lower() == "lean" else "full"
        )
        settings["continuityAutoChain"] = bool(settings.get("continuityAutoChain", False))
        settings["requireAnimaticConfirm"] = bool(settings.get("requireAnimaticConfirm", False))
        settings["image_provider"] = (
            "comfy"
            if str(settings.get("image_provider") or "").strip().lower() == "comfy"
            else "ark"
        )
        settings["video_provider"] = (
            "comfy"
            if str(settings.get("video_provider") or "").strip().lower() == "comfy"
            else "ark"
        )
        image_fallback = str(settings.get("image_fallback_provider") or "").strip().lower()
        settings["image_fallback_provider"] = (
            image_fallback
            if image_fallback in {"ark", "comfy"} and image_fallback != settings["image_provider"]
            else ""
        )
        text_fallback = str(settings.get("text_fallback_provider") or "").strip().lower()
        settings["text_fallback_provider"] = (
            text_fallback
            if text_fallback in {"ark", "deepseek"} and text_fallback != settings["text_provider"]
            else ""
        )
        try:
            settings["retry_max_attempts"] = max(1, min(6, int(settings.get("retry_max_attempts", 3))))
        except (TypeError, ValueError):
            settings["retry_max_attempts"] = 3
        try:
            settings["retry_base_delay"] = max(0.0, min(10.0, float(settings.get("retry_base_delay", 0.8))))
        except (TypeError, ValueError):
            settings["retry_base_delay"] = 0.8
        settings["comfy_autostart"] = bool(settings.get("comfy_autostart", True))
        settings["comfy_launch_bat"] = str(settings.get("comfy_launch_bat") or "").strip()
        settings["comfy_ipadapter"] = str(
            settings.get("comfy_ipadapter", DEFAULT_SETTINGS["comfy_ipadapter"]) or ""
        ).strip()
        settings["comfy_clip_vision"] = str(
            settings.get("comfy_clip_vision", DEFAULT_SETTINGS["comfy_clip_vision"]) or ""
        ).strip()
        try:
            settings["comfy_ipadapter_weight"] = min(
                2.0, max(0.0, float(settings.get("comfy_ipadapter_weight", 0.8)))
            )
        except (TypeError, ValueError):
            settings["comfy_ipadapter_weight"] = 0.8
        try:
            settings["comfy_launch_timeout"] = max(
                30, min(600, int(settings.get("comfy_launch_timeout", 120)))
            )
        except (TypeError, ValueError):
            settings["comfy_launch_timeout"] = 120
        settings["voiceLibrary"] = normalize_voice_library(settings.get("voiceLibrary"))
        mode = str(settings.get("voiceSegmentMode") or "prompt").strip().lower()
        settings["voiceSegmentMode"] = "split" if mode == "split" else "prompt"
        settings["autoVoiceCasting"] = bool(settings.get("autoVoiceCasting", True))
        try:
            major_lines = int(settings.get("voiceMajorLines") or 8)
        except (TypeError, ValueError):
            major_lines = 8
        settings["voiceMajorLines"] = max(1, min(40, major_lines))
        try:
            reuse = int(settings.get("voicePoolReuse") or 3)
        except (TypeError, ValueError):
            reuse = 3
        settings["voicePoolReuse"] = max(1, min(10, reuse))
        settings["costPrices"] = normalize_cost_prices(settings.get("costPrices"))
        return settings

    def chapter_source_dir(self) -> Path:
        """Folder used by the chapter import browser.

        Stored in the vault settings (not next to the executable), so moving or
        reinstalling the app never changes where the manuscript repository is
        looked up.  Empty means the vault's own ``chapters/`` folder.
        """
        raw = str(self.load_settings().get("chapter_source_dir") or "").strip()
        if not raw:
            return self.chapters_dir
        expanded = os.path.expandvars(os.path.expanduser(raw))
        path = Path(expanded)
        if not path.is_absolute():
            path = self.vault_dir / path
        return path.resolve()

    def save_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        current = self.load_settings()
        for key in ALLOWED_SETTING_KEYS:
            if key in patch:
                current[key] = patch[key]
        current["base_url"] = str(current["base_url"]).strip().rstrip("/")
        parsed = urlparse(current["base_url"])
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("接口地址必须是有效的 http(s) URL")
        current["plan_base_url"] = str(current.get("plan_base_url") or DEFAULT_SETTINGS["plan_base_url"]).strip().rstrip("/")
        plan_parsed = urlparse(current["plan_base_url"])
        if plan_parsed.scheme not in {"http", "https"} or not plan_parsed.netloc:
            raise ValueError("Agent Plan 接口地址必须是有效的 http(s) URL")
        current["prefer_plan"] = bool(current.get("prefer_plan", True))
        current["plan_image_model"] = str(current.get("plan_image_model") or "").strip() or DEFAULT_SETTINGS["plan_image_model"]
        current["plan_video_model"] = str(current.get("plan_video_model") or "").strip() or DEFAULT_SETTINGS["plan_video_model"]
        current["image_model"] = str(current["image_model"]).strip() or DEFAULT_SETTINGS["image_model"]
        current["video_model"] = str(current["video_model"]).strip() or DEFAULT_SETTINGS["video_model"]
        current["text_provider"] = "ark" if str(current.get("text_provider") or "").lower() == "ark" else "deepseek"
        current["text_model"] = str(current.get("text_model") or DEFAULT_SETTINGS["text_model"]).strip()
        current["deepseek_base_url"] = str(current.get("deepseek_base_url") or DEFAULT_SETTINGS["deepseek_base_url"]).strip().rstrip("/")
        deepseek_url = urlparse(current["deepseek_base_url"])
        if deepseek_url.scheme not in {"http", "https"} or not deepseek_url.netloc:
            raise ValueError("DeepSeek 接口地址必须是有效的 http(s) URL")
        current["deepseek_model"] = str(current.get("deepseek_model") or DEFAULT_SETTINGS["deepseek_model"]).strip()
        try:
            current["request_timeout"] = max(30, min(900, int(current.get("request_timeout", 300))))
        except (TypeError, ValueError):
            current["request_timeout"] = 300
        current["chapter_source_dir"] = str(current.get("chapter_source_dir") or "").strip()
        current["prompt_mode"] = (
            "lean" if str(current.get("prompt_mode") or "").strip().lower() == "lean" else "full"
        )
        current["continuityAutoChain"] = bool(current.get("continuityAutoChain", False))
        current["requireAnimaticConfirm"] = bool(current.get("requireAnimaticConfirm", False))
        current["image_provider"] = (
            "comfy"
            if str(current.get("image_provider") or "").strip().lower() == "comfy"
            else "ark"
        )
        current["video_provider"] = (
            "comfy"
            if str(current.get("video_provider") or "").strip().lower() == "comfy"
            else "ark"
        )
        image_fallback = str(current.get("image_fallback_provider") or "").strip().lower()
        current["image_fallback_provider"] = (
            image_fallback
            if image_fallback in {"ark", "comfy"} and image_fallback != current["image_provider"]
            else ""
        )
        text_fallback = str(current.get("text_fallback_provider") or "").strip().lower()
        current["text_fallback_provider"] = (
            text_fallback
            if text_fallback in {"ark", "deepseek"} and text_fallback != current["text_provider"]
            else ""
        )
        try:
            current["retry_max_attempts"] = max(1, min(6, int(current.get("retry_max_attempts", 3))))
        except (TypeError, ValueError):
            current["retry_max_attempts"] = 3
        try:
            current["retry_base_delay"] = max(0.0, min(10.0, float(current.get("retry_base_delay", 0.8))))
        except (TypeError, ValueError):
            current["retry_base_delay"] = 0.8
        current["comfy_autostart"] = bool(current.get("comfy_autostart", True))
        current["comfy_launch_bat"] = str(current.get("comfy_launch_bat") or "").strip()
        current["comfy_ipadapter"] = str(current.get("comfy_ipadapter") or "").strip()
        current["comfy_clip_vision"] = str(current.get("comfy_clip_vision") or "").strip()
        try:
            current["comfy_ipadapter_weight"] = min(
                2.0, max(0.0, float(current.get("comfy_ipadapter_weight", 0.8)))
            )
        except (TypeError, ValueError):
            current["comfy_ipadapter_weight"] = 0.8
        try:
            current["comfy_launch_timeout"] = max(
                30, min(600, int(current.get("comfy_launch_timeout", 120)))
            )
        except (TypeError, ValueError):
            current["comfy_launch_timeout"] = 120
        current["costPrices"] = normalize_cost_prices(current.get("costPrices"))
        atomic_write_json(self.settings_file, current)
        return current

    # ------------------------------------------------------------------
    # secrets
    # ------------------------------------------------------------------
    def _stored_secrets(self) -> dict[str, Any]:
        raw = read_json(self.secrets_file, {})
        return dict(raw) if isinstance(raw, dict) else {}

    def _write_secrets(self, data: dict[str, Any]) -> None:
        atomic_write_json(self.secrets_file, data)
        try:
            os.chmod(self.secrets_file, 0o600)
        except OSError:
            pass

    def _stored_secret(self) -> str:
        raw = self._stored_secrets()
        value = raw.get("apiKey") or raw.get("api_key") or ""
        return value.strip() if isinstance(value, str) else ""

    def api_key(self) -> tuple[str, str]:
        """Return (Ark key, source). Environment wins over the local secret file."""
        env_key = (os.environ.get("ARK_API_KEY") or os.environ.get("VOLC_ARK_API_KEY") or "").strip()
        if env_key:
            return env_key, "环境变量 ARK_API_KEY"
        stored = self._stored_secret()
        if stored:
            return stored, "本机设置"
        return "", "未配置"

    def save_api_key(self, key: str) -> None:
        key = (key or "").strip()
        if not key:
            self.clear_api_key()
            return
        data = self._stored_secrets()
        data["apiKey"] = key
        self._write_secrets(data)

    def clear_api_key(self) -> None:
        data = self._stored_secrets()
        data.pop("apiKey", None)
        data.pop("api_key", None)
        self._write_secrets(data)

    def doubao_audio_api_key(self) -> tuple[str, str]:
        """豆包音频（Seed-Audio）专用 Key；没填就回退到普通 ARK Key。"""
        env_key = (os.environ.get("DOUBAO_AUDIO_API_KEY") or "").strip()
        if env_key:
            return env_key, "环境变量 DOUBAO_AUDIO_API_KEY"
        raw = self._stored_secrets()
        value = raw.get("doubaoAudioApiKey") or ""
        stored = value.strip() if isinstance(value, str) else ""
        if stored:
            return stored, "本机设置"
        return self.api_key()

    def save_doubao_audio_key(self, key: str) -> None:
        key = (key or "").strip()
        if not key:
            self.clear_doubao_audio_key()
            return
        data = self._stored_secrets()
        data["doubaoAudioApiKey"] = key
        self._write_secrets(data)

    def clear_doubao_audio_key(self) -> None:
        data = self._stored_secrets()
        data.pop("doubaoAudioApiKey", None)
        self._write_secrets(data)

    def deepseek_api_key(self) -> tuple[str, str]:
        """Return (DeepSeek key, source). Environment wins over the local secret file."""
        env_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
        if env_key:
            return env_key, "环境变量 DEEPSEEK_API_KEY"
        raw = self._stored_secrets()
        value = raw.get("deepseekApiKey") or raw.get("deepseek_api_key") or ""
        stored = value.strip() if isinstance(value, str) else ""
        if stored:
            return stored, "本机设置"
        return "", "未配置"

    def save_deepseek_api_key(self, key: str) -> None:
        key = (key or "").strip()
        if not key:
            self.clear_deepseek_api_key()
            return
        data = self._stored_secrets()
        data["deepseekApiKey"] = key
        self._write_secrets(data)

    def clear_deepseek_api_key(self) -> None:
        data = self._stored_secrets()
        data.pop("deepseekApiKey", None)
        data.pop("deepseek_api_key", None)
        self._write_secrets(data)

    def agent_plan_api_key(self) -> tuple[str, str]:
        """Return (Agent Plan key, source). Environment wins over local secret."""
        env_key = (
            os.environ.get("ARK_AGENT_PLAN_API_KEY")
            or os.environ.get("AGENT_PLAN_API_KEY")
            or ""
        ).strip()
        if env_key:
            return env_key, "环境变量 ARK_AGENT_PLAN_API_KEY"
        raw = self._stored_secrets()
        value = raw.get("agentPlanApiKey") or raw.get("agent_plan_api_key") or ""
        stored = value.strip() if isinstance(value, str) else ""
        if stored:
            return stored, "本机设置"
        return "", "未配置"

    def save_agent_plan_api_key(self, key: str) -> None:
        key = (key or "").strip()
        if not key:
            self.clear_agent_plan_api_key()
            return
        data = self._stored_secrets()
        data["agentPlanApiKey"] = key
        self._write_secrets(data)

    def clear_agent_plan_api_key(self) -> None:
        data = self._stored_secrets()
        data.pop("agentPlanApiKey", None)
        data.pop("agent_plan_api_key", None)
        self._write_secrets(data)

    def public_settings(self) -> dict[str, Any]:
        settings = self.load_settings()
        key, source = self.api_key()
        deepseek_key, deepseek_source = self.deepseek_api_key()
        plan_key, plan_source = self.agent_plan_api_key()
        active_text_model = settings["deepseek_model"] if settings["text_provider"] == "deepseek" else settings["text_model"]
        credential_warning = ""
        if key and deepseek_key and key == deepseek_key:
            credential_warning = "方舟 Key 与 DeepSeek Key 是同一串；方舟会拒绝，人物图/视频无法生成。请重新填写方舟 API Key。"
        return {
            "baseUrl": settings["base_url"],
            "planBaseUrl": settings["plan_base_url"],
            "preferPlan": bool(settings["prefer_plan"]),
            "planImageModel": settings["plan_image_model"],
            "planVideoModel": settings["plan_video_model"],
            "imageModel": settings["image_model"],
            "videoModel": settings["video_model"],
            "textProvider": settings["text_provider"],
            "textModel": settings["text_model"],
            "deepseekBaseUrl": settings["deepseek_base_url"],
            "deepseekModel": settings["deepseek_model"],
            "scanModel": settings["scan_model"],
            "activeTextModel": active_text_model,
            "defaultImageSize": settings["default_image_size"],
            "defaultVideoResolution": settings["default_video_resolution"],
            "defaultVideoDuration": settings["default_video_duration"],
            "imageProvider": settings["image_provider"],
            "imageFallbackProvider": settings.get("image_fallback_provider") or "",
            "videoProvider": settings["video_provider"],
            "textFallbackProvider": settings.get("text_fallback_provider") or "",
            "retryMaxAttempts": settings.get("retry_max_attempts", 3),
            "retryBaseDelay": settings.get("retry_base_delay", 0.8),
            "costPrices": dict(settings.get("costPrices") or {}),
            "continuityAutoChain": bool(settings.get("continuityAutoChain", False)),
            "requireAnimaticConfirm": bool(settings.get("requireAnimaticConfirm", False)),
            "comfyHost": str(settings.get("comfy_host") or ""),
            "comfyCkpt": str(settings.get("comfy_ckpt") or ""),
            "comfyControlnet": str(settings.get("comfy_controlnet") or ""),
            "comfyInputDir": str(settings.get("comfy_input_dir") or ""),
            "comfyIpadapter": str(settings.get("comfy_ipadapter") or ""),
            "comfyClipVision": str(settings.get("comfy_clip_vision") or ""),
            "comfyIpadapterWeight": float(settings.get("comfy_ipadapter_weight") or 0.8),
            "comfyAutostart": bool(settings.get("comfy_autostart", True)),
            "comfyLaunchBat": str(settings.get("comfy_launch_bat") or ""),
            "comfyLaunchTimeout": int(settings.get("comfy_launch_timeout") or 120),
            "requestTimeout": settings["request_timeout"],
            "networkProxy": settings["network_proxy"],
            "voiceRoot": settings["voiceRoot"],
            "voiceEngine": settings["voiceEngine"],
            "voiceModelRoot": str(settings.get("voiceModelRoot") or ""),
            "doubaoAudioModel": str(settings.get("doubaoAudioModel") or ""),
            "doubaoBaseUrl": str(settings.get("doubaoBaseUrl") or ""),
            "doubaoVoice": str(settings.get("doubaoVoice") or ""),
            "hasDoubaoAudioKey": bool(self.doubao_audio_api_key()[0]),
            "voicePython": settings["voicePython"],
            "voicePythons": settings["voicePythons"],
            "voiceTakes": settings["voiceTakes"],
            "voiceLibrary": settings.get("voiceLibrary") or [],
            "voiceSegmentMode": settings.get("voiceSegmentMode") or "prompt",
            "autoVoiceCasting": bool(settings.get("autoVoiceCasting", True)),
            "voiceMajorLines": settings.get("voiceMajorLines") or 8,
            "voicePoolReuse": settings.get("voicePoolReuse") or 3,
            "voiceServer": bool(settings.get("voiceServer", True)),
            "voiceServerTimeout": int(settings.get("voiceServerTimeout") or 900),
            "hasApiKey": bool(key),
            "keySource": source,
            "hasPlanKey": bool(plan_key),
            "planKeySource": plan_source,
            "hasDeepseekKey": bool(deepseek_key),
            "deepseekKeySource": deepseek_source,
            "credentialWarning": credential_warning,
            "vaultPath": str(self.vault_dir),
            "chapterSourceDir": str(self.chapter_source_dir()),
            "defaultChapterSourceDir": str(self.chapters_dir),
            "models": {
                "image": list(dict.fromkeys([
                    settings["image_model"],
                    "doubao-seedream-5-5-261028",
                    "doubao-seedream-5-0-pro-260628",
                    "doubao-seedream-5-0-flash-260915",
                    "doubao-seedream-5-0-260128",
                    # 2026-11-29 按账号实际 /models 校正：4.x 只有这个 ID 可用，
                    # 旧的 4-5-251128 / 4-0-250828 在本账号下是 404。
                    "doubao-seedream-4-0-20260415",
                ])),
                "video": [
                    settings["video_model"],
                    "doubao-seedance-2-5-260628",
                    "doubao-seedance-2-5-flash-261115",
                    "doubao-seedance-2-0-260128",
                    "doubao-seedance-1-0-pro-250528",
                    "doubao-seedance-1-0-lite-i2v-250428",
                ],
                "deepseek": [
                    settings["deepseek_model"],
                    "deepseek-flash",
                    "deepseek-chat",
                    "deepseek-v4-pro",
                ],
                "arkText": [
                    settings["text_model"],
                    "deepseek-v4-1-flash-261017",
                    "deepseek-v4-1-flash-260910",
                    "deepseek-v4-pro-ga-260813",
                    "glm-5-3-flash-260828",
                    "kimi-k3-1-pro-261024",
                ],
            },
        }


def json_dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)
