"""对比两张图的姿态与目标骨架的接近程度（DWPose 打分）。

用法：python pose_score.py <目标poseId> <图1> <图2> ...
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np
from rtmlib import Wholebody

MODEL_DIR = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault\models")
LIBRARY = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault\poses\library")

JOINTS = [
    "nose", "neck", "Rshoulder", "Relbow", "Rwrist",
    "Lshoulder", "Lelbow", "Lwrist",
    "Rhip", "Rknee", "Rankle", "Lhip", "Lknee", "Lankle",
    "Reye", "Leye", "Rear", "Lear",
]
COCO_TO_OP18 = {0: 0, 6: 2, 8: 3, 10: 4, 5: 5, 7: 6, 9: 7, 12: 8, 14: 9, 16: 10, 11: 11, 13: 12, 15: 13, 2: 14, 1: 15, 4: 16, 3: 17}


def load_target(pose_id: str) -> dict[str, list[float]]:
    for line in (LIBRARY / "index.jsonl").read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record.get("id") == pose_id:
            return record["pose"]
    raise SystemExit(f"找不到姿势 {pose_id}")


def extract(path: str, model) -> dict[str, list[float]] | None:
    image = cv2.imread(path)
    if image is None:
        return None
    height, width = image.shape[:2]
    keypoints, scores = model(image)
    if keypoints is None or len(keypoints) == 0:
        return None
    best, best_area = None, -1.0
    for index, person in enumerate(keypoints):
        pts = person[:17]
        valid = pts[(pts[:, 0] > 0) | (pts[:, 1] > 0)]
        if len(valid) < 3:
            continue
        area = float((valid[:, 0].max() - valid[:, 0].min()) * (valid[:, 1].max() - valid[:, 1].min()))
        if area > best_area:
            best_area, best = area, index
    if best is None:
        return None
    person = keypoints[best]
    person_scores = scores[best] if scores is not None else None
    pose: dict[str, list[float]] = {}
    for coco, op in COCO_TO_OP18.items():
        if person_scores is not None and person_scores[coco] < 0.40:
            continue
        x, y = float(person[coco][0]) / width, float(person[coco][1]) / height
        if x == 0 and y == 0:
            continue
        pose[JOINTS[op]] = [x, y]
    if "Rshoulder" in pose and "Lshoulder" in pose:
        pose["neck"] = [
            (pose["Rshoulder"][0] + pose["Lshoulder"][0]) / 2,
            (pose["Rshoulder"][1] + pose["Lshoulder"][1]) / 2,
        ]
    return pose


def similarity(target: dict[str, list[float]], candidate: dict[str, list[float]]) -> tuple[float, int]:
    common = [j for j in target if j in candidate]
    if len(common) < 6:
        return 0.0, len(common)
    ys = [target[j][1] for j in common] + [candidate[j][1] for j in common]
    scale = max(1e-6, max(ys) - min(ys))
    distances = [np.hypot(target[j][0] - candidate[j][0], target[j][1] - candidate[j][1]) for j in common]
    return 1 - min(float(np.mean(distances)) / scale, 1.0), len(common)


def main(argv: list[str]) -> None:
    target_id = argv[1]
    target = load_target(target_id)
    model = Wholebody(
        to_openpose=False,
        det=str(MODEL_DIR / "yolox_l.onnx"),
        pose=str(MODEL_DIR / "dw-ll_ucoco_384.onnx"),
        device="cpu",
        backend="onnxruntime",
    )
    print(f"目标 {target_id}（{len(target)} 个关节）\n")
    for path in argv[2:]:
        pose = extract(path, model)
        if not pose:
            print(f"{Path(path).name:26s} 抽不到骨架")
            continue
        score, common = similarity(target, pose)
        bar = "█" * int(score * 20)
        print(f"{Path(path).name:26s} 相似度 {score:.2f} {bar:<20s} （{len(pose)} 关节 / 共用 {common}）")


if __name__ == "__main__":
    main(sys.argv)
