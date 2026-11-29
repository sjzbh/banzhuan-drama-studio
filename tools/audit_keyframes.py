"""关键帧解剖审核：多余的手、手穿过身体、左右手、抓握关系。

生成首帧/关键帧时最容易出的错，肉眼要放大才看得见，但一到视频里就会穿帮：

- 一只手被画成另一只（左右手镜像）；
- 老师抓着织雪，织雪胸口却多出一只手；
- 手从衣服/身体里穿出来、六指、手指融合。

做法是两遍：先整图找人和明显问题，再按人物框放大，逐个数「手掌 / 手臂」，
对不上的手掌就是穿模或多余的手。整图那遍会漏掉胸口那只小手，放大才看得见。

用法：

    python tools/audit_keyframes.py --shot 产线/manju_v2/shots/ep0001_s01_breakin.json
    python tools/audit_keyframes.py --image 产线/manju_v2/work/EP0001-S01/keyframes/FC.png \
        --expect "老师右手抓着织雪后领，左手垂在身侧"
    python tools/audit_keyframes.py --image ... --fast   # 只跑整图那遍，省 token

只调用 DeepSeek 视觉模型，不生成图片；有 error 时退出码为 1。
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.config import Config  # noqa: E402

FRAME_PROMPT = """你是分镜关键帧的解剖与连续性审核。只根据这张图回答，不要凭常识补全。

这一帧的文字描述（供对照，不要盲信）：
{expect}

上一帧的描述（如果有）：
{previous}

请检查：
1. 画面里有几个人、各自是谁、在画面什么位置；
2. 每个人的手：能数出几只、分别在哪、有没有手从衣服或身体里穿出来、
   多出来的手/第三只手、六指、手指融合；
3. 左右手：描述里写了左右手时，画面是否相符；
4. 抓握关系：谁抓着谁/什么，手在衣服外侧还是内侧；
5. 明显穿模：手臂穿过身体、两个人身体融合、衣物与手混在一起。

只输出 JSON：
{{
  "people": [{{"who": "名字或描述", "hands": 2}}],
  "issues": [
    {{"type": "extra_hand|hand_through_body|handedness|grip|clip|other",
      "who": "谁", "detail": "一句话说清哪里不对", "severity": "error|warn"}}
  ],
  "summary": "一句话结论"
}}
没有问题 issues 为空。拿不准的写 warn，不要编造。"""

HAND_PROMPT = """只根据这张放大图回答（画面里可能有一个人或局部）：
1. 数出能看到的**所有手掌**，逐个说明位置；
2. 数出与它们相连的**小臂/手臂**；
3. 有没有哪只手掌找不到连接的手臂，或者从衣服/胸口里长出来？它在谁的什么位置？

注意：手臂被纸张、身体、衣袖正常遮挡**不算**「从身体里长出来」；
只有手掌四周都看不到手臂、而且明显是从布料或皮肤里穿出来时才算。

