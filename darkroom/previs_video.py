"""把章节原文 3D 世界白模预演导出为 MP4 视频。

流程：
1. 用 ``PrevisService`` 以 ``chapter-world`` 模式重新生成并打开 Kunpeng 舞台；
2. 用 Playwright 打开舞台，点击自带的「导出 1080p MP4」，拦截 ``/api/render/jobs``
   把舞台逐帧截取的 PNG 直接落到本地目录（不依赖本机 ffmpeg）；
3. 用 Pillow 叠加章节标题、镜头信息与原文片段字幕；
4. 优先用 ffmpeg（如果装了）编码 H.264；没有 ffmpeg 时在 macOS 上调用
   ``tools/previs_encode.swift``（AVFoundation）编码。

    python -m darkroom.previs_video --vault <vault> --episode ep0001 \\
        --out out/previs/ep0001-世界白模.mp4
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

DEFAULT_FPS = 24
STAGE_FPS = 24  # 舞台前端逐帧导出固定按 24fps 计算
DEFAULT_TIMEOUT = 1800.0
MODE = "chapter-world"
FRAME_PATTERN = "frame-%05d.png"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
FONT_CANDIDATES = (
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
)
CAMERA_MOVE_LABELS = {
    "static": "固定",
    "push_in": "推镜",
    "push": "推镜",
    "pull_out": "拉镜",
    "pull": "拉镜",
    "pan_left": "左摇",
    "pan_right": "右摇",
    "pan-left": "左摇",
    "pan-right": "右摇",
    "tilt_up": "上摇",
    "tilt_down": "下摇",
    "tilt-up": "上摇",
    "tilt-down": "下摇",
    "track": "跟拍",
    "truck_left": "左移",
    "truck_right": "右移",
    "crane_up": "升镜",
    "crane_down": "降镜",
    "crane-up": "升镜",
    "crane-down": "降镜",
    "orbit": "环绕",
    "handheld": "手持",
}


class PrevisVideoError(RuntimeError):
    """导出流程中的可读错误（缺舞台、缺浏览器、编码失败等）。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def target_size(aspect: Any) -> tuple[int, int]:
    value = str(aspect or "16:9")
    if value == "9:16":
        return 1080, 1920
    if value == "4:3":
        return 1440, 1080
    if value == "1:1":
        return 1080, 1080
    return 1920, 1080


def camera_move_label(value: Any, engine_value: Any = "") -> str:
    for key in (value, engine_value):
        key = str(key or "").strip()
        if key in CAMERA_MOVE_LABELS:
            return CAMERA_MOVE_LABELS[key]
    return str(value or engine_value or "").strip()


def wrap_caption(text: Any, max_chars: int = 34, max_lines: int = 2) -> list[str]:
    """把一段字幕折成最多 ``max_lines`` 行；超长时末尾加省略号。"""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return []
    max_chars = max(4, int(max_chars))
    max_lines = max(1, int(max_lines))
    breaks = "，。；：、！？,.;:!? "
    lines: list[str] = []
    remaining = clean
    while remaining and len(lines) < max_lines:
        if len(remaining) <= max_chars:
            lines.append(remaining)
            remaining = ""
            break
        window_start = max(1, int(max_chars * 0.55))
        cut = 0
        for idx in range(max_chars - 1, window_start - 1, -1):
            if remaining[idx] in breaks:
                cut = idx + 1
                break
        if not cut:
            cut = max_chars
        chunk = remaining[:cut].strip()
        if chunk:
            lines.append(chunk)
        remaining = remaining[cut:].strip()
    if remaining and lines:
        last = lines[-1]
        if len(last) >= max_chars:
            last = last[: max_chars - 1].rstrip("，、；：,;: ") + "…"
        else:
            last = last.rstrip("，、；：,;: ") + "…"
        lines[-1] = last
    return lines


def parse_export_range(text: Any) -> tuple[int, int] | None:
    """解析舞台导出弹窗里的 ``I 0f → O 1439f`` 范围摘要。"""
    match = re.search(r"I\s*(\d+)\s*f\s*→\s*O\s*(\d+)\s*f", str(text or ""))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def scene_at(scenes: list[dict[str, Any]], seconds: float) -> tuple[int, dict[str, Any]] | None:
    """按时间（秒）定位当前镜头；缝隙归前一镜，末尾归最后一镜。"""
    if not scenes:
        return None
    t = max(0.0, float(seconds))
    for idx, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            continue
        try:
            start = float(scene.get("startSec") or 0.0)
            duration = float(scene.get("durationSec") or 0.0)
        except (TypeError, ValueError):
            start, duration = 0.0, 0.0
        end = start + duration
        if start <= t < end:
            return idx, scene
        if t < start:
            if idx > 0 and isinstance(scenes[idx - 1], dict):
                return idx - 1, scenes[idx - 1]
            return idx, scene
    for idx in range(len(scenes) - 1, -1, -1):
        if isinstance(scenes[idx], dict):
            return idx, scenes[idx]
    return None


def frame_files(frames_dir: str | Path) -> list[tuple[int, Path]]:
    """返回按帧号升序排列的 ``[(frame_number, path), ...]``。"""
    folder = Path(frames_dir)
    if not folder.is_dir():
        return []
    items: list[tuple[int, Path]] = []
    for path in folder.iterdir():
        if not path.is_file() or path.suffix.lower() != ".png":
            continue
        match = re.search(r"(\d+)$", path.stem)
        if match:
            items.append((int(match.group(1)), path))
    items.sort(key=lambda item: (item[0], item[1].name))
    return items


def png_size(path: str | Path) -> tuple[int, int]:
    """只读 PNG 文件头拿宽高，不依赖 Pillow。"""
    try:
        with open(path, "rb") as handle:
            head = handle.read(24)
    except OSError:
        return 0, 0
    if len(head) < 24 or not head.startswith(PNG_MAGIC):
        return 0, 0
    width, height = struct.unpack(">II", head[16:24])
    return int(width), int(height)


def find_cjk_font() -> str:
    override = str(os.environ.get("BANZHUAN_CJK_FONT") or "").strip()
    if override and Path(override).is_file():
        return override
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return ""


