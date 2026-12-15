"""面部稳定性 A/B：精细化提示词到底能把「同一张脸」稳住多少。

三组各 8 张，都用本地 SDXL 出图，然后用人脸模型（YuNet 检测 + SFace 特征）
算**组内两两余弦相似度**。相似度越高 = 这一组的「人」越稳定。

  A 短描述 + 变种子    —— 基线：只靠一句干净描述
  B 精细描述 + 变种子  —— 加长加细的脸描述有没有用
  C 短描述 + 固定种子  —— 只锁噪声起点，能买到多少稳定

判定参考：OpenCV SFace 官方建议同一个人阈值是余弦 0.363。

用法：
    python tools/face_stability_probe.py --host http://127.0.0.1:8199 \
        --models "C:\\Users\\30244\\AppData\\Local\\BanzhuanStudio\\vault\\models"
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from darkroom.config import Config  # noqa: E402
from darkroom.providers import ImageGenerationService  # noqa: E402
from darkroom.store import Library  # noqa: E402

GROUP_LABELS = [
    "A 短描述+变种子",
    "B 精细描述+变种子",
    "C 短描述+固定种子",
    "D 精细描述+固定种子",
]

# 和他们 scoring.py 里的一致：缩到这个长边 YuNet 才稳稳检得到
DETECT_MAX_SIDE = 1100
MIN_FACE_PX = 48
SAME_PERSON_THRESHOLD = 0.363

SIZE = "768x1024"
SEEDS = [11, 22, 33, 44, 55, 66, 77, 88]

BASE = "close-up portrait, head and shoulders, a young woman, 25 years old, black hair, "
SHORT = BASE + "simple grey background"
DETAIL = (
    "close-up portrait, head and shoulders, a young woman, 25 years old, "
    "oval face, straight nose, almond eyes, thin lips, pale skin, "
    "straight shoulder-length black hair, calm neutral expression, simple grey background"
)
SCENES = [
    "in a dark forest", "on a city street at night", "by the sea at dawn", "in an old library",
    "in a snowy field", "on a rooftop", "inside a temple", "in a desert",
]


def _embed(path: Path, detector, recognizer):
    """返回这张图最大那张脸的 SFace 特征；检不到就 None。

    注意：不能用 ``cv2.imread``。OpenCV 在 Windows 上按 ANSI 路径读文件，
    库里带中文/「·」的文件名会直接读不到——而且不报错，只是返回 None，
    看起来像"这张图没有人脸"。这里用 fromfile+imdecode 绕开。
    """
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    if data.size == 0:
        return None
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        return None
    height, width = image.shape[:2]
    scale = min(1.0, DETECT_MAX_SIDE / max(height, width))
    if scale < 1.0:
        image = cv2.resize(image, (int(width * scale), int(height * scale)))
    height, width = image.shape[:2]
    detector.setInputSize((width, height))
    _retval, faces = detector.detect(image)
    if faces is None or not len(faces):
        return None
    faces = sorted(faces, key=lambda row: float(row[2]) * float(row[3]), reverse=True)
    x, y, w, h = (float(v) for v in faces[0][:4])
    if w < MIN_FACE_PX:
        return None
    aligned = recognizer.alignCrop(image, faces[0])
    feature = recognizer.feature(aligned)
    norm = float(cv2.norm(feature))
    if not norm:
        return None
    return feature / norm


def _stats(values: list[float]) -> dict:
    if not values:
        return {"pairs": 0}
    ordered = sorted(values)
    return {
        "pairs": len(ordered),
        "mean": round(sum(ordered) / len(ordered), 4),
        "median": round(ordered[len(ordered) // 2], 4),
        "min": round(ordered[0], 4),
        "max": round(ordered[-1], 4),
        "sameRate": round(
            sum(1 for v in ordered if v >= SAME_PERSON_THRESHOLD) / len(ordered), 3
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="http://127.0.0.1:8199")
    parser.add_argument(
        "--models",
        default=r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault\models",
    )
    parser.add_argument("--out", default="")
    parser.add_argument(
        "--vault",
        default="",
        help="只重算已有结果：给一个已出图的 vault 路径，跳过生成直接打分",
    )
    args = parser.parse_args()

    models = Path(args.models)
    detector = cv2.FaceDetectorYN.create(
        str(models / "face_detection_yunet_2023mar.onnx"), "", (320, 320), 0.8, 0.3, 5000
    )
    recognizer = cv2.FaceRecognizerSF.create(
        str(models / "face_recognition_sface_2021dec.onnx"), ""
    )

    started = time.time()
    groups: dict[str, list[Path]] = {}

    if args.vault:
        # 只重算：按出图顺序切三段，每组 8 张
        config = Config(vault_dir=Path(args.vault))
        library = Library(config)
        records = sorted(library.images.values(), key=lambda item: item.seq)
        paths = [config.images_dir / record.file for record in records]
        for index in range(0, len(paths), len(SEEDS)):
            block = index // len(SEEDS)
            label = GROUP_LABELS[block] if block < len(GROUP_LABELS) else f"组{block + 1}"
            groups[label] = paths[index : index + len(SEEDS)]
        print(f"复用 {len(paths)} 张已有结果，跳过生成", flush=True)
    else:
        vault = Path(tempfile.mkdtemp(prefix="probe-face-"))
        config = Config(vault_dir=vault)
        config.save_settings(
            {
                "image_provider": "comfy",
                "comfy_host": args.host,
                "comfy_input_dir": r"<workspace>\.tmp\comfy-in",
                "comfy_ckpt": "sd_xl_base_1.0.safetensors",
                "comfy_autostart": False,
                "request_timeout": 600,
            }
        )
        library = Library(config)
        service = ImageGenerationService(library, config)

        plan: list[tuple[str, str, int]] = []
        for seed in SEEDS:
            plan.append((GROUP_LABELS[0], SHORT, seed))
        for seed in SEEDS:
            plan.append((GROUP_LABELS[1], DETAIL, seed))
        for scene in SCENES:
            plan.append((GROUP_LABELS[2], BASE + scene, 424242))

        for index, (group, prompt, seed) in enumerate(plan, start=1):
            result = service.generate(
                prompt=prompt,
                prompt_id=None,
                model="sd_xl_base_1.0.safetensors",
                size=SIZE,
                controls={"seed": seed},
            )
            record = library.get_image(result["images"][0]["id"])
            groups.setdefault(group, []).append(config.images_dir / record.file)
            print(
                f"[{index:02d}/{len(plan)}] {group} seed={seed} "
                f"{(time.time() - started):.0f}s",
                flush=True,
            )

    report: dict = {"size": SIZE, "threshold": SAME_PERSON_THRESHOLD, "groups": {}}
    for group, paths in groups.items():
        features = []
        undetected = 0
        for path in paths:
            feature = _embed(path, detector, recognizer)
            if feature is None:
                undetected += 1
            else:
                features.append(feature)
        values = [
            float(features[i].flatten() @ features[j].flatten())
            for i, j in itertools.combinations(range(len(features)), 2)
        ]
        stats = _stats(values)
        stats["images"] = len(paths)
        stats["detected"] = len(features)
        stats["undetected"] = undetected
        report["groups"][group] = stats

    report["elapsedSeconds"] = round(time.time() - started, 1)
    print("\n===== 结果 =====")
    header = f"{'组':<22}{'检出':>6}{'对数':>6}{'均值':>8}{'中位':>8}{'最小':>8}{'≥0.363':>9}"
    print(header)
    print("-" * len(header))
    for group, stats in report["groups"].items():
        if not stats.get("pairs"):
            print(f"{group:<22} 没有可用样本")
            continue
        print(
            f"{group:<22}{stats['detected']:>6}{stats['pairs']:>6}"
            f"{stats['mean']:>8.3f}{stats['median']:>8.3f}{stats['min']:>8.3f}"
            f"{stats['sameRate'] * 100:>8.0f}%"
        )
    print(f"\n耗时 {report['elapsedSeconds']}s")

    out = Path(args.out) if args.out else vault / "face_stability.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"明细写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
