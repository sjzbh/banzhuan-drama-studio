"""运动曲线：从成片里量「动作什么时候开始、持续多久、有多少秒能用」。

镜头语言层管不了这件事，它属于视频模型的随机残差：

- 首尾帧之间，模型常把变化推到段尾，前 3 秒几乎静止；
- 一条 5 秒片段实际只有 1.2 秒有用（``产线/manju_v2`` 的 ``use`` 窗口就是这么量出来的）。

这里把这条曲线变成数字：逐帧灰度差 → ``onset`` / ``end`` / 有效占比 → 建议 use 窗口。
只读本地文件，用 ffmpeg + Pillow，不调用任何 API。
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_FPS = 8.0
FRAME_WIDTH = 128
# 低于这个灰度差算「静止」（编码噪声 / 胶片颗粒）。
DIFF_FLOOR = 0.8
# 阈值 = 基线 + 动态范围的 18%，避免手持微晃把整条判成“一直在动”。
ONSET_RATIO = 0.18
# 连续 2 帧超过阈值才算动作开始，滤掉单帧跳变。
MIN_RUN = 2
# 「强动作」用更高门槛，用来决定中间镜头切在哪里：尘土/衣角的慢速漂移
# 会把动作尾巴拉长 0.3–0.5 秒，全留着就是切点前的一次停顿。
STRONG_FACTOR = 1.8
PRE_ROLL = 0.1
POST_ROLL = 0.05
# 有效时长低于这个比例就值得预警：5 秒片段至少要有 1.5 秒能用。
MIN_USABLE_RATIO = 0.3


def _runs(flags: list[bool]) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    start = None
    for index, flag in enumerate(flags):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            runs.append((start, index - 1))
            start = None
    if start is not None:
        runs.append((start, len(flags) - 1))
    return [run for run in runs if run[1] - run[0] + 1 >= MIN_RUN]


def analyze_curve(
    values: list[float],
    fps: float = DEFAULT_FPS,
    *,
    duration: float | None = None,
) -> dict[str, Any]:
    """把逐帧灰度差变成动作区间。纯函数，方便单测。"""
    n = len(values)
    total = float(duration if duration and duration > 0 else n / max(fps, 0.01))
    if n < 3:
        return {
            "ok": False,
            "moving": False,
            "duration": round(total, 2),
            "frames": n,
            "problems": ["帧数不足，无法判断运动"],
        }
    ordered = sorted(values)
    quiet = ordered[: max(1, int(n * 0.4))]
    baseline = quiet[len(quiet) // 2]
    peak = max(values)
    # 用 p75 而不是 max 算动态范围：成片里的硬切会产生一个极高值，
    # 拿它当分母会把切点之间的真实动作全部压到阈值以下。
    robust_peak = ordered[min(n - 1, int(n * 0.75))]
    dynamic = max(0.0, robust_peak - baseline)
    threshold = baseline + max(DIFF_FLOOR, dynamic * ONSET_RATIO)
    flags = [value > threshold for value in values]
    runs = _runs(flags)
    curve = [round(value, 2) for value in values]
    bucket_size = max(1, n // 8)
    buckets = [
        round(sum(values[index:index + bucket_size]) / len(values[index:index + bucket_size]), 2)
        for index in range(0, n, bucket_size)
    ]
    run_ranges = [
        {
            "start": round(run[0] / max(fps, 0.01), 2),
            "end": round(min(total, (run[1] + 1) / max(fps, 0.01)), 2),
            "peak": round(max(values[run[0]:run[1] + 1]), 2),
        }
        for run in runs
    ]
    common = {
        "ok": True,
        "duration": round(total, 2),
        "frames": n,
        "fps": round(float(fps), 2),
        "baseline": round(baseline, 2),
        "peak": round(peak, 2),
        "threshold": round(threshold, 2),
        "curve": curve,
        "buckets": buckets,
        "runs": run_ranges,
    }
    if not runs:
        return {
            **common,
            "moving": False,
            "onset": None,
            "end": None,
            "activeRatio": 0.0,
            "usableRatio": 0.0,
            "suggestedUse": [0.0, round(total, 2)],
            "lateOnset": False,
            "notes": ["整段没有超过阈值的运动：可能是空镜、静止表情，或模型根本没动"],
        }

    onset_frame = runs[0][0]
    strong_flags = [value > threshold * STRONG_FACTOR for value in values]
    strong_runs = _runs(strong_flags)
    strong_end = strong_runs[-1][1] if strong_runs else runs[-1][1]
    # 强运动结束后还有「落定」：尘土扩散、衣角回摆、烟。用更低的软阈值往后找，
    # 但最多延长 1 秒（短片段）或 20% 时长，避免把编码噪声当成动作。
    soft_threshold = baseline + max(0.4, dynamic * 0.06)
    cap_frame = min(n, strong_end + 1 + int((1.0 if total < 6 else total * 0.2) * max(fps, 0.01)))
    settle_frame = strong_end
    quiet_run = 0
    for index in range(strong_end + 1, cap_frame):
        if values[index] > soft_threshold:
            quiet_run = 0
            settle_frame = index
        else:
            quiet_run += 1
            if quiet_run >= 2:
                break
    onset = round(onset_frame / max(fps, 0.01), 2)
    end = round(min(total, (settle_frame + 1) / max(fps, 0.01)), 2)
    strong_end_time = round(min(total, (strong_end + 1) / max(fps, 0.01)), 2)
    still_head = round(onset, 2)
    still_tail = round(max(0.0, total - end), 2)
    active_ratio = round(max(0.0, (end - onset)) / total, 3) if total else 0.0
    use_start = max(0.0, round(onset - PRE_ROLL, 2))
    use_end = min(round(total, 2), round(end + POST_ROLL, 2))
    usable_ratio = round(max(0.0, use_end - use_start) / total, 3) if total else 0.0
    late = onset >= max(total * 0.6, 1.2)

    notes: list[str] = []
    if still_head >= 1.0:
        notes.append(f"前 {still_head:.1f}s 几乎没动：模型把变化推到后段，这段是白生成的")
    if still_tail >= 0.8:
        notes.append(f"尾部 {still_tail:.1f}s 静止：可以剪掉")
    if late:
        notes.append("动作起点落在后 40%：按整条计费，实际只有尾部能用")
    if usable_ratio < MIN_USABLE_RATIO:
        notes.append(
            f"有效时长只占 {usable_ratio:.0%}：把动作写进 entryState / 缩短段长，别靠模型自己起手"
        )
    return {
        **common,
        "moving": True,
        "onset": onset,
        "end": end,
        "strongEnd": strong_end_time,
        "stillHead": still_head,
        "stillTail": still_tail,
        "activeRatio": active_ratio,
        "usableRatio": usable_ratio,
        "suggestedUse": [use_start, use_end],
        "lateOnset": late,
        "notes": notes,
    }


def _frames(video: Path, fps: float, workdir: Path, ffmpeg: str, width: int) -> list[Path]:
    pattern = workdir / "f%05d.png"
    command = [
        ffmpeg, "-v", "error", "-y", "-i", str(video),
        "-vf", f"fps={fps},scale={width}:-2,format=gray",
        str(pattern),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=180)
    return sorted(workdir.glob("f*.png"))


def motion_curve(
    video: Path | str,
    *,
    fps: float = DEFAULT_FPS,
    ffmpeg: str | None = None,
    width: int = FRAME_WIDTH,
) -> dict[str, Any]:
    """抽帧算灰度差。视频本身不动时返回 ``moving=False``，不抛异常。"""
    path = Path(video)
    if not path.exists():
        return {"ok": False, "moving": False, "problems": ["视频不存在"], "video": str(path)}
    exe = ffmpeg or shutil.which("ffmpeg")
    if not exe:
        return {"ok": False, "moving": False, "problems": ["找不到 ffmpeg"], "video": str(path)}
    try:
        from PIL import Image, ImageChops, ImageStat
    except Exception as exc:  # pragma: no cover - Pillow 是硬依赖，这里只防御安装损坏
        return {"ok": False, "moving": False, "problems": [f"Pillow 不可用：{exc}"], "video": str(path)}

    with tempfile.TemporaryDirectory(prefix="darkroom-motion-") as temp:
        workdir = Path(temp)
        try:
            frames = _frames(path, fps, workdir, exe, width)
        except (subprocess.SubprocessError, OSError) as exc:
            return {"ok": False, "moving": False, "problems": [f"抽帧失败：{type(exc).__name__}"], "video": str(path)}
        values: list[float] = []
        previous = None
        for frame in frames:
            with Image.open(frame) as handle:
                current = handle.convert("L")
            if previous is not None:
                diff = ImageChops.difference(previous, current)
                values.append(float(ImageStat.Stat(diff).mean[0]))
            previous = current
        result = analyze_curve(values, fps)
        result["video"] = str(path)
        result["extracted"] = len(frames)
        return result


analyze_video = motion_curve


def choose_use_window(
    result: dict[str, Any],
    *,
    fallback: list[float] | None = None,
    duration: float | None = None,
    min_seconds: float = 0.35,
    pre_roll: float | None = None,
    post_roll: float | None = None,
    settle: bool = False,
) -> dict[str, Any]:
    """决定这一段最终裁哪里。

    优先级：**自动量出来的窗口 > 手填的 fallback > 整段**。

    ``settle=False``（默认，中间镜头）只取强动作，不留落定尾巴——落定会冻住
    半秒，连起来就是「卡顿」；``settle=True``（最后一条）才把尘土/衣角的落定带上。
    自动窗口由 ``onset − pre_roll`` 到 ``end + post_roll`` 得到，默认 0.1 / 0.05 秒。
    """
    total = float(duration or result.get("duration") or 0.0)
    pre = PRE_ROLL if pre_roll is None else float(pre_roll)
    post = POST_ROLL if post_roll is None else max(0.0, float(post_roll))
    manual: tuple[float, float] | None = None
    if fallback and len(fallback) >= 2:
        try:
            start, end = float(fallback[0]), float(fallback[1])
        except (TypeError, ValueError):
            start = end = 0.0
        if end > start:
            manual = (max(0.0, start), end)

    if result.get("ok") and result.get("moving"):
        onset_value = result.get("onset")
        end_value = result.get("end") if settle else (result.get("strongEnd") or result.get("end"))
        if onset_value is not None and end_value is not None:
            onset_at = float(onset_value)
            # pre 为负 = 切进动作里（晚于 onset 起），用于反应镜：第一帧就已经在动。
            # 动作从 0 秒开始时不能这么切，否则会把入画的开头吃掉。
            start = 0.0 if onset_at <= 0.05 else max(0.0, onset_at - pre)
            end = float(end_value) + post
        else:
            start, end = result.get("suggestedUse") or [0.0, total]
            start = max(0.0, float(start))
            end = float(end)
        if total:
            end = min(end, total)
        if end <= start:
            start, end = 0.0, total or min_seconds
        if end - start < min_seconds:
            # 太短时以「动作中点」为中心撑开，而不是重新从 onset 起算：
            # 贴片尾的动作要保住结尾，不能被撑到片头去。
            center = (start + end) / 2
            start = max(0.0, center - min_seconds / 2)
            end = start + min_seconds
            if total and end > total:
                end = total
                start = max(0.0, end - min_seconds)
        return {
            "start": round(start, 2),
            "end": round(end, 2),
            "source": "auto",
            "reason": (
                f"onset {result.get('onset')}s，"
                f"{'含落定' if settle else '切在强动作结束'}，"
                f"可用 {float(result.get('usableRatio') or 0):.0%}"
            ),
        }

    if manual:
        start, end = manual
        if total:
            start = min(start, max(0.0, total - 0.1))
            end = min(end, total)
        if end > start:
            reason = "自动不可用，用手填窗口"
            if result.get("ok") and not result.get("moving"):
                reason = "整段没有可测运动，用手填窗口"
            return {"start": round(start, 2), "end": round(end, 2), "source": "manual", "reason": reason}

    return {
        "start": 0.0,
        "end": round(total, 2),
        "source": "full",
        "reason": "没有可用窗口，保留整段",
    }


def scene_motion_fields(
    result: dict[str, Any], *, duration: float | None = None, settle: bool = False
) -> dict[str, Any]:
    """把 ``motion_curve`` 的结果整理成要写回 scene 的字段（纯函数）。

    - ``motionCurve``：紧凑摘要（不存整条曲线），供 UI/审计查看；
    - ``motionWindow``：建议的剪辑窗口（``choose_use_window``，含 source/reason）。
    """
    window = choose_use_window(result, duration=duration or result.get("duration"), settle=settle)
    keys = (
        "ok",
        "moving",
        "duration",
        "onset",
        "end",
        "strongEnd",
        "stillHead",
        "stillTail",
        "activeRatio",
        "usableRatio",
        "suggestedUse",
        "lateOnset",
        "notes",
        "problems",
    )
    summary = {key: result.get(key) for key in keys if result.get(key) is not None}
    return {"motionCurve": summary, "motionWindow": window}


def sparkline(values: list[float], width: int = 48) -> str:
    """终端里看一眼曲线形状，不依赖中文字体。"""
    blocks = "▁▂▃▄▅▆▇█"
    if not values:
        return ""
    step = max(1, len(values) // width)
    sampled = values[::step][:width]
    peak = max(sampled) or 1.0
    return "".join(blocks[min(len(blocks) - 1, int(value / peak * (len(blocks) - 1)))] for value in sampled)
