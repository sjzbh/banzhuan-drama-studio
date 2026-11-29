"""镜头评分：把「像不像」变成数字。

只做测量，不生成、不调用任何付费 API。

三个维度：

- ``identity``  这一镜里的脸，像不像它应该像的那个人。做法是「排名 + 概率」：
  检出人脸后，和全片每个有定妆图的角色各算一次余弦，再用 softmax 归一。
  某个角色拿到 0.9 表示这张脸明显更像他/她；0.5 表示只是勉强赢过别人。
  **刻意不用绝对阈值**——实测 ep0002 的三张定妆图两两之间就有 0.38–0.46，
  AI 写实人像的余弦分布和真人不一样，任何写死的阈值都会误判。
- ``palette``   画面主色是否还落在画风色板里。抓「色彩闪烁 / 跑色」。
- ``presence``  该有人的镜头里到底有没有脸。抓「人物凭空消失 / 变成空镜」。

用法见 ``tools/score_shots.py``。这里刻意不 import ``pipeline`` / ``store``：
本机内存紧张时，评分脚本不应该把整个应用栈拉起来，更不应该为了打分去调 LLM。
"""

from __future__ import annotations

import ctypes
import json
import math
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

from .staging import judge_framing, staging_from_scene

MODELS: dict[str, tuple[str, str]] = {
    "detect": (
        "face_detection_yunet_2023mar.onnx",
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_detection_yunet/face_detection_yunet_2023mar.onnx",
    ),
    "recognize": (
        "face_recognition_sface_2021dec.onnx",
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_recognition_sface/face_recognition_sface_2021dec.onnx",
    ),
}

# 检测分辨率。YuNet 对「脸在画面里占多少像素」很挑：1728px 的定妆图在原始
# 尺寸下检不到（3/4 侧脸 + 阈值 0.8），缩到 ~1100px 长边反而全部检到。
DETECT_MAX_SIDE = 1100

# 检测框宽度低于这个像素就不做身份判定：虚焦背景里的小脸，
# SFace 提不出可靠特征，硬评只会把「正常构图」误报成「角色漂移」。
MIN_FACE_PX = 48

# 用「最大的脸占画面宽度的比例」估景别。实测：双人中景里脸宽约 12–18%，
# 大全景只有 3–6%；靠这个数字能挡住「说好中景、画成全景」的候选。
SHOT_SIZE_STEPS: tuple[tuple[float, str], ...] = (
    (0.28, "特写"),
    (0.15, "近景"),
    (0.09, "中近景"),
    (0.055, "中景"),
    (0.03, "全景"),
    (0.0, "远景"),
)


def shot_size_from_ratio(ratio: float) -> str:
    for threshold, label in SHOT_SIZE_STEPS:
        if ratio >= threshold:
            return label
    return "远景"

# softmax 温度。余弦差 0.05 大约对应「明显更像」，0.01 对应「几乎平手」。
SOFTMAX_TEMPERATURE = 0.05

IDENTITY_OK = 75.0
IDENTITY_WARN = 55.0
IDENTITY_FLOOR = 40.0
PALETTE_OK = 70.0
PALETTE_WARN = 50.0

# 评级用的硬门槛：先看「够不够用」，再看「谁更好」。
# 加权求和在这里是错的——一张 99 分的脸不该把构图、人数全错的图画到第一。
GRADE_IDENTITY_PASS = 80.0   # 人物可用线
GRADE_IDENTITY_WARN = 60.0   # 人物勉强
GRADE_PALETTE_PASS = 50.0

SIZE_ORDER = ("大远景", "远景", "全景", "中景", "中近景", "近景", "特写")


def staging_from_owners(owners: list[tuple[int, str, float, float]]) -> dict[str, Any]:
    """从「每张脸最像谁」推两个几何级调度问题。

    - duplicate：同一个角色被画成两张脸（过肩前景被当成第二个人）
    - strangers：对不上任何角色的陌生脸

    注意：只有「正面脸」才检得到；背对镜头的人（后脑勺）不会出现在这里，
    那种第三人要靠视觉模型判断。
    """
    seen: dict[str, int] = {}
    for _index, owner, sim, margin in owners:
        if sim >= 0.30 and margin >= 0.02:
            seen[owner] = seen.get(owner, 0) + 1
    duplicate = any(count >= 2 for count in seen.values())
    strangers = sum(1 for _i, _o, sim, _m in owners if sim < 0.22)
    return {"duplicate": duplicate, "strangers": strangers, "perOwner": seen}


