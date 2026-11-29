"""把 H3 的 768x1344 转成产线规格 1080x1920 无音轨，放回 s4_motion 槽位。

原文件先备份，方便回头改规格。
"""
import shutil, subprocess
from pathlib import Path
import imageio_ffmpeg
from _paths import MANJU_ROOT

FF = imageio_ffmpeg.get_ffmpeg_exe()
ART = MANJU_ROOT / "work/pipeline_out/artifacts/s4_motion"
SRC = ART / "S05.mp4"
RAW_DIR = ART / "_h3_raw"
RAW_DIR.mkdir(exist_ok=True)

raw = RAW_DIR / "S05_h3_raw.mp4"
if not raw.exists():
    shutil.copy2(SRC, raw)
    print("已备份原始 H3 输出 ->", raw)

tmp = ART / "_S05_conv.mp4"
cmd = [FF, "-y", "-i", str(raw),
       "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920",
       "-r", "24", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
       "-pix_fmt", "yuv420p", "-an", "-loglevel", "error", str(tmp)]
r = subprocess.run(cmd, capture_output=True, text=True)
if r.returncode != 0:
    print("转码失败:", r.stderr[-500:]); raise SystemExit(1)
tmp.replace(SRC)

# 校验规格
p = subprocess.run([FF, "-i", str(SRC)], capture_output=True, text=True)
for l in p.stderr.splitlines():
    if "Duration" in l or "Stream" in l:
        print(" ", l.strip())
print("替换完成 ->", SRC)
