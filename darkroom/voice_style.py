# -*- coding: utf-8 -*-
"""配音风格：音色是"这个人"，风格是"这一刻"。

音色卡里只放**基本音色**（参考音频 + 稳定质感 + 默认风格）；
每一句/每一场再按情境选一个**风格**（吵架、日常、撒娇、恳求、疲惫、得意、冷淡、威胁）。
风格决定 emotion / tone / performance / 禁止项 / 语速偏置，所以同一把嗓子
可以吵架，也可以在真的需要时撒娇——而不会把"禁止撒娇"写死在人设里。
"""

from __future__ import annotations

from typing import Any

DEFAULT_STYLE = "daily"

STYLES: dict[str, dict[str, Any]] = {
    "quarrel": {
        "label": "吵架/顶嘴",
        "emotion": "压着火、讥讽、寸步不让",
        "tone": "音量抬高、一句顶一句、句尾往下砸；不用气声、不拖腔、不上扬",
        "performance": "像真的在跟对面的人吵架，说给对方听，不是念给观众听",
        "forbidden": ["撒娇", "卖萌", "软糯", "念稿感", "上扬尾音"],
        "rateBias": 1.12,
    },
    "daily": {
        "label": "日常对话",
        "emotion": "平静，带一点自己的心思",
        "tone": "语速正常、音量中等、句尾自然收住，像平时说话",
        "performance": "说给对面的人听，有停顿、有换气，不是朗读",
        "forbidden": ["播音腔", "拖腔", "夸张情绪", "念稿感"],
        "rateBias": 1.0,
    },
    "sweet": {
        "label": "撒娇/软下来",
        "emotion": "故意软下来，带一点赖和试探",
        "tone": "音量轻、尾音上扬、拖半拍，带一点鼻音",
        "performance": "像跟熟人讨价还价，故意把气焰收起来",
        "forbidden": ["攻击性", "冷硬", "喊", "念稿感"],
        "rateBias": 0.95,
    },
    "plead": {
        "label": "恳求/着急",
        "emotion": "着急、放低姿态",
        "tone": "语速偏快、气息不稳、句尾发虚",
        "performance": "像怕对方不答应，边说边盯着对方的反应",
        "forbidden": ["强势", "讥讽", "冷笑", "播音腔"],
        "rateBias": 1.08,
    },
    "tired": {
        "label": "疲惫/认命",
        "emotion": "没劲、懒得争",
        "tone": "声音放低放软、气声多、句子短、句尾掉下去",
        "performance": "像一天没吃东西，说话省力气",
        "forbidden": ["明亮", "亢奋", "上扬尾音", "播音腔"],
        "rateBias": 0.92,
    },
    "proud": {
        "label": "得意/扬眉吐气",
        "emotion": "得意，带一点挑衅",
        "tone": "尾音上挑、带笑、语速偏快，音量不必大",
        "performance": "像赢了之后还要补一句，说给对方听",
        "forbidden": ["阴沉", "压抑", "念稿感"],
        "rateBias": 1.06,
    },
    "cold": {
        "label": "冷淡/疏离",
        "emotion": "疏离、不耐烦",
        "tone": "音量低、语速偏慢、不带起伏，句尾平",
        "performance": "像不想多说一个字",
        "forbidden": ["热情", "撒娇", "上扬尾音", "播音腔"],
        "rateBias": 0.95,
    },
    "barker": {
        "label": "吆喝/招揽",
        "emotion": "热络、有劲，见客立刻换脸",
        "tone": "音量放开、尾音拖长上扬，节奏短促有拍子，带一点沙",
        "performance": "像在街上叫卖，声音要穿过人群，不是对着话筒念",
        "forbidden": ["播音腔", "平铺", "念稿感", "气声"],
        "rateBias": 1.1,
    },
    "threat": {
        "label": "威胁/警告",
        "emotion": "压着的火，认真",
        "tone": "语速慢、音量低、每个字往下砸，停顿清楚",
        "performance": "像在给对方最后一个机会",
        "forbidden": ["撒娇", "抖", "软糯", "笑场"],
        "rateBias": 0.9,
    },
}

# 从 delivery / intent 文本里猜风格（模型没给 voiceStyle 时的兜底）
_HINTS = (
    # 顺序有讲究：越具体的越靠前。吆喝、威胁这种"行为特征"要先判，
    # 否则会被"软""急"这类泛化的情绪词先吃掉。
    ("barker", ("吆喝", "叫卖", "卖报", "招揽", "高声吆", "兜售")),
    ("threat", ("威胁", "警告", "最后一个机会", "压低声音说", "别让我")),
    ("quarrel", ("吵", "顶嘴", "争", "骂", "讥讽", "反驳", "怼", "寸步不让",
                 "一句顶一句", "抬高音量", "当街", "强势")),
    ("plead", ("求", "恳", "拜托", "求饶", "着急")),
    ("tired", ("累", "疲", "叹气", "认命", "没力气")),
    ("proud", ("得意", "扬眉", "炫耀", "胜利", "挑衅")),
    ("sweet", ("撒娇", "赖着", "哄", "娇", "黏")),
    ("cold", ("冷淡", "面无表情", "疏离", "不想多说", "冷冷")),
)


def resolve(style_id: str) -> dict[str, Any]:
    key = str(style_id or "").strip().lower()
    if key not in STYLES:
        key = DEFAULT_STYLE
    return dict(STYLES[key], id=key)


def options() -> list[dict[str, str]]:
    return [{"id": key, "label": value["label"]} for key, value in STYLES.items()]


def infer(*texts: Any) -> str:
    """从台词语气/这一拍的意图里猜风格；猜不出就日常。"""
    haystack = " ".join(str(item or "") for item in texts)
    for style_id, hints in _HINTS:
        if any(hint in haystack for hint in hints):
            return style_id
    return DEFAULT_STYLE


def build_prompt(
    *,
    setting: str,
    role: str,
    style: dict[str, Any],
    line_text: str,
) -> str:
    """导演式配音提示词：场景 / 角色（音色）/ 情绪 / 语气 / 表演 / 禁止。"""
    parts = [
        f"场景：{str(setting or '室内')[:120]}",
        f"角色：{str(role or '成年女性，声音中性')[:140]}",
        f"情绪：{str(style.get('emotion') or '')[:90]}",
        f"语气：{str(style.get('tone') or '')[:170]}",
        f"表演：{str(style.get('performance') or '像真的在说话，不是念稿')[:170]}",
        f"台词只说这一段：「{line_text}」。不得增删台词。",
    ]
    bans = [str(item).strip() for item in (style.get("forbidden") or []) if str(item).strip()]
    if bans:
        parts.append("禁止：" + "、".join(bans[:8]) + "。")
    parts.append("不得添加背景音乐或其他人声。")
    return "".join(parts)