def requested_shot_size(text: Any) -> str:
    """从镜头语言里认出这一镜要的景别（最长匹配，避免「中近景」被认成「近景」）。"""
    body = str(text or "")
    for label in sorted(SIZE_ORDER, key=len, reverse=True):
        if label in body:
            return label
    return ""


def size_distance(a: str, b: str) -> int:
    """两个景别相差几档；无法比较时返回 9。"""
    if not a or not b or a not in SIZE_ORDER or b not in SIZE_ORDER:
        return 9
    return abs(SIZE_ORDER.index(a) - SIZE_ORDER.index(b))


def grade_shot(row: dict[str, Any], expected_size: str = "") -> dict[str, Any]:
    """多维度评级：先过门槛，同级再比综合分。

    维度：
    - 身份：主角色人脸概率（够用线 80）
    - 景别：和镜头语言要求的景别差几档（≤1 档算过）
    - 在场：该有人的镜头里有没有人
    - 色板：画面是否还在画风里

    等级：
    - A：身份 ≥80、景别差 ≤1 档、主体在场、色板 ≥50
    - B：身份 ≥80，但景别差 ≥2 档或主体缺帧
    - C：身份 60–80（人物勉强可用）
    - F：身份 <60，或该有人却全程没人
    """
    identity = (row.get("identity") or {}).get("avg")
    size = (row.get("shotSize") or {}).get("label") or ""
    face_ratio = (row.get("shotSize") or {}).get("faceRatio")
    presence = row.get("presence") or {}
    palette = (row.get("palette") or {}).get("avg")
    frames_with_face = int(presence.get("framesWithFace") or 0)
    expected = int(presence.get("expected") or 0)

    distance = size_distance(size, expected_size) if expected_size else 0
    gates = [
        {"name": "身份", "ok": identity is not None and identity >= GRADE_IDENTITY_PASS, "value": identity},
        {"name": "景别", "ok": distance == 0, "value": size, "want": expected_size, "distance": distance},
        {"name": "在场", "ok": (not expected) or frames_with_face > 0, "value": frames_with_face},
        {"name": "色板", "ok": palette is None or palette >= GRADE_PALETTE_PASS, "value": palette},
    ]
    staging = row.get("staging") or {}
    if staging:
        gates.append(
            {
                "name": "人数",
                "ok": not staging.get("duplicate") and int(staging.get("strangers") or 0) == 0,
                "value": {
                    "duplicateFrames": staging.get("duplicateFrames"),
                    "strangers": staging.get("strangers"),
                },
            }
        )
    framing = row.get("framing") or {}
    if framing.get("ok") is not None:
        gates.append(
            {
                "name": "构图",
                "ok": bool(framing.get("ok")),
                "value": framing.get("head"),
                "target": framing.get("target"),
                "problems": framing.get("problems") or [],
            }
        )
    motion = row.get("motion") or {}
    if motion.get("moving"):
        usable = float(motion.get("usableRatio") or 0.0)
        late = bool(motion.get("lateOnset"))
        gates.append(
            {
                "name": "运动",
                "ok": not late and usable >= 0.3,
                "value": usable,
                "onset": motion.get("onset"),
                "problems": motion.get("notes") or [],
            }
        )
    elif motion.get("expectsMotion") is True:
        gates.append(
            {
                "name": "运动",
                "ok": False,
                "value": 0.0,
                "problems": ["这一镜写了动作，但整段没有测到运动"],
            }
        )
    failed = [gate["name"] for gate in gates if not gate["ok"]]

    if expected and frames_with_face == 0:
        grade = "F"
    elif identity is None:
        grade = "C"
    elif identity < GRADE_IDENTITY_WARN:
        grade = "F"
    elif identity < GRADE_IDENTITY_PASS:
        grade = "C"
    elif failed:
        grade = "B"
    else:
        grade = "A"

    # 同级内部排序：身份为主，构图和色板只是「谁更好」，不能翻越等级。
    identity_score = identity or 0.0
    size_fit = max(0.0, 100.0 - 25.0 * distance)
    palette_score = palette or 0.0
    composite = round(identity_score * 0.5 + size_fit * 0.2 + palette_score * 0.3, 1)
    return {
        "grade": grade,
        "composite": composite,
        "gates": gates,
        "failed": failed,
        "wantSize": expected_size,
        "sizeDistance": distance,
        "faceRatio": face_ratio,
        # 三个维度单独留一份：自动选片的校准（calibration.py）靠它算权重。
        "dimensions": {"identity": identity_score, "sizeFit": size_fit, "palette": palette_score},
    }


