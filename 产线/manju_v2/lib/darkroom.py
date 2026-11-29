"""
工坊本地服务封装：启动、入库、读取资产。

工坊仍然是资产的唯一存放地；v2 流程只是把它的生成能力绕过去，
产出（首帧、关键帧、视频）仍回传入库，保证资产不分裂。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
BASE = CONFIG["darkroom"]["base"]


def _get(path: str, timeout: int = 30):
    with urllib.request.urlopen(f"{BASE}{path}", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _post_json(path: str, payload: dict, timeout: int = 180):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE}{path}", data=data,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def is_up() -> bool:
    try:
        _get("/api/stats", timeout=5)
        return True
    except Exception:
        return False


def ensure_up(wait_s: int = 60) -> bool:
    if is_up():
        return True
    exe = (CONFIG["darkroom"].get("exe") or "").strip()
    vault = os.path.expandvars(CONFIG["darkroom"]["vault_arg"])
    if exe:
        subprocess.Popen([exe, "--vault", vault], cwd=str(Path(exe).parent))
    else:
        # 没配 exe 时用仓库里的源码版起一个服务
        server = Path(__file__).resolve().parents[3] / "server.py"
        subprocess.Popen(
            [sys.executable, str(server), "--port", "8765", "--vault", vault, "--no-browser"],
            cwd=str(server.parent),
        )
    for _ in range(wait_s):
        time.sleep(1)
        if is_up():
            return True
    return False


def upload_image(path: Path, title: str, tags: list[str] | None = None) -> str:
    """把本地图片入库，返回 imageId。"""
    import base64
    raw = path.read_bytes()
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    payload = {
        "dataUrl": f"data:{mime};base64," + base64.b64encode(raw).decode("ascii"),
        "filename": path.name,
        "title": title,
        "promptId": None,
        "tags": tags or ["v2"],
    }
    resp = _post_json("/api/images/upload", payload, timeout=180)
    return resp["image"]["id"]


def characters() -> list[dict]:
    return _get("/api/characters")["items"]


def character(char_id: str) -> dict:
    return _get(f"/api/characters/{char_id}")["character"]


def fetch_image_to(image_id: str, out_path: Path) -> Path:
    """从工坊媒体目录里取一张已入库的图。"""
    vault = Path(os.path.expandvars(CONFIG["darkroom"]["vault_arg"]))
    images = vault / "images"
    hits = sorted(images.glob(f"{image_id[1:]}*")) if image_id.startswith("i") else []
    if not hits:
        raise FileNotFoundError(f"找不到 {image_id}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(hits[0].read_bytes())
    return out_path


if __name__ == "__main__":
    print("darkroom up:", is_up())
    if is_up():
        print("characters:", len(characters()))
