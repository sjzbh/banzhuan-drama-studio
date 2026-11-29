"""H3 批量生成：漫画风 + 锁构图。

用法:
  python run_batch.py S01 S05 S18      # 指定镜号
  python run_batch.py all              # 全片
断点续跑：已有的 <镜号>.mp4 会跳过。
"""
import sys, json, time, subprocess
from pathlib import Path
import imageio_ffmpeg

sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import MiniMaxClient

FF = imageio_ffmpeg.get_ffmpeg_exe()
MANJU = Path(__file__).resolve().parent.parent
SHOTLIST = MANJU / "work" / "01_script" / "shotlist.json"
ART = MANJU / "work" / "pipeline_out" / "artifacts" / "s4_motion"
RAW = ART / "_h3_raw"
ART.mkdir(parents=True, exist_ok=True)
RAW.mkdir(parents=True, exist_ok=True)
LEDGER = ART / "_ledger.json"

STYLE = ("中国古风漫画，明清木刻插图与工笔白描质感，宣纸水墨底，墨线勾边，淡彩设色，"
         "东亚面孔，中国古代人物，明代汉族服饰。画面：")
LOCK = ("。镜头要求：严格保持上面描述的机位与人物朝向，不要改变构图，"
        "不要改成正面或仰视，保持{size}与{motion}。")

COST_PER_SEC = 0.08


def load_ledger():
    if LEDGER.exists():
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    return {"spent_usd": 0.0, "done": []}


def save_ledger(d):
    LEDGER.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def build_prompt(shot):
    p = STYLE + shot["prompt"]
    if shot.get("chars"):
        p += ("。人物要求：画面里必须出现人物的完整头部——头发、额头、眉眼、鼻子、嘴、下巴都要在画面内，"
              "并带出肩膀与上半身；不要只拍眼睛、不要只拍局部特写。")
    p += LOCK.format(size=shot["size"], motion=shot["motion"])
    return p


def to_pipeline_spec(raw_mp4, out_mp4, dur):
    """768x1344 -> 1080x1920 无音轨，并裁到目标时长。"""
    vf = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920"
    cmd = [FF, "-y", "-i", str(raw_mp4), "-vf", vf,
           "-t", f"{dur:.2f}", "-r", "24", "-c:v", "libx264",
           "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
           "-an", "-loglevel", "error", str(out_mp4)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-400:])


def gen_one(c, shot, ledger, force=False):
    sid = shot["id"]
    out = ART / f"{sid}.mp4"
    if out.exists() and out.stat().st_size > 10000 and not force:
        print(f"  [skip] {sid} 已存在")
        return True
    raw = RAW / f"{sid}_h3.mp4"
    prompt = build_prompt(shot)
    print(f"  submit {sid} …", end="", flush=True)
    tid = c.submit_video(prompt, duration=4, resolution="768P", ratio="9:16")
    print(f" {tid}", flush=True)

    t0 = time.time()
    last = None
    while time.time() - t0 < 1500:
        d = c.query_task(tid)
        st = (d or {}).get("status", "")
        if st != last:
            print(f"    [{time.time()-t0:.0f}s] {st}", flush=True)
            last = st
        if st.lower() in ("success", "succeeded", "finished"):
            fid = d.get("file_id")
            f = c.fetch_file(fid)
            url = ((f or {}).get("file") or {}).get("download_url")
            c.download(url, raw)
            to_pipeline_spec(raw, out, shot["dur"])
            ledger["spent_usd"] = round(ledger["spent_usd"] + 4 * COST_PER_SEC, 4)
            ledger["done"].append(sid)
            save_ledger(ledger)
            print(f"    ✔ {sid} 完成，累计 ${ledger['spent_usd']:.2f}", flush=True)
            return True
        if st.lower() in ("fail", "failed", "error"):
            print("    失败:", json.dumps(d, ensure_ascii=False)[:400], flush=True)
            return False
        time.sleep(8)
    print("    超时")
    return False


def main():
    shots = json.loads(SHOTLIST.read_text(encoding="utf-8"))["shots"]
    force = "--force" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")] or ["all"]
    if args == ["all"]:
        todo = shots
    else:
        want = set(args)
        todo = [s for s in shots if s["id"] in want]
    print(f"计划 {len(todo)} 镜，已花费 ${load_ledger()['spent_usd']:.2f}，force={force}")
    c = MiniMaxClient()
    ledger = load_ledger()
    ok = 0
    for s in todo:
        if gen_one(c, s, ledger, force=force):
            ok += 1
    print(f"\n完成 {ok}/{len(todo)}，累计花费 ${ledger['spent_usd']:.2f}")


if __name__ == "__main__":
    main()
