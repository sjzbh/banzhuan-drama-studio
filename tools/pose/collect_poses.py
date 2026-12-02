"""漫剧姿势资源包：自动采集流水线。

链路：
    大肥鱼报告目录（*.md）里解析出 BV 号
      → 每个 BV 取 360p 直链
      → 每 5 秒抽一帧
      → DWPose 抽骨架（置信度过滤）
      → 按姿态签名去重
      → 落到 vault/poses/library/

设计原则：
    - **无人值守**：只依赖已处理清单，跑多少次都不会重复。
    - **可失败**：单个 BV 出错只记一笔，不影响后面的。
    - **只要身体**：特写帧抽不出骨架是正常的，不是 bug。

用法：
    python collect_poses.py                 # 跑一轮
    python collect_poses.py --bv BV1xx      # 只处理一个
    python collect_poses.py --seconds 600   # 每个源最多取多少秒
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from pose import JOINTS, render  # noqa: E402

REPORT_DIR = Path(r"C:\Users\30244\.dsh\bili-duty\out\reports")
VAULT_POSES = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault\poses")
LIBRARY = VAULT_POSES / "library"
INDEX = LIBRARY / "index.jsonl"
DONE_FILE = VAULT_POSES / "processed_bv.jsonl"

MODEL_DIR = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault\models")
DET = str(MODEL_DIR / "yolox_l.onnx")
POSE_MODEL = str(MODEL_DIR / "dw-ll_ucoco_384.onnx")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
    "Referer": "https://www.bilibili.com",
}
FRAME_INTERVAL = 5      # 秒
MIN_HEIGHT_PCT = 22.0   # 人物高度占画面百分比下限
MIN_JOINTS = 10         # 至少这么多关节可信
DEDUP_GRID = 16         # 姿态签名网格（越小越宽松）


# ----------------------------------------------------------------------
# B站
# ----------------------------------------------------------------------
def http_json(url: str) -> dict:
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def play_url(bvid: str) -> tuple[str, int] | tuple[None, int]:
    view = http_json(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
    if view.get("code") != 0:
        return None, 0
    cid = view["data"]["cid"]
    duration = int(view["data"].get("duration") or 0)
    play = http_json(
        f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}&qn=16&fnval=16&fourk=0"
    )
    if play.get("code") != 0 or not play.get("data", {}).get("dash"):
        return None, duration
    videos = play["data"]["dash"].get("video") or []
    if not videos:
        return None, duration
    # 挑分辨率最低的那路：抽骨架用不着高清，省流量
    best = min(videos, key=lambda item: item.get("bandwidth") or 10**12)
    return best["baseUrl"], duration


# ----------------------------------------------------------------------
# 抽帧
# ----------------------------------------------------------------------
def grab_frames(url: str, seconds: int, out_dir: Path) -> int:
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-headers", "Referer: https://www.bilibili.com\r\nUser-Agent: Mozilla/5.0",
        "-i", url, "-t", str(seconds),
        "-vf", f"fps=1/{FRAME_INTERVAL}", "-q:v", "4",
        "-y", str(out_dir / "f-%04d.jpg"),
    ]
    subprocess.run(command, check=False, timeout=1800)
    return len(list(out_dir.glob("f-*.jpg")))


# ----------------------------------------------------------------------
# 骨架
# ----------------------------------------------------------------------
COCO_TO_OP18 = {
    0: 0, 6: 2, 8: 3, 10: 4, 5: 5, 7: 6, 9: 7,
    12: 8, 14: 9, 16: 10, 11: 11, 13: 12, 15: 13,
    2: 14, 1: 15, 4: 16, 3: 17,
}


def coco_to_op18(kp, sc) -> dict[str, list[float]] | None:
    pose: dict[str, list[float]] = {}
    for coco, op in COCO_TO_OP18.items():
        if coco >= len(kp):
            continue
        if sc is not None and sc[coco] < 0.40:
            continue
        x, y = float(kp[coco][0]), float(kp[coco][1])
        if x == 0 and y == 0:
            continue
        pose[JOINTS[op]] = [x, y]
    if "Rshoulder" in pose and "Lshoulder" in pose:
        pose["neck"] = [
            (pose["Rshoulder"][0] + pose["Lshoulder"][0]) / 2,
            (pose["Rshoulder"][1] + pose["Lshoulder"][1]) / 2,
        ]
    torso = [k for k in ("Rshoulder", "Lshoulder", "Rhip", "Lhip") if k in pose]
    if len(torso) < 4 or len(pose) < MIN_JOINTS:
        return None
    return pose


def signature(pose: dict[str, list[float]]) -> str:
    """姿态签名：把每个关节量化到网格上，拼成字符串再哈希。

    同一类姿势（比如"坐着"）会得到同一个签名，用来去重。
    """
    cells = []
    for name in JOINTS:
        value = pose.get(name)
        if not value:
            cells.append("--")
            continue
        cells.append(f"{int(value[0] * DEDUP_GRID):02d}{int(value[1] * DEDUP_GRID):02d}")
    return hashlib.sha1("|".join(cells).encode("utf-8")).hexdigest()[:12]


# ----------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------
def load_done() -> set[str]:
    done: set[str] = set()
    if DONE_FILE.exists():
        for line in DONE_FILE.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line)["bvid"])
            except (ValueError, KeyError):
                continue
    return done


def report_bvs() -> list[str]:
    found: list[str] = []
    if not REPORT_DIR.is_dir():
        return found
    for path in sorted(REPORT_DIR.glob("*.md")):
        for match in re.findall(r"BV[0-9A-Za-z]{10}", path.read_text(encoding="utf-8", errors="replace")):
            if match not in found:
                found.append(match)
    return found


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bv", default="")
    parser.add_argument("--seconds", type=int, default=900, help="每个源最多抽多少秒的画面")
    parser.add_argument("--max-bv", type=int, default=3)
    args = parser.parse_args()

    LIBRARY.mkdir(parents=True, exist_ok=True)
    VAULT_POSES.mkdir(parents=True, exist_ok=True)

    done = load_done()
    targets = [args.bv] if args.bv else [b for b in report_bvs() if b not in done][: args.max_bv]
    if not targets:
        print("没有待处理的 BV。")
        return
    print(f"待处理 {len(targets)} 个：{', '.join(targets)}")

    from rtmlib import Wholebody

    model = Wholebody(to_openpose=False, det=DET, pose=POSE_MODEL, device="cpu", backend="onnxruntime")
    seen_signatures: set[str] = set()
    if INDEX.exists():
        for line in INDEX.read_text(encoding="utf-8").splitlines():
            try:
                seen_signatures.add(json.loads(line).get("signature", ""))
            except ValueError:
                continue
    print(f"已有姿势 {len(seen_signatures)} 个")

    seq = len(seen_signatures)
    saved = 0
    for bvid in targets:
        started = time.time()
        url, duration = play_url(bvid)
        if not url:
            print(f"  {bvid} 取不到直链，跳过")
            continue
        seconds = min(args.seconds, duration or args.seconds)
        with tempfile.TemporaryDirectory() as tmp:
            frames_dir = Path(tmp)
            count = grab_frames(url, seconds, frames_dir)
            print(f"  {bvid} 抽帧 {count} 张（{seconds}s）")
            keep = 0
            for frame in sorted(frames_dir.glob("f-*.jpg")):
                image = cv2.imread(str(frame))
                if image is None:
                    continue
                height, width = image.shape[:2]
                keypoints, scores = model(image)
                if keypoints is None or len(keypoints) == 0:
                    continue
                best, best_area = 0, -1.0
                for person_index, person in enumerate(keypoints):
                    pts = person[:17]
                    valid = pts[(pts[:, 0] > 0) | (pts[:, 1] > 0)]
                    if len(valid) < 3:
                        continue
                    area = float((valid[:, 0].max() - valid[:, 0].min()) * (valid[:, 1].max() - valid[:, 1].min()))
                    if area > best_area:
                        best_area, best = area, person_index
                person = keypoints[best][:134].copy()
                person[:, 0] /= width
                person[:, 1] /= height
                person_scores = scores[best] if scores is not None else None
                pose = coco_to_op18(person, person_scores)
                if not pose:
                    continue
                bbox_h = (max(p[1] for p in pose.values()) - min(p[1] for p in pose.values())) * 100
                if bbox_h < MIN_HEIGHT_PCT:
                    continue
                sig = signature(pose)
                if sig in seen_signatures:
                    continue
                seen_signatures.add(sig)
                seq += 1
                pose_id = f"p{seq:04d}"
                render(pose).save(LIBRARY / f"{pose_id}.png")
                record = {
                    "id": pose_id,
                    "source": {"platform": "bilibili", "bvid": bvid, "frame": frame.name},
                    "people": len(keypoints),
                    "heightPct": round(bbox_h, 1),
                    "signature": sig,
                    "pose": pose,
                }
                with INDEX.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                (LIBRARY / f"{pose_id}.json").write_text(
                    json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                keep += 1
                saved += 1
            print(f"    新增 {keep} 个姿势，用时 {time.time() - started:.0f}s")
        with DONE_FILE.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps({"bvid": bvid, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False) + "\n")

    print(f"本轮新增 {saved} 个姿势，库中共 {seq} 个 -> {LIBRARY}")


if __name__ == "__main__":
    main()

