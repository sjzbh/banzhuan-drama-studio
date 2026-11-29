"""P0 asset registry: content-addressed, license-aware, relational.

The registry is deliberately separate from the existing file-backed library.
It indexes what is already in the vault (characters, images, videos, prompts,
episodes, chapters, asset cards) without moving or rewriting those files.  New
imported files can be copied into ``vault/registry/blobs/<sha256>``.

SQLite is used as a local index, not as the source of truth for bytes.  A
project lockfile can later pin ``asset id + version + sha256``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from .config import Config
from .utils import atomic_write_json, now_iso, read_json, split_list

SCHEMA_VERSION = 1

LICENSES = {"own", "cc0", "cc-by", "authorized", "unknown"}

TYPE_PREFIX: dict[str, str] = {
    "character": "CHAR",
    "look": "LOOK",
    "expression": "EXPR",
    "pose": "POSE",
    "scene": "SCENE",
    "prop": "PROP",
    "style": "STYLE",
    "lut": "LUT",
    "motion": "MOTION",
    "audio": "AUDIO",
    "keyframe": "KEY",
    "shot": "SHOT",
    "image": "IMG",
    "video": "VID",
    "prompt": "PRM",
    "episode": "EP",
    "chapter": "CH",
    "asset_card": "CARD",
    "project": "PROJ",
    "asset": "AST",
}

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    subtype TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'imported',
    source TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL DEFAULT 'unknown',
    author TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    metadata TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1,
    canonical INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assets_type ON assets(type);
CREATE INDEX IF NOT EXISTS idx_assets_license ON assets(license);
CREATE INDEX IF NOT EXISTS idx_assets_status ON assets(status);
CREATE INDEX IF NOT EXISTS idx_assets_updated ON assets(updated);

CREATE TABLE IF NOT EXISTS asset_files (
    asset_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'main',
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    mime TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    duration REAL NOT NULL DEFAULT 0,
    created TEXT NOT NULL,
    PRIMARY KEY(asset_id, role, sha256),
    FOREIGN KEY(asset_id) REFERENCES assets(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_files_sha ON asset_files(sha256);

CREATE TABLE IF NOT EXISTS asset_relations (
    from_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    to_id TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    created TEXT NOT NULL,
    PRIMARY KEY(from_id, relation, to_id),
    FOREIGN KEY(from_id) REFERENCES assets(id) ON DELETE CASCADE,
    FOREIGN KEY(to_id) REFERENCES assets(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_relations_to ON asset_relations(to_id);

CREATE TABLE IF NOT EXISTS asset_versions (
    asset_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    snapshot TEXT NOT NULL,
    created TEXT NOT NULL,
    PRIMARY KEY(asset_id, version),
    FOREIGN KEY(asset_id) REFERENCES assets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS external_refs (
    namespace TEXT NOT NULL,
    external_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    PRIMARY KEY(namespace, external_id),
    FOREIGN KEY(asset_id) REFERENCES assets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS registry_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS registry_seq (
    prefix TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
"""


