# -*- coding: utf-8 -*-
"""短视频体检：时长预算、脚本/生成/交付三级检查。

这一层是从漫剧流水线里**成熟且不需要角色身份锁**的几块搬过来的：

* ``timing.shot_floor`` 的思路——镜头秒数由台词、运镜、动作、读图四件事里
  最大的那个决定，而不是模型随手给的整数；
* ``speech.py`` 的中文语速标定——旁白念不完的镜头必须加长；
* ``pipeline.validate_scenes`` 的生成前体检——缺首帧、缺参考、画风串了、
  提示词写了别的画风，都在花钱之前拦住；
* ``quality.py`` 的交付门——成片、字幕、封面、标题/文案/标签长度。

漫剧里的角色身份码、场景卡、道具卡、导演 coverage、连续性门禁**没有搬**：
短视频本来就是「每一镜可以有自己的脸和景」，把这些门搬过来只会把流程做死。
"""

from __future__ import annotations

import math
import re
from typing import Any, Iterable

from .speech import line_seconds
from .styles import style_conflict_words

MIN_SHOT_SECONDS = 4
MAX_SHOT_SECONDS = 12
MIN_SHOTS = 2
MAX_SHOTS = 14
SPEECH_PAD = 0.35
VIDEO_PRICE_PER_SECOND_YUAN = 1.5

# 首帧提示词里不应该出现运镜：首帧是静帧，运镜交给 videoPrompt。
MOTION_WORDS = (
    "推近", "推镜", "推进", "拉远", "拉镜", "拉出", "摇镜", "摇摄", "横移", "平移",
    "跟拍", "跟镜", "环绕", "航拍", "升降", "变焦", "甩镜", "移镜", "运镜", "镜头运动",
)
# 画面里不该出现的字：字幕/水印/文字会直接毁掉首帧。
TEXT_WORDS = ("文字", "字幕", "水印", "logo", "LOGO", "Logo", "二维码", "标题字", "UI 元素")
# 一个镜头里不能切镜/换场景。
CUT_WORDS = ("切镜", "换场景", "转场", "同上", "接上一镜", "延续上一镜", "分镜格")
SPEAKER_RE = re.compile(r"(^|[。！？…；\s])([^：:。！？…；\s]{1,12})[：:]")


def spoken_text(value: Any) -> str:
    """去掉「阿强：」「旁白：」这类说话人前缀再量语速。

    这些前缀是给视频模型/字幕层看的，不会被念出来；如果不剥掉，
    每镜的台词时长会凭空多出一两秒，体检就会误报「念不完」。
    """
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return SPEAKER_RE.sub(r"\1", text).strip()

# 运镜本身吃时间：大运镜 / 小运镜 / 固定
MOVE_BIG = ("航拍", "俯冲", "穿过", "穿透", "掠过", "擦过", "升降", "环绕", "甩镜", "旋转", "旋转半周")
MOVE_SMALL = ("推近", "拉远", "推镜", "拉镜", "跟拍", "横移", "平移", "摇镜", "摇摄", "滑轨", "摇臂")
ACTION_WORDS = (
    "走", "跑", "冲", "转身", "回头", "抬头", "低头", "抬手", "伸手", "抓住", "抱住",
    "推开", "拉开", "递", "接", "放下", "拿起", "坐下", "站起", "开门", "关门", "推门",
    "跑过", "跨过", "蹲下", "起身", "倒下", "鼓掌", "挥手", "点头", "摇头", "笑", "哭",
)
INSERT_WORDS = ("特写", "大特写", "看清", "读", "招牌", "纸条", "手机屏", "面板", "报纸", "字幕牌")


def _clamp_int(value: Any, low: int, high: int, default: int | None = None) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        number = low if default is None else default
    return max(low, min(high, number))


def speech_seconds(text: Any) -> float:
    """一句旁白按中文语速至少要说多久（含标点停顿）。"""
    return round(float(line_seconds(spoken_text(text))), 2)


