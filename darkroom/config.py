"""Runtime paths and provider settings.

Secrets are deliberately kept in a separate file and are never returned by
the public settings API.  The browser only ever learns whether a key exists.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .utils import atomic_write_json, read_json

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
    # 关键帧候选生成后自动按等级选一张设为首帧；人工在 UI 里点选后不再覆盖。
    "auto_pick_keyframe": True,
    # 自动选帧时是否再用视觉模型审一遍（人数/朝向/对坐）。需要 DeepSeek Key。
    "vision_audit": True,
    # 自动选帧全被否时，是否自动重出一轮（不等人）。2026-11-28：人只参与，不做审批。
    "auto_retry_keyframe": True,
    # 自动重试轮数，1 轮约等于多花 2 张图；上限 2。
    "auto_retry_rounds": 1,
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
        self.chapters_dir = self.vault_dir / "chapters"
        self.logs_dir = self.vault_dir / "logs"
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
            self.chapters_dir,
            self.logs_dir,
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
            "requestTimeout": settings["request_timeout"],
            "networkProxy": settings["network_proxy"],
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