def find_browser(env: dict[str, str] | None = None) -> str:
    """定位可用于无头导出的本机 Chrome/Chromium；找不到返回空串（交给 Playwright 自带浏览器）。"""
    env = env if env is not None else os.environ
    for key in ("BANZHUAN_CHROME", "BANZHUAN_PREVIS_BROWSER"):
        value = str(env.get(key) or "").strip()
        if value and Path(value).is_file():
            return value
    candidates: list[str] = []
    system = platform.system()
    if system == "Darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ]
    elif system == "Windows":
        for base in (env.get("PROGRAMFILES"), env.get("PROGRAMFILES(X86)"), env.get("LOCALAPPDATA")):
            if base:
                joined = Path(base)
                candidates += [
                    str(joined / "Google/Chrome/Application/chrome.exe"),
                    str(joined / "Microsoft/Edge/Application/msedge.exe"),
                ]
    else:
        candidates += [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
        ]
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def project_total_seconds(project: Any) -> float:
    """取当前激活计划所有镜头时长之和（与舞台计算的导出总帧一致）。"""
    if not isinstance(project, dict):
        return 0.0
    plans = project.get("plans") if isinstance(project.get("plans"), list) else []
    plan = None
    for item in plans:
        if isinstance(item, dict) and item.get("id") == project.get("activePlanId"):
            plan = item
            break
    if plan is None and plans and isinstance(plans[0], dict):
        plan = plans[0]
    if not isinstance(plan, dict):
        return 0.0
    total = 0.0
    for shot in plan.get("shots") or []:
        if not isinstance(shot, dict):
            continue
        try:
            total += max(0.0, float(shot.get("durationSec") or 0.0))
        except (TypeError, ValueError):
            continue
    return total


