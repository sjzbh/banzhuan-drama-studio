"""提交一镜真实生成：S05 沈砚睁眼。参数先探，错了改。"""
import sys, json, time
from pathlib import Path
from _paths import MANJU_ROOT

sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import MiniMaxClient

PROMPT = ("特写，一个22岁清瘦年轻男子躺在泥地上睁开眼，湿黑短发贴在额前，脸颊有泥痕，"
          "单眼皮细长眼，眼神从涣散猛地转为锐利，天光从上方斜射进眼睛，雨夜牢房，"
          "国风写实漫画，电影级光影，浅景深，冷青色调")

# H3 时长通常 4-15 秒，先试 4
for dur in (4,):
    print(f"=== 试 duration={dur} ===")
    c = MiniMaxClient()
    try:
        tid = c.submit_video(PROMPT, duration=dur, resolution="768P")
    except Exception as e:
        print("  提交失败:", e)
        continue
    print("  提交成功，开始轮询（最多 40 分钟）")
    d = c.wait(tid, timeout=2400, interval=10)
    if not d:
        continue
    st = (d.get("status") or "")
    br = d.get("base_resp") or {}
    if br.get("status_code") not in (0, None) or st.lower() not in ("success", "succeeded", "finished"):
        print("  任务未成功，状态:", st, "| base_resp:", br.get("status_msg"))
        MANJU_ROOT / "work/_probe/h3_api_result.json".write_text(
            json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        continue

    print("  成功！file_id =", d.get("file_id"))
    f = c.fetch_file(d["file_id"])
    print("  文件信息:", json.dumps(f, ensure_ascii=False)[:600])
    url = (f or {}).get("file", {}).get("download_url") or (f or {}).get("download_url")
    if url:
        c.download(url, str(MANJU_ROOT / "work/pipeline_out/artifacts/s4_motion/S05.mp4"))
    break