def motion_seconds(shot: dict[str, Any]) -> dict[str, float]:
    """运镜 / 动作 / 读图各自需要几秒（``timing.shot_floor`` 的短视频轻量版）。

    短视频镜头没有漫剧那套 ``shotSize/camera/action/dialogue`` 字段，
    只能从 ``videoPrompt``（和 ``imagePrompt`` 里的景别）推断。推断得粗，
    所以只当下限用，不反过来压内容。
    """
    video = str(shot.get("videoPrompt") or "")
    image = str(shot.get("imagePrompt") or "")
    text = f"{video} {image}"
    move = 0.0
    if any(word in video for word in MOVE_BIG):
        move = 3.2
    elif any(word in video for word in MOVE_SMALL):
        move = 1.8
    if any(word in text for word in INSERT_WORDS):
        move = max(move, 2.5)
    segments = [part for part in re.split(r"[；;。，,、]", text) if part.strip()]
    action_hits = sum(1 for part in segments if any(word in part for word in ACTION_WORDS))
    action = 0.0
    if action_hits:
        action = min(7.0, 2.0 + 1.1 * (action_hits - 1))
    insert = 2.5 if any(word in text for word in INSERT_WORDS) else 0.0
    return {
        "move": round(move, 2),
        "action": round(action, 2),
        "insert": round(insert, 2),
    }


def shot_floor(shot: dict[str, Any]) -> dict[str, Any]:
    """这一镜至少需要几秒，以及是被什么撑住的。

    返回 ``{"floor","speech","move","action","insert","driver","reason"}``。
    """
    speech = speech_seconds(shot.get("narration"))
    timing = motion_seconds(shot)
    candidates = {
        "speech": speech + SPEECH_PAD if speech else 0.0,
        "move": timing["move"] + 1.0 if timing["move"] else 0.0,
        "action": timing["action"] + 1.0 if timing["action"] else 0.0,
        "insert": timing["insert"] + 0.6 if timing["insert"] else 0.0,
    }
    raw = max(MIN_SHOT_SECONDS, max(candidates.values(), default=0.0))
    floor = min(MAX_SHOT_SECONDS, int(math.ceil(raw)))
    driver = max(candidates, key=lambda key: candidates[key])
    reasons = {
        "speech": f"旁白 {speech:.1f}s",
        "move": f"运镜 {timing['move']:.1f}s",
        "action": f"动作 {timing['action']:.1f}s",
        "insert": f"特写/读图 {timing['insert']:.1f}s",
    }
    return {
        "floor": floor,
        "speech": speech,
        "move": timing["move"],
        "action": timing["action"],
        "insert": timing["insert"],
        "driver": driver,
        "reason": reasons[driver],
    }


def _fit_total(values: list[int], floors: list[int], maximum: int, target: int) -> list[int]:
    """把整数秒的总和修到 target，且不越过 floor/maximum。"""
    values = list(values)
    diff = target - sum(values)
    guard = 0
    while diff and guard < 20000:
        guard += 1
        if diff > 0:
            candidates = [index for index, value in enumerate(values) if value < maximum]
            if not candidates:
                break
            index = min(candidates, key=lambda item: (values[item], item))
            values[index] += 1
            diff -= 1
        else:
            candidates = [
                index for index, value in enumerate(values)
                if value > floors[index]
            ]
            if not candidates:
                break
            index = max(
                candidates,
                key=lambda item: (values[item] - floors[item], values[item]),
            )
            values[index] -= 1
            diff += 1
    return values