def _json(value: Any, default: Any) -> Any:
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _tags(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return split_list(value)


def _license(value: Any) -> str:
    text = str(value or "unknown").strip().lower()
    return text if text in LICENSES else "unknown"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _guess_mime(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


class Registry:
    def __init__(self, config: Config, db_path: str | Path | None = None) -> None:
        self.config = config
        self.vault = Path(config.vault_dir).resolve()
        self.dir = self.vault / "registry"
        self.blobs_dir = self.dir / "blobs"
        self.manifests_dir = self.dir / "manifests"
        self.db_path = Path(db_path or (self.vault / "registry.sqlite")).resolve()
        self.lock = threading.RLock()
        self.initialize()

    # ------------------------------------------------------------------
    # plumbing
    # ------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def initialize(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        self.manifests_dir.mkdir(parents=True, exist_ok=True)
        with self.lock:
            conn = self._connect()
            try:
                with conn:
                    conn.executescript(SCHEMA)
                    conn.execute(
                        "INSERT OR REPLACE INTO registry_meta(key, value) VALUES('schema_version', ?)",
                        (str(SCHEMA_VERSION),),
                    )
            finally:
                conn.close()

    def _next_id(self, conn: sqlite3.Connection, prefix: str) -> str:
        row = conn.execute("SELECT value FROM registry_seq WHERE prefix=?", (prefix,)).fetchone()
        value = int(row["value"]) + 1 if row else 1
        conn.execute(
            "INSERT INTO registry_seq(prefix, value) VALUES(?, ?) "
            "ON CONFLICT(prefix) DO UPDATE SET value=excluded.value",
            (prefix, value),
        )
        return f"{prefix}-{value:04d}"

    def _find_external(self, conn: sqlite3.Connection, namespace: str, external_id: str) -> str | None:
        if not namespace or not external_id:
            return None
        row = conn.execute(
            "SELECT asset_id FROM external_refs WHERE namespace=? AND external_id=?",
            (namespace, external_id),
        ).fetchone()
        return str(row["asset_id"]) if row else None

    def _rel_path(self, path: str | Path) -> str:
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.vault / candidate
        candidate = candidate.resolve()
        try:
            return candidate.relative_to(self.vault).as_posix()
        except ValueError:
            return str(candidate)

    def _abs_path(self, relative: str) -> Path:
        path = Path(relative)
        if path.is_absolute():
            return path
        return (self.vault / path).resolve()

    def _file_record(
        self,
        *,
        role: str,
        path: str | Path,
        sha256: str = "",
        mime: str = "",
        width: int = 0,
        height: int = 0,
        duration: float = 0,
    ) -> dict[str, Any]:
        relative = self._rel_path(path)
        absolute = self._abs_path(relative)
        size = 0
        if absolute.exists() and absolute.is_file():
            size = absolute.stat().st_size
            if not sha256:
                sha256 = _sha256_file(absolute)
        return {
            "role": str(role or "main"),
            "path": relative,
            "sha256": str(sha256 or ""),
            "mime": str(mime or (_guess_mime(absolute) if absolute.suffix else "")),
            "size": int(size),
            "width": int(width or 0),
            "height": int(height or 0),
            "duration": float(duration or 0),
        }

    def _insert_file(self, conn: sqlite3.Connection, asset_id: str, record: dict[str, Any]) -> None:
        if not record.get("sha256"):
            return
        conn.execute(
            "INSERT OR REPLACE INTO asset_files"
            "(asset_id, role, path, sha256, mime, size, width, height, duration, created) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                asset_id,
                record["role"],
                record["path"],
                record["sha256"],
                record["mime"],
                record["size"],
                record["width"],
                record["height"],
                record["duration"],
                now_iso(),
            ),
        )

    def _snapshot(self, conn: sqlite3.Connection, asset_id: str) -> None:
        detail = self._detail_conn(conn, asset_id)
        if not detail:
            return
        conn.execute(
            "INSERT OR REPLACE INTO asset_versions(asset_id, version, snapshot, created) VALUES(?,?,?,?)",
            (asset_id, int(detail["version"]), json.dumps(detail, ensure_ascii=False), now_iso()),
        )

    def _row_asset(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "type": row["type"],
            "subtype": row["subtype"],
            "name": row["name"],
            "status": row["status"],
            "source": row["source"],
            "provider": row["provider"],
            "license": row["license"],
            "author": row["author"],
            "sourceUrl": row["source_url"],
            "notes": row["notes"],
            "tags": _json(row["tags"], []),
            "metadata": _json(row["metadata"], {}),
            "version": int(row["version"]),
            "canonical": bool(row["canonical"]),
            "created": row["created"],
            "updated": row["updated"],
        }

    def _detail_conn(self, conn: sqlite3.Connection, asset_id: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
        if not row:
            return None
        item = self._row_asset(row)
        files = []
        for file_row in conn.execute(
            "SELECT * FROM asset_files WHERE asset_id=? ORDER BY role, path", (asset_id,)
        ).fetchall():
            relative_path = str(file_row["path"])
            if relative_path.startswith("images/"):
                media_url = "/media/images/" + relative_path[len("images/"):]
            elif relative_path.startswith("thumbs/"):
                media_url = "/media/thumbs/" + relative_path[len("thumbs/"):]
            elif relative_path.startswith("videos/"):
                media_url = "/media/videos/" + relative_path[len("videos/"):]
            elif relative_path.startswith("episodes/") and relative_path.endswith(".mp4"):
                media_url = "/media/episodes/" + relative_path[len("episodes/"):]
            else:
                media_url = None
            files.append(
                {
                    "role": file_row["role"],
                    "path": relative_path,
                    "sha256": file_row["sha256"],
                    "mime": file_row["mime"],
                    "size": file_row["size"],
                    "width": file_row["width"],
                    "height": file_row["height"],
                    "duration": file_row["duration"],
                    "url": media_url,
                }
            )
        item["files"] = files
        refs = []
        for ref in conn.execute(
            "SELECT namespace, external_id FROM external_refs WHERE asset_id=?", (asset_id,)
        ).fetchall():
            refs.append({"namespace": ref["namespace"], "externalId": ref["external_id"]})
        item["externalRefs"] = refs
        out = []
        for rel in conn.execute(
            "SELECT relation, to_id, metadata FROM asset_relations WHERE from_id=? ORDER BY relation, to_id",
            (asset_id,),
        ).fetchall():
            out.append(
                {
                    "relation": rel["relation"],
                    "toId": rel["to_id"],
                    "metadata": _json(rel["metadata"], {}),
                }
            )
        incoming = []
        for rel in conn.execute(
            "SELECT relation, from_id, metadata FROM asset_relations WHERE to_id=? ORDER BY relation, from_id",
            (asset_id,),
        ).fetchall():
            incoming.append(
                {
                    "relation": rel["relation"],
                    "fromId": rel["from_id"],
                    "metadata": _json(rel["metadata"], {}),
                }
            )
        item["relations"] = out
        item["backlinks"] = incoming
        item["versionCount"] = int(
            conn.execute("SELECT COUNT(*) AS n FROM asset_versions WHERE asset_id=?", (asset_id,)).fetchone()["n"]
        )
        return item

    # ------------------------------------------------------------------
    # writes
    # ------------------------------------------------------------------
    def register_asset(
        self,
        data: dict[str, Any],
        *,
        files: Iterable[dict[str, Any]] | None = None,
        namespace: str = "",
        external_id: str = "",
        snapshot: bool = True,
    ) -> dict[str, Any]:
        """Create or update one asset, idempotent when external refs are given."""
        asset_type = str(data.get("type") or "asset").strip().lower()
        name = str(data.get("name") or "").strip() or "未命名资产"
        license_value = _license(data.get("license"))
        tags = _tags(data.get("tags"))
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        now = now_iso()
        with self.lock:
            conn = self._connect()
            try:
                with conn:
                    existing_id = self._find_external(conn, namespace, external_id)
                    if existing_id:
                        conn.execute(
                            "UPDATE assets SET name=?, subtype=?, status=?, source=?, provider=?, "
                            "license=?, author=?, source_url=?, notes=?, tags=?, metadata=?, "
                            "canonical=?, updated=? WHERE id=?",
                            (
                                name,
                                str(data.get("subtype") or "").strip(),
                                str(data.get("status") or "imported").strip(),
                                str(data.get("source") or "").strip(),
                                str(data.get("provider") or "").strip(),
                                license_value,
                                str(data.get("author") or "").strip(),
                                str(data.get("sourceUrl") or "").strip(),
                                str(data.get("notes") or "").strip(),
                                json.dumps(tags, ensure_ascii=False),
                                json.dumps(metadata, ensure_ascii=False),
                                1 if data.get("canonical") else 0,
                                now,
                                existing_id,
                            ),
                        )
                        asset_id = existing_id
                    else:
                        prefix = TYPE_PREFIX.get(asset_type, "AST")
                        asset_id = self._next_id(conn, prefix)
                        conn.execute(
                            "INSERT INTO assets"
                            "(id, type, subtype, name, status, source, provider, license, author, "
                            "source_url, notes, tags, metadata, version, canonical, created, updated) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                asset_id,
                                asset_type,
                                str(data.get("subtype") or "").strip(),
                                name,
                                str(data.get("status") or "imported").strip(),
                                str(data.get("source") or "").strip(),
                                str(data.get("provider") or "").strip(),
                                license_value,
                                str(data.get("author") or "").strip(),
                                str(data.get("sourceUrl") or "").strip(),
                                str(data.get("notes") or "").strip(),
                                json.dumps(tags, ensure_ascii=False),
                                json.dumps(metadata, ensure_ascii=False),
                                1,
                                1 if data.get("canonical") else 0,
                                now,
                                now,
                            ),
                        )
                        if namespace and external_id:
                            conn.execute(
                                "INSERT OR IGNORE INTO external_refs(namespace, external_id, asset_id) "
                                "VALUES(?,?,?)",
                                (namespace, external_id, asset_id),
                            )
                    for file in files or []:
                        if not isinstance(file, dict) or not file.get("path"):
                            continue
                        record = self._file_record(
                            role=str(file.get("role") or "main"),
                            path=file["path"],
                            sha256=str(file.get("sha256") or ""),
                            mime=str(file.get("mime") or ""),
                            width=int(file.get("width") or 0),
                            height=int(file.get("height") or 0),
                            duration=float(file.get("duration") or 0),
                        )
                        self._insert_file(conn, asset_id, record)
                    if snapshot:
                        self._snapshot(conn, asset_id)
            finally:
                conn.close()
        return self.detail(asset_id) or {}

    def update_asset(self, asset_id: str, data: dict[str, Any], *, snapshot: bool = True) -> dict[str, Any]:
        asset = self.detail(asset_id)
        if not asset:
            raise KeyError("资产不存在")
        merged = dict(asset)
        for key in (
            "name", "subtype", "status", "source", "provider", "license", "author",
            "sourceUrl", "notes", "tags", "metadata", "canonical",
        ):
            if key in data:
                merged[key] = data[key]
        merged["version"] = int(asset["version"]) + 1
        merged["files"] = data.get("files", asset.get("files", []))
        # Re-register through the same write path without creating a second id.
        with self.lock:
            conn = self._connect()
            try:
                with conn:
                    conn.execute(
                        "UPDATE assets SET name=?, subtype=?, status=?, source=?, provider=?, "
                        "license=?, author=?, source_url=?, notes=?, tags=?, metadata=?, "
                        "version=?, canonical=?, updated=? WHERE id=?",
                        (
                            str(merged.get("name") or asset["name"]),
                            str(merged.get("subtype") or ""),
                            str(merged.get("status") or "imported"),
                            str(merged.get("source") or ""),
                            str(merged.get("provider") or ""),
                            _license(merged.get("license")),
                            str(merged.get("author") or ""),
                            str(merged.get("sourceUrl") or ""),
                            str(merged.get("notes") or ""),
                            json.dumps(_tags(merged.get("tags")), ensure_ascii=False),
                            json.dumps(merged.get("metadata") or {}, ensure_ascii=False),
                            int(merged["version"]),
                            1 if merged.get("canonical") else 0,
                            now_iso(),
                            asset_id,
                        ),
                    )
                    for file in merged.get("files") or []:
                        if isinstance(file, dict) and file.get("path"):
                            record = self._file_record(
                                role=str(file.get("role") or "main"),
                                path=file["path"],
                                sha256=str(file.get("sha256") or ""),
                                mime=str(file.get("mime") or ""),
                                width=int(file.get("width") or 0),
                                height=int(file.get("height") or 0),
                                duration=float(file.get("duration") or 0),
                            )
                            self._insert_file(conn, asset_id, record)
                    if snapshot:
                        self._snapshot(conn, asset_id)
            finally:
                conn.close()
        return self.detail(asset_id) or {}

    def relate(self, from_id: str, relation: str, to_id: str, metadata: dict[str, Any] | None = None) -> None:
        if not from_id or not to_id or not relation:
            return
        with self.lock:
            conn = self._connect()
            try:
                with conn:
                    exists = conn.execute(
                        "SELECT 1 FROM assets WHERE id IN (?,?)", (from_id, to_id)
                    ).fetchall()
                    if len(exists) < 2:
                        return
                    conn.execute(
                        "INSERT OR IGNORE INTO asset_relations(from_id, relation, to_id, metadata, created) "
                        "VALUES(?,?,?,?,?)",
                        (from_id, relation, to_id, json.dumps(metadata or {}, ensure_ascii=False), now_iso()),
                    )
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------
    def detail(self, asset_id: str) -> dict[str, Any] | None:
        with self.lock:
            conn = self._connect()
            try:
                return self._detail_conn(conn, asset_id)
            finally:
                conn.close()

    def find_external(self, namespace: str, external_id: str) -> dict[str, Any] | None:
        with self.lock:
            conn = self._connect()
            try:
                asset_id = self._find_external(conn, namespace, external_id)
                return self._detail_conn(conn, asset_id) if asset_id else None
            finally:
                conn.close()

    def list_assets(
        self,
        *,
        type: str = "",
        q: str = "",
        license: str = "",
        status: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        limit = max(1, min(5000, int(limit or 50)))
        offset = max(0, int(offset or 0))
        where: list[str] = []
        params: list[Any] = []
        if type:
            where.append("type=?")
            params.append(type)
        if license:
            where.append("license=?")
            params.append(_license(license))
        if status:
            where.append("status=?")
            params.append(status)
        if q:
            where.append("(name LIKE ? OR notes LIKE ? OR tags LIKE ? OR metadata LIKE ?)")
            like = f"%{q}%"
            params.extend([like, like, like, like])
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        with self.lock:
            conn = self._connect()
            try:
                total = conn.execute(f"SELECT COUNT(*) AS n FROM assets {clause}", params).fetchone()["n"]
                rows = conn.execute(
                    f"SELECT * FROM assets {clause} ORDER BY updated DESC, id DESC LIMIT ? OFFSET ?",
                    [*params, limit, offset],
                ).fetchall()
                items = []
                for row in rows:
                    item = self._row_asset(row)
                    file_row = conn.execute(
                        "SELECT path, mime, size FROM asset_files WHERE asset_id=? "
                        "ORDER BY CASE role WHEN 'thumbnail' THEN 0 WHEN 'image' THEN 1 ELSE 2 END, path LIMIT 1",
                        (row["id"],),
                    ).fetchone()
                    item["fileCount"] = int(
                        conn.execute(
                            "SELECT COUNT(*) AS n FROM asset_files WHERE asset_id=?", (row["id"],)
                        ).fetchone()["n"]
                    )
                    item["previewPath"] = file_row["path"] if file_row else ""
                    item["previewMime"] = file_row["mime"] if file_row else ""
                    items.append(item)
                return {"items": items, "total": int(total), "limit": limit, "offset": offset}
            finally:
                conn.close()

    def stats(self) -> dict[str, Any]:
        with self.lock:
            conn = self._connect()
            try:
                def rows(sql: str) -> list[dict[str, Any]]:
                    return [dict(row) for row in conn.execute(sql).fetchall()]

                total = conn.execute("SELECT COUNT(*) AS n FROM assets").fetchone()["n"]
                files = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS bytes FROM asset_files").fetchone()
                return {
                    "schemaVersion": SCHEMA_VERSION,
                    "total": int(total),
                    "files": int(files["n"]),
                    "bytes": int(files["bytes"]),
                    "byType": {row["type"]: row["n"] for row in rows("SELECT type, COUNT(*) AS n FROM assets GROUP BY type ORDER BY n DESC")},
                    "byLicense": {row["license"]: row["n"] for row in rows("SELECT license, COUNT(*) AS n FROM assets GROUP BY license")},
                    "byStatus": {row["status"]: row["n"] for row in rows("SELECT status, COUNT(*) AS n FROM assets GROUP BY status")},
                    "unknownLicense": int(
                        conn.execute("SELECT COUNT(*) AS n FROM assets WHERE license='unknown'").fetchone()["n"]
                    ),
                    "database": str(self.db_path),
                }
            finally:
                conn.close()

    def export_manifest(self, out_path: str | Path | None = None) -> dict[str, Any]:
        stats = self.stats()
        listed = self.list_assets(limit=5000)
        assets = []
        for item in listed["items"]:
            detail = self.detail(item["id"])
            if detail:
                assets.append(detail)
        manifest = {
            "manifestVersion": 1,
            "schemaVersion": SCHEMA_VERSION,
            "generatedAt": now_iso(),
            "vault": str(self.vault),
            "stats": stats,
            "assets": assets,
        }
        target = Path(out_path) if out_path else (
            self.manifests_dir / f"registry-{manifest['generatedAt'].replace(':', '').replace('-', '')}.json"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, manifest)
        manifest["path"] = str(target)
        return manifest

    # ------------------------------------------------------------------
    # legacy vault import
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_character_card(text: str) -> dict[str, Any]:
        data: dict[str, Any] = {}
        name = ""
        for line in text.splitlines()[:80]:
            value = line.strip()
            if value.startswith("# ") and not name:
                name = value[2:].strip()
                continue
            if value.startswith("## "):
                break
            match = re.match(r"^([^:：#]+):\s*(.*)$", value)
            if match:
                data[match.group(1).strip()] = match.group(2).strip()
        data["_name"] = name
        return data

    @staticmethod
    def _external_image_id(raw: dict[str, Any], stem: str) -> str:
        value = str(raw.get("id") or "").strip()
        if value:
            return value
        match = re.match(r"^(\d+)", stem)
        return f"i{int(match.group(1)):04d}" if match else stem

    @staticmethod
    def _external_video_id(raw: dict[str, Any], stem: str) -> str:
        value = str(raw.get("id") or "").strip()
        if value:
            return value
        match = re.match(r"^(\d+)", stem)
        return f"v{int(match.group(1)):04d}" if match else stem

    @staticmethod
    def _external_prompt_id(stem: str) -> str:
        match = re.match(r"^(\d+)", stem)
        return f"p{int(match.group(1)):04d}" if match else stem

    def import_vault(self, progress=None) -> dict[str, Any]:
        """Index the existing vault without moving or rewriting its files."""
        summary = {
            "images": 0, "videos": 0, "characters": 0, "prompts": 0,
            "episodes": 0, "chapters": 0, "asset_cards": 0, "relations": 0,
        }

        def report(message: str) -> None:
            if callable(progress):
                progress(message)

        images_dir = self.vault / "images"
        if images_dir.exists():
            report("导入图片…")
            for sidecar in sorted(images_dir.glob("*.json")):
                raw = read_json(sidecar, None)
                if not isinstance(raw, dict):
                    continue
                filename = str(raw.get("file") or "")
                if not filename:
                    continue
                image_path = images_dir / filename
                if not image_path.exists():
                    continue
                image_id = self._external_image_id(raw, sidecar.stem)
                provider = raw.get("provider") if isinstance(raw.get("provider"), dict) else {}
                source = str(raw.get("source") or "upload")
                license_value = "own" if source in {"seedream", "placeholder"} else "unknown"
                tags = _tags(raw.get("tags"))
                self.register_asset(
                    {
                        "type": "image",
                        "name": str(raw.get("title") or sidecar.stem),
                        "status": "imported",
                        "source": source,
                        "provider": str(raw.get("model") or ""),
                        "license": license_value,
                        "tags": tags,
                        "metadata": {
                            "width": int(raw.get("width") or 0),
                            "height": int(raw.get("height") or 0),
                            "styleKey": str(raw.get("styleKey") or provider.get("styleKey") or ""),
                            "characterId": str(provider.get("characterId") or ""),
                            "provider": provider,
                            "categories": raw.get("categories") or {},
                        },
                    },
                    files=[
                        {"role": "image", "path": image_path},
                        {"role": "sidecar", "path": sidecar},
                    ],
                    namespace="image",
                    external_id=image_id,
                )
                summary["images"] += 1
        videos_dir = self.vault / "videos"
        if videos_dir.exists():
            report("导入视频…")
            for sidecar in sorted(videos_dir.glob("*.json")):
                raw = read_json(sidecar, None)
                if not isinstance(raw, dict):
                    continue
                filename = str(raw.get("file") or "")
                if not filename:
                    continue
                video_path = videos_dir / filename
                if not video_path.exists():
                    continue
                video_id = self._external_video_id(raw, sidecar.stem)
                self.register_asset(
                    {
                        "type": "video",
                        "name": str(raw.get("title") or sidecar.stem),
                        "status": "imported",
                        "source": str(raw.get("source") or "seedance"),
                        "provider": str(raw.get("model") or ""),
                        "license": "own",
                        "tags": _tags(raw.get("tags")),
                        "metadata": {
                            "duration": float(raw.get("duration") or 0),
                            "resolution": str(raw.get("resolution") or ""),
                            "hasAudio": bool(raw.get("hasAudio")),
                            "characterId": str(raw.get("characterId") or ""),
                            "imageId": str(raw.get("imageId") or ""),
                        },
                    },
                    files=[{"role": "video", "path": video_path}, {"role": "sidecar", "path": sidecar}],
                    namespace="video",
                    external_id=video_id,
                )
                summary["videos"] += 1
        prompts_dir = self.vault / "prompts"
        if prompts_dir.exists():
            report("导入提示词…")
            for path in sorted(prompts_dir.glob("*.md")):
                text = path.read_text(encoding="utf-8", errors="replace")
                name = next((line[2:].strip() for line in text.splitlines() if line.startswith("# ")), path.stem)
                prompt_id = self._external_prompt_id(path.stem)
                self.register_asset(
                    {
                        "type": "prompt",
                        "name": name or path.stem,
                        "status": "imported",
                        "source": "legacy-vault",
                        "license": "own",
                        "tags": [],
                        "metadata": {"file": path.name},
                    },
                    files=[{"role": "prompt", "path": path}],
                    namespace="prompt",
                    external_id=prompt_id,
                )
                summary["prompts"] += 1
        cards_path = self.vault / "assets" / "assets.json"
        if cards_path.exists():
            report("导入资产卡…")
            raw_cards = read_json(cards_path, None)
            items = raw_cards.get("items") if isinstance(raw_cards, dict) and isinstance(raw_cards.get("items"), dict) else {}
            for code, item in items.items():
                if not isinstance(item, dict):
                    continue
                self.register_asset(
                    {
                        "type": "asset_card",
                        "subtype": str(item.get("category") or ""),
                        "name": str(item.get("name") or code),
                        "status": "imported",
                        "source": "legacy-vault",
                        "license": "own",
                        "tags": [str(item.get("category") or "")],
                        "metadata": {"code": code, "prompt": item.get("prompt") or "", "raw": item},
                    },
                    files=[{"role": "sidecar", "path": cards_path}],
                    namespace="asset_card",
                    external_id=str(code),
                )
                summary["asset_cards"] += 1
        episodes_dir = self.vault / "episodes"
        if episodes_dir.exists():
            report("导入剧集…")
            for path in sorted(episodes_dir.glob("*.json")):
                raw = read_json(path, None)
                if not isinstance(raw, dict):
                    continue
                episode_id = str(raw.get("id") or path.stem)
                self.register_asset(
                    {
                        "type": "episode",
                        "name": str(raw.get("title") or episode_id),
                        "status": "imported",
                        "source": "legacy-vault",
                        "license": "own",
                        "tags": [],
                        "metadata": {
                            "status": raw.get("status") or "",
                            "styleKey": (raw.get("settings") or {}).get("styleKey") or "",
                            "targetSeconds": raw.get("targetSeconds"),
                            "cast": raw.get("cast") or [],
                        },
                    },
                    files=[{"role": "project", "path": path}],
                    namespace="episode",
                    external_id=episode_id,
                )
                summary["episodes"] += 1
        chapters_dir = self.vault / "chapters"
        if chapters_dir.exists():
            report("导入章节…")
            for path in sorted(chapters_dir.glob("*.md")):
                self.register_asset(
                    {
                        "type": "chapter",
                        "name": path.stem,
                        "status": "imported",
                        "source": "legacy-vault",
                        "license": "own",
                        "tags": [],
                        "metadata": {"filename": path.name},
                    },
                    files=[{"role": "chapter", "path": path}],
                    namespace="chapter",
                    external_id=path.stem,
                )
                summary["chapters"] += 1
        characters_dir = self.vault / "characters"
        if characters_dir.exists():
            report("导入人物卡…")
            for path in sorted(characters_dir.glob("*.md")):
                text = path.read_text(encoding="utf-8", errors="replace")
                raw = self._parse_character_card(text)
                character_id = str(raw.get("编号") or path.stem)
                refs = split_list(raw.get("参考图"))
                self.register_asset(
                    {
                        "type": "character",
                        "name": str(raw.get("_name") or raw.get("姓名") or path.stem),
                        "status": "imported",
                        "source": "legacy-vault",
                        "license": "own",
                        "tags": split_list(raw.get("标签")),
                        "metadata": {
                            **raw,
                            "referenceIds": refs,
                            "styleKey": raw.get("风格锁") or "",
                            "baseImageId": raw.get("基础图") or "",
                        },
                    },
                    files=[{"role": "card", "path": path}],
                    namespace="character",
                    external_id=character_id,
                )
                summary["characters"] += 1

        report("建立关系…")
        for image in self.list_assets(type="image", limit=5000)["items"]:
            meta = image.get("metadata") or {}
            character_id = str(meta.get("characterId") or "")
            if character_id:
                character = self.find_external("character", character_id)
                if character:
                    self.relate(image["id"], "depicts", character["id"])
                    summary["relations"] += 1
        for character in self.list_assets(type="character", limit=5000)["items"]:
            meta = character.get("metadata") or {}
            for image_id in meta.get("referenceIds") or []:
                image = self.find_external("image", str(image_id))
                if image:
                    self.relate(character["id"], "has_reference", image["id"])
                    self.relate(image["id"], "depicts", character["id"])
                    summary["relations"] += 1
            base_image = str(meta.get("baseImageId") or "")
            if base_image:
                image = self.find_external("image", base_image)
                if image:
                    self.relate(character["id"], "base_image", image["id"])
                    summary["relations"] += 1
        for video in self.list_assets(type="video", limit=5000)["items"]:
            meta = video.get("metadata") or {}
            image = self.find_external("image", str(meta.get("imageId") or "")) if meta.get("imageId") else None
            character = self.find_external("character", str(meta.get("characterId") or "")) if meta.get("characterId") else None
            if image:
                self.relate(video["id"], "generated_from", image["id"])
                summary["relations"] += 1
            if character:
                self.relate(video["id"], "depicts", character["id"])
                summary["relations"] += 1
        for episode in self.list_assets(type="episode", limit=5000)["items"]:
            meta = episode.get("metadata") or {}
            for cast in meta.get("cast") or []:
                if not isinstance(cast, dict):
                    continue
                character = self.find_external("character", str(cast.get("characterId") or "")) if cast.get("characterId") else None
                if character:
                    self.relate(episode["id"], "features", character["id"])
                    summary["relations"] += 1
        summary["stats"] = self.stats()
        return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="工坊资产注册表（P0）")
    parser.add_argument("--vault", default=os.environ.get("PROMPT_DARKROOM_VAULT", ""), help="vault 路径")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("import", help="导入现有 vault")
    sub.add_parser("stats", help="统计")
    list_parser = sub.add_parser("list", help="列出资产")
    list_parser.add_argument("--type", default="")
    list_parser.add_argument("--q", default="")
    list_parser.add_argument("--license", default="")
    list_parser.add_argument("--limit", type=int, default=50)
    show_parser = sub.add_parser("show", help="查看资产")
    show_parser.add_argument("asset_id")
    export_parser = sub.add_parser("export", help="导出 manifest")
    export_parser.add_argument("--out", default="")
    args = parser.parse_args(argv)

    config = Config(args.vault or None)
    registry = Registry(config)
    if args.command == "import":
        print(json.dumps(registry.import_vault(progress=lambda message: print(message)), ensure_ascii=False, indent=2))
    elif args.command == "stats":
        print(json.dumps(registry.stats(), ensure_ascii=False, indent=2))
    elif args.command == "list":
        print(json.dumps(registry.list_assets(type=args.type, q=args.q, license=args.license, limit=args.limit), ensure_ascii=False, indent=2))
    elif args.command == "show":
        print(json.dumps(registry.detail(args.asset_id), ensure_ascii=False, indent=2))
    elif args.command == "export":
        print(json.dumps(registry.export_manifest(args.out or None), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

