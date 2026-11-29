"""同镜换漫画风写法，和写实版对比。只跑一镜（约 2.3 元）。"""
import sys, json, time
from pathlib import Path
from _paths import MANJU_ROOT

sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import MiniMaxClient

# 强约束：把「漫画」顶到最前，明确排除照片/真人
PROMPT = ("漫画风格插画，厚涂笔触，清晰的墨线勾边，网点阴影，纸面肌理，"
          "非照片，非真人实拍。画面内容：一个22岁清瘦年轻男子躺在雨夜牢房的泥地上，"
          "湿黑短发贴在额前，脸颊有泥痕，单眼皮细长眼，眼神从涣散猛地转为锐利，"
          "冷青色天光从上方铁栅栏斜射下来，铁栅与泥水反光，电影式构图，竖幅")

OUT = MANJU_ROOT / "work/pipeline_out/artifacts/_h3_raw/S05_comic.mp4"

c = MiniMaxClient()
print("提交漫画风版本…")
tid = c.submit_video(PROMPT, duration=4, resolution="768P", ratio="9:16")
print("  task_id =", tid)

t0 = time.time()
last = None
deadline = 1800
while time.time() - t0 < deadline:
    d = c.query_task(tid)
    st = (d or {}).get("status", "")
    if st != last:
        print(f"  [{time.time()-t0:.0f}s] {st}", flush=True)
        last = st
    if st.lower() in ("success", "succeeded", "finished"):
        fid = d.get("file_id")
        print(f"  file_id={fid}  {d.get('video_width')}x{d.get('video_height')}")
        f = c.fetch_file(fid)
        url = ((f or {}).get("file") or {}).get("download_url")
        c.download(url, OUT)
        print("  DONE", OUT)
        break
    if st.lower() in ("fail", "failed", "error"):
        print("失败:", json.dumps(d, ensure_ascii=False)[:600]); break
    time.sleep(10)