def reconcile_durations(
    durations: Iterable[Any],
    shots: Iterable[dict[str, Any]],
    target: Any,
    *,
    minimum: int = MIN_SHOT_SECONDS,
    maximum: int = MAX_SHOT_SECONDS,
    shrink_only: bool = True,
) -> dict[str, Any]:
    """把镜头秒数归一到一个可执行的预算。

    和漫剧的 ``reconcile_durations`` 有一处**故意不同**：短视频默认只在
    「总和超预算」时往下压（``shrink_only=True``），不把 12 秒的内容硬拉成
    30 秒——短片的节奏比凑满时长重要。内容确实太少时，报告里会提示加镜头，
    而不是把每一镜拖成慢镜头。

    单镜仍夹在 4–12 秒；旁白念不完的镜头有更高的下限，这个下限不会被压掉。
    """
    shots = [shot if isinstance(shot, dict) else {} for shot in (shots or [])]
    model = [
        _clamp_int(value, minimum, maximum, minimum)
        for value in (durations or [])
    ]
    if not shots:
        return {
            "durations": [],
            "floors": [],
            "speechSeconds": [],
            "target": 0,
            "total": 0,
            "speechTotal": 0.0,
            "deviation": 0,
            "overBudget": False,
            "underBudget": False,
            "changed": False,
            "notes": [],
        }
    if len(model) < len(shots):
        model.extend([minimum] * (len(shots) - len(model)))
    model = model[: len(shots)]
    floors: list[int] = []
    speeches: list[float] = []
    for shot in shots:
        info = shot_floor(shot)
        floors.append(max(minimum, info["floor"]))
        speeches.append(info["speech"])
    planned = [max(model[index], floors[index]) for index in range(len(shots))]
    try:
        raw_target = int(round(float(target)))
    except (TypeError, ValueError):
        raw_target = minimum * len(shots)
    budget = max(minimum * len(shots), min(maximum * len(shots), raw_target))
    notes: list[str] = []

    if sum(planned) > budget:
        ratio = budget / float(sum(planned))
        values = [
            max(floors[index], min(maximum, int(math.floor(planned[index] * ratio))))
            for index in range(len(shots))
        ]
        values = _fit_total(values, floors, maximum, budget)
        notes.append(f"总时长 {sum(planned)}s 超过预算 {budget}s，按比例压到 {sum(values)}s")
    elif not shrink_only and sum(planned) < budget:
        values = _fit_total(list(planned), floors, maximum, budget)
        notes.append(f"总时长 {sum(planned)}s 少于预算 {budget}s，已补到 {sum(values)}s")
    else:
        values = list(planned)

    for index, value in enumerate(values):
        if value != model[index] and value == floors[index] and floors[index] > model[index]:
            info = shot_floor(shots[index])
            notes.append(
                f"s{index + 1:02d} 的下限是 {floors[index]}s（{info['reason']}），"
                f"模型给的是 {model[index]}s，已抬到下限"
            )
    return {
        "durations": values,
        "floors": floors,
        "speechSeconds": [round(value, 2) for value in speeches],
        "target": budget,
        "total": sum(values),
        "speechTotal": round(sum(speeches), 2),
        "deviation": sum(values) - budget,
        "overBudget": sum(floors) > budget,
        "underBudget": sum(values) < budget,
        "changed": values != model,
        "notes": notes,
    }


# ----------------------------------------------------------------------
# 三级体检
# ----------------------------------------------------------------------
def _issue(level: str, code: str, message: str, shot_id: str = "") -> dict[str, str]:
    return {"level": level, "code": code, "message": message, "shotId": str(shot_id or "")}


def _summary(issues: list[dict[str, str]]) -> dict[str, int]:
    errors = sum(1 for item in issues if item["level"] == "error")
    warnings = sum(1 for item in issues if item["level"] == "warning")
    infos = sum(1 for item in issues if item["level"] == "info")
    return {"errors": errors, "warnings": warnings, "infos": infos}


def _shots(project: dict[str, Any]) -> list[dict[str, Any]]:
    return [shot for shot in (project.get("shots") or []) if isinstance(shot, dict)]


def _duration(shot: dict[str, Any]) -> int:
    return _clamp_int(shot.get("duration"), MIN_SHOT_SECONDS, MAX_SHOT_SECONDS, 5)


def _cast_map(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(member.get("id")): member
        for member in (project.get("cast") or [])
        if isinstance(member, dict)
    }