def _memory_status() -> dict[str, Any]:
    """Windows 下的提交内存占比；拿不到就返回空。"""
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return {}
        total = status.ullTotalPageFile or 1
        used = total - status.ullAvailPageFile
        return {
            "commitPercent": round(used / total * 100, 1),
            "freeGB": round(status.ullAvailPhys / 1024 ** 3, 2),
        }
    except Exception:
        return {}


def _read_image(path: Path):
    """读图。cv2.imread 在 Windows 上读不了中文路径，所以走字节流。"""
    import cv2
    import numpy as np

    data = path.read_bytes()
    return cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)


def _prepare(image, max_side: int = DETECT_MAX_SIDE):
    """长边缩到 max_side 以内再检测（YuNet 的检测率对输入尺寸很敏感）。"""
    import cv2

    height, width = image.shape[:2]
    scale = min(1.0, float(max_side) / max(height, width))
    if scale >= 1.0:
        return image, 1.0
    resized = cv2.resize(image, (max(1, int(width * scale)), max(1, int(height * scale))))
    return resized, scale


def palette_score(path: Path, palette: list[str]) -> tuple[float, str]:
    """画面平均色离画风色板多远（0–100）。"""
    try:
        from PIL import Image

        with Image.open(path) as img:
            img = img.convert("RGB").resize((48, 48))
            pixels = list(img.getdata())
        average = tuple(sum(pixel[index] for pixel in pixels) / len(pixels) for index in range(3))
        colors = []
        for value in palette:
            text = str(value).lstrip("#")
            if len(text) == 6:
                colors.append(tuple(int(text[index:index + 2], 16) for index in (0, 2, 4)))
        if not colors:
            return 0.0, "无风格色板"
        nearest = min(
            sum((average[index] - color[index]) ** 2 for index in range(3)) ** 0.5
            for color in colors
        )
        return round(max(0.0, min(100.0, 100.0 * (1.0 - nearest / 441.67))), 1), "色板接近度"
    except Exception as exc:  # pragma: no cover - 只影响报告
        return 0.0, f"评分不可用：{type(exc).__name__}"


def softmax(values: list[float], temperature: float = SOFTMAX_TEMPERATURE) -> list[float]:
    if not values:
        return []
    peak = max(values)
    exps = [math.exp((value - peak) / temperature) for value in values]
    total = sum(exps) or 1.0
    return [value / total for value in exps]