只输出 JSON：
{{"hands": ["..."], "arms": ["..."], "detached": ["..."], "issues": [
  {{"type": "extra_hand|hand_through_body|handedness|clip",
    "who": "", "detail": "", "severity": "error|warn"}}
]}}"""

BOX_PROMPT = """列出画面里所有人物，给出每个人的归一化包围框（左上角与右下角，0–1 的坐标）。
只输出 JSON：{"people":[{"who":"","box":[x1,y1,x2,y2]}]}"""


def _encode_image(image, max_side: int = 768) -> str:
    image = image.convert("RGB")
    image.thumbnail((max_side, max_side))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def _parse(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("视觉模型没有返回 JSON")
    return json.loads(text[start:end + 1])


def _ask(config: Config, image_uri: str, prompt: str) -> dict:
    settings = config.load_settings()
    key, _source = config.deepseek_api_key()
    if not key:
        raise RuntimeError("没有配置 DeepSeek Key，无法做视觉审核")
    payload = {
        "model": settings["deepseek_model"],
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_uri}},
                ],
            }
        ],
        "temperature": 0,
        "max_tokens": 4000,
    }
    content = ""
    for budget in (4000, 7000):
        payload["max_tokens"] = budget
        request = urllib.request.Request(
            str(settings["deepseek_base_url"]).rstrip("/") + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        )
        with urllib.request.urlopen(request, timeout=180) as response:
            body = json.loads(response.read().decode("utf-8"))
        content = str(body["choices"][0]["message"].get("content") or "").strip()
        if content:
            break
    if not content:
        raise RuntimeError("视觉模型返回空内容（推理占满 max_tokens）")
    return _parse(content)


def _crop(image, box: list[float], margin: float = 0.12):
    width, height = image.size
    try:
        x1, y1, x2, y2 = (float(value) for value in box[:4])
    except (TypeError, ValueError):
        return None
    if x2 <= x1 or y2 <= y1:
        return None
    pad_x = (x2 - x1) * margin
    pad_y = (y2 - y1) * margin
    left = max(0, int((x1 - pad_x) * width))
    top = max(0, int((y1 - pad_y) * height))
    right = min(width, int((x2 + pad_x) * width))
    bottom = min(height, int((y2 + pad_y) * height))
    if right - left < 40 or bottom - top < 40:
        return None
    return image.crop((left, top, right, bottom))


def audit(config: Config, path: Path, expect: str = "", previous: str = "", deep: bool = True) -> dict:
    from PIL import Image

    with Image.open(path) as handle:
        image = handle.convert("RGB")
    frame_uri = _encode_image(image, 1024)
    result = _ask(
        config,
        frame_uri,
        FRAME_PROMPT.format(
            expect=expect or "（没有写描述，只查画面本身是否自洽）",
            previous=previous or "（无）",
        ),
    )
    issues = list(result.get("issues") or [])
    if not deep:
        result["issues"] = issues
        return result

    # 单独一次短请求拿人物框：把「找框」和「查解剖」放在同一个长提示里，
    # 推理模型会把 token 预算耗在找框上，content 直接为空。
    boxes: list[dict] = []
    try:
        detected = _ask(config, frame_uri, BOX_PROMPT)
        boxes = [item for item in detected.get("people") or [] if isinstance(item, dict)]
    except (RuntimeError, ValueError):
        boxes = [item for item in result.get("people") or [] if isinstance(item, dict)]

    for person in boxes:
        crop = _crop(image, person.get("box") or [])
        if crop is None:
            continue
        try:
            hand = _ask(config, _encode_image(crop, 768), HAND_PROMPT)
        except (RuntimeError, ValueError):
            continue
        for item in hand.get("issues") or []:
            if isinstance(item, dict):
                item.setdefault("who", str(person.get("who") or ""))
                item["detail"] = f"{person.get('who') or '?'}：{item.get('detail') or ''}"
                issues.append(item)
        for detail in hand.get("detached") or []:
            issues.append(
                {
                    "type": "hand_through_body",
                    "who": str(person.get("who") or ""),
                    "detail": f"{person.get('who') or '?'}：{detail}",
                    "severity": "error",
                }
            )
    # 去掉完全重复的条目，以及同一个人重复报的「手穿身体」（放大时会报很多次）
    seen: set[tuple[str, str]] = set()
    seen_through: set[str] = set()
    unique = []
    for item in issues:
        key = (str(item.get("type")), str(item.get("detail")))
        if key in seen:
            continue
        if str(item.get("type")) == "hand_through_body":
            who_key = str(item.get("who") or item.get("detail") or "")[:20]
            if who_key in seen_through:
                continue
            seen_through.add(who_key)
        seen.add(key)
        unique.append(item)
    result["issues"] = unique
    return result


def _report(label: str, result: dict) -> int:
    people = result.get("people") or []
    issues = result.get("issues") or []
    errors = [item for item in issues if item.get("severity") == "error"]
    heads = "、".join(
        f"{p.get('who') or '?'}（{p.get('hands') if p.get('hands') is not None else '?'} 手）"
        for p in people
        if isinstance(p, dict)
    )
    print(f"{label}  人物：{heads or '未识别'}  问题：{len(issues)}")
    for item in issues:
        mark = "ERROR" if item.get("severity") == "error" else "warn "
        print(f"  [{mark}] {item.get('type')} {item.get('who') or ''}：{item.get('detail')}")
    if result.get("summary"):
        print(f"  → {result['summary']}")
    return 1 if errors else 0


def _shot_config(shot_path: Path) -> Config:
    root = shot_path.parent.parent
    config_path = root / "config.json"
    vault = Path(os.path.expandvars(r"%LOCALAPPDATA%\PromptDarkroom\vault"))
    if config_path.exists():
        try:
            manju = json.loads(config_path.read_text(encoding="utf-8"))
            candidate = manju.get("darkroom", {}).get("vault_arg") or ""
            if candidate:
                vault = Path(os.path.expandvars(candidate))
        except (OSError, ValueError):
            pass
    return Config(vault_dir=vault)


def main() -> int:
    parser = argparse.ArgumentParser(description="关键帧解剖审核")
    parser.add_argument("--shot", help="镜头 JSON（逐帧审核）")
    parser.add_argument("--work", help="工作目录（默认 work/<shot_id>）")
    parser.add_argument("--image", action="append", default=[], help="单张图片，可重复")
    parser.add_argument("--expect", default="", help="单张图片的文字描述")
    parser.add_argument("--fast", action="store_true", help="只跑整图，不放大逐人查手")
    args = parser.parse_args()

    failures = 0
    if args.shot:
        shot_path = Path(args.shot)
        shot = json.loads(shot_path.read_text(encoding="utf-8"))
        shot_id = str(shot.get("shot_id") or shot_path.stem)
        work = Path(args.work) if args.work else shot_path.parent.parent / "work" / shot_id
        config = _shot_config(shot_path)
        previous = ""
        for keyframe in shot.get("keyframes") or []:
            image = work / "keyframes" / f"{keyframe.get('id')}.png"
            if not image.exists():
                print(f"{keyframe.get('id')}  缺图：{image}")
                failures += 1
                continue
            result = audit(
                config, image, str(keyframe.get("prompt") or ""), previous, deep=not args.fast
            )
            failures += _report(f"{keyframe.get('id')}  {image.name}", result)
            previous = str(keyframe.get("prompt") or "")
        return 1 if failures else 0

    if not args.image:
        parser.print_help()
        return 2
    vault = Path(os.path.expandvars(r"%LOCALAPPDATA%\PromptDarkroom\vault"))
    config = Config(vault_dir=vault)
    for raw in args.image:
        path = Path(raw)
        if not path.exists():
            print(f"缺图：{path}")
            failures += 1
            continue
        result = audit(config, path, args.expect, deep=not args.fast)
        failures += _report(path.name, result)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