def _valid_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def audit_script(project: dict[str, Any]) -> dict[str, Any]:
    """脚本阶段：还没花钱，先把「念不完 / 没钩子 / 提示词写错」挑出来。"""
    shots = _shots(project)
    issues: list[dict[str, str]] = []
    if not shots:
        issues.append(_issue("error", "no_shots", "还没有分镜：先生成脚本。"))
    elif len(shots) < MIN_SHOTS:
        issues.append(_issue("error", "too_few_shots", f"只有 {len(shots)} 个镜头，短视频至少需要 {MIN_SHOTS} 个。"))
    if len(shots) > MAX_SHOTS:
        issues.append(_issue("error", "too_many_shots", f"有 {len(shots)} 个镜头，超过上限 {MAX_SHOTS}；拆成两条更好。"))

    cast = _cast_map(project)
    style_key = str(project.get("styleKey") or "")
    onscreen_seen: dict[str, str] = {}
    planned = 0
    speech_total = 0.0
    for index, shot in enumerate(shots, start=1):
        shot_id = str(shot.get("id") or f"s{index:02d}")
        duration = _duration(shot)
        planned += duration
        narration = _valid_text(shot.get("narration"))
        onscreen = _valid_text(shot.get("onScreenText"))
        image_prompt = _valid_text(shot.get("imagePrompt"))
        video_prompt = _valid_text(shot.get("videoPrompt"))
        info = shot_floor(shot)
        speech_total += info["speech"]

        if not image_prompt:
            issues.append(_issue("error", "empty_image_prompt", f"{shot_id} 没有首帧提示词，Seedream 不知道画什么。", shot_id))
        if info["speech"] > MAX_SHOT_SECONDS - 0.2:
            issues.append(
                _issue(
                    "error",
                    "speech_too_long",
                    f"{shot_id} 的旁白按语速要 {info['speech']:.1f}s，超过单镜上限 {MAX_SHOT_SECONDS}s；拆成两镜或删句。",
                    shot_id,
                )
            )
        elif info["floor"] > duration:
            issues.append(
                _issue(
                    "error",
                    "too_short_for_content",
                    f"{shot_id} 只有 {duration}s，但这一镜至少需要 {info['floor']}s（{info['reason']}）；"
                    "先加时长或删内容。",
                    shot_id,
                )
            )
        elif info["speech"] and info["speech"] > duration - 0.6:
            issues.append(
                _issue(
                    "warning",
                    "speech_dense",
                    f"{shot_id} 的旁白要念 {info['speech']:.1f}s，只剩 {max(0, duration - info['speech']):.1f}s 给动作和呼吸。",
                    shot_id,
                )
            )

        if len(onscreen) > 20:
            issues.append(_issue("error", "onscreen_too_long", f"{shot_id} 的画面大字 {len(onscreen)} 字，超过 20 字会糊成一团。", shot_id))
        elif len(onscreen) > 14:
            issues.append(_issue("warning", "onscreen_long", f"{shot_id} 的画面大字 {len(onscreen)} 字，建议压到 14 字以内。", shot_id))
        if onscreen:
            key = onscreen.lower()
            if key in onscreen_seen:
                issues.append(_issue("warning", "onscreen_duplicate", f"{shot_id} 的画面大字和 {onscreen_seen[key]} 重复了。", shot_id))
            else:
                onscreen_seen[key] = shot_id

        if any(word in image_prompt for word in MOTION_WORDS):
            issues.append(
                _issue(
                    "warning",
                    "prompt_motion_words",
                    f"{shot_id} 的首帧提示词里写了运镜。首帧是一张静帧，运镜写进 videoPrompt 才有用。",
                    shot_id,
                )
            )
        if any(word in f"{image_prompt} {video_prompt}" for word in TEXT_WORDS):
            issues.append(
                _issue(
                    "warning",
                    "prompt_text_words",
                    f"{shot_id} 的提示词里提到文字/水印；模型可能真的把字画进画面，字幕请交给合成阶段。",
                    shot_id,
                )
            )
        if any(word in video_prompt for word in CUT_WORDS):
            issues.append(
                _issue(
                    "warning",
                    "video_prompt_cut",
                    f"{shot_id} 的运动提示词里写了切镜/换场景；Seedance 单镜做不到，结尾会跳。",
                    shot_id,
                )
            )
        cast_ids = [str(item) for item in (shot.get("castIds") or []) if str(item).strip()]
        if len(cast_ids) > 4:
            issues.append(_issue("error", "cast_too_many", f"{shot_id} 绑了 {len(cast_ids)} 个角色，单镜最多参考 4 个。", shot_id))
        for cast_id in cast_ids:
            member = cast.get(cast_id)
            if member is None:
                issues.append(_issue("error", "unknown_cast", f"{shot_id} 引用了不存在的角色 {cast_id}。", shot_id))
                continue
            if not (member.get("selectedImageId") or member.get("candidates")):
                issues.append(
                    _issue(
                        "warning",
                        "cast_without_reference",
                        f"{shot_id} 的角色「{member.get('name') or cast_id}」还没有候选图；出首帧时不会带上参考。",
                        shot_id,
                    )
                )
        prompt_all = f"{image_prompt}\n{video_prompt}"
        conflicts = style_conflict_words(prompt_all, style_key) if style_key else []
        if conflicts:
            issues.append(
                _issue(
                    "warning",
                    "prompt_style_words",
                    f"{shot_id} 的提示词里混进了别的画风词（{'、'.join(conflicts[:3])}），生成时会以画风预设为准。",
                    shot_id,
                )
            )

    if shots:
        first = shots[0]
        first_text = _valid_text(first.get("narration")) + _valid_text(first.get("onScreenText"))
        if not _valid_text(project.get("hook")) and not first_text:
            issues.append(_issue("error", "no_hook", "第一镜没有旁白也没有大字，前 3 秒没有钩子。"))
        last = shots[-1]
        if not (_valid_text(last.get("narration")) or _valid_text(last.get("onScreenText"))):
            issues.append(_issue("warning", "last_shot_flat", "最后一镜没有旁白/大字，结尾可能收不住。"))

    try:
        target = int(round(float(project.get("targetDuration") or 0)))
    except (TypeError, ValueError):
        target = 0
    if target and shots:
        if planned < target * 0.75 and target - planned >= 4:
            issues.append(
                _issue(
                    "warning",
                    "budget_under",
                    f"计划 {planned}s，比目标 {target}s 少 {target - planned}s；加镜头比把每镜拖长更好。",
                )
            )
        elif planned > target * 1.2 and planned - target >= 4:
            issues.append(
                _issue(
                    "warning",
                    "budget_over",
                    f"计划 {planned}s，比目标 {target}s 多 {planned - target}s；要么删镜，要么把目标时长改到 {planned}s。",
                )
            )
        if sum(info["floor"] for info in (shot_floor(shot) for shot in shots)) > target:
            issues.append(
                _issue(
                    "warning",
                    "speech_over_budget",
                    f"按台词和运镜算，这些镜头至少要 {sum(shot_floor(shot)['floor'] for shot in shots)}s，"
                    f"已经超过目标 {target}s；需要删句或减少镜头。",
                )
            )

    title = _valid_text(project.get("title"))
    caption = _valid_text(project.get("caption"))
    hashtags = project.get("hashtags") or []
    if len(title) > 80:
        issues.append(_issue("error", "title_too_long", f"标题 {len(title)} 字，B 站上限 80 字。"))
    elif len(title) > 40:
        issues.append(_issue("warning", "title_long", f"标题 {len(title)} 字，短视频标题建议 40 字以内。"))
    if len(caption) > 1000:
        issues.append(_issue("error", "caption_too_long", "发布文案超过 1000 字，抖音会截断。"))
    elif len(caption) > 300:
        issues.append(_issue("warning", "caption_long", f"发布文案 {len(caption)} 字，建议压到 300 字以内。"))
    if len(hashtags) > 10:
        issues.append(_issue("error", "too_many_tags", f"有 {len(hashtags)} 个标签，B 站最多 10 个。"))
    elif 0 < len(hashtags) < 3:
        issues.append(_issue("warning", "few_tags", f"只有 {len(hashtags)} 个标签，建议 3–6 个。"))

    return {
        "stage": "script",
        "ok": not any(item["level"] == "error" for item in issues),
        "issues": issues,
        "counts": _summary(issues),
        "stats": {
            "shots": len(shots),
            "plannedSeconds": planned,
            "speechSeconds": round(speech_total, 2),
            "targetSeconds": target,
            "deviationSeconds": planned - target if target else 0,
            "estimatedImageCalls": len(shots),
        },
    }


