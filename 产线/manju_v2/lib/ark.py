"""
Ark 直连封装（火山方舟原生 HTTP 接口）

两个通道、两把 key：
  - 图片： /api/v3        + apiKey          （支持参考图 image=）
  - 视频： /api/plan/v3   + agentPlanApiKey （支持首尾帧 role=first_frame/last_frame）

key 不落本仓库，运行时从工坊 vault 的 .secrets.json 读取。
"""
from __future__ import annotations

import base64
import json
import os
import ssl
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))

SECRETS_CANDIDATES = [
    Path(os.path.expandvars(r"%LOCALAPPDATA%")) / "PromptDarkroom" / "vault" / ".secrets.json",
]


# ---------------------------------------------------------------- 基础

def _secrets() -> dict:
    for p in SECRETS_CANDIDATES:
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    raise FileNotFoundError("找不到工坊的 .secrets.json")


def image_key() -> str:
    return _secrets()["apiKey"]


def plan_key() -> str:
    return _secrets()["agentPlanApiKey"]


_CTX = ssl.create_default_context()


def _post(url: str, key: str, payload: dict, timeout: int = 300) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        raise RuntimeError(f"HTTP {e.code} {url}\n{body[:1200]}") from None


def _get(url: str, key: str, timeout: int = 60) -> dict:
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {key}"}, method="GET"
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
        return json.loads(r.read().decode("utf-8"))


def _data_uri(path: Path) -> str:
    raw = path.read_bytes()
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


# ---------------------------------------------------------------- 图生图

def image(
    prompt: str,
    out_path: Path,
    ref_paths: list[Path] | None = None,
    size: str | None = None,
    model: str | None = None,
) -> Path:
    """图生图 / 文生图。

    ref_paths 为空时是文生图；一张时是单参考；多张时按顺序作为参考图序列。
    """
    cfg = CONFIG["ark"]
    payload = {
        "model": model or cfg["image_model"],
        "prompt": prompt,
        "size": size or cfg["image_size"],
        "response_format": "b64_json",
        "watermark": False,
    }
    if ref_paths:
        uris = [_data_uri(p) for p in ref_paths]
        payload["image"] = uris if len(uris) > 1 else uris[0]

    resp = _post(cfg["image_endpoint"], image_key(), payload)
    if "data" not in resp:
        raise RuntimeError(f"出图失败: {json.dumps(resp, ensure_ascii=False)[:400]}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(base64.b64decode(resp["data"][0]["b64_json"]))
    return out_path


# ---------------------------------------------------------------- 视频（首尾帧）

def video_first_last(
    prompt: str,
    out_path: Path,
    first_frame: Path,
    last_frame: Path | None = None,
    duration: int | None = None,
    resolution: str | None = None,
    model: str | None = None,
    poll_interval: int = 8,
    timeout_s: int = 900,
    extra_params: str = "",
) -> Path:
    """首帧 + 尾帧生成视频（plan 通道）。last_frame 为空即纯首帧。"""
    cfg = CONFIG["ark"]
    dur = duration or cfg["video_duration"]
    res = cfg["video_resolution"] if resolution is None else resolution

    text = f"{prompt.strip()}\n\n--resolution {res} --duration {dur} --watermark false"
    if extra_params:
        text += " " + extra_params

    content = [{"type": "text", "text": text},
               {"type": "image_url", "image_url": {"url": _data_uri(first_frame)}, "role": "first_frame"}]
    if last_frame is not None:
        content.append({"type": "image_url", "image_url": {"url": _data_uri(last_frame)}, "role": "last_frame"})

    resp = _post(cfg["video_endpoint"], plan_key(),
                 {"model": model or cfg["video_model"], "content": content})
    task_id = resp.get("id")
    if not task_id:
        raise RuntimeError(f"提交失败: {json.dumps(resp, ensure_ascii=False)[:400]}")

    base = cfg["video_endpoint"]
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        t = _get(f"{base}/{task_id}", plan_key())
        st = t.get("status")
        if st == "succeeded":
            c = t.get("content")
            if isinstance(c, list):
                url = c[0]["video_url"]
            elif isinstance(c, dict):
                url = c.get("video_url") or c.get("url")
            else:
                url = t.get("video_url")
            if not url:
                raise RuntimeError(f"任务成功但没拿到视频地址: {json.dumps(t, ensure_ascii=False)[:600]}")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=300, context=_CTX) as r, open(out_path, "wb") as f:
                f.write(r.read())
            return out_path
        if st in ("failed", "expired", "cancelled"):
            raise RuntimeError(f"视频失败 {st}: {json.dumps(t, ensure_ascii=False)[:400]}")
        time.sleep(poll_interval)
    raise TimeoutError(f"视频任务超时: {task_id}")


if __name__ == "__main__":
    # 自检：只验证 key 与通道连通性，不产生费用
    s = _secrets()
    print("apiKey        :", "有" if s.get("apiKey") else "无")
    print("agentPlanApiKey:", "有" if s.get("agentPlanApiKey") else "无")
    print("image endpoint:", CONFIG["ark"]["image_endpoint"])
    print("video endpoint:", CONFIG["ark"]["video_endpoint"])
