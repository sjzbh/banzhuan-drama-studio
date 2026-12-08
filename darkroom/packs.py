"""Compressed character packs.

A *pack* is one zip under ``vault/packs/`` holding a whole collection of
character sheets.  Because the entries are already-compressed WebP they are
stored (not deflated) so the server can seek straight to a single image and
hand those bytes to the browser: no extraction, no temp directory, no "unzip
before viewing" step.

Layout inside every pack::

    manifest.json      index for the UI (groups + items, no prompt bodies)
    full/<id>.webp     q90, original pixel size
    thumb/<id>.webp    <=720px wide
    prompt/<id>.json   {"pos": "...", "neg": "..."}

Manifests are cached in memory and re-read when the zip's mtime/size changes.
"""

from __future__ import annotations

import json
import logging
import threading
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

LOGGER = logging.getLogger("darkroom.packs")

MIME = {
    ".webp": "image/webp",
    ".json": "application/json; charset=utf-8",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}
LIST_LIMIT = 200


class PackService:
    def __init__(self, config) -> None:
        self.config = config
        self.dir = config.vault_dir / "packs"
        self._lock = threading.RLock()
        self._cache: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # discovery / cache
    # ------------------------------------------------------------------
    def _files(self) -> list[Path]:
        try:
            return sorted(self.dir.glob("*.zip"))
        except OSError:
            return []

    def _path(self, pack_id: str) -> Path | None:
        wanted = str(pack_id or "").strip()
        if not wanted or "/" in wanted or "\\" in wanted or wanted in {".", ".."}:
            return None
        for path in self._files():
            if path.stem == wanted:
                return path
        return None

    def _load(self, pack_id: str) -> dict[str, Any] | None:
        path = self._path(pack_id)
        if not path:
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        stamp = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            cached = self._cache.get(pack_id)
            if cached and cached["stamp"] == stamp:
                return cached
            if cached:
                try:
                    cached["zip"].close()
                except Exception:  # noqa: BLE001
                    pass
            try:
                archive = zipfile.ZipFile(path)
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
                LOGGER.warning("人物素材包读取失败 %s: %s", path.name, exc)
                return None
            entry = {
                "stamp": stamp,
                "path": path,
                "zip": archive,
                "manifest": manifest,
                "names": set(archive.namelist()),
                "lock": threading.RLock(),
                "search": None,
            }
            self._cache[pack_id] = entry
            return entry

    def _entry(self, pack_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._cache.get(pack_id) or self._load(pack_id)

    # ------------------------------------------------------------------
    # read API
    # ------------------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        packs = []
        for path in self._files():
            entry = self._load(path.stem)
            if not entry:
                continue
            manifest = entry["manifest"]
            items = manifest.get("items") or []
            packs.append(
                {
                    "id": path.stem,
                    "title": manifest.get("title") or path.stem,
                    "count": len(items),
                    "size": path.stat().st_size,
                    "created": manifest.get("created") or "",
                    "quality": manifest.get("quality") or 90,
                    "groups": [
                        {
                            "key": group.get("key"),
                            "label": group.get("label") or group.get("key"),
                            "count": group.get("count") or 0,
                        }
                        for group in manifest.get("groups") or []
                    ],
                }
            )
        return {"packs": packs, "total": sum(pack["count"] for pack in packs)}

    def detail(self, pack_id: str) -> dict[str, Any] | None:
        entry = self._entry(pack_id)
        if not entry:
            return None
        manifest = entry["manifest"]
        return {
            "id": pack_id,
            "title": manifest.get("title") or pack_id,
            "source": manifest.get("source") or "",
            "created": manifest.get("created") or "",
            "quality": manifest.get("quality") or 90,
            "count": len(manifest.get("items") or []),
            "groups": manifest.get("groups") or [],
        }

    def _public(self, pack_id: str, item: dict[str, Any], group_labels: dict[str, str]) -> dict[str, Any]:
        full = item.get("f") or ""
        thumb = item.get("th") or ""
        prompt = item.get("p") or ""
        base = f"/media/pack/{quote(pack_id)}/"
        return {
            "id": item.get("id") or "",
            "title": item.get("title") or item.get("id") or "",
            "name": item.get("tn") or "",
            "excerpt": item.get("ex") or "",
            "cat": item.get("cat") or "",
            "group": item.get("g") or "",
            "groupLabel": group_labels.get(item.get("g") or "", ""),
            "index": item.get("idx") or 0,
            "width": item.get("w") or 0,
            "height": item.get("h") or 0,
            "fullUrl": base + quote(full) if full else "",
            "thumbUrl": base + quote(thumb) if thumb else "",
            "promptUrl": base + quote(prompt) if prompt else "",
            "size": item.get("fs") or 0,
            "hasPrompt": bool(prompt and (item.get("plen") or 0) > 60),
        }

    def _search_index(self, entry: dict[str, Any]) -> dict[str, str]:
        with entry["lock"]:
            if entry["search"] is not None:
                return entry["search"]
            index: dict[str, str] = {}
            archive: zipfile.ZipFile = entry["zip"]
            for item in entry["manifest"].get("items") or []:
                name = item.get("p")
                if not name:
                    continue
                try:
                    data = json.loads(archive.read(name).decode("utf-8"))
                except (KeyError, ValueError, OSError):
                    continue
                text = str(data.get("pos") or "")
                if text:
                    index[item.get("id") or ""] = text.casefold()
            entry["search"] = index
            return index

    def items(
        self,
        pack_id: str,
        group: str = "",
        cat: str = "",
        q: str = "",
        offset: int = 0,
        limit: int = 60,
    ) -> dict[str, Any] | None:
        entry = self._entry(pack_id)
        if not entry:
            return None
        manifest = entry["manifest"]
        items = manifest.get("items") or []
        group_labels = {str(g.get("key")): str(g.get("label") or "") for g in manifest.get("groups") or []}
        group = str(group or "").strip()
        cat = str(cat or "").strip()
        needle = str(q or "").strip().casefold()
        if group or cat:
            items = [item for item in items if (not group or item.get("g") == group) and (not cat or item.get("cat") == cat)]
        if needle:
            index = self._search_index(entry)
            items = [
                item
                for item in items
                if needle in str(item.get("title") or "").casefold()
                or needle in str(item.get("cat") or "").casefold()
                or needle in group_labels.get(item.get("g") or "", "").casefold()
                or needle in index.get(item.get("id") or "", "")
            ]
        total = len(items)
        offset = max(0, int(offset or 0))
        limit = max(1, min(LIST_LIMIT, int(limit or 60)))
        chunk = items[offset : offset + limit]
        return {
            "pack": pack_id,
            "total": total,
            "offset": offset,
            "limit": limit,
            "items": [self._public(pack_id, item, group_labels) for item in chunk],
            "cats": self._cats(manifest),
        }

    @staticmethod
    def _cats(manifest: dict[str, Any]) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        for item in manifest.get("items") or []:
            key = str(item.get("cat") or "")
            counts[key] = counts.get(key, 0) + 1
        return [{"key": key, "label": key, "count": count} for key, count in counts.items()]

    def blob(self, pack_id: str, name: str) -> tuple[bytes, str] | None:
        """Return (bytes, mime) for one entry, or None when it is not in the pack."""
        entry = self._entry(pack_id)
        if not entry:
            return None
        clean = str(name or "").replace("\\", "/").lstrip("/")
        if not clean or clean not in entry["names"]:
            return None
        try:
            with entry["lock"]:
                data = entry["zip"].read(clean)
        except (KeyError, OSError, zipfile.BadZipFile) as exc:
            LOGGER.warning("人物素材包条目读取失败 %s/%s: %s", pack_id, clean, exc)
            return None
        suffix = Path(clean).suffix.lower()
        return data, MIME.get(suffix, "application/octet-stream")

    def close(self) -> None:
        with self._lock:
            for entry in self._cache.values():
                try:
                    entry["zip"].close()
                except Exception:  # noqa: BLE001
                    pass
            self._cache.clear()
