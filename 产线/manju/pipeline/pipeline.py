"""
漫剧产线主控 —— 六工位 DAG + 人工可选介入。

设计原则：
  1. 文件系统即接口 —— 人想接管某个工位，直接把产物丢进 artifacts/<stage>/ 即可，
     下次运行检测到文件就跳过生成。不改配置、不动代码。
  2. 每个工位可配 auto / human / skip 三态。
  3. 断点续跑 —— 产物 + 指纹落盘，中断后从断点继续。

用法：
  python pipeline.py                 # 跑全程
  python pipeline.py --from s3_keyframe
  python pipeline.py --force s3_keyframe
  python pipeline.py --status
"""
import json, os, sys, hashlib, subprocess, time, argparse
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg

HERE = Path(__file__).resolve().parent
MANJU = HERE.parent
FF = imageio_ffmpeg.get_ffmpeg_exe()
OUT = HERE.parent / "work" / "pipeline_out"

W, H, FPS = 1080, 1920, 24
FONT = "C:/Windows/Fonts/msyh.ttc"
FONT_B = "C:/Windows/Fonts/msyhbd.ttc"

STAGES = ["s1_script", "s2_asset", "s3_keyframe", "s4_motion", "s5_voice", "s6_compose"]


# ---------- 基础工具 ----------

def load(p):
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def sha1(p):
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def run(cmd, cwd=None, label=""):
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if r.returncode != 0:
        print(f"  ! ffmpeg 失败 {label}\n{r.stderr[-600:]}")
        raise SystemExit(1)
    return r


def needs(srcs, out):
    """增量构建：产物缺失，或任一源文件比产物新 -> 需要重建。"""
    if not out.exists():
        return True
    newest = max((p.stat().st_mtime for p in srcs if p.exists()), default=0)
    return out.stat().st_mtime < newest


def font(sz, bold=False):
    try:
        return ImageFont.truetype(FONT_B if bold else FONT, sz)
    except Exception:
        return ImageFont.load_default()


# ---------- 时间轴 ----------

def dialogue_ids(d):
    """'V02+V03' -> ['V02','V03']；None -> []"""
    if not d:
        return []
    return [x.strip() for x in d.split("+") if x.strip()]


def timeline(shots):
    t, out = 0.0, {}
    for s in shots:
        out[s["id"]] = (t, t + s["dur"])
        t += s["dur"]
    return out, t


# ---------- 工位实现 ----------

def s1_script(ctx):
    """分镜表已就绪，只校验。"""
    p = MANJU / "work" / "01_script" / "shotlist.json"
    if not p.exists():
        raise SystemExit("缺少 shotlist.json")
    return {"files": [str(p.relative_to(MANJU))], "info": f"{len(ctx['shots'])} 镜"}


