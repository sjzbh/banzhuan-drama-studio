"""Structured asset warehouse: face / hair / body / costume / palette / prop.

The character card stores *codes*, not descriptions.  Each code resolves to a
stable prompt fragment, so the same face can be reused across episodes, seasons
and styles without re-typing it (and without the model inventing drift).

Storage is one JSON index under ``vault/assets/``.  Codes are sequential per
category (FACE-0001, HAIR-0001, ...), which is what a production bible needs:
short, sortable, copy-pasteable.
"""

from __future__ import annotations

import re
import threading
from typing import Any

from .config import Config
from .utils import atomic_write_json, now_iso, read_json, split_list

CATEGORY_ORDER = ["face", "hair", "body", "costume", "palette", "prop", "scene"]

CATEGORIES: dict[str, dict[str, str]] = {
    "face": {"label": "脸型", "prefix": "FACE", "hint": "脸型、眼型、鼻型、唇型、肤色、年龄感"},
    "hair": {"label": "发型", "prefix": "HAIR", "hint": "发型、发长、发色、发饰"},
    "body": {"label": "体型", "prefix": "BODY", "hint": "身高、肩宽、体态、比例"},
    "costume": {"label": "服装", "prefix": "COST", "hint": "形制、材质、主色、配色、配饰"},
    "palette": {"label": "色板", "prefix": "PAL", "hint": "主色、辅色、点缀色、禁用色"},
    "prop": {"label": "道具", "prefix": "PROP", "hint": "形制、材质、尺寸、纹样、发光"},
    "scene": {
        "label": "场景",
        "prefix": "SCENE",
        "hint": "地点、时间、天气、光线、空间结构、锚点物、机位方向",
    },
}

LABELS = {key: value["label"] for key, value in CATEGORIES.items()}
CODE_RE = re.compile(r"^(FACE|HAIR|BODY|COST|PAL|PROP|SCENE)-(\d{4})$")


def empty_assets() -> dict[str, Any]:
    return {"face": "", "hair": "", "body": "", "costumes": [], "props": []}


def normalize_assets(value: Any) -> dict[str, Any]:
    data = value if isinstance(value, dict) else {}
    costumes = data.get("costumes") or data.get("costume") or []
    props = data.get("props") or data.get("prop") or []
    if isinstance(costumes, str):
        costumes = split_list(costumes)
    if isinstance(props, str):
        props = split_list(props)
    return {
        "face": str(data.get("face") or "").strip()[:40],
        "hair": str(data.get("hair") or "").strip()[:40],
        "body": str(data.get("body") or "").strip()[:40],
        "costumes": [str(item).strip()[:40] for item in costumes if str(item).strip()][:4],
        "props": [str(item).strip()[:40] for item in props if str(item).strip()][:4],
    }


