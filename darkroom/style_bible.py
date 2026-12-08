"""P2 Style Bible: global style board, palette, negatives and LUT.

The style bible is the "look of the show" layer.  It is deliberately separate
from character cards and the per-image style preset:

- style preset = model-agnostic prompt recipe (semi / cel / ink ...)
- style bible = this production's board, palette, extra prompt, negative terms
  and the LUT used when the final cut is assembled.

Only the LUT is applied to video output; the board/palette/prompt are metadata
and prompt context.  Nothing here overwrites existing images.
"""

from __future__ import annotations

import base64
import hashlib
import re
import threading
from pathlib import Path
from typing import Any

from .config import Config
from .styles import DEFAULT_STYLE_KEY, normalize_style_key, resolve_style
from .utils import atomic_write_json, now_iso, read_json, safe_slug

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class StyleBibleService:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.vault = Path(config.vault_dir)
        self.global_path = self.vault / "style_bible.json"
        self.project_dir = self.vault / "style_bibles"
        self.lut_dir = self.vault / "luts"
        self.lock = threading.RLock()
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.lut_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # storage
    # ------------------------------------------------------------------
    def _project_path(self, project_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", project_id)[:60]
        return self.project_dir / f"{safe}.json"

    @staticmethod
    def _default() -> dict[str, Any]:
        preset = resolve_style(DEFAULT_STYLE_KEY)
        return {
            "schemaVersion": 1,
            "name": "主风格",
            "styleKey": DEFAULT_STYLE_KEY,
            "promptSuffix": "",
            "negativeTerms": [],
            "palette": list(preset.get("palette") or []),
            "boardImageIds": [],
            "lutPath": "",
            "lutEnabled": True,
            "updated": "",
        }

    @staticmethod
    def _normalize(raw: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
        data = dict(base or StyleBibleService._default())
        for key in ("name", "styleKey", "promptSuffix", "lutPath"):
            if key in raw:
                data[key] = str(raw.get(key) or "").strip()
        data["styleKey"] = normalize_style_key(data.get("styleKey") or DEFAULT_STYLE_KEY)
        if "negativeTerms" in raw:
            terms = raw.get("negativeTerms")
            if isinstance(terms, str):
                terms = re.split(r"[,，\n]", terms)
            data["negativeTerms"] = [str(item).strip() for item in (terms or []) if str(item).strip()][:80]
        if "palette" in raw:
            colors = raw.get("palette")
            if isinstance(colors, str):
                colors = re.split(r"[,，\s]+", colors)
            clean: list[str] = []
            for color in colors or []:
                value = str(color).strip()
                if HEX_RE.match(value):
                    clean.append(value.upper())
            data["palette"] = clean[:12]
        if "boardImageIds" in raw:
            values = raw.get("boardImageIds")
            if isinstance(values, str):
                values = [values]
            data["boardImageIds"] = [str(item).strip() for item in (values or []) if str(item).strip()][:12]
        if "lutEnabled" in raw:
            data["lutEnabled"] = bool(raw.get("lutEnabled"))
        data["updated"] = now_iso()
        return data

    def load(self, project_id: str = "") -> dict[str, Any]:
        with self.lock:
            base = self._default()
            raw_global = read_json(self.global_path, None)
            if isinstance(raw_global, dict):
                base = self._normalize(raw_global, base)
            if project_id:
                raw_project = read_json(self._project_path(project_id), None)
                if isinstance(raw_project, dict):
                    base = self._normalize(raw_project, base)
            return base

    def save(self, data: dict[str, Any], project_id: str = "") -> dict[str, Any]:
        with self.lock:
            merged = self._normalize(data, self.load(project_id))
            target = self._project_path(project_id) if project_id else self.global_path
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(target, merged)
            return merged

    # ------------------------------------------------------------------
    # LUT
    # ------------------------------------------------------------------
    def lut_path(self, project_id: str = "") -> Path | None:
        data = self.load(project_id)
        value = str(data.get("lutPath") or "").strip()
        if not value:
            return None
        path = Path(value)
        if not path.is_absolute():
            path = self.vault / path
        path = path.resolve()
        try:
            path.relative_to(self.vault.resolve())
        except ValueError:
            return None
        return path if path.exists() and path.suffix.lower() == ".cube" else None

    @staticmethod
    def _decode_lut_payload(filename: str, data: str, raw: str) -> bytes:
        if raw:
            return base64.b64decode(raw)
        if data.startswith("data:") and "," in data:
            data = data.split(",", 1)[1]
        return base64.b64decode(re.sub(r"\s+", "", data))

    def upload_lut(self, filename: str, *, data: str = "", raw: str = "", project_id: str = "") -> dict[str, Any]:
        if not data and not raw:
            raise ValueError("缺少 LUT 文件数据")
        try:
            content = self._decode_lut_payload(filename, data, raw)
        except Exception as exc:
            raise ValueError("LUT base64 无法解码") from exc
        if len(content) > 8 * 1024 * 1024:
            raise ValueError("LUT 超过 8 MB")
        text = content.decode("utf-8", "replace")
        if "LUT_3D_SIZE" not in text:
            raise ValueError("不是有效的 .cube LUT（缺少 LUT_3D_SIZE）")
        stem = safe_slug(Path(filename or "style").stem, "style", 48)
        digest = hashlib.sha256(content).hexdigest()[:8]
        target = self.lut_dir / f"{stem}-{digest}.cube"
        target.write_bytes(content)
        relative = target.relative_to(self.vault).as_posix()
        data_now = self.load(project_id)
        data_now["lutPath"] = relative
        data_now["lutEnabled"] = True
        merged = self.save(data_now, project_id)
        return {"lutPath": relative, "status": "ok", "bible": merged}

    # ------------------------------------------------------------------
    # prompt / filter helpers
    # ------------------------------------------------------------------
    def prompt_suffix(self, project_id: str = "", *, label: str = "项目风格") -> str:
        """风格串；``label`` 由调用方决定，避免套两层「项目风格：项目风格：」。"""
        data = self.load(project_id)
        parts: list[str] = []
        name = str(data.get("name") or "").strip()
        if name:
            parts.append(f"{label}：{name}" if label else name)
        palette = data.get("palette") or []
        if palette:
            parts.append("主色板：" + "、".join(palette))
        extra = str(data.get("promptSuffix") or "").strip()
        if extra:
            parts.append(extra)
        return "；".join(parts)

    def negative_suffix(self, project_id: str = "") -> str:
        terms = self.load(project_id).get("negativeTerms") or []
        return "；".join(str(item) for item in terms if str(item).strip())

    @staticmethod
    def ffmpeg_path(path: Path) -> str:
        # ffmpeg filter paths: forward slashes, escaped colon, escaped quote.
        value = str(path.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        return f"'{value}'"

    def lut_filter(self, label_in: str, label_out: str, project_id: str = "") -> str:
        path = self.lut_path(project_id)
        if not path:
            return ""
        return f"[{label_in}]lut3d=file={self.ffmpeg_path(path)}:interp=trilinear[{label_out}]"

    def summary(self, project_id: str = "") -> dict[str, Any]:
        data = self.load(project_id)
        lut = self.lut_path(project_id)
        return {
            **data,
            "projectId": project_id,
            "lutPath": str(lut.relative_to(self.vault)) if lut else "",
            "lutReady": bool(lut),
            "promptSuffixPreview": self.prompt_suffix(project_id),
            "palette": data.get("palette") or [],
        }
