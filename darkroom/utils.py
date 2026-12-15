"""Small, dependency-free helpers shared by the app."""

from __future__ import annotations

import json
import os
import re
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today_stamp() -> str:
    return datetime.now().strftime("%Y%m%d")


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, payload)


def _unlink_quiet(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _write_text_file(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())


def atomic_write_text(path: Path, text: str) -> None:
    """Write text without ever spinning on temp-name collisions.

    ``tempfile.mkstemp`` retries forever when Windows reports a permission
    error whose directory still looks writable (it checks ``os.access``).  A
    sandboxed/read-only data folder then makes the app appear hung while it
    generates millions of random names.  Use an explicit exclusive create,
    then fall back to a direct write; if both are denied, raise a short,
    actionable error instead of looping.
    """
    path = Path(path)
    if path.exists() and path.is_dir():
        raise OSError(f"无法写入 {path}：目标是一个目录，请换一个文件路径。")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = str(text)
    last_error: OSError | None = None
    for _ in range(4):
        temp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        try:
            with open(temp, "x", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
            return
        except FileExistsError:
            continue
        except PermissionError as exc:
            last_error = exc
            _unlink_quiet(temp)
            break
        except OSError as exc:
            last_error = exc
            _unlink_quiet(temp)
            if getattr(exc, "winerror", None) in {5, 32, 33}:
                break
            raise
    # A direct write is not atomic, but it is much better than an infinite
    # retry loop.  This also handles folders where only hidden temp names are
    # blocked by policy.
    try:
        _write_text_file(path, payload)
    except OSError as exc:
        raise OSError(
            f"无法写入 {path}：{exc}。请确认文件夹不是只读，或把数据目录/原文仓库换到可写位置。"
        ) from (last_error or exc)


def safe_slug(value: str, fallback: str = "untitled", limit: int = 48) -> str:
    value = unicodedata.normalize("NFKC", str(value or "")).strip()
    value = re.sub(r"[\s/\\:*?\"<>|\x00-\x1f]+", "-", value)
    value = re.sub(r"-+", "-", value).strip(" .-")
    if not value:
        value = fallback
    reserved = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if value.upper() in reserved:
        value = f"_{value}"
    return value[:limit].rstrip(" .-") or fallback


def parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on", "是"}:
            return True
        if normalized in {"0", "false", "no", "off", "否"}:
            return False
    return default


def split_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = re.split(r"[,，、;；|]", str(value))
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        clean = str(item).strip()
        if clean and clean not in seen:
            result.append(clean)
            seen.add(clean)
    return result


def clip_text(value: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def human_size(num: int) -> str:
    size = float(max(0, num))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{num} B"


def stamp_for_file() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_inside(base: Path, candidate: Path) -> bool:
    try:
        base_resolved = base.resolve()
        candidate_resolved = candidate.resolve()
        return candidate_resolved == base_resolved or base_resolved in candidate_resolved.parents
    except OSError:
        return False
