"""视觉审核：拿能看图的模型检查首帧/成片的调度。

为什么不能只数人头：
- 背景有路人时，画面 3 人可能完全合法；
- 三个角色里「织雪」被画成「星瑕」时，也还是 3 个人，但角色是错的。
所以这里让模型**逐个人物认领角色**，再由代码核对：每个该出现的角色恰好一次，
路人只允许在背景，前景不许有来路不明的大头。

用 DeepSeek 的 flash 模型（实测支持图片输入）。注意它是**推理模型**：
max_tokens 给小了会把预算全花在 reasoning 上、content 返回空，所以从 3000 起。
"""

from __future__ import annotations

import base64
import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .providers import _opener_for

VISION_PROMPT = """你是分镜质检。只根据这张图回答，不要凭常识补全。

本镜应该出现的角色（只能从这些人里认领）：
{cast_block}

请把画面里**所有能看到的人**都列出来，包括只露后脑、肩膀或局部的人：
- 是上面列出的角色 → who 填角色名；
- 明显是背景路人（不是任何列出的角色）→ who 填「路人」；
- 拿不准 → who 填「不确定」，并在 desc 里写依据。

只输出一个 JSON：
{{
  "people": [
    {{
      "who": "角色名 / 路人 / 不确定",
      "desc": "一句话外形，例如 红发马尾女子、灰衬衫短发少年",
      "position": "前景 / 中景 / 背景",
      "back": false,
      "facingCamera": false,
      "seated": true
    }}
  ],
  "facingEachOther": false,
  "issues": ["用一句中文说清问题，没有就空数组"]
}}
"""


FRAME_REVIEW_PROMPT = """你是短视频首帧质检。只根据这张图回答，不要凭常识补全，不要评价剧情。

本镜预期：
{expectation}

本镜允许出现的角色（只能从这些人里认领）：
{cast_block}

逐项检查：
1. 人数：画面里只能有 1 个少女；背景也不能有其他人，包括只露手、肩膀、后脑或局部的人。手部特写允许脸不入画，但仍然只能有她自己的两只手。
2. 手：数清画面里看得见的手/手臂；只能有她自己的两只手；不能有第三只手、另一双手、多余手指、断手、六指、左右手错位。
3. 比例：头身比、肩宽、手臂长度、手掌大小是否自然；是否大头、小短手、幼儿化、长颈、身体被拉长；水壶/刀/砧板等道具与手的大小比例是否正常。
4. 视线：如果脸可见，她是否看镜头/与镜头对视；应该看植物、手、桌面或地面。脸不可见时写 not_applicable。
5. 文字/水印/边框/UI，以及画面里不属于本镜的其他人或物品。

只输出一个 JSON：
{{
  "verdict": "pass / warn / fail",
  "people_count": 1,
  "hands": {{"visible_hand_count": 2, "extra_hands": false, "notes": ""}},
  "proportion": {{"natural": true, "issues": []}},
  "gaze": {{"looks_at_camera": false, "target": "植物 / 手 / 桌面 / 地面 / not_applicable", "not_applicable": false}},
  "issues": [
    {{"code": "extra_hand / extra_person / proportion / gaze / text / other", "level": "error / warning", "message": "一句中文说清"}}
  ],
  "summary": "一句话结论"
}}
"""

