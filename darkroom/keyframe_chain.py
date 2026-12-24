"""关键帧链：共享中间帧、帧距定时与一镜多段（流程收敛 D3）。

主流程原来一个镜头只能整段生成一次（首帧 + 可选尾帧）。v2 ``产线/manju_v2``
验证过的做法是：

- 一镜 = 2–3 个关键帧（首帧 → 中间帧 FB → 尾帧），相邻段共享同一关键帧：
  FB 既是上一段的尾帧，也是下一段的首帧；
- 每段单独生成 4–15 秒，成片里按**帧距**（0.2–2.5 秒，常用 0.5 / 1.5）剪出；
- 帧距写在目标关键帧的 ``frameSeconds`` 上，也可在段上用 ``frameSeconds`` 覆盖；
- 没有显式 ``useWindow`` 时，默认取生成片段的尾部 ``frameSeconds`` 秒。

数据落在 ``scene.segments[]``，关键帧仍用 ``scene.keyframes[]``（role=event 即
中间帧）。本模块只做纯数据规范化、校验与时间计算；读写/生成在 mixin 与 render 里。
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any

from . import timing as timing_layer

DEFAULT_DURATION = 5
MIN_DURATION = timing_layer.SCENE_MIN  # 4
MAX_DURATION = timing_layer.SCENE_MAX  # 15

DEFAULT_FRAME_SECONDS = 1.0
MIN_FRAME_SECONDS = timing_layer.MIN_USE_SECONDS  # 0.2
MAX_FRAME_SECONDS = 2.5  # 提示词包建议剪辑时长上限

_RUNTIME_KEYS = (
    "status",
    "providerTaskId",
    "providerChannel",
    "providerStatus",
    "videoFile",
    "takeId",
    "error",
    "promptSent",
    "motionCurve",
    "motionWindow",
    "created",
)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    raw = str(value or "").strip()
    if not raw:
        return None
    match = re.search(r"-?\d+(?:\.\d+)?", raw)
    return float(match.group(0)) if match else None


def _text(value: Any, limit: int = 2000) -> str:
    return str(value or "").strip()[:limit]


def normalize_frame_seconds(value: Any, *, default: float | None = None) -> float | None:
    """帧距 / 剪辑表演时长：夹在 0.2–2.5 秒；空值返回 default。"""
    number = _number(value)
    if number is None:
        return default
    return round(max(MIN_FRAME_SECONDS, min(MAX_FRAME_SECONDS, number)), 2)


def normalize_duration(value: Any, *, default: int = DEFAULT_DURATION) -> int:
    """单段生成时长：4–15 秒（视频模型约束），默认 5 秒。"""
    number = _number(value)
    if number is None:
        number = float(default)
    return int(round(max(MIN_DURATION, min(MAX_DURATION, number))))


def keyframe_map(scene: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """scene.keyframes[] → {keyframeId: keyframe}。"""
    result: dict[str, dict[str, Any]] = {}
    if not isinstance(scene, dict):
        return result
    for item in scene.get("keyframes") or []:
        if isinstance(item, dict) and item.get("keyframeId"):
            result[str(item["keyframeId"])] = item
    return result


def normalize_segment(
    raw: Any,
    index: int = 0,
    *,
    keyframes: dict[str, dict[str, Any]] | None = None,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """规范化单段；字段非法抛 ValueError（带段号，方便定位）。"""
    if not isinstance(raw, dict):
        raise ValueError(f"第 {index + 1} 段不是对象")
    segment_id = _text(
        raw.get("segmentId") if raw.get("segmentId") is not None else raw.get("id", ""),
        60,
    ) or f"seg-{index + 1}"
    from_id = _text(
        raw.get("fromKeyframeId")
        if raw.get("fromKeyframeId") is not None
        else raw.get("from", ""),
        80,
    )
    to_id = _text(
        raw.get("toKeyframeId")
        if raw.get("toKeyframeId") is not None
        else raw.get("to", ""),
        80,
    )
    if not from_id or not to_id:
        raise ValueError(f"分段 {segment_id} 需要 fromKeyframeId 和 toKeyframeId")
    if from_id == to_id:
        raise ValueError(f"分段 {segment_id} 的首帧和尾帧不能是同一个关键帧")
    if keyframes is not None:
        for label, ref in (("起始", from_id), ("目标", to_id)):
            if ref not in keyframes:
                raise ValueError(f"分段 {segment_id} 的{label}关键帧不存在：{ref}")
    prompt = _text(
        raw.get("prompt")
        if raw.get("prompt") is not None
        else raw.get("动作", raw.get("提示词", "")),
        2000,
    )
    duration = normalize_duration(
        raw.get("duration") if raw.get("duration") is not None else raw.get("生成时长")
    )
    raw_frame = (
        raw.get("frameSeconds")
        if raw.get("frameSeconds") is not None
        else raw.get("frameDistance", raw.get("帧距"))
    )
    frame_default: float | None = None
    if keyframes is not None:
        target = keyframes.get(to_id) or {}
        frame_default = normalize_frame_seconds(target.get("frameSeconds"), default=None)
    frame_seconds = normalize_frame_seconds(raw_frame, default=None)
    if frame_seconds is None:
        frame_seconds = frame_default
    if frame_seconds is None:
        frame_seconds = DEFAULT_FRAME_SECONDS
    raw_window = (
        raw.get("useWindow")
        if raw.get("useWindow") is not None
        else raw.get("use")
    )
    use_window = timing_layer.normalize_use_window(raw_window)
    window_source = ""
    if use_window is not None:
        legacy = raw.get("useWindow") is None and raw.get("use") is not None
        window_source = "manual"
        if isinstance(raw.get("useWindowSource"), str) and raw.get("useWindowSource"):
            window_source = raw["useWindowSource"]
        elif legacy:
            window_source = "manual"

    item: dict[str, Any] = {
        "segmentId": segment_id,
        "fromKeyframeId": from_id,
        "toKeyframeId": to_id,
        "prompt": prompt,
        "duration": duration,
        "frameSeconds": frame_seconds,
    }
    if use_window is not None:
        item["useWindow"] = use_window
        if window_source:
            item["useWindowSource"] = window_source

    # 编辑已有段：首尾没变就保留生成结果，避免改一个字重新花钱。
    runtime_source = existing if isinstance(existing, dict) else None
    if runtime_source is not None:
        same_refs = (
            str(runtime_source.get("fromKeyframeId") or "") == from_id
            and str(runtime_source.get("toKeyframeId") or "") == to_id
        )
        if same_refs:
            for key in _RUNTIME_KEYS:
                if key in runtime_source:
                    item[key] = runtime_source[key]
            if runtime_source.get("useWindowSource") == "motion" and "useWindow" not in item:
                item["useWindow"] = runtime_source.get("useWindow")
                item["useWindowSource"] = "motion"
    item.setdefault("status", "draft")
    item.setdefault("created", _now())
    return item


def normalize_segments(
    raw: Any,
    *,
    keyframes: dict[str, dict[str, Any]] | None = None,
    existing: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """整表规范化：空/None → []；重复 segmentId 报错。"""
    if raw is None:
        return []
    if isinstance(raw, dict) and isinstance(raw.get("segments"), list):
        raw = raw.get("segments")
    if not isinstance(raw, list):
        raise ValueError("segments 必须是数组")
    existing_by_id = {
        str(item.get("segmentId")): item
        for item in (existing or [])
        if isinstance(item, dict) and item.get("segmentId")
    }
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"第 {index + 1} 段不是对象")
        guessed_id = _text(entry.get("segmentId") if entry.get("segmentId") is not None else entry.get("id", ""), 60)
        item = normalize_segment(
            entry,
            index,
            keyframes=keyframes,
            existing=existing_by_id.get(guessed_id) if guessed_id else None,
        )
        if item["segmentId"] in seen:
            raise ValueError(f"分段编号重复：{item['segmentId']}")
        seen.add(item["segmentId"])
        result.append(item)
    return result


def resolve_frame_seconds(segment: dict[str, Any], keyframes: dict[str, dict[str, Any]] | None = None) -> float:
    """这一段的帧距（剪辑时长）；段上没填就看目标关键帧，再退回默认 1.0s。"""
    if not isinstance(segment, dict):
        return DEFAULT_FRAME_SECONDS
    value = normalize_frame_seconds(segment.get("frameSeconds"), default=None)
    if value is not None:
        return value
    if keyframes:
        target = keyframes.get(str(segment.get("toKeyframeId") or "")) or {}
        value = normalize_frame_seconds(target.get("frameSeconds"), default=None)
        if value is not None:
            return value
    return DEFAULT_FRAME_SECONDS


def frame_window(duration: float, frame_seconds: float) -> dict[str, float]:
    """没有显式窗口时按帧距剪生成片段尾部：``[duration - frame, duration]``。

    尾帧就是下一段首帧，动作结果落在片段末尾；默认取尾部帧距，避免把
    前段「还没开始动」的平静画面剪进成片。
    """
    total = max(0.0, float(duration or 0.0))
    frame = max(MIN_FRAME_SECONDS, min(MAX_FRAME_SECONDS, float(frame_seconds or DEFAULT_FRAME_SECONDS)))
    if total <= frame:
        return {"start": 0.0, "end": round(total or frame, 3)}
    return {"start": round(total - frame, 3), "end": round(total, 3)}


def segment_window(
    segment: dict[str, Any],
    clip_seconds: float | None = None,
    *,
    keyframes: dict[str, dict[str, Any]] | None = None,
) -> dict[str, float]:
    """这一段在成片里实际播哪一截（秒）。

    优先显式 ``useWindow``（手工/运动曲线），否则按帧距取片段尾部；
    给了素材真实长度时夹到素材长度内。
    """
    raw_window = segment.get("useWindow") if isinstance(segment, dict) else None
    window = timing_layer.normalize_use_window(raw_window, clip_seconds)
    if window is not None:
        return window
    base = clip_seconds if clip_seconds and clip_seconds > 0 else None
    if base is None:
        base = float(segment.get("duration") or DEFAULT_DURATION)
    frame = resolve_frame_seconds(segment, keyframes)
    return timing_layer.normalize_use_window(frame_window(base, frame), base) or {
        "start": 0.0,
        "end": round(base, 3),
    }


def segment_cut_seconds(
    segment: dict[str, Any],
    clip_seconds: float | None = None,
    *,
    keyframes: dict[str, dict[str, Any]] | None = None,
) -> float:
    window = segment_window(segment, clip_seconds, keyframes=keyframes)
    return round(max(0.0, window["end"] - window["start"]), 3)


def shared_keyframe_ids(segments: list[dict[str, Any]] | None) -> list[str]:
    """被两段以上引用的关键帧（既当上一段尾帧又当下一段首帧的共享中间帧）。"""
    counts: dict[str, int] = {}
    order: list[str] = []
    for item in segments or []:
        if not isinstance(item, dict):
            continue
        for key in ("fromKeyframeId", "toKeyframeId"):
            ref = str(item.get(key) or "")
            if not ref:
                continue
            if ref not in counts:
                counts[ref] = 0
                order.append(ref)
            counts[ref] += 1
    return [ref for ref in order if counts.get(ref, 0) > 1]


def validate_chain(
    keyframes: list[dict[str, Any]] | dict[str, dict[str, Any]] | None,
    segments: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """校验关键帧链：返回 ``{"errors", "warnings", "sharedKeyframes", "brokenLinks"}``。

    - errors：引用了不存在的关键帧、首尾相同、缺少段编号；
    - warnings：相邻段没有共享帧（衔接会跳）、被引用的关键帧还没图。
    """
    mapping = keyframes if isinstance(keyframes, dict) else {
        str(item.get("keyframeId")): item
        for item in (keyframes or [])
        if isinstance(item, dict) and item.get("keyframeId")
    }
    items = [item for item in (segments or []) if isinstance(item, dict)]
    errors: list[str] = []
    warnings: list[str] = []
    seen: set[str] = set()
    for index, segment in enumerate(items):
        seg_id = str(segment.get("segmentId") or f"seg-{index + 1}")
        if seg_id in seen:
            errors.append(f"分段编号重复：{seg_id}")
        seen.add(seg_id)
        from_id = str(segment.get("fromKeyframeId") or "")
        to_id = str(segment.get("toKeyframeId") or "")
        if not from_id or not to_id:
            errors.append(f"分段 {seg_id} 缺少首帧或尾帧引用")
        elif from_id == to_id:
            errors.append(f"分段 {seg_id} 的首帧和尾帧相同：{from_id}")
        for label, ref in (("起始", from_id), ("目标", to_id)):
            if ref and ref not in mapping:
                errors.append(f"分段 {seg_id} 的{label}关键帧不存在：{ref}")
            elif ref and not str(mapping.get(ref, {}).get("imageId") or "").strip():
                warnings.append(f"关键帧 {ref} 还没有图片（分段 {seg_id} 无法生成）")
    broken: list[str] = []
    for index in range(len(items) - 1):
        left = items[index]
        right = items[index + 1]
        to_id = str(left.get("toKeyframeId") or "")
        from_id = str(right.get("fromKeyframeId") or "")
        if to_id and from_id and to_id != from_id:
            broken.append(f"{left.get('segmentId') or index + 1}→{right.get('segmentId') or index + 2}")
            warnings.append(
                f"相邻段 {left.get('segmentId') or index + 1} 与 {right.get('segmentId') or index + 2} "
                f"没有共享关键帧（{to_id} ≠ {from_id}），切点会跳"
            )
    return {
        "errors": errors,
        "warnings": warnings,
        "sharedKeyframes": shared_keyframe_ids(items),
        "brokenLinks": broken,
    }


def generation_blockers(scene: dict[str, Any], segments: list[dict[str, Any]] | None = None) -> list[str]:
    """生成前检查：每段首尾关键帧都要有图，段本身不能为空。"""
    items = segments if segments is not None else (scene.get("segments") or [])
    mapping = keyframe_map(scene)
    blockers = validate_chain(mapping, items)["errors"]
    for index, segment in enumerate(items):
        if not isinstance(segment, dict):
            continue
        seg_id = str(segment.get("segmentId") or f"seg-{index + 1}")
        for label, key in (("起始", "fromKeyframeId"), ("目标", "toKeyframeId")):
            ref = str(segment.get(key) or "")
            keyframe = mapping.get(ref)
            if keyframe is not None and not str(keyframe.get("imageId") or "").strip():
                blockers.append(f"分段 {seg_id} 的{label}关键帧 {ref} 还没有图片")
    return list(dict.fromkeys(blockers))


def segment_plan(scene: dict[str, Any]) -> list[dict[str, Any]]:
    """给 UI / 测试看的分段计划：每段的图片、生成时长、帧距与剪窗。"""
    mapping = keyframe_map(scene)
    raw_segments = scene.get("segments") if isinstance(scene, dict) else None
    shared = set(shared_keyframe_ids(raw_segments if isinstance(raw_segments, list) else []))
    result: list[dict[str, Any]] = []
    for index, segment in enumerate(raw_segments or []):
        if not isinstance(segment, dict):
            continue
        seg_id = str(segment.get("segmentId") or f"seg-{index + 1}")
        from_id = str(segment.get("fromKeyframeId") or "")
        to_id = str(segment.get("toKeyframeId") or "")
        from_kf = mapping.get(from_id) or {}
        to_kf = mapping.get(to_id) or {}
        duration = normalize_duration(segment.get("duration"))
        frame_seconds = resolve_frame_seconds(segment, mapping)
        window = segment_window(segment, None, keyframes=mapping)
        result.append(
            {
                "segmentId": seg_id,
                "fromKeyframeId": from_id,
                "toKeyframeId": to_id,
                "fromImageId": str(from_kf.get("imageId") or ""),
                "toImageId": str(to_kf.get("imageId") or ""),
                "prompt": str(segment.get("prompt") or ""),
                "duration": duration,
                "frameSeconds": frame_seconds,
                "useWindow": window,
                "cutSeconds": round(window["end"] - window["start"], 3),
                "sharedFrom": from_id in shared,
                "sharedTo": to_id in shared,
                "status": str(segment.get("status") or "draft"),
                "videoFile": str(segment.get("videoFile") or ""),
            }
        )
    return result


def usable_segments(scene: dict[str, Any] | None) -> list[dict[str, Any]]:
    """镜头配置的分段（顺序即成片顺序）；是否全部生成完看 ``segments_ready``。"""
    if not isinstance(scene, dict):
        return []
    return [item for item in (scene.get("segments") or []) if isinstance(item, dict)]


def segments_ready(scene: dict[str, Any] | None) -> bool:
    """这一镜配置了分段且每段都有视频文件。"""
    if not isinstance(scene, dict):
        return False
    segments = [item for item in (scene.get("segments") or []) if isinstance(item, dict)]
    return bool(segments) and all(str(item.get("videoFile") or "").strip() for item in segments)


def scene_has_clip(scene: dict[str, Any] | None) -> bool:
    """一镜是否有可合成素材：单段 videoFile 或全部分段就绪。"""
    if not isinstance(scene, dict):
        return False
    return bool(str(scene.get("videoFile") or "").strip()) or segments_ready(scene)


def segments_total_seconds(
    scene: dict[str, Any],
    clip_seconds_by_id: dict[str, float] | None = None,
) -> float:
    """一镜多段的成片总时长：每段按帧距/显式窗口剪完相加。"""
    segments = usable_segments(scene)
    if not segments:
        return 0.0
    mapping = keyframe_map(scene)
    total = 0.0
    for segment in segments:
        seg_id = str(segment.get("segmentId") or "")
        clip = (clip_seconds_by_id or {}).get(seg_id)
        total += segment_cut_seconds(segment, clip, keyframes=mapping)
    return round(total, 3)


class KeyframeChainMixin:
    """scene.segments 的读写服务（API 层与测试用）。"""

    def _scene_by_id(self, episode: dict[str, Any], scene_id: str) -> dict[str, Any]:
        scene = next(
            (
                item
                for item in (episode.get("scenes") or [])
                if isinstance(item, dict) and str(item.get("id")) == str(scene_id)
            ),
            None,
        )
        if scene is None:
            raise KeyError("分镜不存在")
        return scene

    @staticmethod
    def _chain_kwargs(scene: dict[str, Any]):
        return {"keyframes": keyframe_map(scene)}

    def list_segments(self, episode_id: str, scene_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene = self._scene_by_id(episode, scene_id)
            raw_segments = scene.get("segments") if isinstance(scene.get("segments"), list) else []
            mapping = keyframe_map(scene)
            validation = validate_chain(mapping, raw_segments)
            return {
                "episodeId": str(episode.get("id") or episode_id),
                "sceneId": str(scene.get("id") or scene_id),
                "segments": segment_plan(scene),
                "validation": validation,
                "keyframes": [
                    {
                        "keyframeId": str(item.get("keyframeId") or ""),
                        "imageId": str(item.get("imageId") or ""),
                        "role": str(item.get("role") or ""),
                        "order": int(item.get("order") or 0),
                        "event": str(item.get("event") or ""),
                        "frameSeconds": normalize_frame_seconds(item.get("frameSeconds"), default=None),
                        "shared": str(item.get("keyframeId") or "") in set(validation["sharedKeyframes"]),
                    }
                    for item in (scene.get("keyframes") or [])
                    if isinstance(item, dict)
                ],
            }

    def set_segments(self, episode_id: str, scene_id: str, raw: Any) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene = self._scene_by_id(episode, scene_id)
            existing = scene.get("segments") if isinstance(scene.get("segments"), list) else []
            segments = normalize_segments(raw, existing=existing, **self._chain_kwargs(scene))
            if segments:
                scene["segments"] = segments
            else:
                scene.pop("segments", None)
            self._save(episode)
            return self._public(episode)

    def upsert_segment(self, episode_id: str, scene_id: str, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ValueError("分段数据必须是对象")
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene = self._scene_by_id(episode, scene_id)
            existing = [item for item in (scene.get("segments") or []) if isinstance(item, dict)]
            target_id = _text(data.get("segmentId") if data.get("segmentId") is not None else data.get("id", ""), 60)
            index = next(
                (position for position, item in enumerate(existing) if str(item.get("segmentId")) == target_id),
                None,
            )
            if index is None:
                index = len(existing)
                existing.append(dict(data))
                existing[-1].setdefault("segmentId", f"seg-{len(existing)}")
            else:
                merged = dict(existing[index])
                merged.update(data)
                existing[index] = merged
            segments = normalize_segments(existing, existing=existing, **self._chain_kwargs(scene))
            scene["segments"] = segments
            self._save(episode)
            return self._public(episode)

    def delete_segment(self, episode_id: str, scene_id: str, segment_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene = self._scene_by_id(episode, scene_id)
            existing = [item for item in (scene.get("segments") or []) if isinstance(item, dict)]
            remaining = [
                item for item in existing if str(item.get("segmentId")) != str(segment_id)
            ]
            if len(remaining) == len(existing):
                raise KeyError("分段不存在")
            scene["segments"] = remaining
            if not remaining:
                scene.pop("segments", None)
            self._save(episode)
            return self._public(episode)
