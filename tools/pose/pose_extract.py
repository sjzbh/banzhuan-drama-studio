"""从视频帧里抽骨架，产出 OpenPose BODY_18 的 JSON + 火柴人 PNG。

模型：yolox_l（人体检测）+ dw-ll_ucoco_384（DWPose 全身 134 点）
输出：每个输入帧一个 .json（坐标，归一化）+ 一个 .png（骨架预览）

用法：
    python pose_extract.py <帧目录> <输出目录> [--limit N]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from pose import JOINTS, render  # noqa: E402

MODEL_DIR = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault\models")
DET = str(MODEL_DIR / "yolox_l.onnx")
POSE = str(MODEL_DIR / "dw-ll_ucoco_384.onnx")

# COCO-WholeBody 前 17 点 → OpenPose BODY_18
COCO_TO_OP18 = {
    0: 0,    # nose
    6: 2,    # Rshoulder（COCO 的 right_shoulder = 人物右肩 = 画面左）
    8: 3,    # Relbow
    10: 4,   # Rwrist
    5: 5,    # Lshoulder
    7: 6,    # Lelbow
    9: 7,    # Lwrist
    12: 8,   # Rhip
    14: 9,   # Rknee
    16: 10,  # Rankle
    11: 11,  # Lhip
    13: 12,  # Lknee
    15: 13,  # Lankle
    2: 14,   # Reye
    1: 15,   # Leye
    4: 16,   # Rear
    3: 17,   # Lear
}
NECK = 1


def coco_to_op18(kp: np.ndarray) -> dict[str, list[float]]:
    pose: dict[str, list[float]] = {}
    for coco, op in COCO_TO_OP18.items():
        if coco >= len(kp):
            continue
        x, y = float(kp[coco][0]), float(kp[coco][1])
        if x == 0 and y == 0:
            continue
        pose[JOINTS[op]] = [x, y]
    # 脖子 = 两肩中点
    if "Rshoulder" in pose and "Lshoulder" in pose:
        pose["neck"] = [
            (pose["Rshoulder"][0] + pose["Lshoulder"][0]) / 2,
            (pose["Rshoulder"][1] + pose["Lshoulder"][1]) / 2,
        ]
    return pose


def main(argv: list[str]) -> None:
    src = Path(argv[1] if len(argv) > 1 else r"<workspace>\.tmp\lora-gen\real")
    dst = Path(argv[2] if len(argv) > 2 else r"<workspace>\.tmp\lora-gen\skeletons")
    limit = int(argv[argv.index("--limit") + 1]) if "--limit" in argv else 0

    from rtmlib import Wholebody

    dst.mkdir(parents=True, exist_ok=True)
    files = sorted(src.glob("*.jpg")) + sorted(src.glob("*.png"))
    if limit:
        files = files[:limit]
    print(f"输入 {len(files)} 帧 -> {dst}")

    t0 = time.time()
    model = Wholebody(to_openpose=False, det=DET, pose=POSE, device="cpu", backend="onnxruntime")
    print(f"模型装载 {time.time() - t0:.1f}s")

    records = []
    started = time.time()
    for index, path in enumerate(files, start=1):
        image = cv2.imread(str(path))
        if image is None:
            continue
        height, width = image.shape[:2]
        keypoints, scores = model(image)
        if keypoints is None or len(keypoints) == 0:
            records.append({"file": path.name, "people": 0, "pose": None})
            continue
        # 取面积最大的那个人（主主体）
        best = 0
        best_area = -1.0
        for person_index, person in enumerate(keypoints):
            pts = person[:17]
            valid = pts[(pts[:, 0] > 0) | (pts[:, 1] > 0)]
            if len(valid) < 3:
                continue
            area = float((valid[:, 0].max() - valid[:, 0].min()) * (valid[:, 1].max() - valid[:, 1].min()))
            if area > best_area:
                best_area = area
                best = person_index
        person = keypoints[best]
        person_scores = scores[best] if scores is not None and best < len(scores) else None
        normalised = person[:134].copy()
        normalised[:, 0] /= width
        normalised[:, 1] /= height
        # 只保留置信度够的关节：闭眼、特写、身体出画时 DWPose 会瞎猜，
        # 不过滤就会画出一堆横穿身体的鬼线。
        if person_scores is not None:
            for coco in list(COCO_TO_OP18.keys()):
                if coco < len(person_scores) and person_scores[coco] < 0.40:
                    normalised[coco] = [0.0, 0.0]
        pose = coco_to_op18(normalised)
        # 躯干四点（双肩+双髋）必须齐，否则这个人整体不可用
        torso = [k for k in ("Rshoulder", "Lshoulder", "Rhip", "Lhip") if k in pose]
        if len(pose) < 9 or len(torso) < 4:
            records.append({"file": path.name, "people": len(keypoints), "pose": None, "reason": "body-not-visible"})
            continue
        render(pose).save(dst / f"{path.stem}.png")
        bbox = [
            float(person[:17][:, 0].min()), float(person[:17][:, 1].min()),
            float(person[:17][:, 0].max()), float(person[:17][:, 1].max()),
        ]
        records.append(
            {
                "file": path.name,
                "people": len(keypoints),
                "pose": pose,
                "bbox": bbox,
                "heightPct": round((bbox[3] - bbox[1]) / height * 100, 1),
            }
        )
        if index % 20 == 0:
            elapsed = time.time() - started
            print(f"  {index}/{len(files)}  {elapsed:.0f}s  平均 {elapsed / index:.2f}s/帧", flush=True)

    with (dst / "index.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    ok = sum(1 for r in records if r.get("pose"))
    print(f"完成：{len(records)} 帧，抽到骨架 {ok}，用时 {time.time() - started:.0f}s")
    print(f"索引：{dst / 'index.jsonl'}")


if __name__ == "__main__":
    main(sys.argv)