SHOT_REVIEW_PROMPT = """你是漫剧关键帧复查员。只根据这张候选图、镜头契约与参考包判断，不要凭常识补全，不要评价剧情好坏。

镜头契约（这一镜必须怎么拍）：
{contract_block}

参考包（这一镜绑定的人物/服装/场景/道具/画风/反向约束）：
{pack_brief}

本镜角色：
{cast_block}

逐项核对以下槽位，能看见就判，看不见或画面里不涉及就判 ok 并在 note 写「不适用」：
1. shot_size：景别、人物占画面比例是否符合镜头契约；
2. camera_angle / axis：机位、朝向、轴线与契约是否一致；
3. lighting：光线方向、明暗、时间感是否符合契约；
4. location_anchors：场景锚点（门、窗、招牌等）是否出现且没被替换；
5. identity：每个绑定角色的脸型、发型、体型、身份特征是否与参考包身份槽位一致，是否重复出现或混入陌生人；
6. outfit：服装颜色、款式是否符合参考包服装槽位；
7. prop：道具外形、颜色、材质、持有人说是否符合参考包道具槽位，是否被画成禁止的样子；
8. style：画风、色板是否贴合参考包画风槽位；
9. negative：是否出现参考包反向槽位禁止的内容（文字/水印/多余人物/现代物品等）；
10. people：画面总人数是否等于本镜绑定角色数（背景路人也要指出）。

只输出一个 JSON：
{{
  "verdict": "pass / warn / fail",
  "checks": [
    {{"slot": "shot_size / camera_angle / lighting / location_anchors / identity / outfit / prop / style / negative / people", "ok": true, "note": "一句中文"}}
  ],
  "issues": [
    {{
      "code": "shot_size / identity / outfit / prop / style / negative / people / other",
      "slot": "shot_size / identity / outfit / location / prop / style / negative / other",
      "level": "error / warning",
      "message": "一句中文说清哪里不对",
      "correction": "一句中文说清下一轮怎么改"
    }}
  ],
  "summary": "一句话结论"
}}
硬错误用 error（会判 fail），轻微偏差用 warning；完全符合时 issues 为空数组。
"""

EXPRESSION_EMOTIONS = (
    "开心", "愤怒", "悲伤", "惊讶", "恐惧", "疑惑",
    "无语", "尴尬", "得意", "呆滞", "晕眩", "平静",
)

EXPRESSION_DEVICES = (
    "白眼", "圈圈眼", "星星眼", "汗滴问号等符号", "Q版二头身", "纸片表情", "无",
)

# 2026-11-28 实测（21 张样本剧截图，1024px）：情绪 16/21，表现手法 15/21；
# 用 3000→4200 token 重试后，两例「推理占满、content 为空」也能救回。
EXPRESSION_PROMPT = """看这张影视截图，只回答画面里**最明显的那个人物**的状态。

情绪只能从下面选一个：{emotions}
表现手法可多选：{devices}

注意：这是 3D 国漫，人物可能是 3D 的，也可能被换成了 Q 版二头身、纸片表情、或眼睛被换成 2D 符号。
不要靠字幕判断情绪，只看脸和身上的符号。

只输出一个 JSON：
{{"emotion": "从情绪表里选一个", "intensity": 1-5, "devices": ["从表现手法里选"], "evidence": "一句话，指出眼睛/嘴/符号", "confidence": 0-1}}
"""


LOOK_PROMPT = """看这张角色图，只提取画面主体人物**可见的外形**。不要评价、不要猜性格、剧情、关系或画风。

只输出一个 JSON：
{
  "people": "人群：只能从 男童/女童/少年/少女/女性青年/男性青年/女性中年/男性中年/女性老人/男性老人 里选一个",
  "face": "脸型/五官/肤色/年龄感，例如：窄长脸，单眼皮细长眼，鼻梁高，冷白皮，二十岁上下",
  "hair": "发色/长度/发型/发饰，例如：黑色长发，低马尾，银色发夹",
  "body": "身高/体型/体态，例如：身形偏瘦，肩窄，站姿直",
  "outfitTop": "上装：外套、衬衫、校服等",
  "outfitBottom": "下装：长裤、裙子等",
  "socks": "袜子；看不见就留空",
  "shoes": "鞋子；看不见就留空",
  "accessories": "发饰、帽子、包、首饰等；看不见就留空"
}

只写看得见的特征；看不清、被挡住或画面里没有的字段写空字符串，不要编造。
如果画面里有多个人，只描述最靠前/最大的那个主体。"""