class ShotScorer:
    """给一个 episode 里的镜头打分。"""

    def __init__(
        self,
        config: Any,
        *,
        frame_count: int = 4,
        model_dir: Path | None = None,
    ) -> None:
        self.config = config
        self.vault = Path(config.vault_dir)
        self.images_dir = Path(config.images_dir)
        self.videos_dir = Path(config.videos_dir)
        self.model_dir = Path(model_dir or (self.vault / "models"))
        self.frame_count = max(2, min(8, int(frame_count)))
        self._detector = None
        self._recognizer = None
        self._image_index_map: dict[str, Path] | None = None
        self._ref_cache: dict[str, Any] = {}

    # ------------------------------------------------------------------
    # 环境
    # ------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        report: dict[str, Any] = {"models": {}, "memory": _memory_status()}
        try:
            import cv2

            report["cv2"] = cv2.__version__
            report["faceApi"] = bool(
                hasattr(cv2, "FaceDetectorYN") and hasattr(cv2, "FaceRecognizerSF")
            )
        except Exception as exc:
            report["cv2"] = f"缺失（{type(exc).__name__}）"
            report["faceApi"] = False
        for key, (name, _url) in MODELS.items():
            path = self.model_dir / name
            report["models"][key] = {
                "file": name,
                "present": path.exists(),
                "sizeMB": round(path.stat().st_size / 1024 ** 2, 1) if path.exists() else 0,
            }
        report["ffmpeg"] = bool(self._ffmpeg())
        return report

    def install_models(self) -> dict[str, Any]:
        self.model_dir.mkdir(parents=True, exist_ok=True)
        result: dict[str, Any] = {}
        for key, (name, url) in MODELS.items():
            path = self.model_dir / name
            if path.exists() and path.stat().st_size > 1024:
                result[key] = "already"
                continue
            try:
                with urllib.request.urlopen(url, timeout=120) as response:
                    data = response.read()
                path.write_bytes(data)
                result[key] = f"downloaded {len(data)} bytes"
            except Exception as exc:
                result[key] = f"failed: {type(exc).__name__}: {exc}"
        return result

    @staticmethod
    def _ffmpeg() -> str:
        import shutil

        return shutil.which("ffmpeg") or ""

    def _ensure_models(self) -> None:
        missing = [name for name, _url in MODELS.values() if not (self.model_dir / name).exists()]
        if missing:
            raise RuntimeError(
                "人脸模型还没下载：" + "、".join(missing) + "。先跑 `python tools/score_shots.py --setup`。"
            )

    def _ensure_engines(self) -> None:
        self._ensure_models()
        import cv2

        memory = _memory_status()
        try:
            if self._detector is None:
                self._detector = cv2.FaceDetectorYN.create(
                    str(self.model_dir / MODELS["detect"][0]), "", (640, 640), 0.7, 0.3, 5000
                )
            if self._recognizer is None:
                self._recognizer = cv2.FaceRecognizerSF.create(
                    str(self.model_dir / MODELS["recognize"][0]), ""
                )
        except (cv2.error, MemoryError) as exc:
            raise MemoryError(
                f"加载人脸模型失败（{type(exc).__name__}）。当前提交内存 {memory.get('commitPercent')}%"
                f"、可用物理内存 {memory.get('freeGB')}GB；先关掉几个窗口/浏览器标签再跑。"
            ) from exc

    # ------------------------------------------------------------------
    # 素材
    # ------------------------------------------------------------------
    def refresh_index(self) -> None:
        """重新扫 images/*.json。刚生成完图片时必须调用，否则新图不在索引里。"""
        self._image_index_map = None

    def image_index(self) -> dict[str, Path]:
        """image id -> 文件路径（只读 images/*.json，不建 Library）。"""
        if self._image_index_map is not None:
            return self._image_index_map
        index: dict[str, Path] = {}
        for meta in self.images_dir.glob("*.json"):
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            image_id = str(data.get("id") or "")
            file_name = str(data.get("file") or "")
            if image_id and file_name:
                index[image_id] = self.images_dir / file_name
        self._image_index_map = index
        return index

    def reference_feature(self, image_id: str):
        if image_id in self._ref_cache:
            return self._ref_cache[image_id]
        feature = None
        path = self.image_index().get(str(image_id or ""))
        if path and path.exists():
            image = _read_image(path)
            if image is not None:
                features = self._face_features(image)
                feature = features[0][0] if features else None
        self._ref_cache[image_id] = feature
        return feature

    def _face_features(self, image) -> list[tuple[Any, float]]:
        """返回 [(SFace 特征, 人脸框宽度像素)]，按人脸面积从大到小。"""
        self._ensure_engines()
        prepared, _scale = _prepare(image)
        height, width = prepared.shape[:2]
        self._detector.setInputSize((width, height))
        _count, faces = self._detector.detect(prepared)
        if faces is None or len(faces) == 0:
            return []
        ordered = sorted(faces, key=lambda row: float(row[2]) * float(row[3]), reverse=True)
        features: list[tuple[Any, float]] = []
        for row in ordered[:4]:
            if float(row[2]) < MIN_FACE_PX:
                continue
            try:
                aligned = self._recognizer.alignCrop(prepared, row)
                features.append((self._recognizer.feature(aligned), float(row[2])))
            except Exception:
                continue
        return features

    def _detect_boxes(self, image) -> list[tuple[float, float, float, float]]:
        """归一化人脸框 (x, y, w, h)，按面积从大到小。"""
        self._ensure_engines()
        prepared, _scale = _prepare(image)
        height, width = prepared.shape[:2]
        self._detector.setInputSize((width, height))
        _count, faces = self._detector.detect(prepared)
        if faces is None:
            return []
        boxes: list[tuple[float, float, float, float]] = []
        for row in faces:
            x, y, box_w, box_h = (float(row[index]) for index in range(4))
            if box_w < MIN_FACE_PX:
                continue
            boxes.append((x / width, y / height, box_w / width, box_h / height))
        return sorted(boxes, key=lambda box: box[2] * box[3], reverse=True)

    def measure_frame(self, path: Path, staging: dict[str, Any] | None = None) -> dict[str, Any]:
        """量一张首帧的构图：头高、头顶留白、检出几张脸。

        YuNet 的框从下巴到额头，约占头高的 0.78；换算成整颗头再和
        ``staging`` 推出来的目标区间比。只在首帧上量——视频里的景别会变。
        """
        image = _read_image(Path(path))
        if image is None:
            return {"faces": 0, "head": None, "headroom": None, "ok": None, "problems": ["读不到图"]}
        boxes = self._detect_boxes(image)
        if not boxes:
            measure: dict[str, Any] = {
                "faces": 0,
                "head": None,
                "headroom": None,
                "faceRatio": None,
                "box": None,
            }
        else:
            _x, y, box_w, box_h = boxes[0]
            measure = {
                "faces": len(boxes),
                "head": round(min(1.0, box_h / 0.78), 3),
                "headroom": round(max(0.0, y - 0.22 * box_h), 3),
                "faceRatio": round(box_w, 3),
                "box": [round(value, 3) for value in boxes[0]],
            }
        if staging:
            measure.update(judge_framing(measure, staging))
        else:
            measure["ok"] = None
        return measure

    def _resolve_video(self, video_name: str, episode_id: str = "") -> Path | None:
        """成片可能落在 videos/，也可能落在 episodes/<id>/ 的媒体目录里。"""
        path = Path(video_name)
        if path.is_absolute():
            return path if path.exists() else None
        candidates: list[Path] = []
        if episode_id:
            candidates.append(Path(self.config.episodes_dir) / episode_id / video_name)
        candidates.append(self.videos_dir / video_name)
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return None

    def frames_for_scene(
        self,
        scene: dict[str, Any],
        workdir: Path,
        episode_id: str = "",
    ) -> tuple[list[Path], str]:
        """优先用成片抽帧；没有成片就用关键帧候选图。"""
        video_name = str(scene.get("videoFile") or "").strip()
        if video_name:
            video = self._resolve_video(video_name, episode_id)
            if video is not None:
                frames = self._extract_frames(video, workdir, str(scene.get("id") or "shot"))
                if frames:
                    return frames, "video"
        candidates: list[str] = []
        for item in scene.get("keyframes") or []:
            if isinstance(item, dict) and item.get("imageId"):
                candidates.append(str(item["imageId"]))
        for item in scene.get("keyframeCandidates") or []:
            if isinstance(item, dict) and item.get("imageId"):
                candidates.append(str(item["imageId"]))
        for key in ("firstFrameImageId", "keyframeImageId"):
            if scene.get(key):
                candidates.append(str(scene[key]))
        index = self.image_index()
        paths = [index[c] for c in dict.fromkeys(candidates) if c in index and index[c].exists()]
        return paths[:4], "keyframe" if paths else "none"

    def _extract_frames(self, video: Path, workdir: Path, tag: str) -> list[Path]:
        ffmpeg = self._ffmpeg()
        if not ffmpeg:
            return []
        duration = self._duration(video)
        if duration <= 0:
            return []
        frames: list[Path] = []
        for index in range(self.frame_count):
            ratio = (index + 0.5) / self.frame_count
            out = workdir / f"{tag}-{index:02d}.jpg"
            command = [
                ffmpeg, "-v", "error", "-ss", f"{duration * ratio:.2f}", "-i", str(video),
                "-frames:v", "1", "-q:v", "3", "-y", str(out),
            ]
            try:
                subprocess.run(command, check=False, capture_output=True, timeout=60)
            except (OSError, subprocess.SubprocessError):
                continue
            if out.exists() and out.stat().st_size > 0:
                frames.append(out)
        return frames

    @staticmethod
    def _duration(video: Path) -> float:
        import shutil

        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            return 0.0
        command = [
            ffprobe, "-v", "error", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", str(video),
        ]
        try:
            result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=30)
            return float((result.stdout or "0").strip() or 0)
        except (OSError, ValueError, subprocess.SubprocessError):
            return 0.0

    # ------------------------------------------------------------------
    # 打分
    # ------------------------------------------------------------------
    @staticmethod
    def _cosine(feature_a, feature_b) -> float:
        import numpy as np

        a = feature_a.ravel()
        b = feature_b.ravel()
        return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))

    def _face_owners(
        self,
        faces: list[Any],
        references: dict[str, Any],
    ) -> list[tuple[int, str, float, float]]:
        """每张脸最像谁：(脸序号, 最像的角色, 余弦, 与第二名的差)。"""
        owners: list[tuple[int, str, float, float]] = []
        for index, (feature, _width) in enumerate(faces):
            sims = sorted(
                ((name, self._cosine(feature, reference)) for name, reference in references.items()),
                key=lambda item: -item[1],
            )
            if not sims:
                continue
            best_name, best_sim = sims[0]
            runner_up = sims[1][1] if len(sims) > 1 else 0.0
            owners.append((index, best_name, best_sim, best_sim - runner_up))
        return owners

    def _assign(
        self,
        faces: list[Any],
        names: list[str],
        references: dict[str, Any],
    ) -> dict[str, tuple[int, dict[str, float]]]:
        """一帧里把脸分配给在场角色。
        取完把这张脸和这个角色都划掉。多人同框时够用，且不会出现一张脸被两个
        角色同时占用。
        """
        matrix: dict[tuple[str, int], float] = {}
        for name in names:
            reference = references.get(name)
            if reference is None:
                continue
            for index, (feature, _width) in enumerate(faces):
                matrix[(name, index)] = self._cosine(feature, reference)
        assigned: dict[str, tuple[int, dict[str, float]]] = {}
        used_faces: set[int] = set()
        while matrix:
            (name, index), _sim = max(matrix.items(), key=lambda item: item[1])
            if index in used_faces or name in assigned:
                matrix.pop((name, index), None)
                continue
            sims = {
                other: self._cosine(faces[index][0], reference)
                for other, reference in references.items()
                if other != name
            }
            sims[name] = _sim
            assigned[name] = (index, sims)
            used_faces.add(index)
            for key in [key for key in matrix if key[0] == name or key[1] == index]:
                matrix.pop(key, None)
        return assigned

    def score_scene(
        self,
        scene: dict[str, Any],
        references: dict[str, Any],
        palette: list[str],
        episode_id: str = "",
        staging: dict[str, Any] | None = None,
        with_motion: bool = False,
    ) -> dict[str, Any]:
        names = [str(name) for name in scene.get("characters") or [] if str(name) in references]
        with tempfile.TemporaryDirectory(prefix="darkroom-score-") as temp:
            frames, source = self.frames_for_scene(scene, Path(temp), episode_id)
            if not frames:
                return {
                    "sceneId": scene.get("id"),
                    "beatIndex": scene.get("beatIndex"),
                    "source": "none",
                    "seconds": int(scene.get("duration") or 5),
                    "retries": int(scene.get("qualityRetries") or 0),
                    "identity": None,
                    "palette": None,
                    "presence": None,
                    "overall": None,
                    "verdict": "no-material",
                    "notes": ["没有成片，也没有关键帧"],
                }
            # L1 构图：只量第一帧。构图在首帧就定死了，成片再量没有意义。
            framing = self.measure_frame(frames[0], staging) if staging else None
            # L2 运动：镜头语言管不到的残差——动作什么时候开始、占了几个可用秒。
            motion = None
            if with_motion and source == "video":
                video_name = str(scene.get("videoFile") or "")
                video = self._resolve_video(video_name, episode_id) if video_name else None
                if video is not None:
                    try:
                        from .motion import motion_curve

                        motion = motion_curve(video)
                    except Exception as exc:
                        motion = {
                            "ok": False,
                            "moving": False,
                            "problems": [f"运动曲线不可用：{type(exc).__name__}"],
                        }
                    motion["expectsMotion"] = bool(str(scene.get("action") or "").strip())
            per_character: dict[str, dict[str, list[float]]] = {}
            palette_scores: list[float] = []
            frames_with_face = 0
            frames_assigned = 0
            face_ratios: list[float] = []
            duplicate_frames = 0
            stranger_faces = 0
            for path in frames:
                if palette:
                    score, _note = palette_score(path, palette)
                    palette_scores.append(score)
                image = _read_image(path)
                if image is None:
                    continue
                faces = self._face_features(image)
                if faces:
                    frames_with_face += 1
                    width = float(image.shape[1] or 1)
                    face_ratios.append(max(w for _f, w in faces) / width)
                    if references:
                        # 同一个角色被画成两张脸（过肩前景被当成第二个人），
                        # 或者画面里出现对不上任何角色的陌生脸。
                        owners = self._face_owners(faces, references)
                        staging = staging_from_owners(owners)
                        if staging["duplicate"]:
                            duplicate_frames += 1
                        stranger_faces += staging["strangers"]
                if not faces or not names:
                    continue
                assignment = self._assign(faces, names, references)
                if assignment:
                    frames_assigned += 1
                for name, (face_index, sims) in assignment.items():
                    ordered = sorted(sims.items(), key=lambda item: -item[1])
                    rank = next(
                        (position + 1 for position, (other, _v) in enumerate(ordered) if other == name),
                        len(ordered),
                    )
                    probability = softmax([value for _k, value in ordered])[
                        next(position for position, (other, _v) in enumerate(ordered) if other == name)
                    ]
                    if len(references) < 2:
                        # 只有一个角色有定妆图时 softmax 恒等于 1，改用一个保守的
                        # 绝对映射：同画风同人约 0.40–0.50，0.15 以下视为不像。
                        probability = max(0.0, min(1.0, (sims[name] - 0.15) / 0.35))
                    best_other = max((value for other, value in sims.items() if other != name), default=0.0)
                    bucket = per_character.setdefault(
                        name, {"prob": [], "sim": [], "rank": [], "margin": [], "width": []}
                    )
                    bucket["prob"].append(probability)
                    bucket["sim"].append(sims[name])
                    bucket["rank"].append(rank)
                    bucket["margin"].append(sims[name] - best_other)
                    bucket["width"].append(faces[face_index][1])

            identity_detail: dict[str, Any] = {}
            for name, bucket in per_character.items():
                probs = bucket["prob"]
                if not probs:
                    continue
                widths = bucket["width"] or [0.0]
                identity_detail[name] = {
                    "frames": len(probs),
                    "avgProb": round(sum(probs) / len(probs), 3),
                    "minProb": round(min(probs), 3),
                    "avgSim": round(sum(bucket["sim"]) / len(bucket["sim"]), 3),
                    "minSim": round(min(bucket["sim"]), 3),
                    "avgMargin": round(sum(bucket["margin"]) / len(bucket["margin"]), 3),
                    "rankHits": sum(1 for rank in bucket["rank"] if rank == 1),
                    "avgWidth": round(sum(widths) / len(widths), 1),
                }

            # 只判主角色：画面里脸最大的那个人才是这一镜的主体。
            # 背景角色侧脸/虚焦/低头时 SFace 不可靠，硬判会把正常构图误报成漂移。
            primary_name = (
                max(identity_detail, key=lambda key: identity_detail[key]["avgWidth"])
                if identity_detail
                else ""
            )
            primary = identity_detail.get(primary_name) or {}
            identity_avg = round(100 * primary["avgProb"], 1) if primary else None
            primary_min = float(primary.get("minProb", 0.0)) if primary else 1.0
            palette_avg = round(sum(palette_scores) / len(palette_scores), 1) if palette_scores else None
            notes: list[str] = []
            style_hint = False
            if names and not identity_detail:
                notes.append("该镜有角色，但没检出可用人脸（可能侧脸/背影/太小）")
            if names and frames_with_face == 0:
                notes.append("所有帧都没有脸：确认是不是空镜或背影")
            if source == "keyframe":
                notes.append("用的是关键帧候选图，不是成片")
            secondary = [
                name for name in identity_detail
                if name != primary_name and identity_detail[name]["avgProb"] < 0.5
            ]
            if secondary:
                notes.append(
                    "背景角色未参与判定（脸小/侧脸）：" + "、".join(secondary)
                )
            if identity_avg is not None and identity_avg < IDENTITY_FLOOR:
                notes.append("主角色人脸对不上：参考图和成片可能不是同一画风")
            mean_sim = primary.get("avgSim") if primary else None
            if mean_sim is not None and mean_sim < 0.25:
                # 实测：同画风同人的余弦在 0.4–0.5；不同人 0.1–0.3；
                # 跨画风时全部掉到 0.1 附近。低于 0.25 时这个数字不能当"漂移"读。
                notes.append(
                    "主角色余弦低于 0.25：先确认定妆图和成片是不是同一画风，"
                    "跨画风时这个分数没有意义"
                )
                style_hint = True
            else:
                style_hint = False

            verdict = self._verdict(identity_avg, primary_min, palette_avg)
            overall = None
            if identity_avg is not None and palette_avg is not None:
                overall = round(identity_avg * 0.7 + palette_avg * 0.3, 1)
            elif identity_avg is not None:
                overall = identity_avg
            elif palette_avg is not None:
                overall = palette_avg
            result = {
                "sceneId": scene.get("id"),
                "beatIndex": scene.get("beatIndex"),
                "title": str(scene.get("title") or "")[:40],
                "source": source,
                "seconds": int(scene.get("duration") or 5),
                "retries": int(scene.get("qualityRetries") or 0),
                "frames": len(frames),
                "framesWithFace": frames_with_face,
                "framesAssigned": frames_assigned,
                "characters": [str(name) for name in scene.get("characters") or []],
                "identity": {
                    "avg": identity_avg,
                    "worst": round(100 * primary_min, 1) if identity_detail else None,
                    "primary": primary_name,
                    "perCharacter": identity_detail,
                },
                "shotSize": {
                    "label": shot_size_from_ratio(
                        sum(face_ratios) / len(face_ratios) if face_ratios else 0.0
                    ),
                    "faceRatio": round(sum(face_ratios) / len(face_ratios), 4) if face_ratios else None,
                },
                "palette": {"avg": palette_avg},
                "staging": {
                    "duplicateFrames": duplicate_frames,
                    "strangers": stranger_faces,
                    "duplicate": duplicate_frames > 0,
                },
                "presence": {
                    "expected": len(names),
                    "framesWithFace": frames_with_face,
                    "missing": bool(names and frames_with_face == 0),
                },
                "overall": overall,
                "verdict": verdict,
                "styleHint": style_hint,
                "framing": framing,
                "motion": motion,
                "notes": notes,
            }
            result["grade"] = grade_shot(
                result,
                requested_shot_size(scene.get("videoPrompt") or scene.get("prompt") or ""),
            )
            # 人工确认过的镜头以人为准：算法评级只留档，不再作为重跑/换帧的依据。
            if scene.get("humanApproved"):
                result["humanApproved"] = True
                result["grade"]["approved"] = True
                result["grade"]["computedGrade"] = result["grade"]["grade"]
                result["grade"]["grade"] = "A"
                result["grade"]["failed"] = []
                result["grade"]["approvedNote"] = str(scene.get("humanApprovedNote") or "")[:200]
            return result

    @staticmethod
    def _verdict(identity: float | None, worst_prob: float, palette: float | None) -> str:
        if identity is None and palette is None:
            return "unknown"
        if identity is not None:
            if identity * 1.0 < IDENTITY_WARN or worst_prob * 100 < IDENTITY_FLOOR:
                return "fail"
        if palette is not None and palette < PALETTE_WARN:
            return "fail"
        if identity is not None and identity < IDENTITY_OK:
            return "warn"
        if palette is not None and palette < PALETTE_OK:
            return "warn"
        return "ok"

    def score_episode(
        self,
        episode_id: str,
        scene_ids: list[str] | None = None,
        *,
        with_motion: bool = False,
    ) -> dict[str, Any]:
        from darkroom.styles import resolve_style

        episode = self.load_episode(episode_id)
        settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
        style_key = str(settings.get("styleKey") or "").strip()
        palette = list(resolve_style(style_key).get("palette") or []) if style_key else []
        references = self.references_for(episode)
        selected = {str(value) for value in scene_ids or [] if str(value).strip()}
        rows = []
        for scene in episode.get("scenes") or []:
            if not isinstance(scene, dict) or scene.get("trashed"):
                continue
            if selected and str(scene.get("id")) not in selected:
                continue
            rows.append(
                self.score_scene(
                    scene,
                    references,
                    palette,
                    episode_id,
                    staging=staging_from_scene(scene, episode),
                    with_motion=with_motion,
                )
            )
        scored = [row for row in rows if row.get("overall") is not None]
        summary = {
            "sceneCount": len(rows),
            "scored": len(scored),
            "ok": sum(1 for row in scored if row["verdict"] == "ok"),
            "warn": sum(1 for row in scored if row["verdict"] == "warn"),
            "fail": sum(1 for row in scored if row["verdict"] == "fail"),
            "avgOverall": round(sum(row["overall"] for row in scored) / len(scored), 1) if scored else None,
        }
        return {
            "episode": episode_id,
            "styleKey": style_key,
            "memory": _memory_status(),
            "summary": summary,
            "rows": rows,
        }

    def score_image(
        self,
        image_id: str,
        names: list[str],
        references: dict[str, Any],
        palette: list[str] | None = None,
        text: str = "",
        staging: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """给单张图（关键帧候选）打分，复用 score_scene 的整套判定。

        ``text`` 传这一镜的镜头语言，用来比对景别；不传就只比身份和色板。
        ``staging`` 传这一镜归一化后的空间描述，额外量头高/留白（L1 构图）。
        """
        scene = {
            "id": str(image_id),
            "characters": list(names),
            "keyframeCandidates": [{"imageId": str(image_id)}],
            "duration": 5,
            "prompt": str(text or ""),
        }
        return self.score_scene(scene, references, list(palette or []), staging=staging)

    def load_episode(self, episode_id: str) -> dict[str, Any]:
        path = Path(self.config.episodes_dir) / f"{episode_id}.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def references_for(self, episode: dict[str, Any]) -> dict[str, Any]:
        """角色名 -> 定妆图特征（只用有定妆图的角色）。"""
        references: dict[str, Any] = {}
        for member in episode.get("cast") or []:
            if not isinstance(member, dict):
                continue
            name = str(member.get("name") or "")
            image_id = str(member.get("referenceImageId") or "")
            if not name or not image_id:
                continue
            feature = self.reference_feature(image_id)
            if feature is not None:
                references[name] = feature
        return references