class AssetService:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.dir = config.vault_dir / "assets"
        self.path = self.dir / "assets.json"
        self.lock = threading.RLock()

    # ------------------------------------------------------------------
    # storage
    # ------------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        data = read_json(self.path, None)
        if not isinstance(data, dict):
            data = {}
        items = data.get("items") if isinstance(data.get("items"), dict) else {}
        seq = data.get("seq") if isinstance(data.get("seq"), dict) else {}
        return {"version": 1, "seq": dict(seq), "items": dict(items)}

    def _save(self, data: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.path, data)

    def _next_code(self, data: dict[str, Any], prefix: str) -> str:
        seq = int(data["seq"].get(prefix) or 0) + 1
        data["seq"][prefix] = seq
        return f"{prefix}-{seq:04d}"

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------
    def list(self, category: str = "", query: str = "") -> list[dict[str, Any]]:
        with self.lock:
            data = self._load()
        items = list(data["items"].values())
        category = str(category or "").strip()
        if category:
            items = [item for item in items if item.get("category") == category]
        needle = str(query or "").strip().casefold()
        if needle:
            def hit(item: dict[str, Any]) -> bool:
                haystack = " ".join(
                    [
                        str(item.get("id") or ""),
                        str(item.get("name") or ""),
                        str(item.get("summary") or ""),
                        str(item.get("prompt") or ""),
                        " ".join(item.get("tags") or []),
                        " ".join(str(value) for value in (item.get("params") or {}).values()),
                    ]
                ).casefold()
                return needle in haystack
            items = [item for item in items if hit(item)]
        order = {key: index for index, key in enumerate(CATEGORY_ORDER)}
        items.sort(key=lambda item: (order.get(str(item.get("category")), 99), str(item.get("id"))))
        return items

    def get(self, asset_id: str) -> dict[str, Any] | None:
        with self.lock:
            data = self._load()
        item = data["items"].get(str(asset_id or "").strip())
        return item if isinstance(item, dict) else None

    def summary(self) -> dict[str, Any]:
        with self.lock:
            data = self._load()
        counts = {key: 0 for key in CATEGORY_ORDER}
        for item in data["items"].values():
            category = str(item.get("category") or "")
            if category in counts:
                counts[category] += 1
        return {
            "total": len(data["items"]),
            "counts": counts,
            "categories": [
                {"key": key, **CATEGORIES[key], "count": counts[key]}
                for key in CATEGORY_ORDER
            ],
        }

    def create(self, data: dict[str, Any]) -> dict[str, Any]:
        category = str(data.get("category") or "").strip().lower()
        if category not in CATEGORIES:
            raise ValueError("资产类别无效")
        name = str(data.get("name") or "").strip()[:60]
        if not name:
            raise ValueError("资产名称不能为空")
        params = data.get("params") if isinstance(data.get("params"), dict) else {}
        clean_params = {
            str(key).strip()[:20]: str(value).strip()[:120]
            for key, value in params.items()
            if str(key).strip() and str(value).strip()
        }
        prompt = str(data.get("prompt") or "").strip()[:600]
        if not prompt:
            prompt = "，".join(clean_params.values()) or name
        now = now_iso()
        with self.lock:
            store = self._load()
            code = self._next_code(store, CATEGORIES[category]["prefix"])
            item = {
                "id": code,
                "code": code,
                "category": category,
                "name": name,
                "summary": str(data.get("summary") or "").strip()[:160],
                "params": clean_params,
                "prompt": prompt,
                "tags": split_list(data.get("tags"))[:12],
                "imageIds": [str(value) for value in (data.get("imageIds") or [])][:6],
                "notes": str(data.get("notes") or "").strip()[:400],
                "created": now,
                "updated": now,
            }
            store["items"][code] = item
            self._save(store)
            return item

    def update(self, asset_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            store = self._load()
            item = store["items"].get(str(asset_id or ""))
            if not isinstance(item, dict):
                raise KeyError("资产不存在")
            if "name" in data:
                name = str(data.get("name") or "").strip()[:60]
                if not name:
                    raise ValueError("资产名称不能为空")
                item["name"] = name
            if "summary" in data:
                item["summary"] = str(data.get("summary") or "").strip()[:160]
            if "params" in data and isinstance(data.get("params"), dict):
                item["params"] = {
                    str(key).strip()[:20]: str(value).strip()[:120]
                    for key, value in data["params"].items()
                    if str(key).strip() and str(value).strip()
                }
            if "prompt" in data:
                item["prompt"] = str(data.get("prompt") or "").strip()[:600]
            if not item.get("prompt") and item.get("params"):
                item["prompt"] = "，".join(str(value) for value in item["params"].values())
            if "tags" in data:
                item["tags"] = split_list(data.get("tags"))[:12]
            if "notes" in data:
                item["notes"] = str(data.get("notes") or "").strip()[:400]
            if "imageIds" in data:
                item["imageIds"] = [str(value) for value in (data.get("imageIds") or [])][:6]
            item["updated"] = now_iso()
            store["items"][str(asset_id)] = item
            self._save(store)
            return item

    def delete(self, asset_id: str) -> None:
        with self.lock:
            store = self._load()
            if str(asset_id) not in store["items"]:
                raise KeyError("资产不存在")
            del store["items"][str(asset_id)]
            self._save(store)

    # ------------------------------------------------------------------
    # prompt expansion
    # ------------------------------------------------------------------
    def describe_ids(self, asset_ids: list[str]) -> list[str]:
        parts = []
        for asset_id in asset_ids or []:
            item = self.get(asset_id)
            if item:
                parts.append(f"{LABELS.get(str(item.get('category')), '资产')}：{item.get('prompt') or item.get('name')}")
        return parts

    def describe_character(self, assets: dict[str, Any] | None) -> str:
        normalized = normalize_assets(assets)
        parts: list[str] = []
        for key in ("face", "hair", "body"):
            asset_id = normalized.get(key)
            if asset_id:
                parts.extend(self.describe_ids([asset_id]))
        for key in ("costumes", "props"):
            parts.extend(self.describe_ids(list(normalized.get(key) or [])))
        return "；".join(dict.fromkeys(parts))

    def used_by(self, asset_id: str) -> int:
        """How many character cards reference this code (cheap scan)."""
        count = 0
        for character in self._iter_characters():
            assets = character
            if asset_id in {
                assets.get("face"), assets.get("hair"), assets.get("body"),
                *(assets.get("costumes") or []), *(assets.get("props") or []),
            }:
                count += 1
        return count

    def _iter_characters(self):
        for path in self.config.characters_dir.glob("*.md"):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            match = re.search(r"^资产:\s*(.+)$", text, re.MULTILINE)
            if not match:
                continue
            yield parse_asset_line(match.group(1))


def parse_asset_line(value: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for part in str(value or "").split(","):
        if "=" not in part:
            continue
        key, raw = part.split("=", 1)
        key = key.strip()
        raw = raw.strip()
        if key in {"face", "hair", "body"}:
            data[key] = raw
        elif key == "costume":
            data["costumes"] = [item for item in raw.split("|") if item]
        elif key == "prop":
            data["props"] = [item for item in raw.split("|") if item]
    return data


def asset_line(assets: dict[str, Any]) -> str:
    normalized = normalize_assets(assets)
    parts = []
    for key in ("face", "hair", "body"):
        if normalized.get(key):
            parts.append(f"{key}={normalized[key]}")
    if normalized["costumes"]:
        parts.append("costume=" + "|".join(normalized["costumes"]))
    if normalized["props"]:
        parts.append("prop=" + "|".join(normalized["props"]))
    return ", ".join(parts)