LOOK_FIELDS = (
    "people",
    "face",
    "hair",
    "body",
    "outfitTop",
    "outfitBottom",
    "socks",
    "shoes",
    "accessories",
)


def _encode(path: Path, max_side: int = 512) -> str:
    from PIL import Image

    image = Image.open(path).convert("RGB")
    image.thumbnail((max_side, max_side))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def _encode_bytes(data: bytes, max_side: int = 512) -> str:
    """直接把 zip 里读出来的字节编码成 data URL，不落临时文件。"""
    from PIL import Image

    image = Image.open(io.BytesIO(data)).convert("RGB")
    image.thumbnail((max_side, max_side))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def _cast_block(cast: list[dict[str, str]]) -> str:
    lines = []
    for item in cast:
        name = str(item.get("name") or "")
        look = str(item.get("look") or "").strip()
        lines.append(f"- {name}：{look}" if look else f"- {name}")
    return "\n".join(lines) if lines else "（本镜没有指定角色，画面里不该有人）"


class VisualAuditor:
    """用 DeepSeek 的视觉能力审一张图。"""

    def __init__(self, config: Any) -> None:
        self.config = config
        self.settings = config.load_settings()
        self.base_url = str(self.settings["deepseek_base_url"]).rstrip("/")
        self.model = str(self.settings["deepseek_model"])
        self.proxy = str(self.settings.get("network_proxy") or "").strip()
        try:
            self.key, self.key_source = config.deepseek_api_key()
        except Exception:
            self.key, self.key_source = "", "未配置"

    def available(self) -> bool:
        return bool(self.key)

    def _chat(self, prompt: str, encoded: str, max_tokens: int) -> str:
        """一次视觉调用，返回 content；错误照常抛给调用方重试。"""
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": encoded}},
                    ],
                }
            ],
            "temperature": 0,
            "max_tokens": max_tokens,
        }
        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"},
        )
        # 和 providers 一样显式绕开 Windows 系统代理，否则本机代理没开时
        # 所有视觉审核都会在连接阶段被拒（WinError 10061）。
        with _opener_for(self.proxy).open(request, timeout=240) as response:
            body = json.loads(response.read().decode("utf-8"))
        return str(body["choices"][0]["message"].get("content") or "").strip()

    def audit(self, path: Path | str, cast: list[dict[str, str]] | None = None, *, attempts: int = 2) -> dict[str, Any]:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(str(path))
        if not self.key:
            raise RuntimeError("没有配置 DeepSeek Key，无法做视觉审核")
        encoded = _encode(path)
        prompt = VISION_PROMPT.format(cast_block=_cast_block(cast or []))
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            budget = 3000 if attempt == 0 else 4200
            try:
                content = self._chat(prompt, encoded, budget)
                if not content:
                    last_error = RuntimeError("视觉模型返回空内容（推理占满 max_tokens）")
                    continue
                data = _parse_json(content)
                people = []
                for item in data.get("people") or []:
                    if not isinstance(item, dict):
                        continue
                    people.append(
                        {
                            "who": str(item.get("who") or "不确定").strip(),
                            "desc": str(item.get("desc") or "")[:60],
                            "position": str(item.get("position") or "").strip(),
                            "back": bool(item.get("back")),
                            "facingCamera": bool(item.get("facingCamera")),
                            "seated": bool(item.get("seated")),
                        }
                    )
                return {
                    "people": people,
                    "count": len(people),
                    "facingEachOther": bool(data.get("facingEachOther")),
                    "issues": [str(x) for x in (data.get("issues") or [])],
                    "raw": content[:600],
                }
            except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError) as exc:
                last_error = exc
        raise RuntimeError(f"视觉审核失败：{type(last_error).__name__}: {last_error}")

    def review_frame(
        self,
        path: Path | str,
        cast: list[dict[str, str]] | None = None,
        expectation: str = "",
        *,
        max_side: int = 1024,
        attempts: int = 2,
    ) -> dict[str, Any]:
        """审一张首帧：人数、手、比例、视线、文字/水印。

        这不是「审美评分」，而是把已知会翻车的硬错误先拦住：
        第三只手、比例漂移、看镜头、背景多一个人。
        """
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(str(path))
        if not self.key:
            raise RuntimeError("没有配置 DeepSeek Key，无法做首帧审查")
        encoded = _encode(path, max_side)
        prompt = FRAME_REVIEW_PROMPT.format(
            expectation=(expectation or "单人日常，只有少女一个人")[:1200],
            cast_block=_cast_block(cast or []),
        )
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            budget = 5200 if attempt == 0 else 7200
            try:
                content = self._chat(prompt, encoded, budget)
                if not content:
                    last_error = RuntimeError("视觉模型返回空内容（推理占满 max_tokens）")
                    continue
                data = _parse_json(content)
                issues = []
                for item in data.get("issues") or []:
                    if not isinstance(item, dict):
                        continue
                    level = str(item.get("level") or "warning").strip().lower()
                    if level not in {"error", "warning"}:
                        level = "warning"
                    issues.append(
                        {
                            "code": str(item.get("code") or "other")[:40],
                            "level": level,
                            "message": str(item.get("message") or "")[:240],
                        }
                    )
                verdict = str(data.get("verdict") or "").strip().lower()
                if verdict not in {"pass", "warn", "fail"}:
                    verdict = "fail" if any(x["level"] == "error" for x in issues) else ("warn" if issues else "pass")
                hands = data.get("hands") if isinstance(data.get("hands"), dict) else {}
                proportion = data.get("proportion") if isinstance(data.get("proportion"), dict) else {}
                gaze = data.get("gaze") if isinstance(data.get("gaze"), dict) else {}
                return {
                    "verdict": verdict,
                    "peopleCount": int(data.get("people_count") or 0),
                    "hands": {
                        "visibleHandCount": int(hands.get("visible_hand_count") or 0),
                        "extraHands": bool(hands.get("extra_hands")),
                        "notes": str(hands.get("notes") or "")[:160],
                    },
                    "proportion": {
                        "natural": bool(proportion.get("natural")),
                        "issues": [str(x)[:160] for x in (proportion.get("issues") or [])][:8],
                    },
                    "gaze": {
                        "looksAtCamera": bool(gaze.get("looks_at_camera")),
                        "target": str(gaze.get("target") or "")[:80],
                        "notApplicable": bool(gaze.get("not_applicable")),
                    },
                    "issues": issues[:12],
                    "summary": str(data.get("summary") or "")[:300],
                    "raw": content[:800],
                }
            except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError, TimeoutError) as exc:
                last_error = exc
        raise RuntimeError(f"首帧审查失败：{type(last_error).__name__}: {last_error}")

    def review_shot(
        self,
        path: Path | str,
        *,
        contract: dict[str, Any] | None = None,
        reference_pack: dict[str, Any] | None = None,
        cast: list[dict[str, str]] | None = None,
        max_side: int = 1024,
        attempts: int = 2,
    ) -> dict[str, Any]:
        """按镜头契约 + 参考包复查一张候选关键帧，返回定向修正项。"""
        from . import reference_pack as ref_pack
        from . import shot_contract as contract_layer

        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(str(path))
        if not self.key:
            raise RuntimeError("没有配置 DeepSeek Key，无法做镜头审查")
        encoded = _encode(path, max_side)
        contract_data = contract if isinstance(contract, dict) else {}
        contract_block = contract_layer.prompt_block(contract_data, force=True)
        if not contract_block:
            contract_block = "（镜头契约缺失：按画面人物、服装、场景与道具本身核对一致性）"
        prompt = SHOT_REVIEW_PROMPT.format(
            contract_block=contract_block[:2400],
            pack_brief=ref_pack.review_brief(reference_pack)[:3000],
            cast_block=_cast_block(cast or []),
        )
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            budget = 5200 if attempt == 0 else 7200
            try:
                content = self._chat(prompt, encoded, budget)
                if not content:
                    last_error = RuntimeError("视觉模型返回空内容（推理占满 max_tokens）")
                    continue
                data = _parse_json(content)
                normalized = normalize_shot_review(data)
                normalized["raw"] = content[:800]
                return normalized
            except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError, TimeoutError) as exc:
                last_error = exc
        raise RuntimeError(f"镜头审查失败：{type(last_error).__name__}: {last_error}")

    def expression(self, path: Path | str, *, max_side: int = 1024, attempts: int = 2) -> dict[str, Any]:
        """读一张图里的情绪 + 搞笑手法（给喜剧分镜做复核用）。

        `max_side` 默认 1024：实测 512px 认情绪只有 62%，1024px 到 76%
        （21 张样本剧截图的对照，见 docs/VISION_CHECK.md）。人数审核仍走 512 就够。
        """
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(str(path))
        if not self.key:
            raise RuntimeError("没有配置 DeepSeek Key，无法读表情")
        encoded = _encode(path, max_side)
        prompt = EXPRESSION_PROMPT.format(
            emotions="、".join(EXPRESSION_EMOTIONS),
            devices="、".join(EXPRESSION_DEVICES),
        )
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            budget = 3000 if attempt == 0 else 4200
            try:
                content = self._chat(prompt, encoded, budget)
                if not content:
                    last_error = RuntimeError("视觉模型返回空内容（推理占满 max_tokens）")
                    continue
                return normalize_expression(_parse_json(content))
            except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError) as exc:
                last_error = exc
        raise RuntimeError(f"读表情失败：{type(last_error).__name__}: {last_error}")

    def describe_look(self, path: Path | str, *, max_side: int = 1024, attempts: int = 2) -> dict[str, str]:
        """从一张角色参考图里提取可见外形，给「图生图建卡」补留空项用。

        这是辅助解析，不是像素级复刻：看不清的字段留空，由人工核对。
        """
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(str(path))
        if not self.key:
            raise RuntimeError("没有配置 DeepSeek Key，无法解析参考图")
        encoded = _encode(path, max_side)
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            budget = 3000 if attempt == 0 else 4200
            try:
                content = self._chat(LOOK_PROMPT, encoded, budget)
                if not content:
                    last_error = RuntimeError("视觉模型返回空内容（推理占满 max_tokens）")
                    continue
                return normalize_look(_parse_json(content))
            except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError) as exc:
                last_error = exc
        raise RuntimeError(f"解析参考图失败：{type(last_error).__name__}: {last_error}")


    def describe_look_bytes(self, data: bytes, *, max_side: int = 1024, attempts: int = 2) -> dict[str, str]:
        """同 describe_look，但输入是图片字节（素材包在 zip 里，先不解盘）。"""
        if not self.key:
            raise RuntimeError("没有配置 DeepSeek Key，无法解析参考图")
        encoded = _encode_bytes(data, max_side)
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            budget = 3000 if attempt == 0 else 4200
            try:
                content = self._chat(LOOK_PROMPT, encoded, budget)
                if not content:
                    last_error = RuntimeError("视觉模型返回空内容（推理占满 max_tokens）")
                    continue
                return normalize_look(_parse_json(content))
            except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError) as exc:
                last_error = exc
        raise RuntimeError(f"解析参考图失败：{type(last_error).__name__}: {last_error}")