def s2_asset(ctx):
    """角色定妆：mock 适配器。真接 H3 / 即梦时只改这个函数。"""
    d = OUT / "artifacts" / "s2_asset"
    d.mkdir(parents=True, exist_ok=True)
    files = []
    for i, (name, desc) in enumerate(ctx["chars"].items()):
        fp = d / f"{name}.png"
        if not fp.exists():
            img = Image.new("RGB", (W, H), (20, 26, 32))
            dr = ImageDraw.Draw(img)
            for y in range(H):
                dr.line([(0, y), (W, y)], fill=(18 + y // 100, 24 + y // 120, 30 + y // 90))
            dr.rectangle([80, 780, W - 80, 790], fill=(110, 145, 155))
            dr.text((80, 820), f"角色定妆 · {name}", font=font(56, True), fill=(225, 238, 245))
            dr.text((80, 920), "（MOCK 占位 · 待替换为真实定妆）", font=font(30), fill=(150, 170, 180))
            # 描述折行
            y = 1010
            for seg in [desc[i:i + 26] for i in range(0, min(len(desc), 130), 26)]:
                dr.text((80, y), seg, font=font(26), fill=(170, 190, 200))
                y += 40
            img.save(fp)
        files.append(str(fp.relative_to(MANJU)))
    return {"files": files, "info": f"{len(files)} 个角色"}


def s3_keyframe(ctx):
    """每镜关键帧：mock 适配器。"""
    d = OUT / "artifacts" / "s3_keyframe"
    d.mkdir(parents=True, exist_ok=True)
    files = []
    src = [MANJU / "work" / "01_script" / "shotlist.json"]
    src += sorted((OUT / "artifacts" / "s2_asset").glob("*.png"))
    for s in ctx["shots"]:
        fp = d / f"{s['id']}.png"
        if needs(src, fp):
            img = Image.new("RGB", (W, H), (20, 26, 32))
            dr = ImageDraw.Draw(img)
            for y in range(H):
                dr.line([(0, y), (W, y)], fill=(18 + y // 110, 26 + y // 130, 32 + y // 100))
            dr.rectangle([70, 620, W - 70, 632], fill=(110, 145, 155))
            dr.text((70, 670), s["id"], font=font(120, True), fill=(230, 240, 248))
            dr.text((70, 830), f'{s["size"]} · {s["motion"]} · {s["dur"]}s · {s["kind"]}',
                    font=font(34), fill=(150, 200, 215))
            y = 940
            for seg in [s["prompt"][i:i + 24] for i in range(0, min(len(s["prompt"]), 120), 24)]:
                dr.text((70, y), seg, font=font(28), fill=(175, 195, 205))
                y += 44
            img.save(fp)
        files.append(str(fp.relative_to(MANJU)))
    return {"files": files, "info": f"{len(files)} 张关键帧"}


def s4_motion(ctx):
    """运镜/动效：ffmpeg zoompan。真接 H3 时在这里换成 H3 调用。"""
    d = OUT / "artifacts" / "s4_motion"
    d.mkdir(parents=True, exist_ok=True)
    files = []
    for s in ctx["shots"]:
        fp = d / f"{s['id']}.mp4"
        src = OUT / "artifacts" / "s3_keyframe" / f"{s['id']}.png"
        if needs([src], fp):
            frames = max(2, int(s["dur"] * FPS))
            if s["kind"] == "I2V" or "推" in s["motion"]:
                z = f"1+0.08*on/{frames}"
            elif "摇" in s["motion"] or "移" in s["motion"]:
                z = f"1.04+0.02*on/{frames}"
            else:
                z = f"1+0.012*on/{frames}"
            vf = (f"zoompan=z='{z}':d={frames}:s={W}x{H}:fps={FPS}"
                  f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'")
            run([FF, "-y", "-loop", "1", "-i", str(src), "-vf", vf,
                 "-t", str(s["dur"]), "-r", str(FPS), "-an",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                 "-pix_fmt", "yuv420p", "-loglevel", "error", str(fp)], label=s["id"])
        files.append(str(fp.relative_to(MANJU)))
    return {"files": files, "info": f"{len(files)} 段镜头"}


def s5_voice(ctx):
    """配音：mock TTS（不同频率正弦波占位）。真接 MiniMax/火山时改这里。"""
    d = OUT / "artifacts" / "s5_voice"
    d.mkdir(parents=True, exist_ok=True)
    tl, _ = timeline(ctx["shots"])
    freq = {"沈禾": 520, "旁白": 180, "周通判": 140, "沈砚": 300, "群杂": 380}
    shot_of = {}
    for s in ctx["shots"]:
        if s.get("dialogue"):
            shot_of.setdefault(s["dialogue"], s["id"])
    files = []
    shot_file = MANJU / "work" / "01_script" / "shotlist.json"
    for vid, v in ctx["voice"].items():
        fp = d / f"{vid}.wav"
        if needs([shot_file], fp):
            sid = shot_of.get(vid, "S01")
            start, end = tl[sid]
            dur = max(0.8, min(end - start - 0.2, len(v["text"]) / 5.5))
            f0 = freq.get(v["char"], 300)
            run([FF, "-y", "-f", "lavfi", "-i",
                 f"sine=frequency={f0}:duration={dur:.2f}",
                 "-af", "volume=0.10,tremolo=f=6:d=0.6",
                 "-ar", "24000", "-loglevel", "error", str(fp)], label=vid)
        files.append(str(fp.relative_to(MANJU)))
    return {"files": files, "info": f"{len(files)} 条音轨"}


def s6_compose(ctx):
    """合成：concat + 台词混音 + 字幕烧录。"""
    d = OUT / "artifacts" / "s6_compose"
    d.mkdir(parents=True, exist_ok=True)
    tl, total = timeline(ctx["shots"])
    final = d / "final_sub.mp4"
    srcs = (sorted((OUT / "artifacts" / "s4_motion").glob("*.mp4"))
            + sorted((OUT / "artifacts" / "s5_voice").glob("*.wav")))
    if not needs(srcs, final):
        return {"files": [str(final.relative_to(MANJU))],
                "info": f"{total:.1f}s / {len(ctx['shots'])} 镜（已是最新）"}
    silent = d / "_video_silent.mp4"

    # 1) 拼接视频
    lst = d / "_concat.txt"
    lines = []
    for s in ctx["shots"]:
        p = (OUT / "artifacts" / "s4_motion" / f"{s['id']}.mp4").as_posix()
        lines.append(f"file '{p}'")
    lst.write_text("\n".join(lines), encoding="utf-8")
    run([FF, "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
         "-c", "copy", "-an", "-loglevel", "error", str(silent)], label="concat")

    # 2) 台词按时间轴混音（支持 V02+V03 复合台词，镜内均分）
    slots = []
    for s in ctx["shots"]:
        ids = dialogue_ids(s.get("dialogue"))
        if not ids:
            continue
        st, en = tl[s["id"]]
        span = (en - st) / len(ids)
        for k, vid in enumerate(ids):
            slots.append((vid, st + k * span, span))
    inputs, chains, labels = [], [], []
    for vid, t0, span in slots:
        wav = OUT / "artifacts" / "s5_voice" / f"{vid}.wav"
        if not wav.exists():
            continue
        inputs += ["-i", str(wav)]
        ms = int(t0 * 1000) + 150
        n = len(chains)
        chains.append(f"[{len(inputs)//2}:a]adelay={ms}|{ms},volume=1.0[a{n}]")
        labels.append(f"[a{n}]")

    mixed = d / "_audio.m4a"
    if labels:
        fc = ";".join(chains) + f";{''.join(labels)}amix=inputs={len(labels)}:normalize=0[aout]"
        run([FF, "-y", "-i", str(silent)] + inputs +
            ["-filter_complex", fc, "-map", "0:v", "-map", "[aout]",
             "-c:v", "copy", "-c:a", "aac", "-ar", "24000", "-loglevel", "error", str(mixed)],
            label="amix")
    else:
        mixed = silent

    # 3) 字幕
    srt = d / "_subs.srt"
    rows, idx = [], 1
    def ts(x):
        h, r = divmod(x, 3600); m, s = divmod(r, 60)
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int((s-int(s))*1000):03d}"
    for vid, t0, span in slots:
        if vid not in ctx["voice"]:
            continue
        rows.append(f"{idx}\n{ts(t0)} --> {ts(t0 + min(span, 3.2))}\n{ctx['voice'][vid]['text']}\n")
        idx += 1
    srt.write_text("\n".join(rows), encoding="utf-8")

    style = ("FontName=Microsoft YaHei,FontSize=15,PrimaryColour=&H00FFFFFF,"
             "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,Alignment=2,MarginV=60")
    run([FF, "-y", "-i", str(mixed), "-vf", f"subtitles=_subs.srt:force_style='{style}'",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
         "-c:a", "copy", "-loglevel", "error", "final_sub.mp4"], cwd=d, label="subs")

    return {"files": [str((d / "final_sub.mp4").relative_to(MANJU))],
            "info": f"{total:.1f}s / {len(ctx['shots'])} 镜"}


IMPL = {"s1_script": s1_script, "s2_asset": s2_asset, "s3_keyframe": s3_keyframe,
        "s4_motion": s4_motion, "s5_voice": s5_voice, "s6_compose": s6_compose}


# ---------- 主控 ----------

# 依赖图：上游产物变了，下游必须重跑
DEPS = {
    "s1_script": [],
    "s2_asset": ["s1_script"],
    "s3_keyframe": ["s2_asset"],
    "s4_motion": ["s3_keyframe"],
    "s5_voice": ["s1_script"],
    "s6_compose": ["s4_motion", "s5_voice"],
}


def done_path(stage):
    return OUT / "artifacts" / stage / "done.json"


def snapshot(upstream):
    """上游产物快照（size:mtime_ns），用于判断依赖是否变化。"""
    snap = {}
    for st in upstream:
        d = OUT / "artifacts" / st
        if not d.exists():
            continue
        for f in d.rglob("*"):
            if f.is_file() and f.name != "done.json":
                s = f.stat()
                key = str(f.relative_to(MANJU)).replace("\\", "/")
                snap[key] = f"{s.st_size}:{s.st_mtime_ns}"
    return snap


def is_done(stage):
    """
    只判断「产物在不在」。是否重建交给各工位内部的 needs() 按 mtime 决定 —
    这样任何历史状态错位都能自愈，人替换的文件也不会被冲掉。
    """
    p = done_path(stage)
    if not p.exists():
        return False
    meta = load(p)
    owned = f"work/pipeline_out/artifacts/{stage}/"
    for rel, h in meta.get("files", {}).items():
        f = MANJU / rel
        if not f.exists():
            return False
        if not rel.startswith(owned) and sha1(f) != h:
            return False
    return bool(meta.get("files"))


def mark_done(stage, files):
    p = done_path(stage)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "stage": stage, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "files": {f: sha1(MANJU / f) for f in files},
        "upstream": snapshot(DEPS[stage]),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def write_task(stage, cfg):
    t = OUT / "TASKS"
    t.mkdir(parents=True, exist_ok=True)
    hint = cfg.get("human_hint", "按分镜表放入产物")
    (t / f"{stage}.md").write_text(
        f"# 待人工处理：{stage}\n\n{cfg.get('desc','')}\n\n{hint}\n\n"
        f"产物目录：`work/pipeline_out/artifacts/{stage}/`\n\n放好后重跑：`python pipeline.py --from {stage}`\n",
        encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default=None)
    ap.add_argument("--force", default=None, help="强制重跑某工位")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()

    cfg = load(HERE / "config.json")
    shot = load(MANJU / "work" / "01_script" / "shotlist.json")
    ctx = {"cfg": cfg, "shots": shot["shots"], "chars": shot["characters"],
           "voice": shot["voice"]}

    OUT.mkdir(parents=True, exist_ok=True)

    if a.status:
        for s in STAGES:
            m = cfg["stages"][s]["mode"]
            st = "done" if is_done(s) else ("missing" if not (OUT/"artifacts"/s).exists() else "stale")
            print(f"{s:<14} mode={m:<6} {st}")
        return

    start_i = STAGES.index(a.start) if a.start in STAGES else 0
    print(f">> {cfg['project']} 第{cfg['episode']}集 · {len(ctx['shots'])} 镜\n")

    for i, stage in enumerate(STAGES):
        if i < start_i:
            continue
        scfg = cfg["stages"][stage]
        mode = scfg["mode"]

        # 不在这里整段跳过：交给各工位内部的 needs() 按 mtime 决定重建，
        # 否则人工替换的产物会永远被「已完成」挡住。
        if mode == "skip":
            print(f"-> {stage:<14} 跳过（配置 skip）")
            continue

        if mode == "human":
            write_task(stage, scfg)
            print(f"[WAIT] {stage:<14} 需人工：{scfg.get('human_hint','')}")
            print(f"  打开 work/pipeline_out/TASKS/{stage}.md")
            mark_done(stage, [])
            continue

        print(f">> {stage:<14} 运行中...", end="", flush=True)
        t0 = time.time()
        r = IMPL[stage](ctx)
        mark_done(stage, r["files"])
        print(f"\r[OK] {stage:<14} {r['info']}  ({time.time()-t0:.1f}s)")

    print(f"\n成片：{OUT / 'artifacts' / 's6_compose' / 'final_sub.mp4'}")


if __name__ == "__main__":
    main()