# ---------------------------------------------------------------------------
# 舞台导出请求拦截（只落 PNG，不真正编码）
# ---------------------------------------------------------------------------
def _handle_render_request(
    method: str,
    url: str,
    body: bytes | None,
    state: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """模拟 Kunpeng 舞台的 ``/api/render/jobs`` 协议，把帧写入 state['frames_dir']。"""
    clean = urlparse(str(url)).path.rstrip("/")
    prefix = "/api/render/jobs"
    method = str(method or "").upper()
    if clean == prefix and method == "POST":
        try:
            job = json.loads((body or b"{}").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return 400, {"ok": False, "error": "无效的渲染任务参数"}
        if not isinstance(job, dict):
            return 400, {"ok": False, "error": "无效的渲染任务参数"}
        state["job"] = job
        state["job_id"] = "previs-export-1"
        state["frames_received"] = 0
        state["last_frame"] = None
        state["finished"] = False
        state["limit_reached"] = False
        state["deleted"] = False
        return 200, {"ok": True, "result": {"id": state["job_id"]}}
    if not clean.startswith(prefix + "/"):
        return 404, {"ok": False, "error": "未知的渲染请求"}
    parts = clean[len(prefix) + 1 :].split("/")
    job_id = parts[0]
    if state.get("job_id") and job_id != state["job_id"]:
        return 404, {"ok": False, "error": "渲染任务不存在"}
    if len(parts) == 1 and method == "DELETE":
        state["deleted"] = True
        return 200, {"ok": True}
    if len(parts) == 3 and parts[1] == "frames" and method == "POST":
        try:
            number = int(parts[2])
        except ValueError:
            return 400, {"ok": False, "error": "无效的帧编号"}
        data = body or b""
        if not data.startswith(PNG_MAGIC):
            return 400, {"ok": False, "error": "帧数据不是 PNG"}
        max_frames = int(state.get("max_frames") or 0)
        if max_frames and int(state.get("frames_received") or 0) >= max_frames:
            state["limit_reached"] = True
            return 409, {"ok": False, "error": "已达到预览帧数上限"}
        target = Path(state["frames_dir"]) / (FRAME_PATTERN % number)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            return 500, {"ok": False, "error": f"无法写入帧：{exc}"}
        state["frames_received"] = int(state.get("frames_received") or 0) + 1
        state["last_frame"] = number
        return 200, {"ok": True}
    if len(parts) == 2 and parts[1] == "finish" and method == "POST":
        state["finished"] = True
        state["finish_path"] = str(state.get("result_path") or "")
        return 200, {"ok": True, "result": {"path": state["finish_path"]}}
    return 404, {"ok": False, "error": "未知的渲染请求"}


# ---------------------------------------------------------------------------
# 逐帧截取（Playwright）
# ---------------------------------------------------------------------------
def capture_frames(
    stage_url: str,
    frames_dir: str | Path,
    *,
    fps: int = DEFAULT_FPS,
    labels: bool = False,
    max_frames: int = 0,
    expected_frames: int = 0,
    timeout: float = DEFAULT_TIMEOUT,
    progress: Callable[[int, int], None] | None = None,
    quiet: bool = True,
) -> dict[str, Any]:
    """驱动 Kunpeng 舞台自带导出，把逐帧 PNG 截到 ``frames_dir``。"""
    del quiet  # 进度交给 progress 回调；保持参数兼容
    if int(fps) != STAGE_FPS:
        raise PrevisVideoError("Kunpeng 舞台固定按 24fps 逐帧导出，--fps 目前只能为 24")
    folder = Path(frames_dir)
    folder.mkdir(parents=True, exist_ok=True)
    for stale in folder.glob("frame-*.png"):
        try:
            stale.unlink()
        except OSError:
            pass
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise PrevisVideoError(
            "导出白模视频需要 Playwright：请先 pip install playwright，"
            "并确保本机有 Chrome/Chromium（或设置 BANZHUAN_CHROME）"
        ) from exc

    executable = find_browser()
    state: dict[str, Any] = {
        "frames_dir": str(folder),
        "max_frames": max(0, int(max_frames or 0)),
        "job": {},
        "job_id": "",
        "frames_received": 0,
        "finished": False,
        "limit_reached": False,
        "deleted": False,
        "finish_path": "",
        "result_path": str(folder),
    }
    finish_events: list[str] = []

    with sync_playwright() as pw:
        args = ["--hide-scrollbars", "--mute-audio", "--force-device-scale-factor=1"]
        if not executable:
            args += ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
        try:
            browser = pw.chromium.launch(headless=True, executable_path=executable or None, args=args)
        except PlaywrightError as exc:
            raise PrevisVideoError(
                f"无法启动导出用浏览器（{executable or 'Playwright Chromium'}）：{exc}"
            ) from exc
        try:
            context = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
            try:
                context.add_init_script(
                    "try{localStorage.setItem('kunpeng-director.locale','zh-CN')}catch(e){}"
                )
            except Exception:
                pass
            page = context.new_page()
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            def route_handler(route: Any) -> None:
                try:
                    body = route.request.post_data_buffer
                except Exception:
                    body = None
                try:
                    status, payload = _handle_render_request(route.request.method, route.request.url, body, state)
                except Exception as exc:  # noqa: BLE001 - 任何异常都要回给页面，不能卡住导出
                    status, payload = 500, {"ok": False, "error": str(exc)}
                try:
                    route.fulfill(
                        status=status,
                        content_type="application/json",
                        body=json.dumps(payload, ensure_ascii=False),
                    )
                except Exception:
                    pass

            page.route("**/api/render/jobs**", route_handler)
            try:
                page.goto(str(stage_url), wait_until="domcontentloaded", timeout=60000)
                page.wait_for_selector(".topbar", timeout=60000)
                page.wait_for_function(
                    "() => !document.querySelector('.loading') && !!document.querySelector('canvas')",
                    timeout=60000,
                )
                page.wait_for_timeout(250)
                export_btn = page.locator("header.topbar button", has_text="导出").first
                export_btn.wait_for(state="visible", timeout=30000)
                export_btn.click()
                page.wait_for_selector(".export-modal", timeout=30000)
                page.wait_for_timeout(150)

                range_loc = page.locator(".export-modal .export-range-summary strong").first
                range_now: tuple[int, int] | None = None
                try:
                    range_now = parse_export_range(range_loc.inner_text(timeout=3000))
                except Exception:
                    range_now = None
                if expected_frames and expected_frames > 0:
                    want_last = max(0, int(expected_frames) - 1)
                    probe_deadline = time.monotonic() + 5.0
                    while time.monotonic() < probe_deadline and (not range_now or range_now[1] != want_last):
                        page.wait_for_timeout(100)
                        try:
                            range_now = parse_export_range(range_loc.inner_text(timeout=1500))
                        except Exception:
                            range_now = None
                    if not range_now or range_now[1] != want_last:
                        # 兜底：点时间轴上的「全部」重置入出点
                        try:
                            page.evaluate("() => document.querySelector('.range-reset')?.click()")
                            page.wait_for_timeout(200)
                            range_now = parse_export_range(range_loc.inner_text(timeout=1500))
                        except Exception:
                            range_now = range_now
                    if not range_now or range_now[1] != want_last:
                        raise PrevisVideoError(
                            f"舞台导出范围不是全片：界面显示 {range_now or '未知'}，期望出点 {want_last}f"
                        )
                elif range_now is None:
                    page.wait_for_timeout(300)

                checkbox = page.locator(".export-modal .export-checkbox input[type=checkbox]").first
                try:
                    if checkbox.count() and checkbox.is_checked() != bool(labels):
                        checkbox.click()
                except Exception:
                    pass
                name_input = page.locator(".export-modal .wide-field input").first
                try:
                    if name_input.count():
                        name_input.fill("previs-world.mp4")
                except Exception:
                    pass

                primary = page.locator(".export-modal .export-actions button.primary").first
                primary.wait_for(state="visible", timeout=10000)
                primary.click()

                deadline = time.monotonic() + max(1.0, float(timeout))
                last_reported = -1
                banner_checked_at = 0.0
                while True:
                    if state["finished"] or state["limit_reached"] or state["deleted"]:
                        break
                    if time.monotonic() > deadline:
                        raise PrevisVideoError(
                            f"舞台导出超时（{float(timeout):.0f}s），已捕获 {state['frames_received']} 帧"
                        )
                    page.wait_for_timeout(100)
                    received = int(state["frames_received"])
                    if received != last_reported:
                        last_reported = received
                        if progress:
                            job_info = state.get("job") if isinstance(state.get("job"), dict) else {}
                            planned = 0
                            try:
                                planned = int(job_info.get("end_frame") or 0) - int(job_info.get("start_frame") or 0) + 1
                            except (TypeError, ValueError):
                                planned = 0
                            if state.get("max_frames") and planned > state["max_frames"]:
                                planned = int(state["max_frames"])
                            if expected_frames:
                                wanted = int(expected_frames)
                                if state.get("max_frames"):
                                    wanted = min(wanted, int(state["max_frames"]))
                                planned = wanted
                            progress(received, planned)
                    now = time.monotonic()
                    if not state["job_id"] and now - banner_checked_at > 0.4:
                        banner_checked_at = now
                        try:
                            banner = page.locator(".error-banner").first
                            if banner.count() > 0:
                                message = banner.inner_text(timeout=1000).strip()
                                raise PrevisVideoError(f"舞台导出失败：{message or '未知错误'}")
                        except PrevisVideoError:
                            raise
                        except Exception:
                            pass

                if state["deleted"] and not state["limit_reached"]:
                    message = ""
                    try:
                        banner = page.locator(".error-banner").first
                        if banner.count() > 0:
                            message = banner.inner_text(timeout=1000).strip()
                    except Exception:
                        pass
                    raise PrevisVideoError("舞台导出被中止" + (f"：{message}" if message else ""))
                captured = int(state["frames_received"])
                if captured <= 0:
                    detail = "；".join(page_errors[:2])
                    raise PrevisVideoError("舞台没有导出任何帧" + (f"（{detail}）" if detail else ""))
                want = int(expected_frames or 0)
                if state.get("max_frames"):
                    want = min(want, int(state["max_frames"])) if want else int(state["max_frames"])
                if want and captured != want:
                    raise PrevisVideoError(f"舞台只导出了 {captured} 帧，期望 {want} 帧")
                finish_events.append(str(state.get("finish_path") or ""))
                return {
                    "frames": captured,
                    "job": dict(state.get("job") or {}),
                    "labels": bool(labels),
                    "max_frames": int(state.get("max_frames") or 0),
                    "finished": bool(state["finished"]),
                    "limit_reached": bool(state["limit_reached"]),
                    "pageErrors": page_errors[:5],
                }
            except PlaywrightError as exc:
                raise PrevisVideoError(f"驱动舞台导出失败：{exc}") from exc
            finally:
                try:
                    context.close()
                except Exception:
                    pass
        finally:
            try:
                browser.close()
            except Exception:
                pass
    raise PrevisVideoError("舞台导出没有返回结果")


# ---------------------------------------------------------------------------
# 字幕 / 标题叠加（Pillow）
# ---------------------------------------------------------------------------
def _fit_text(draw: Any, text: str, font: Any, max_width: float) -> str:
    text = str(text or "")
    if not text or max_width <= 0:
        return text
    try:
        if draw.textlength(text, font=font) <= max_width:
            return text
        ellipsis = "…"
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if draw.textlength(text[:mid] + ellipsis, font=font) <= max_width:
                low = mid
            else:
                high = mid - 1
        return (text[:low].rstrip() or text[:1]) + ellipsis
    except Exception:
        return text


def build_overlay_layer(
    size: tuple[int, int],
    scene: dict[str, Any],
    index: int,
    total: int,
    meta: dict[str, Any],
    font_path: str,
    *,
    badge_text: str = "",
) -> Any:
    """按镜头内容生成一张透明 RGBA 叠加层（左上章节/镜头、右上白模角标、底部字幕）。"""
    from PIL import Image, ImageDraw, ImageFont

    width, height = int(size[0]), int(size[1])
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    margin = max(18, round(width * 0.032))
    pad = max(12, round(width * 0.012))
    title_size = max(20, round(width * 0.018))
    sub_size = max(13, round(width * 0.0122))
    cap_size = max(20, round(width * 0.0205))
    badge_size = max(12, round(width * 0.011))
    title_font = ImageFont.truetype(font_path, title_size)
    sub_font = ImageFont.truetype(font_path, sub_size)
    cap_font = ImageFont.truetype(font_path, cap_size)
    badge_font = ImageFont.truetype(font_path, badge_size)

    # 右上角白模角标
    badge_w = 0
    if badge_text:
        try:
            badge_text_w = draw.textlength(badge_text, font=badge_font)
        except Exception:
            badge_text_w = len(badge_text) * badge_size
        bpad_x = max(8, round(badge_size * 0.65))
        bpad_y = max(5, round(badge_size * 0.42))
        badge_w = int(badge_text_w + 2 * bpad_x)
        badge_h = int(badge_size * 1.25 + 2 * bpad_y)
        bx = int(width - margin - badge_w)
        draw.rounded_rectangle(
            [bx, margin, bx + badge_w, margin + badge_h],
            radius=max(6, round(badge_size * 0.55)),
            fill=(10, 12, 18, 128),
        )
        draw.text((bx + bpad_x, margin + bpad_y), badge_text, font=badge_font, fill=(232, 236, 245, 238))

    # 左上角章节 + 镜号/标题/景别/运镜
    chapter_title = str(meta.get("chapterTitle") or meta.get("title") or "").strip()
    parts: list[str] = [f"{index + 1:02d}/{max(1, total):02d}"]
    scene_title = str(scene.get("title") or scene.get("beatTitle") or "").strip()
    if scene_title:
        parts.append(scene_title)
    shot_size = str(scene.get("shotSize") or "").strip()
    if shot_size:
        parts.append(shot_size)
    move_label = camera_move_label(scene.get("cameraMove"), scene.get("engineCameraMove"))
    if move_label:
        parts.append(move_label)
    sub_line = " · ".join(parts)
    max_header_w = width - 2 * margin - (badge_w + pad if badge_w else 0)
    max_header_w = max(int(width * 0.4), max_header_w)
    max_text_w = max(80, max_header_w - 2 * pad)
    chapter_title = _fit_text(draw, chapter_title, title_font, max_text_w)
    sub_line = _fit_text(draw, sub_line, sub_font, max_text_w)
    if chapter_title or sub_line:
        title_line_h = round(title_size * 1.28) if chapter_title else 0
        sub_line_h = round(sub_size * 1.42) if sub_line else 0
        try:
            title_w = draw.textlength(chapter_title, font=title_font) if chapter_title else 0.0
            sub_w = draw.textlength(sub_line, font=sub_font) if sub_line else 0.0
        except Exception:
            title_w, sub_w = 0.0, 0.0
        box_w = int(min(max_header_w, max(80, pad * 2 + max(title_w, sub_w))))
        box_h = int(pad * 2 + title_line_h + sub_line_h)
        draw.rounded_rectangle(
            [margin, margin, margin + box_w, margin + box_h],
            radius=max(8, round(title_size * 0.35)),
            fill=(10, 12, 18, 150),
        )
        y = margin + pad
        if chapter_title:
            draw.text((margin + pad + 1, y + 1), chapter_title, font=title_font, fill=(0, 0, 0, 150))
            draw.text((margin + pad, y), chapter_title, font=title_font, fill=(246, 247, 250, 255))
            y += title_line_h
        if sub_line:
            draw.text((margin + pad, y), sub_line, font=sub_font, fill=(208, 216, 230, 245))

    # 底部字幕条
    caption = str(scene.get("caption") or "").strip()
    if caption:
        cap_pad_x = max(14, round(cap_size * 0.72))
        cap_pad_y = max(8, round(cap_size * 0.46))
        usable = max(60, int(width * 0.88) - 2 * cap_pad_x)
        max_chars = min(36, max(8, int(usable / max(1, cap_size))))
        lines = wrap_caption(caption, max_chars=max_chars, max_lines=2)
        if lines:
            line_h = round(cap_size * 1.4)
            try:
                widths = [draw.textlength(line, font=cap_font) for line in lines]
            except Exception:
                widths = [len(line) * cap_size for line in lines]
            box_w = int(min(width - 2 * max(12, margin // 2), max(widths) + 2 * cap_pad_x))
            box_h = int(len(lines) * line_h + 2 * cap_pad_y)
            bottom = max(22, round(height * 0.042))
            left = int((width - box_w) // 2)
            top = int(height - bottom - box_h)
            draw.rounded_rectangle(
                [left, top, left + box_w, top + box_h],
                radius=max(8, round(cap_size * 0.42)),
                fill=(8, 10, 16, 172),
            )
            for line_idx, line in enumerate(lines):
                try:
                    bbox = draw.textbbox((0, 0), line, font=cap_font)
                    glyph_h = bbox[3] - bbox[1]
                except Exception:
                    bbox, glyph_h = (0, 0, 0, cap_size), cap_size
                y = top + cap_pad_y + line_idx * line_h + (line_h - glyph_h) / 2 - bbox[1]
                x = (width - widths[line_idx]) / 2
                draw.text((x + 2, y + 2), line, font=cap_font, fill=(0, 0, 0, 170))
                draw.text((x, y), line, font=cap_font, fill=(250, 248, 240, 255))
    return layer


def apply_overlays(
    frames_dir: str | Path,
    meta: dict[str, Any],
    *,
    font_path: str | None = None,
    fps: int = DEFAULT_FPS,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """把章节标题、镜头信息与原文片段字幕画到所有帧上（原地替换 PNG）。"""
    try:
        from PIL import Image
    except ImportError as exc:
        raise PrevisVideoError("叠加字幕需要 Pillow：pip install pillow（或加 --no-captions 跳过）") from exc
    meta = meta if isinstance(meta, dict) else {}
    scenes = [item for item in (meta.get("scenes") or []) if isinstance(item, dict)]
    warnings: list[str] = []
    files = frame_files(frames_dir)
    if not files:
        raise PrevisVideoError("没有可叠加字幕的 PNG 帧")
    if not scenes:
        warnings.append("工程缺少镜头字幕信息，未叠加标题与字幕")
        return {"overlaid": 0, "skipped": True, "warnings": warnings}
    font = font_path or find_cjk_font()
    if not font or not Path(font).is_file():
        warnings.append("未找到中文字体，未叠加标题与字幕（可设置 BANZHUAN_CJK_FONT）")
        return {"overlaid": 0, "skipped": True, "warnings": warnings}
    world = meta.get("world") if isinstance(meta.get("world"), dict) else {}
    try:
        passer_count = int(world.get("passerCount") or len(world.get("passersby") or []))
    except (TypeError, ValueError):
        passer_count = 0
    lead_info = world.get("lead") if isinstance(world.get("lead"), dict) else {}
    lead_name = str(lead_info.get("name") or "").strip()
    badge_parts = ["原文世界白模"]
    if lead_name:
        badge_parts.append(f"主演 {lead_name}")
    if passer_count:
        badge_parts.append(f"路人 {passer_count} 人")
    badge_text = " · ".join(badge_parts)
    rate = int(fps) if fps else DEFAULT_FPS
    total = len(files)
    cache: dict[tuple[Any, ...], Any] = {}
    overlaid = 0
    first_size: tuple[int, int] | None = None
    for number, path in files:
        try:
            with Image.open(path) as handle:
                base = handle.convert("RGBA")
        except Exception as exc:  # noqa: BLE001 - 单帧损坏不阻断整片
            warnings.append(f"无法读取帧 {path.name}：{exc}")
            continue
        if first_size is None:
            first_size = base.size
        elif base.size != first_size and "帧尺寸不一致" not in " ".join(warnings):
            warnings.append(f"帧尺寸不一致：{path.name} {base.size} != {first_size}")
        matched = scene_at(scenes, number / float(rate))
        if matched is None:
            continue
        index, scene = matched
        key = (
            index,
            scene.get("sceneId") or scene.get("shotId") or "",
            base.size,
            str(scene.get("caption") or ""),
            str(scene.get("title") or ""),
            badge_text,
        )
        layer = cache.get(key)
        if layer is None:
            layer = build_overlay_layer(
                base.size, scene, index, len(scenes), meta, font, badge_text=badge_text
            )
            if len(cache) > 64:
                cache.clear()
            cache[key] = layer
        composited = Image.alpha_composite(base, layer).convert("RGB")
        tmp = path.with_name(path.name + ".tmp")
        try:
            composited.save(tmp, format="PNG", compress_level=1)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        overlaid += 1
        if progress:
            progress(overlaid, total)
    return {"overlaid": overlaid, "skipped": overlaid == 0, "warnings": warnings}


# ---------------------------------------------------------------------------
# 编码（ffmpeg 优先，macOS 回退 AVFoundation）
# ---------------------------------------------------------------------------
def ffmpeg_command(
    ffmpeg: str,
    frames_dir: str | Path,
    out_path: str | Path,
    fps: int = DEFAULT_FPS,
    start_number: int = 0,
) -> list[str]:
    pattern = str(Path(frames_dir) / FRAME_PATTERN)
    return [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-framerate",
        str(int(fps)),
        "-start_number",
        str(int(start_number)),
        "-i",
        pattern,
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(out_path),
    ]


def swift_compile_command(swiftc: str, source: str | Path, binary: str | Path) -> list[str]:
    return [swiftc, "-O", str(source), "-o", str(binary)]


def swift_encode_command(binary: str | Path, frames_dir: str | Path, fps: int, out_path: str | Path) -> list[str]:
    return [str(binary), str(frames_dir), str(int(fps)), str(out_path)]


def _run(run: Callable[..., Any], cmd: list[str], *, timeout: float) -> Any:
    try:
        proc = run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        raise PrevisVideoError(f"执行编码命令失败：{cmd[0]}：{exc}") from exc
    code = getattr(proc, "returncode", 0)
    if code not in (0, None):
        tail = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
        tail = tail[-800:]
        raise PrevisVideoError(f"编码命令失败（退出码 {code}）：{cmd[0]}" + (f"：{tail}" if tail else ""))
    return proc


def is_mp4_file(path: str | Path) -> bool:
    try:
        with open(path, "rb") as handle:
            head = handle.read(64)
    except OSError:
        return False
    return b"ftyp" in head[:40]


def encode_frames(
    frames_dir: str | Path,
    out_path: str | Path,
    fps: int = DEFAULT_FPS,
    *,
    run: Callable[..., Any] | None = None,
    which: Callable[[str], str | None] | None = None,
    platform_name: str | None = None,
    tmp_dir: str | Path | None = None,
    timeout: float = 900.0,
) -> dict[str, Any]:
    """把 frames_dir 中的 PNG 编码成 H.264 MP4。"""
    frames = frame_files(frames_dir)
    if not frames:
        raise PrevisVideoError("没有可编码的 PNG 帧")
    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    run = run or subprocess.run
    which = which or shutil.which
    platform_name = platform_name or platform.system()
    first_number = frames[0][0]
    width, height = png_size(frames[0][1])
    encoder = ""
    ffmpeg = which("ffmpeg")
    if ffmpeg:
        encoder = "ffmpeg"
        cmd = ffmpeg_command(ffmpeg, frames_dir, out_file, fps, first_number)
        _run(run, cmd, timeout=timeout)
    else:
        if platform_name == "Darwin" and which("swiftc"):
            swiftc = which("swiftc")
            source = Path(__file__).resolve().parent.parent / "tools" / "previs_encode.swift"
            if not source.is_file():
                raise PrevisVideoError(f"缺少 AVFoundation 编码器源码：{source}")
            cache_dir = Path(tmp_dir) if tmp_dir else Path(tempfile.gettempdir())
            cache_dir.mkdir(parents=True, exist_ok=True)
            binary = cache_dir / "banzhuan-previs-encode"
            needs_build = not binary.is_file()
            if not needs_build:
                try:
                    needs_build = binary.stat().st_mtime < source.stat().st_mtime
                except OSError:
                    needs_build = True
            if needs_build:
                compile_cmd = swift_compile_command(swiftc, source, binary)
                _run(run, compile_cmd, timeout=240.0)
            if not binary.is_file():
                raise PrevisVideoError("Swift 编码器编译后未生成可执行文件")
            encoder = "swift"
            cmd = swift_encode_command(binary, frames_dir, fps, out_file)
            _run(run, cmd, timeout=timeout)
        else:
            raise PrevisVideoError(
                "未找到 ffmpeg 或 macOS swiftc，无法编码 MP4；"
                "请安装 ffmpeg（brew install ffmpeg），macOS 也可直接用系统 AVFoundation"
            )
    if not out_file.is_file() or out_file.stat().st_size <= 0:
        raise PrevisVideoError(f"编码完成但没有生成有效文件：{out_file}")
    if not is_mp4_file(out_file):
        raise PrevisVideoError(f"编码输出不是有效的 MP4 文件：{out_file}")
    return {
        "encoder": encoder,
        "outPath": str(out_file),
        "bytes": out_file.stat().st_size,
        "frames": len(frames),
        "width": width,
        "height": height,
        "fps": int(fps),
    }


# ---------------------------------------------------------------------------
# 编排与 CLI
# ---------------------------------------------------------------------------
def _load_world_meta(world_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    meta_path = world_dir / "meta.json"
    project_path = world_dir / "project.json"
    if not meta_path.is_file() or not project_path.is_file():
        raise PrevisVideoError(
            f"原文世界白模工程文件缺失：{world_dir}（需要先打开一次原文世界白模）"
        )
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        project = json.loads(project_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PrevisVideoError(f"读取原文世界白模工程失败：{exc}") from exc
    if not isinstance(meta, dict) or not isinstance(project, dict):
        raise PrevisVideoError("原文世界白模工程文件格式不正确")
    return meta, project


def render_video(
    vault: str | Path | None,
    episode_id: str,
    out_path: str | Path,
    *,
    fps: int = DEFAULT_FPS,
    captions: bool = True,
    labels: bool = False,
    max_seconds: float = 0.0,
    workdir: str | Path | None = None,
    keep_frames: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    stage_url: str | None = None,
    font_path: str | None = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> dict[str, Any]:
    """生成原文世界白模并导出 MP4（场景 + 机位运动 + 路人 + 章节字幕）。"""
    if int(fps) != STAGE_FPS:
        raise PrevisVideoError("Kunpeng 舞台固定按 24fps 逐帧导出，--fps 目前只能为 24")
    if not str(episode_id or "").strip():
        raise PrevisVideoError("缺少漫剧编号（--episode）")
    # 延迟导入：没有 Node / 引擎时仍可单独调用字幕与编码工具
    from .config import Config
    from .pipeline import EpisodeService
    from .previs import PrevisService, PrevisUnavailable
    from .store import Library

    config = Config(vault)
    library = Library(config)
    episodes = EpisodeService(config, library)
    previs = PrevisService(config, episodes)
    out_file = Path(out_path).expanduser().resolve()
    out_file.parent.mkdir(parents=True, exist_ok=True)
    work: Path | None = None
    cleanup_work = False
    opened_stage = False
    try:
        if stage_url:
            url = str(stage_url)
        else:
            try:
                current = previs.open_stage(episode_id, force=True, mode=MODE)
            except PrevisUnavailable as exc:
                raise PrevisVideoError(f"3D 世界舞台不可用：{exc}") from exc
            opened_stage = True
            world_state = current.get("world") if isinstance(current, dict) else {}
            stage = world_state.get("stage") if isinstance(world_state, dict) else {}
            if not isinstance(stage, dict):
                stage = {}
            url = str(stage.get("url") or "")
            if not url:
                raise PrevisVideoError("原文世界舞台没有返回地址，无法导出视频")
        world_dir = previs.world_dir_for(episode_id)
        meta, project = _load_world_meta(world_dir)
        total_seconds = project_total_seconds(project)
        if total_seconds <= 0.0:
            raise PrevisVideoError("原文世界白模工程没有可导出的镜头时长")
        total_frames = max(1, int(round(total_seconds * STAGE_FPS)))
        max_frames = 0
        if max_seconds and float(max_seconds) > 0:
            max_frames = max(1, min(total_frames, int(round(float(max_seconds) * STAGE_FPS))))
        if workdir:
            work = Path(workdir).expanduser().resolve()
            work.mkdir(parents=True, exist_ok=True)
            frames_dir = work / "frames"
        else:
            work = Path(tempfile.mkdtemp(prefix="banzhuan-previs-video-"))
            frames_dir = work / "frames"
            cleanup_work = not keep_frames
        frames_dir.mkdir(parents=True, exist_ok=True)

        def capture_progress(done: int, total: int) -> None:
            if progress:
                progress("capture", done, total)

        def overlay_progress(done: int, total: int) -> None:
            if progress:
                progress("overlay", done, total)

        try:
            capture = capture_frames(
                url,
                frames_dir,
                fps=fps,
                labels=labels,
                max_frames=max_frames,
                expected_frames=total_frames,
                timeout=timeout,
                progress=capture_progress,
            )
            overlay_info: dict[str, Any] = {"overlaid": 0, "skipped": True, "warnings": []}
            if captions:
                overlay_info = apply_overlays(
                    frames_dir,
                    meta,
                    font_path=font_path,
                    fps=fps,
                    progress=overlay_progress,
                )
            if progress:
                progress("encode", 0, 1)
            encode_info = encode_frames(frames_dir, out_file, fps)
            if progress:
                progress("encode", 1, 1)
            files = frame_files(frames_dir)
            width, height = png_size(files[0][1]) if files else (0, 0)
            if not width or not height:
                width, height = target_size(meta.get("aspect"))
            warnings = list(overlay_info.get("warnings") or [])
            return {
                "ok": True,
                "episodeId": str(episode_id),
                "outPath": str(out_file),
                "width": width,
                "height": height,
                "fps": int(fps),
                "frames": len(files),
                "durationSec": round(len(files) / float(fps), 3),
                "captions": bool(captions and overlay_info.get("overlaid", 0) > 0),
                "labels": bool(labels),
                "encoder": encode_info.get("encoder", ""),
                "sceneCount": len(meta.get("scenes") or []),
                "title": str(meta.get("title") or ""),
                "chapterTitle": str(meta.get("chapterTitle") or ""),
                "capture": {
                    "frames": capture.get("frames"),
                    "finished": capture.get("finished"),
                    "limitReached": capture.get("limit_reached"),
                },
                "overlay": overlay_info,
                "warnings": warnings,
                "workDir": str(work) if (keep_frames or bool(workdir)) else "",
            }
        finally:
            if cleanup_work and work is not None:
                shutil.rmtree(work, ignore_errors=True)
    finally:
        if opened_stage:
            try:
                previs.stop_stage(episode_id, mode=MODE)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 后台白模视频任务：给 08 视频卡提供本机零费用的异步生成与媒体状态
# ---------------------------------------------------------------------------


class _WorldVideoCancelled(Exception):
    """内部取消信号：进度回调发现用户取消时抛出，中断 render_video。"""


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _progress_percent(phase: str, done: int, total: int) -> int:
    total = max(1, int(total or 0))
    try:
        fraction = max(0.0, min(1.0, float(done) / float(total)))
    except (TypeError, ValueError):
        fraction = 0.0
    if phase == "capture":
        return int(round(fraction * 80))
    if phase == "overlay":
        return 80 + int(round(fraction * 12))
    if phase == "encode":
        return 92 + int(round(fraction * 8))
    if phase == "done":
        return 100
    return int(round(fraction * 100))


class WorldVideoService:
    """在本机后台线程生成原文世界白模视频（不调用 Seedance，零费用）。

    状态落盘到 ``<previs_dir>/<episodeSlug>/world/video.json``，成片写入同目录
    ``video.mp4``（先写临时文件再原子替换）。``/previs-media/`` 只按白名单
    文件名提供当前成片播放。
    """

    STATE_FILE = "video.json"
    OUTPUT_FILE = "video.mp4"
    TEMP_FILE = "video.tmp.mp4"
    MAX_SECONDS_LIMIT = 600.0

    def __init__(self, config, previs=None, episodes=None) -> None:
        self.config = config
        self.previs = previs
        self.episodes = episodes
        self._lock = threading.RLock()
        self._running: dict[str, dict[str, Any]] = {}

    # -- 路径与状态 --------------------------------------------------------

    def _key(self, episode_id: Any) -> str:
        key = str(episode_id or "").strip()
        if not key:
            raise ValueError("缺少漫剧编号")
        return key

    def _slug(self, episode_id: str) -> str:
        from .previs import _episode_component

        return _episode_component(episode_id)

    def world_dir(self, episode_id: str) -> Path:
        return Path(self.config.previs_dir) / self._slug(self._key(episode_id)) / "world"

    def _base_state(self, episode_id: str) -> dict[str, Any]:
        return {
            "episodeId": episode_id,
            "status": "none",
            "jobId": "",
            "progress": {"phase": "", "done": 0, "total": 0, "percent": 0},
            "startedAt": "",
            "finishedAt": "",
            "durationSec": 0.0,
            "frames": 0,
            "width": 0,
            "height": 0,
            "fps": DEFAULT_FPS,
            "sceneCount": 0,
            "captions": True,
            "maxSeconds": 0.0,
            "title": "",
            "chapterTitle": "",
            "encoder": "",
            "warnings": [],
            "error": "",
            "sizeBytes": 0,
            "url": "",
            "cancelling": False,
        }

    def _url_for(self, episode_id: str, out_file: Path) -> str:
        if not out_file.is_file():
            return ""
        try:
            version = out_file.stat().st_mtime_ns
        except OSError:
            return ""
        return f"/previs-media/{self._slug(episode_id)}/video.mp4?v={version}"

    def _write_state_locked(self, world_dir: Path, state: dict[str, Any]) -> None:
        world_dir.mkdir(parents=True, exist_ok=True)
        target = world_dir / self.STATE_FILE
        tmp = world_dir / (self.STATE_FILE + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    def _read_state_locked(self, episode_id: str, world_dir: Path) -> dict[str, Any]:
        base = self._base_state(episode_id)
        state_path = world_dir / self.STATE_FILE
        loaded: Any = None
        try:
            if state_path.is_file():
                loaded = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            loaded = None
        if isinstance(loaded, dict):
            for key, default in base.items():
                if key not in loaded:
                    continue
                value = loaded[key]
                if key == "progress" and isinstance(value, dict):
                    base["progress"] = {
                        field: value.get(field, default[field]) for field in default
                    }
                elif key == "warnings" and isinstance(value, list):
                    base["warnings"] = [str(item) for item in value][:10]
                elif key in {"durationSec", "maxSeconds"}:
                    try:
                        base[key] = float(value or 0.0)
                    except (TypeError, ValueError):
                        base[key] = float(default)
                elif key in {"frames", "width", "height", "fps", "sceneCount", "sizeBytes"}:
                    try:
                        base[key] = int(value or 0)
                    except (TypeError, ValueError):
                        base[key] = int(default)
                else:
                    base[key] = value
        base["episodeId"] = episode_id
        base["cancelling"] = False
        out_file = world_dir / self.OUTPUT_FILE
        changed = False
        status = str(base.get("status") or "none")
        if status not in {"none", "running", "succeeded", "failed", "cancelled"}:
            base["status"] = status = "none"
            changed = True
        if status == "running":
            base["status"] = "failed"
            base["error"] = "服务重启或生成进程中断，白模视频未完成，请重新生成"
            base["finishedAt"] = _iso_now()
            changed = True
        elif status == "succeeded" and not out_file.is_file():
            base["status"] = "failed"
            base["error"] = "白模视频文件已丢失，请重新生成"
            base["sizeBytes"] = 0
            changed = True
        elif status == "none" and out_file.is_file():
            base["status"] = "succeeded"
            try:
                base["sizeBytes"] = out_file.stat().st_size
            except OSError:
                base["sizeBytes"] = 0
            changed = True
        url = self._url_for(episode_id, out_file)
        if base.get("url") != url:
            base["url"] = url
            changed = True
        if changed:
            try:
                self._write_state_locked(world_dir, base)
            except OSError:
                pass
        return base

    def _public_copy(self, state: dict[str, Any], episode_id: str) -> dict[str, Any]:
        copied = copy.deepcopy(state)
        copied["episodeId"] = episode_id
        return copied

    # -- 查询 / 启动 / 取消 ------------------------------------------------

    def state(self, episode_id: str) -> dict[str, Any]:
        key = self._key(episode_id)
        with self._lock:
            live = self._running.get(key)
            if live is not None:
                return self._public_copy(live["state"], key)
            return self._read_state_locked(key, self.world_dir(key))

    def start(
        self,
        episode_id: str,
        *,
        captions: bool = True,
        max_seconds: float = 0.0,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> tuple[dict[str, Any], bool]:
        """启动后台生成；已有任务在跑时直接返回它（started=False）。"""
        key = self._key(episode_id)
        try:
            limit = float(max_seconds or 0.0)
        except (TypeError, ValueError) as exc:
            raise ValueError("maxSeconds 必须是数字") from exc
        if not math.isfinite(limit) or limit < 0:
            raise ValueError("maxSeconds 必须是非负有限数字")
        if limit > self.MAX_SECONDS_LIMIT:
            raise ValueError(f"maxSeconds 不能超过 {self.MAX_SECONDS_LIMIT:g}")
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError("timeout 必须是数字") from exc
        if not math.isfinite(timeout_value) or timeout_value <= 0:
            raise ValueError("timeout 必须大于 0")
        caption_flag = bool(captions)
        with self._lock:
            live = self._running.get(key)
            if live is not None and live["thread"] is not None and live["thread"].is_alive():
                return self._public_copy(live["state"], key), False
            world_dir = self.world_dir(key)
            state = self._base_state(key)
            state.update(
                {
                    "status": "running",
                    "jobId": f"world-video-{uuid.uuid4().hex[:12]}",
                    "startedAt": _iso_now(),
                    "captions": caption_flag,
                    "maxSeconds": round(limit, 3),
                    "progress": {"phase": "starting", "done": 0, "total": 0, "percent": 0},
                }
            )
            live = {
                "episodeId": key,
                "cancel": threading.Event(),
                "state": state,
                "lastPercent": 0,
                "lastPhase": "starting",
                "thread": None,
            }
            self._running[key] = live
            self._write_state_locked(world_dir, state)
            thread = threading.Thread(
                target=self._run,
                args=(key, live, caption_flag, limit, timeout_value),
                name=f"world-video-{key}",
                daemon=True,
            )
            live["thread"] = thread
            thread.start()
            return self._public_copy(state, key), True

    def cancel(self, episode_id: str) -> dict[str, Any]:
        key = self._key(episode_id)
        with self._lock:
            live = self._running.get(key)
            world_dir = self.world_dir(key)
            if live is None:
                return self._read_state_locked(key, world_dir)
            live["cancel"].set()
            live["state"]["cancelling"] = True
            self._write_state_locked(world_dir, live["state"])
            return self._public_copy(live["state"], key)

    def stop_all(self) -> None:
        with self._lock:
            threads = []
            for live in self._running.values():
                live["cancel"].set()
                live["state"]["cancelling"] = True
                if live["thread"] is not None:
                    threads.append(live["thread"])
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=1.0)

    # -- 后台执行 ----------------------------------------------------------

    def _discard(self, path: Path) -> None:
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass

    def _run(
        self,
        key: str,
        live: dict[str, Any],
        captions: bool,
        max_seconds: float,
        timeout: float,
    ) -> None:
        world_dir = self.world_dir(key)
        out_file = world_dir / self.OUTPUT_FILE
        tmp_file = world_dir / self.TEMP_FILE
        cancel: threading.Event = live["cancel"]
        state: dict[str, Any] = live["state"]

        def progress(phase: str, done: int, total: int) -> None:
            if cancel.is_set():
                raise _WorldVideoCancelled()
            with self._lock:
                if self._running.get(key) is not live:
                    raise _WorldVideoCancelled()
                percent = _progress_percent(phase, done, total)
                done_count = max(0, int(done))
                total_count = max(0, int(total))
                state["progress"] = {
                    "phase": phase,
                    "done": done_count,
                    "total": total_count,
                    "percent": percent,
                }
                phase_changed = phase != live["lastPhase"]
                finished_step = total_count > 0 and done_count >= total_count
                if phase_changed or percent != live["lastPercent"] or finished_step:
                    live["lastPercent"] = percent
                    live["lastPhase"] = phase
                    self._write_state_locked(world_dir, state)

        def existing_size() -> int:
            try:
                return out_file.stat().st_size if out_file.is_file() else 0
            except OSError:
                return 0

        try:
            world_dir.mkdir(parents=True, exist_ok=True)
            self._discard(tmp_file)
            vault = getattr(self.config, "vault_dir", None)
            if vault is None and getattr(self.config, "previs_dir", None) is not None:
                vault = Path(self.config.previs_dir).parent
            result = render_video(
                vault,
                key,
                tmp_file,
                captions=captions,
                max_seconds=max_seconds,
                timeout=timeout,
                progress=progress,
            )
            if cancel.is_set():
                raise _WorldVideoCancelled()
            if not tmp_file.is_file() or tmp_file.stat().st_size <= 0:
                raise PrevisVideoError("编码完成但没有生成白模视频文件")
            os.replace(tmp_file, out_file)
            with self._lock:
                state.update(
                    {
                        "status": "succeeded",
                        "finishedAt": _iso_now(),
                        "durationSec": round(float(result.get("durationSec") or 0.0), 3),
                        "frames": int(result.get("frames") or 0),
                        "width": int(result.get("width") or 0),
                        "height": int(result.get("height") or 0),
                        "fps": int(result.get("fps") or DEFAULT_FPS),
                        "sceneCount": int(result.get("sceneCount") or 0),
                        "captions": bool(result.get("captions")),
                        "title": str(result.get("title") or ""),
                        "chapterTitle": str(result.get("chapterTitle") or ""),
                        "encoder": str(result.get("encoder") or ""),
                        "warnings": [str(item) for item in (result.get("warnings") or [])][:10],
                        "error": "",
                        "cancelling": False,
                        "sizeBytes": existing_size(),
                        "url": self._url_for(key, out_file),
                        "progress": {"phase": "done", "done": 1, "total": 1, "percent": 100},
                    }
                )
                self._write_state_locked(world_dir, state)
        except _WorldVideoCancelled:
            self._discard(tmp_file)
            with self._lock:
                state.update(
                    {
                        "status": "cancelled",
                        "finishedAt": _iso_now(),
                        "cancelling": False,
                        "error": "",
                        "sizeBytes": existing_size(),
                        "url": self._url_for(key, out_file),
                    }
                )
                try:
                    self._write_state_locked(world_dir, state)
                except OSError:
                    pass
        except Exception as exc:  # noqa: BLE001
            self._discard(tmp_file)
            message = str(exc).strip() or exc.__class__.__name__
            if not isinstance(exc, PrevisVideoError):
                message = f"白模视频生成失败：{message}"
            with self._lock:
                state.update(
                    {
                        "status": "failed",
                        "finishedAt": _iso_now(),
                        "cancelling": False,
                        "error": message[:400],
                        "sizeBytes": existing_size(),
                        "url": self._url_for(key, out_file),
                    }
                )
                try:
                    self._write_state_locked(world_dir, state)
                except OSError:
                    pass
        finally:
            self._discard(tmp_file)
            with self._lock:
                if self._running.get(key) is live:
                    self._running.pop(key, None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="把章节原文的 3D 世界白模预演导出为 MP4（场景 + 机位运动 + 路人 + 字幕）"
    )
    parser.add_argument("--vault", default=os.environ.get("BANZHUAN_VAULT"), help="数据目录，默认读取环境变量或 vault/")
    parser.add_argument("--episode", required=True, help="漫剧编号，例如 ep0001")
    parser.add_argument("--out", required=True, help="输出 MP4 路径")
    parser.add_argument("--fps", type=int, default=DEFAULT_FPS, help="帧率（舞台固定 24fps，默认 24）")
    parser.add_argument("--no-captions", action="store_true", help="不叠加章节标题与原文片段字幕")
    parser.add_argument("--labels", action="store_true", help="保留舞台人物/道具标签")
    parser.add_argument("--max-seconds", type=float, default=0.0, help="只导出开头 N 秒（预览用）")
    parser.add_argument("--workdir", default="", help="保存临时帧的工作目录（指定后帧会保留）")
    parser.add_argument("--keep-frames", action="store_true", help="临时目录里的 PNG 帧导出后保留")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="逐帧截取超时（秒）")
    parser.add_argument("--quiet", action="store_true", help="不打印进度")
    return parser


def _cli_progress(phase: str, done: int, total: int, state: dict[str, int] | None = None) -> None:
    labels = {"capture": "捕获帧", "overlay": "叠加字幕", "encode": "编码"}
    state = state if state is not None else {}
    if phase in {"capture", "overlay"}:
        step = max(1, total // 12) if total else 60
        previous = state.get(phase, -step)
        if done not in (0, total) and done - previous < step:
            return
        state[phase] = done
    print(f"[previs-video] {labels.get(phase, phase)} {done}/{max(1, total)}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    progress_state: dict[str, int] = {}
    progress = (
        None
        if args.quiet
        else (lambda phase, done, total: _cli_progress(phase, done, total, progress_state))
    )
    try:
        result = render_video(
            args.vault,
            args.episode,
            args.out,
            fps=args.fps,
            captions=not args.no_captions,
            labels=args.labels,
            max_seconds=args.max_seconds,
            workdir=args.workdir or None,
            keep_frames=args.keep_frames,
            timeout=args.timeout,
            progress=progress,
        )
    except PrevisVideoError as exc:
        print(f"导出失败：{exc}", file=sys.stderr)
        return 1
    except (ValueError, OSError) as exc:
        print(f"导出失败：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已取消导出", file=sys.stderr)
        return 130
    if not args.quiet:
        print(f"白模原文视频已导出：{result['outPath']}")
        print(
            f"  {result['width']}x{result['height']} · {result['fps']}fps · "
            f"{result['frames']} 帧 · {result['durationSec']}s · 编码器 {result['encoder']}"
        )
        if result.get("warnings"):
            print("  提示：" + "；".join(result["warnings"]))
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