def normalize_look(data: dict[str, Any]) -> dict[str, str]:
    """把参考图解析结果收成固定的八个外形字段，全部是短文本。"""
    result: dict[str, str] = {}
    for key in LOOK_FIELDS:
        value = str(data.get(key) or "").strip()
        result[key] = value[:300]
    return result


def normalize_expression(data: dict[str, Any]) -> dict[str, Any]:
    """把视觉模型返回的 JSON 收成固定字段，越界值回落到「不确定」。"""
    emotion = str(data.get("emotion") or "").strip()
    if emotion not in EXPRESSION_EMOTIONS:
        emotion = "不确定"
    devices = [
        str(item).strip()
        for item in (data.get("devices") or [])
        if str(item).strip() in EXPRESSION_DEVICES
    ]
    try:
        intensity = max(1, min(5, int(data.get("intensity") or 3)))
    except (TypeError, ValueError):
        intensity = 3
    try:
        confidence = max(0.0, min(1.0, float(data.get("confidence") or 0.0)))
    except (TypeError, ValueError):
        confidence = 0.0
    return {
        "emotion": emotion,
        "intensity": intensity,
        "devices": devices,
        "evidence": str(data.get("evidence") or "")[:120],
        "confidence": round(confidence, 2),
    }


_SHOT_REVIEW_SLOTS = {
    "shot_size": "shot_size",
    "camera_angle": "camera",
    "axis": "camera",
    "camera": "camera",
    "lighting": "lighting",
    "location_anchors": "location",
    "location": "location",
    "identity": "identity",
    "outfit": "outfit",
    "prop": "prop",
    "style": "style",
    "negative": "negative",
    "people": "identity",
    "other": "other",
}


