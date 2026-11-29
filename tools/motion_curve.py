"""运动曲线 CLI：量「动作什么时候开始、有几个秒能用」。

    # 单条视频
    python tools/motion_curve.py work/EP0001-S01/segments/SEG1.mp4

    # 整个镜头（manju_v2 的 shots/*.json）：逐段量，给出建议 use 窗口
    python tools/motion_curve.py --shot shots/ep0001_s01_breakin.json

    # 直接把建议写回 JSON（先备份成 .bak）
    python tools/motion_curve.py --shot shots/ep0001_s01_breakin.json --write

只读本地视频，ffmpeg 抽帧 + Pillow 算灰度差，不调用任何 API。
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.motion import DEFAULT_FPS, choose_use_window, motion_curve, sparkline  # noqa: E402


def _parse(argv: list[str]) -> tuple[dict[str, object], list[str]]:
    opts: dict[str, object] = {}
    positional: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in {"--json", "--write", "--spark"}:
            opts[arg] = True
            index += 1
        elif arg.startswith("--"):
            opts[arg] = argv[index + 1] if index + 1 < len(argv) else ""
            index += 2
        else:
            positional.append(arg)
            index += 1
    return opts, positional


def _ffmpeg_for(shot_path: Path | None) -> str | None:
    if shot_path is not None:
        config_path = shot_path.parent.parent / "config.json"
        if config_path.exists():
            try:
                config = json.loads(config_path.read_text(encoding="utf-8"))
                candidate = str(config.get("media", {}).get("ffmpeg") or "")
                if candidate and Path(candidate).exists():
                    return candidate
            except (OSError, ValueError):
                pass
    return shutil.which("ffmpeg")


def _line(label: str, result: dict) -> str:
    if not result.get("ok"):
        return f"{label:<6} 不可用：{'；'.join(result.get('problems') or ['未知错误'])}"
    if not result.get("moving"):
        return f"{label:<6} {result.get('duration', 0):>5.2f}s  整段无运动（空镜/静止）"
    use = result.get("suggestedUse") or [0, 0]
    flag = "⚠ 起点靠后" if result.get("lateOnset") else ""
    return (
        f"{label:<6} {result.get('duration', 0):>5.2f}s  "
        f"onset {result.get('onset', 0):>4.2f}  结束 {result.get('end', 0):>4.2f}  "
        f"可用 {float(result.get('usableRatio') or 0):.0%}  "
        f"use [{use[0]:.2f}, {use[1]:.2f}]  {flag}"
    )


def _report(label: str, result: dict, *, as_json: bool, with_spark: bool) -> None:
    if as_json:
        print(json.dumps({label: result}, ensure_ascii=False, indent=2))
        return
    print(_line(label, result))
    for note in result.get("notes") or []:
        print(f"       - {note}")
    if with_spark and result.get("curve"):
        print(f"       {sparkline(result['curve'])}")


def _run_shot(shot_path: Path, opts: dict[str, object]) -> int:
    shot = json.loads(shot_path.read_text(encoding="utf-8"))
    shot_name = str(shot.get("shot_id") or shot_path.stem)
    work = (
        Path(str(opts["--work"]))
        if opts.get("--work")
        else shot_path.parent.parent / "work" / shot_name
    )
    segments_dir = work / "segments"
    ffmpeg = _ffmpeg_for(shot_path)
    fps = float(str(opts.get("--fps") or DEFAULT_FPS))
    as_json = bool(opts.get("--json"))
    changed = False
    print(f"# {shot_path.name}  work={work}")
    for segment in shot.get("segments") or []:
        segment_id = str(segment.get("id") or "")
        video = segments_dir / f"{segment_id}.mp4"
        if not video.exists():
            print(f"{segment_id:<6} 缺视频：{video}")
            continue
        result = motion_curve(video, fps=fps, ffmpeg=ffmpeg)
        _report(segment_id, result, as_json=as_json, with_spark=bool(opts.get("--spark")))
        if opts.get("--write") and result.get("ok") and result.get("moving"):
            choice = choose_use_window(result, fallback=segment.get("use"))
            segment["use"] = [choice["start"], choice["end"]]
            segment["note"] = (
                f"实测：动作 {result['onset']:.2f}–{result['end']:.2f}s，"
                f"取 {choice['start']:.2f}–{choice['end']:.2f}（可用 {float(result.get('usableRatio') or 0):.0%}）。"
            )
            changed = True
    if changed:
        backup = shot_path.with_suffix(shot_path.suffix + ".bak")
        backup.write_text(shot_path.read_text(encoding="utf-8"), encoding="utf-8")
        shot_path.write_text(json.dumps(shot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已写回 {shot_path}（备份 {backup.name}）")
    return 0


def _run_videos(paths: list[str], opts: dict[str, object]) -> int:
    fps = float(str(opts.get("--fps") or DEFAULT_FPS))
    as_json = bool(opts.get("--json"))
    failures = 0
    for raw in paths:
        path = Path(raw)
        result = motion_curve(path, fps=fps)
        failures += 0 if result.get("ok") else 1
        _report(path.name, result, as_json=as_json, with_spark=bool(opts.get("--spark")))
    return 1 if failures else 0


def main() -> int:
    opts, positional = _parse([arg for arg in sys.argv[1:] if arg.strip()])
    if opts.get("--shot"):
        shot_path = Path(str(opts["--shot"]))
        if not shot_path.exists():
            print(f"找不到镜头文件：{shot_path}")
            return 2
        return _run_shot(shot_path, opts)
    if not positional:
        print(__doc__)
        return 2
    return _run_videos(positional, opts)


if __name__ == "__main__":
    raise SystemExit(main())