def audit_generation(
    project: dict[str, Any],
    images: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """生成阶段：出视频前检查首帧、参考图、画风、时长。

    ``images`` 是 ``{imageId: {"exists": bool, "styleKey": str}}``；
    缺这个映射时只做不依赖资产库的检查。
    """
    images = images or {}
    shots = _shots(project)
    issues: list[dict[str, str]] = []
    if not shots:
        issues.append(_issue("error", "no_shots", "还没有分镜。"))
    style_key = str(project.get("styleKey") or "")
    cast = _cast_map(project)
    ready = 0
    missing = 0
    pending_seconds = 0
    for index, shot in enumerate(shots, start=1):
        shot_id = str(shot.get("id") or f"s{index:02d}")
        duration = _duration(shot)
        info = shot_floor(shot)
        if info["speech"] > MAX_SHOT_SECONDS - 0.2:
            issues.append(
                _issue(
                    "error",
                    "speech_too_long",
                    f"{shot_id} 的旁白按语速要 {info['speech']:.1f}s，超过单镜上限 {MAX_SHOT_SECONDS}s；拆成两镜。",
                    shot_id,
                )
            )
        elif info["floor"] > duration:
            issues.append(
                _issue(
                    "error",
                    "too_short_for_content",
                    f"{shot_id} 只有 {duration}s，至少需要 {info['floor']}s（{info['reason']}）。",
                    shot_id,
                )
            )
        image_id = str(shot.get("imageId") or "")
        if not image_id:
            missing += 1
            issues.append(_issue("error", "no_frame", f"{shot_id} 还没有首帧；先出图再生成视频。", shot_id))
        else:
            ready += 1
            image = images.get(image_id)
            if image is not None:
                if not image.get("exists", False):
                    issues.append(_issue("error", "missing_frame_file", f"{shot_id} 的首帧文件不在影像库里，请重新生成。", shot_id))
                image_style = str(image.get("styleKey") or "")
                if style_key and image_style and image_style != style_key:
                    issues.append(
                        _issue(
                            "error",
                            "frame_style_mismatch",
                            f"{shot_id} 的首帧是「{image_style}」画风，项目现在是「{style_key}」；重出首帧再生成视频。",
                            shot_id,
                        )
                    )
            if shot.get("status") in {"queued", "running"}:
                issues.append(_issue("info", "video_running", f"{shot_id} 的视频任务还在跑，等状态刷新。", shot_id))
            elif shot.get("status") == "succeeded" and shot.get("videoId"):
                continue
            if not (shot.get("videoId") and shot.get("status") == "succeeded"):
                pending_seconds += duration
        cast_ids = [str(item) for item in (shot.get("castIds") or []) if str(item).strip()]
        if len(cast_ids) > 4:
            issues.append(_issue("error", "cast_too_many", f"{shot_id} 绑了 {len(cast_ids)} 个角色，单镜最多参考 4 个。", shot_id))
        for cast_id in cast_ids:
            member = cast.get(cast_id)
            if member is None:
                issues.append(_issue("error", "unknown_cast", f"{shot_id} 引用了不存在的角色 {cast_id}。", shot_id))
                continue
            if not (member.get("selectedImageId") or member.get("candidates")):
                issues.append(
                    _issue(
                        "error",
                        "cast_without_reference",
                        f"{shot_id} 的角色「{member.get('name') or cast_id}」没有候选图；先抽卡选一张，否则出图不带参考。",
                        shot_id,
                    )
                )
    pending_shots = sum(
        1
        for shot in shots
        if not (shot.get("videoId") and shot.get("status") == "succeeded")
    )
    if pending_shots >= 4:
        issues.append(
            _issue(
                "warning",
                "batch_large",
                f"本次有 {pending_shots} 镜待生成；建议先跑 2–3 镜确认画风和节奏，再批量。",
            )
        )
    return {
        "stage": "generation",
        "ok": not any(item["level"] == "error" for item in issues),
        "issues": issues,
        "counts": _summary(issues),
        "stats": {
            "shots": len(shots),
            "readyShots": ready,
            "missingFrames": missing,
            "pendingSeconds": pending_seconds,
            "estimatedCostYuan": round(pending_seconds * VIDEO_PRICE_PER_SECOND_YUAN, 2),
        },
    }

def audit_delivery(
    project: dict[str, Any],
    files: dict[str, bool] | None = None,
    *,
    final_duration: float = 0.0,
) -> dict[str, Any]:
    """交付阶段：成片、字幕、封面、标题/文案/标签。发布前最后一道。"""
    files = files or {}
    issues: list[dict[str, str]] = []
    duration = float(final_duration or project.get("finalDuration") or 0)
    if not files.get("final"):
        issues.append(_issue("error", "no_final", "还没有合成成片 final.mp4。"))
    elif duration <= 0:
        issues.append(_issue("error", "invalid_final", "成片时长读不出来；可能文件损坏，重新合成一次。"))
    elif duration < 5:
        issues.append(_issue("error", "final_too_short", f"成片只有 {duration:.1f}s，平台通常不收 5 秒以下的视频。"))
    elif duration > 180:
        issues.append(_issue("error", "final_too_long", f"成片 {duration:.1f}s，超过 3 分钟；短视频建议 15–90 秒。"))

    try:
        target = int(round(float(project.get("targetDuration") or 0)))
    except (TypeError, ValueError):
        target = 0
    if target and duration > 0 and abs(duration - target) > max(10, target * 0.6):
        issues.append(
            _issue(
                "warning",
                "duration_drift",
                f"成片 {duration:.1f}s，和目标 {target}s 差得有点多；检查是不是有镜头没生成或被裁掉。",
            )
        )
    if not files.get("subtitles"):
        issues.append(_issue("warning", "no_subtitles", "成片既没烧字幕也没有 srt；短视频静音观看比例高，建议补上。"))
    if not files.get("cover"):
        issues.append(_issue("warning", "no_cover", "没有竖版封面；发布时用第一帧做封面会显得很随便。"))
    if not files.get("coverBili"):
        issues.append(_issue("info", "no_cover_bili", "没有 16:9 封面；B 站投稿会退回用竖版封面裁切。"))
    if not files.get("package"):
        issues.append(_issue("info", "no_package", "还没有生成发布包；投稿前会先生成。"))

    title = _valid_text(project.get("title"))
    caption = _valid_text(project.get("caption"))
    hashtags = project.get("hashtags") or []
    if not title:
        issues.append(_issue("error", "no_title", "标题是空的。"))
    elif len(title) > 80:
        issues.append(_issue("error", "title_too_long", f"标题 {len(title)} 字，B 站上限 80 字。"))
    if len(caption) > 1000:
        issues.append(_issue("error", "caption_too_long", "发布文案超过 1000 字，抖音会截断。"))
    elif not caption:
        issues.append(_issue("warning", "no_caption", "发布文案是空的；平台会拿标题顶上。"))
    if len(hashtags) > 10:
        issues.append(_issue("error", "too_many_tags", f"有 {len(hashtags)} 个标签，B 站最多 10 个。"))
    elif len(hashtags) < 3:
        issues.append(_issue("warning", "few_tags", f"只有 {len(hashtags)} 个标签，建议 3–6 个。"))
    issues.append(_issue("info", "ai_label", "发布时按平台当期规则勾选/标注 AI 生成内容，并确认音乐与肖像授权。"))

    return {
        "stage": "delivery",
        "ok": not any(item["level"] == "error" for item in issues),
        "issues": issues,
        "counts": _summary(issues),
        "stats": {
            "duration": round(duration, 2),
            "targetSeconds": target,
            "shots": len(_shots(project)),
        },
    }


def run(project: dict[str, Any], stage: str, **kwargs: Any) -> dict[str, Any]:
    """按阶段跑体检；未知阶段退回脚本阶段。"""
    key = str(stage or "script").strip().lower()
    if key in {"generation", "video", "shots"}:
        return audit_generation(project, kwargs.get("images"))
    if key in {"delivery", "publish", "final"}:
        return audit_delivery(
            project,
            kwargs.get("files"),
            final_duration=float(kwargs.get("final_duration") or 0),
        )
    return audit_script(project)