def normalize_shot_review(data: dict[str, Any]) -> dict[str, Any]:
    """把 VLM 返回的镜头复查收成固定结构；本身幂等，可直接喂回已规范化的结果。"""
    data = data if isinstance(data, dict) else {}
    raw_checks = data.get("checks")
    checks: list[dict[str, Any]] = []
    if isinstance(raw_checks, dict):
        raw_checks = [
            {"slot": key, "ok": bool(value) if not isinstance(value, dict) else value.get("ok"), "note": value.get("note", "") if isinstance(value, dict) else ""}
            for key, value in raw_checks.items()
        ]
    for item in raw_checks or []:
        if isinstance(item, str):
            checks.append({"slot": item[:40], "ok": True, "note": ""})
            continue
        if not isinstance(item, dict):
            continue
        slot = str(item.get("slot") or item.get("code") or "other").strip().lower()[:40] or "other"
        checks.append(
            {
                "slot": slot,
                "ok": bool(item.get("ok", True)),
                "note": str(item.get("note") or item.get("message") or "")[:160],
            }
        )
        if len(checks) >= 20:
            break
    issues: list[dict[str, Any]] = []
    for item in data.get("issues") or []:
        if isinstance(item, str):
            item = {"message": item}
        if not isinstance(item, dict):
            continue
        message = str(item.get("message") or "").strip()[:240]
        if not message:
            continue
        level = str(item.get("level") or "warning").strip().lower()
        if level not in {"error", "warning"}:
            level = "warning"
        slot_raw = str(item.get("slot") or "").strip().lower()
        slot = _SHOT_REVIEW_SLOTS.get(slot_raw, slot_raw or "other")[:40]
        code = str(item.get("code") or "").strip().lower().replace(" ", "_")
        if not code:
            code = f"shot_{slot}"
        elif not code.startswith("shot_"):
            code = f"shot_{code}"
        code = code[:48]
        correction = str(item.get("correction") or item.get("fix") or "").strip()[:240]
        if not correction:
            correction = message
        issues.append(
            {
                "code": code,
                "slot": slot,
                "level": level,
                "message": message,
                "correction": correction,
            }
        )
        if len(issues) >= 12:
            break
    verdict = str(data.get("verdict") or "").strip().lower()
    if verdict not in {"pass", "warn", "fail"}:
        if any(item["level"] == "error" for item in issues):
            verdict = "fail"
        elif issues:
            verdict = "warn"
        else:
            verdict = "pass"
    if verdict == "fail" and not any(item["level"] == "error" for item in issues):
        if issues:
            issues[0]["level"] = "error"
        else:
            issues.append(
                {
                    "code": "shot_other",
                    "slot": "other",
                    "level": "error",
                    "message": "视觉复查判定不合格，但未列出具体问题",
                    "correction": "按镜头契约与参考包逐项核对后重画",
                }
            )
    elif verdict == "warn" and not issues:
        issues.append(
            {
                "code": "shot_other",
                "slot": "other",
                "level": "warning",
                "message": "视觉复查有警告，但未列出具体问题",
                "correction": "按镜头契约与参考包逐项核对后重画",
            }
        )
    corrections: list[str] = []
    seen: set[str] = set()

    def add_correction(value: Any) -> None:
        text = str(value or "").strip()[:240]
        if text and text not in seen:
            seen.add(text)
            corrections.append(text)

    for item in issues:
        if item["level"] == "error":
            add_correction(item.get("correction") or item.get("message"))
    for item in issues:
        add_correction(item.get("correction") or item.get("message"))
    extra = data.get("corrections")
    if isinstance(extra, str):
        add_correction(extra)
    elif isinstance(extra, (list, tuple)):
        for item in extra:
            add_correction(item)
    summary = str(data.get("summary") or "").strip()[:300]
    if not summary and issues:
        summary = "；".join(item["message"] for item in issues[:3])[:300]
    return {
        "verdict": verdict,
        "ok": verdict != "fail",
        "checks": checks,
        "issues": issues,
        "corrections": corrections[:8],
        "summary": summary,
    }


