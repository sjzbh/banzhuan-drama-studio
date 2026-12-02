"""姿态测量与打分。

为什么要有这一层：
    云端抽卡最大的问题是"不知道抽出来的姿势对不对"。人眼挑是瓶颈，
    而 DWPose 0.42 秒就能从任意一张图里抽出骨架，把这件事变成可计算的。

两个用途：
    1. **筛选**：云端一次出 N 张，按与目标骨架的相似度排序，取最高的。
    2. **把关**：两段式出图（本地骨架 → 云端重绘）之后，量一下姿势还剩多少。

模型在 vault/models/ 下（yolox_l + dw-ll_ucoco_384），首次调用才加载。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

# OpenPose BODY_18 的关节顺序
JOINTS = [
    "nose", "neck",
    "Rshoulder", "Relbow", "Rwrist",
    "Lshoulder", "Lelbow", "Lwrist",
    "Rhip", "Rknee", "Rankle",
    "Lhip", "Lknee", "Lankle",
    "Reye", "Leye", "Rear", "Lear",
]

# COCO-WholeBody 前 17 点 → BODY_18 下标
COCO_TO_OP18 = {
    0: 0, 6: 2, 8: 3, 10: 4, 5: 5, 7: 6, 9: 7,
    12: 8, 14: 9, 16: 10, 11: 11, 13: 12, 15: 13,
    2: 14, 1: 15, 4: 16, 3: 17,
}

KEYPOINT_FLOOR = 0.40       # 低于这个置信度的关节直接丢掉
MIN_JOINTS = 6              # 少于这么多关节就不打分

_lock = threading.Lock()
_model = None


def _detector(model_dir: Path):
    global _model
    if _model is not None:
        return _model
    with _lock:
        if _model is not None:
            return _model
        from rtmlib import Wholebody

        _model = Wholebody(
            to_openpose=False,
            det=str(model_dir / "yolox_l.onnx"),
            pose=str(model_dir / "dw-ll_ucoco_384.onnx"),
            device="cpu",
            backend="onnxruntime",
        )
    return _model


def _imread(path: Path | str):
    """Windows 上 cv2.imread 读不了中文路径，必须走 fromfile + imdecode。"""
    import cv2
    import numpy as np

    try:
        buffer = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    if buffer.size == 0:
        return None
    return cv2.imdecode(buffer, cv2.IMREAD_COLOR)


def extract_pose(image_path: Path | str, model_dir: Path) -> dict[str, list[float]] | None:
    """从一张图里抽主主体的骨架（归一化坐标）。抽不到就返回 None。"""
    image = _imread(image_path)
    if image is None:
        return None
    height, width = image.shape[:2]
    model = _detector(model_dir)
    keypoints, scores = model(image)
    if keypoints is None or len(keypoints) == 0:
        return None
    best, best_key = None, None
    for index, person in enumerate(keypoints):
        pts = person[:17]
        valid = pts[(pts[:, 0] > 0) | (pts[:, 1] > 0)]
        if len(valid) < 3:
            continue
        area = float((valid[:, 0].max() - valid[:, 0].min()) * (valid[:, 1].max() - valid[:, 1].min()))
        # 选人看置信度，不看面积：大场景里"山门/建筑"这类假阳性面积往往更大，
        # 但关键点分数全是 0.1 左右。按 (可信关节数, 平均分, 面积) 排序才选得对。
        conf = scores[index][:17] if scores is not None else None
        if conf is not None:
            good = int((conf >= KEYPOINT_FLOOR).sum())
            mean = float(conf.mean())
        else:
            good, mean = 17, 1.0
        key = (good, mean, area)
        if best_key is None or key > best_key:
            best_key, best = key, index
    if best is None:
        return None
    person = keypoints[best]
    person_scores = scores[best] if scores is not None else None
    pose: dict[str, list[float]] = {}
    for coco, op in COCO_TO_OP18.items():
        if person_scores is not None and person_scores[coco] < KEYPOINT_FLOOR:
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


def similarity(target: dict[str, list[float]], candidate: dict[str, list[float]]) -> dict[str, Any]:
    """1.0 = 完全一致，0 = 完全不像。

    按两个骨架合起来的纵向跨度做尺度归一，避免"大图小图"没法比。
    只统计两边都可信的关节。
    """
    if not target or not candidate:
        return {"score": 0.0, "joints": 0, "reason": "抽不到骨架"}
    common = [joint for joint in target if joint in candidate]
    if len(common) < MIN_JOINTS:
        return {"score": 0.0, "joints": len(common), "reason": "共用关节太少"}
    ys = [target[j][1] for j in common] + [candidate[j][1] for j in common]
    scale = max(1e-6, max(ys) - min(ys))
    total = 0.0
    for joint in common:
        dx = target[joint][0] - candidate[joint][0]
        dy = target[joint][1] - candidate[joint][1]
        total += (dx * dx + dy * dy) ** 0.5
    distance = (total / len(common)) / scale
    return {
        "score": round(1 - min(distance, 1.0), 3),
        "joints": len(common),
        "jointsFound": len(candidate),
        "meanDistance": round(distance, 4),
    }
