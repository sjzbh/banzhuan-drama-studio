"""
v2 关键帧驱动流程 · 总入口

用法:
    python run_pipeline.py --shot ep0001_s01_breakin --stage keyframes
    python run_pipeline.py --shot ... --stage video
    python run_pipeline.py --shot ... --stage edit
    python run_pipeline.py --shot ... --stage all

阶段:
    keyframes  空镜 -> 首帧 -> 关键帧 -> 尾帧（图生图，参考图锁身份）
    video      逐段首尾帧生成
    edit       自动量运动曲线 -> 裁切拼接 + 字幕 + 成片

edit 默认不再用手填的 use：
    - 每段先量「动作什么时候开始、有几个秒能用」，自动算裁切窗口；
    - shot JSON 里的 use 只当兜底（自动量不出来时用），要强制手填加 --manual-use；
    - 只算窗口不写盘：--stage edit --dry-run。

所有产物记录在 work/<shot>/manifest.json（含每段实测的 onset / 窗口来源），
可断点续跑（已存在则跳过，--force 重做）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
# 工坊的运动曲线模块在 banzhuan-drama-studio/darkroom/ 下，和 lib/ 平级。
sys.path.insert(0, str(ROOT.parents[1]))

import darkroom.motion as motion  # noqa: E402
import darkroom.timeline as timeline  # noqa: E402
from lib import ark, darkroom, media  # noqa: E402

CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def _resolve(value: str) -> str:
    """config.json 里的路径：绝对的照用，相对的按本目录解析。"""
    path = Path(os.path.expandvars(value))
    return str(path if path.is_absolute() else (ROOT / path))


PATHS = {key: _resolve(value) for key, value in CONFIG["paths"].items()}
ASSETS = json.loads((Path(PATHS["assets"]) / "entities.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 工具

def log(*a):
    print(*a, flush=True)


def shot_dir(shot_id: str) -> Path:
    d = Path(PATHS["work"]) / shot_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "keyframes").mkdir(exist_ok=True)
    (d / "segments").mkdir(exist_ok=True)
    return d


def load_manifest(shot_id: str) -> dict:
    p = shot_dir(shot_id) / "manifest.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"keyframes": {}, "segments": {}}


def save_manifest(shot_id: str, m: dict):
    (shot_dir(shot_id) / "manifest.json").write_text(
        json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")


def manifest_path(manifest: dict, kind: str, key: str, sd: Path, suffix: str) -> Path:
    """manifest 里可能记着搬家前的旧绝对路径；找不到就按当前 work 目录回填。

    这份 manifest 是从 ``G:\\harness\\manju_v2`` 搬过来的，路径全都失效了；
    素材其实就在 ``work/<shot>/{keyframes,segments}`` 下，回填一次即可。
    """
    recorded = Path(str((manifest.get(kind) or {}).get(key) or ""))
    if recorded.exists():
        return recorded
    subdir = "keyframes" if kind == "keyframes" else "segments"
    candidate = sd / subdir / f"{key}{suffix}"
    if candidate.exists():
        manifest.setdefault(kind, {})[key] = str(candidate)
        return candidate
    return recorded


def entity_ref_image(entity_id: str, cache: Path) -> Path:
    """把实体（人物/场景）的参考图落到本地工作目录。"""
    if entity_id.startswith("CHR-"):
        e = ASSETS["characters"][entity_id]
        img_id = e["base_image"]
    elif entity_id.startswith("SCN-"):
        e = ASSETS["scenes"][entity_id]
        img_id = e.get("plate_image")
        if not img_id:
            raise ValueError(f"{entity_id} 还没有空镜图，先生成 F0")
    else:
        raise ValueError(f"未知实体 {entity_id}")
    out = cache / f"{entity_id}_{img_id}.jpg"
    if not out.exists():
        darkroom.fetch_image_to(img_id, out)
    return out


def resolve_refs(kf: dict, manifest: dict, cache: Path) -> list[Path]:
    refs = []
    for r in kf.get("refs", []):
        if r in manifest["keyframes"]:
            refs.append(Path(manifest["keyframes"][r]))
        elif r.startswith(("CHR-", "SCN-")):
            refs.append(entity_ref_image(r, cache))
        else:
            raise ValueError(f"无法解析参考 {r}")
    return refs


# ---------------------------------------------------------------- 阶段

def stage_keyframes(shot: dict, manifest: dict, force: bool) -> dict:
    sd = shot_dir(shot["shot_id"])
    cache = sd / "refs"
    cache.mkdir(exist_ok=True)
    darkroom.ensure_up()

    for kf in shot["keyframes"]:
        kid = kf["id"]
        out = sd / "keyframes" / f"{kid}.png"
        if out.exists() and not force:
            log(f"[keyframes] {kid} 已存在，跳过")
            manifest["keyframes"][kid] = str(out)
            continue
        refs = resolve_refs(kf, manifest, cache)
        log(f"[keyframes] {kid} 生成中… 参考 {len(refs)} 张")
        ark.image(kf["prompt"], out, refs)
        manifest["keyframes"][kid] = str(out)
        save_manifest(shot["shot_id"], manifest)
        # 空镜生成完后写入场景卡，供后续引用
        if kf["kind"] == "plate":
            img_id = darkroom.upload_image(out, f"{shot['shot_id']} 空镜 {shot['scene']}", ["v2", "plate"])
            log(f"[keyframes] {kid} 已入库 {img_id}")
            manifest.setdefault("uploads", {})[kid] = img_id
            save_manifest(shot["shot_id"], manifest)
        log(f"[keyframes] {kid} 完成 -> {out.name}")
    return manifest


def stage_video(shot: dict, manifest: dict, force: bool) -> dict:
    sd = shot_dir(shot["shot_id"])
    darkroom.ensure_up()
    for seg in shot["segments"]:
        sid = seg["id"]
        out = sd / "segments" / f"{sid}.mp4"
        if out.exists() and not force:
            log(f"[video] {sid} 已存在，跳过")
            manifest["segments"][sid] = str(out)
            continue
        first = manifest_path(manifest, "keyframes", seg["from"], sd, ".png")
        last = manifest_path(manifest, "keyframes", seg["to"], sd, ".png")
        if not first.exists() or not last.exists():
            raise FileNotFoundError(f"{sid} 的关键帧不在：{first} / {last}（先跑 --stage keyframes）")
        log(f"[video] {sid} 生成中… {seg['from']} -> {seg['to']}  {seg['duration']}s")
        ark.video_first_last(seg["prompt"], out, first, last, duration=seg["duration"])
        manifest["segments"][sid] = str(out)
        save_manifest(shot["shot_id"], manifest)
        log(f"[video] {sid} 完成")
    return manifest


def stage_edit(
    shot: dict,
    manifest: dict,
    force: bool,
    *,
    manual_use: bool = False,
    dry_run: bool = False,
    pre_roll: float | None = None,
    post_roll: float | None = None,
) -> Path | None:
    """自动裁切：每段先量运动曲线，再决定 use 窗口。

    - 自动窗口优先；量不出来（整段静止 / 没有 ffmpeg）才退回 shot JSON 的 use；
    - 两样都没有就保留整段；
    - 所有窗口都夹在真实片长内，最短 0.8 秒。
    """
    sd = shot_dir(shot["shot_id"])
    segs = []
    report: dict[str, dict] = {}
    generated = 0.0
    used = 0.0
    manual_seconds = 0.0
    auto_count = 0

    for position, seg in enumerate(shot["segments"]):
        sid = seg["id"]
        last_segment = position == len(shot["segments"]) - 1
        # 首镜留 0.1 秒起幅；后续镜头切进动作里（onset 之后 0.12 秒），
        # 这样切过去第一帧人已经在动，不会先看到几帧「还没开始」的平静脸。
        segment_pre = pre_roll if pre_roll is not None else (0.1 if position == 0 else -0.2)
        if position == 0 and segment_pre < 0:
            # 首镜必须给一点「破门前的安静」，否则观众还没建立就被炸了。
            segment_pre = 0.1
        src = manifest_path(manifest, "segments", sid, sd, ".mp4")
        if not src.exists():
            raise FileNotFoundError(f"{sid} 的片段不存在：{src}（先跑 --stage video）")
        duration = media.duration(src)
        generated += duration
        measured: dict = {}
        if manual_use:
            measured = {"ok": False, "moving": False}
            choice = motion.choose_use_window(
                measured, fallback=seg.get("use"), duration=duration
            )
            choice["reason"] = "手动模式"
        else:
            measured = motion.motion_curve(src, ffmpeg=media.FFMPEG)
            choice = motion.choose_use_window(
                measured,
                fallback=seg.get("use"),
                duration=duration,
                pre_roll=segment_pre,
                post_roll=post_roll,
                settle=last_segment,
            )
        auto_count += 1 if choice["source"] == "auto" else 0
        used += choice["end"] - choice["start"]
        if seg.get("use") and len(seg["use"]) >= 2:
            manual_seconds += max(0.0, float(seg["use"][1]) - float(seg["use"][0]))
        report[sid] = {
            "use": [choice["start"], choice["end"]],
            "source": choice["source"],
            "reason": choice["reason"],
            "duration": round(duration, 2),
            "onset": measured.get("onset"),
            "motionEnd": measured.get("end"),
            "usableRatio": measured.get("usableRatio"),
            "runs": measured.get("runs") or [],
            "notes": measured.get("notes") or [],
        }
        log(
            f"[edit] {sid} {choice['source']:<6} {choice['start']:.2f}–{choice['end']:.2f}"
            f"（{choice['reason']}；片长 {duration:.2f}s）"
        )
        runs = measured.get("runs") or []
        if runs:
            log(
                "       动作段 "
                + str(len(runs))
                + " 个："
                + "、".join(f"{run['start']:.2f}–{run['end']:.2f}" for run in runs[:4])
            )
        for note in (measured.get("notes") or [])[:2]:
            log(f"       - {note}")
        segs.append({"src": src, "start": choice["start"], "end": choice["end"]})

    summary = {
        "segments": len(segs),
        "autoWindows": auto_count,
        "generatedSeconds": round(generated, 2),
        "usedSeconds": round(used, 2),
        "ratio": round(used / generated, 3) if generated else 0.0,
        "manualSeconds": round(manual_seconds, 2),
    }
    manifest["edit"] = report
    manifest["editSummary"] = summary
    log(
        f"[edit] 计划：生成 {summary['generatedSeconds']}s，使用 {summary['usedSeconds']}s"
        f"（{summary['ratio']:.0%}；自动窗口 {auto_count}/{len(segs)}）"
    )
    # 字幕：按「源片段时间」重排到裁切后的时间轴；旧格式按总时长等比缩放。
    plan_segments = [
        {"id": sid, "use": row["use"], "onset": row["onset"]} for sid, row in report.items()
    ]
    planned = timeline.plan_subtitles(
        shot.get("subtitles"), plan_segments, legacy_total=manual_seconds or None
    )
    manifest["subtitles"] = {
        "cues": planned["cues"],
        "dropped": planned["dropped"],
        "notes": planned["notes"],
        "plannedTotal": planned["total"],
    }
    if planned["cues"] or planned["dropped"]:
        log(f"[edit] 字幕 {len(planned['cues'])} 条（时间轴总长 {planned['total']}s）")
    for note in planned["notes"]:
        log(f"       - {note}")
    for dropped in planned["dropped"]:
        log(f"       ! {dropped}")

    if dry_run:
        log("[edit] --dry-run：只算窗口和字幕，没有写盘")
        return None

    rough = sd / f"{shot['shot_id']}_cut.mp4"
    media.concat_segments(segs, rough)
    actual = media.duration(rough)
    summary["actualSeconds"] = round(actual, 2)
    manifest["editSummary"] = summary
    log(f"[edit] 粗剪完成 {rough.name}  {actual:.2f}s（计划 {summary['usedSeconds']}s）")

    factor = actual / planned["total"] if planned["total"] else 1.0
    cues = timeline.scale_cues(planned["cues"], factor)
    if cues and abs(factor - 1.0) >= 0.005:
        log(
            f"[edit] 字幕按实际时长缩放 ×{factor:.3f}"
            f"（计划 {planned['total']}s → 实际 {actual:.2f}s）"
        )
    manifest["subtitles"]["cues"] = cues
    manifest["subtitles"]["actualTotal"] = round(actual, 2)

    out = Path(PATHS["out"]) / f"{shot['shot_id']}_{shot['title']}.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    if cues:
        media.burn_subs(rough, cues, out)
    else:
        out.write_bytes(rough.read_bytes())
    log(f"[edit] 成片 -> {out}")
    save_manifest(shot["shot_id"], manifest)
    return out


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shot", required=True)
    ap.add_argument("--stage", default="all",
                    choices=["keyframes", "video", "edit", "all"])
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--manual-use", action="store_true",
                    help="edit 阶段不量运动，直接用 shot JSON 里的 use（旧行为）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只算 edit 的裁切窗口并打印，不写盘（需配合 --stage edit）")
    ap.add_argument("--pre-roll", type=float, default=None,
                    help="动作起点前留多少秒（默认 0.1；留多了每个切点都会冻几帧）")
    ap.add_argument("--post-roll", type=float, default=None,
                    help="动作结束后再留多少秒（默认 0.05；0 = 切在动作结束那一刻）")
    ap.add_argument("--ignore-flow", action="store_true",
                    help="即使默认流程不是 v2，也强跑本脚本")
    args = ap.parse_args()

    if args.dry_run and args.stage != "edit":
        ap.error("--dry-run 只能配合 --stage edit 使用，避免误跑收费阶段")

    shot_file = Path(PATHS["shots"]) / f"{args.shot}.json"
    shot = json.loads(shot_file.read_text(encoding="utf-8"))

    flow = CONFIG["flow"]["default"]
    if not args.ignore_flow and flow != "v2_keyframe":
        meta = CONFIG["flow"]["available"][flow]
        log(f"当前默认流程是 {flow}（{meta['label']}），本脚本只跑 v2。")
        log("要切回新流程: python switch.py --set v2_keyframe")
        log("要在新流程下临时强跑: 加 --ignore-flow")
        return

    manifest = load_manifest(shot["shot_id"])

    if args.stage in ("keyframes", "all"):
        manifest = stage_keyframes(shot, manifest, args.force)
    if args.stage in ("video", "all"):
        manifest = stage_video(shot, manifest, args.force)
    if args.stage in ("edit", "all"):
        stage_edit(
            shot,
            manifest,
            args.force,
            manual_use=args.manual_use,
            dry_run=args.dry_run,
            pre_roll=args.pre_roll,
            post_roll=args.post_roll,
        )
    if not args.dry_run:
        save_manifest(shot["shot_id"], manifest)


if __name__ == "__main__":
    main()