def judge_shot_review(review: dict[str, Any] | None) -> dict[str, Any]:
    """把复查结果压成可判定的 {ok, problems, corrections, verdict}。"""
    data = normalize_shot_review(review if isinstance(review, dict) else {})
    problems = [item["message"] for item in data["issues"] if item.get("message")]
    return {
        "ok": data["verdict"] != "fail",
        "verdict": data["verdict"],
        "problems": problems,
        "corrections": list(data["corrections"]),
    }


def _parse_json(text: str) -> dict[str, Any]:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("视觉模型没有返回 JSON")
    return json.loads(text[start:end + 1])


def judge(
    audit: dict[str, Any],
    expected_names: list[str],
    *,
    allow_facing_camera: bool = False,
) -> dict[str, Any]:
    """按「每个角色恰好出现一次」判定，路人只允许在背景。

    - 角色缺席 / 重复出现 → 错（这是「织雪被画成星瑕」能被抓住的原因）
    - 路人在前景 → 错（前景不该有来路不明的大头）
    - 路人在中景/背景 → 允许，只记录，不报错
    - 有人正对镜头 → 错（除非剧本要求）
    """
    problems: list[str] = []
    notes: list[str] = []
    people = audit.get("people") or []
    expected = [str(name) for name in expected_names]

    for name in expected:
        hits = [person for person in people if person.get("who") == name]
        if not hits:
            problems.append(f"{name} 没有出现在画面里")
        elif len(hits) >= 2:
            problems.append(f"{name} 出现了 {len(hits)} 次（同一角色被画重复了）")

    unknown = [person for person in people if person.get("who") not in expected]
    foreground_unknown = [p for p in unknown if p.get("position") == "前景"]
    if foreground_unknown:
        problems.append(
            "前景有来路不明的人：" + "、".join(p.get("desc") or "未描述" for p in foreground_unknown)
        )
    background_unknown = [p for p in unknown if p.get("position") != "前景"]
    if background_unknown:
        notes.append(f"背景/中景有 {len(background_unknown)} 个路人（允许）")

    if not allow_facing_camera:
        facing = [person for person in people if person.get("facingCamera")]
        if facing:
            problems.append("有人正面直视镜头：" + "、".join(p.get("who") or "?" for p in facing))

    seated = [person for person in people if person.get("seated")]
    if audit.get("facingEachOther") and len(seated) >= 2:
        problems.append("两个人隔桌对坐（原文/镜头语言没要求对坐）")

    problems.extend(audit.get("issues") or [])
    seen: set[str] = set()
    unique = []
    for item in problems:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return {"ok": not unique, "problems": unique, "notes": notes}
