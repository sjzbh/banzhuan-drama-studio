"""Director knowledge base + deterministic action decomposition.

The goal is not to replace the LLM director.  It gives the director node a
small, explicit body of film-grammar rules and, for recognisable physical
sequences (door breach, grab and carry, pursuit, fight), a minimum coverage
template.  The template is injected before the director call and can fill in
missing coverage if the model under-splits.  This is what stops a 5-second shot
from being asked to do four actions and then inventing characters out of thin
air.

Sources used as general film-grammar background (summarised, not copied):
- Thompson & Bowen, Grammar of the Shot (shot sizes, continuity, coverage).
- Wikipedia: 180-degree rule / screen direction.
- Standard editing practice: match on action, 30-degree rule, establishing
  before action, motivated camera movement.
"""

from __future__ import annotations

import re
from typing import Any

RULES: list[dict[str, Any]] = [
    {
        "id": "grammar-180",
        "tags": ["general", "dialogue", "action", "continuity"],
        "title": "180 度轴线与视线方向",
        "text": "同一空间内保持人物左右关系和视线方向；越过轴线前用移动镜头或中性镜头过渡。A 往右看，切到 B 时应从相反方向看回来，不能两人都朝同一侧。",
    },
    {
        "id": "grammar-30",
        "tags": ["general", "coverage"],
        "title": "30 度与景别差",
        "text": "相邻镜头机位角度变化至少约 30 度，或景别有明显变化；不要用几乎相同的机位硬切，否则会跳帧。",
    },
    {
        "id": "coverage-establish",
        "tags": ["general", "action", "establish"],
        "title": "先建立空间，再发生动作",
        "text": "新空间/新关系第一次出现时，先用 establishing 镜头交代门、桌、椅、窗、人物初始位置；动作镜头从已经建立的空间里开始，不能先空房再凭空生成角色。",
    },
    {
        "id": "coverage-one-action",
        "tags": ["general", "action"],
        "title": "一镜一主动作",
        "text": "一个 4–6 秒镜头只完成一个主动作。破门、抓人、扛人、冲出是四个动作，应拆成多镜或明确的长镜头链；每镜只承担一个新信息。",
    },
    {
        "id": "coverage-cut-on-action",
        "tags": ["general", "action"],
        "title": "动作中剪辑 / 动作与反应",
        "text": "在动作进行中切换，保留动作的连续性；先给动作，再给反应，或先给反应再给动作。不要在同一镜里既破门又完成抓人又冲出楼道。",
    },
    {
        "id": "continuity-layout",
        "tags": ["general", "action", "continuity"],
        "title": "空间与道具连续",
        "text": "门、桌、椅、窗、家具位置在镜内固定；空椅必须对应被抱走角色原本坐的同一把椅子；不要新增/移走家具。角色被抱起前必须已经在画面里，不能由手臂凭空生成。",
    },
    {
        "id": "camera-physical",
        "tags": ["general", "action", "dialogue"],
        "title": "机位必须可落地",
        "text": "机位要有真实落脚点和运动路径。住宅/楼道/小房间不要航拍、高位俯压、穿墙、穿门或隔墙看见室内；门外到门内通过开门、门缝、人物进入或切镜完成。静场优先固定机位、轻微手持或滑轨。",
    },
    {
        "id": "coverage-entrance",
        "tags": ["general", "action"],
        "title": "入画与出画",
        "text": "角色进入必须有物理入口（门/画面边缘/楼梯），入画前先给门外方向或声音；离开必须经过合理出口。不要用剪辑把角色瞬移到空间中央。",
    },
    {
        "id": "dialogue-coverage",
        "tags": ["dialogue"],
        "title": "对话覆盖",
        "text": "对话优先用中近景过肩、干净单人、反应镜头；按说话轮次切换，不要每句都换机位。保留停顿、呼吸和反应，不要求角色每句都做大表情。",
    },
    {
        "id": "dialogue-natural",
        "tags": ["dialogue", "performance"],
        "title": "生活化表演",
        "text": "台词用接近日常说话的音量和语速；不要播音腔、舞台腔、朗诵腔、吼叫或拖长音。情绪靠眼神、呼吸、停顿和手部小动作，不靠瞪眼、皱眉、挥手。",
    },
    {
        "id": "long-take-motivation",
        "tags": ["oner", "action"],
        "title": "长镜头动机",
        "text": "长镜头必须有明确的运动动机（跟随人物、揭示空间、权力变化）；用前景遮挡/人物走动完成转场，不能靠穿墙或瞬移推进。每段仍只完成一个主动作。",
    },
    {
        "id": "safety-minors",
        "tags": ["general", "safety"],
        "title": "未成年与暴力安全",
        "text": "未成年角色只写安全、非性化、非暴力细节；动作冲突用阻挡、失衡、被控制表达，不展示血腥或可模仿伤害。",
    },
]

ACTION_PATTERNS: dict[str, dict[str, Any]] = {
    "breach_grab_carry": {
        "label": "破门抢人 / 掳走",
        "keywords": ["破门", "踹", "踢开", "抢", "掳", "抄起", "扛", "夹住", "夹起", "带走", "强行带走"],
        "requires_any": ["破门", "踹", "踢开"],
        "threshold": 2,
        "minCoverage": 4,
        "reason": "空间入侵 + 控制两名角色 + 带离，至少需要建立空间、破门入画、控制、带离四段。",
        "coverage": [
            {
                "function": "establishing",
                "shotSize": "全景 / 中全景",
                "camera": "固定低机位或极慢推；先空间后人物",
                "content": "先建立房间布局：门、桌、椅、窗、家具位置清楚；被抢角色A坐在桌前椅子上，角色B在桌侧/旁边，均已在画面内；门关着，门外有脚步声或踹门声。不要先给空椅/空房。",
                "actionKey": "pattern-breach-establish",
                "mustShow": ["房间布局", "两个被抢角色的初始位置", "门与出口方向"],
                "mustNotDo": ["人物凭空出现", "空椅特写代替人物", "老师已经站在室内"],
            },
            {
                "function": "action",
                "shotSize": "中景 / 中近景",
                "camera": "低机位固定或轻手持；门的方向明确",
                "content": "门被从外向内踹开，木屑与灰尘向镜头方向扑来；老师从门口入画，披风/下摆被动作带动；被抢角色A、B仍在原来的位置，不消失、不换位。这一镜只完成破门与入画，不抓人。",
                "actionKey": "pattern-breach-entry",
                "mustShow": ["门被破开", "老师从门口进入", "两个被抢角色仍在原位"],
                "mustNotDo": ["老师瞬移到桌边", "被抢角色凭空消失", "同一镜完成抓人"],
            },
            {
                "function": "action",
                "shotSize": "中景 / 近景",
                "camera": "跟随老师半步，保持空间轴线",
                "content": "老师跨到桌前，先控制角色A：一手抓住手臂/肩背，把A从椅子上带起；角色B仍在画面中，位置关系清楚；椅子被A离开后才空出。这一镜只完成第一次控制。",
                "actionKey": "pattern-breach-control-a",
                "mustShow": ["老师与角色A的身体接触", "角色B仍在画面", "椅子与桌子的位置不变"],
                "mustNotDo": ["抱起空气", "同时把两人都扛起", "冲出楼道"],
            },
            {
                "function": "action",
                "shotSize": "中景 / 全景",
                "camera": "低机位跟移，门口方向明确；在门口停住",
                "content": "老师把A扛上肩/夹稳，再用另一只手控制B；两人都保持连续可见，服装和头发被动作带乱但不换人；老师转身向门口移动，镜头跟到门口停住，不冲下楼道。",
                "actionKey": "pattern-breach-carry-out",
                "mustShow": ["两个人同时被控制", "向门口移动", "门外方向"],
                "mustNotDo": ["人物在镜头中凭空出现", "直接跳到楼道", "新增家具/空椅"],
            },
        ],
    },
    "pursuit": {
        "label": "追逐 / 逃跑",
        "keywords": ["追", "逃", "跑", "追逐", "逃跑", "追赶", "追截", "拦下"],
        "threshold": 2,
        "minCoverage": 3,
        "reason": "追逐需要建立追逐关系、空间阻隔和结果，不能只用一镜跑到底。",
        "coverage": [
            {
                "function": "establishing",
                "shotSize": "全景",
                "camera": "固定或跟移，先交代路线与距离",
                "content": "先交代追逐双方的位置、距离、路线和障碍物；观众要知道谁在追谁、往哪里跑。",
                "actionKey": "pattern-pursuit-establish",
                "mustShow": ["追逐双方", "路线", "障碍"],
                "mustNotDo": ["直接贴身", "人物凭空出现"],
            },
            {
                "function": "action",
                "shotSize": "中景 / 全景",
                "camera": "侧向跟移或固定切过",
                "content": "追逐中的一次空间阻隔或转折：穿过门/拐角/人群，保持方向连续；只完成一个阻碍或一次加速。",
                "actionKey": "pattern-pursuit-obstacle",
                "mustShow": ["方向连续", "空间阻隔"],
                "mustNotDo": ["穿墙", "瞬移"],
            },
            {
                "function": "reaction",
                "shotSize": "近景",
                "camera": "固定或轻推",
                "content": "给追逐结果或反应：被追上/拉开距离/失去目标；停在一个明确的结果上。",
                "actionKey": "pattern-pursuit-result",
                "mustShow": ["结果", "呼吸/表情"],
                "mustNotDo": ["无结果直接切走"],
            },
        ],
    },
    "fight": {
        "label": "冲突 / 打斗",
        "keywords": ["打斗", "动手", "挥拳", "拳", "踢", "摔", "扭打", "冲突", "搏斗", "格斗", "踢中"],
        "threshold": 2,
        "minCoverage": 3,
        "reason": "打斗必须先建立空间和距离，再给动作与反应，不能一镜混战。",
        "coverage": [
            {
                "function": "establishing",
                "shotSize": "全景 / 中景",
                "camera": "固定，交代站位和距离",
                "content": "先交代双方站位、距离、可用的空间和障碍；观众要知道谁在哪里。",
                "actionKey": "pattern-fight-establish",
                "mustShow": ["双方站位", "空间障碍"],
                "mustNotDo": ["直接贴身混战"],
            },
            {
                "function": "action",
                "shotSize": "中景 / 近景",
                "camera": "手持或固定，保持轴线",
                "content": "一次明确的攻防动作：出手、格挡、失衡；只完成一个动作，保留动作接点。",
                "actionKey": "pattern-fight-exchange",
                "mustShow": ["一次攻防", "身体接触点"],
                "mustNotDo": ["多动作混剪", "血腥细节"],
            },
            {
                "function": "reaction",
                "shotSize": "近景",
                "camera": "固定或轻推",
                "content": "动作结果与反应：谁占上风、谁失衡；用呼吸、手部、眼神表达，不用夸张表情。",
                "actionKey": "pattern-fight-result",
                "mustShow": ["结果", "反应"],
                "mustNotDo": ["无结果跳走"],
            },
        ],
    },
}


def _text_of(beat: dict[str, Any]) -> str:
    portions = [
        beat.get("title"),
        beat.get("summary"),
        beat.get("intent"),
        beat.get("setting"),
        beat.get("sourceText"),
    ]
    for item in beat.get("dialogue") or []:
        if isinstance(item, dict):
            portions.append(item.get("line"))
    return " ".join(str(value or "") for value in portions)


def detect_action_pattern(beat: dict[str, Any]) -> dict[str, Any] | None:
    mode = str(beat.get("productionMode") or "").strip().lower()
    # A montage may *quote* an action in one sentence while its actual shape is
    # time-compressed; forcing a door/grab template onto it would be wrong.
    if mode in {"montage", "atmosphere"}:
        return None
    text = _text_of(beat)
    best: tuple[int, str] | None = None
    for pattern_id, pattern in ACTION_PATTERNS.items():
        requires = pattern.get("requires_any") or []
        if requires and not any(keyword in text for keyword in requires):
            continue
        score = sum(1 for keyword in pattern["keywords"] if keyword in text)
        if score >= int(pattern["threshold"] or 2) and (best is None or score > best[0]):
            best = (score, pattern_id)
    if not best:
        return None
    pattern = ACTION_PATTERNS[best[1]]
    return {
        "id": best[1],
        "label": pattern["label"],
        "score": best[0],
        "minCoverage": pattern["minCoverage"],
        "reason": pattern["reason"],
        "coverage": [dict(item) for item in pattern["coverage"]],
    }


def rules_for(beat: dict[str, Any] | None = None, *, mode: str = "", limit: int = 8) -> list[dict[str, Any]]:
    beat = beat or {}
    tags = {"general"}
    clean_mode = str(mode or beat.get("productionMode") or "").strip().lower()
    if clean_mode:
        tags.add(clean_mode)
    for item in beat.get("modeTags") or []:
        tags.add(str(item).lower())
    text = _text_of(beat)
    if any(word in text for word in ("对话", "台词", "说", "问", "回答")):
        tags.add("dialogue")
    if any(word in text for word in ("破门", "抢", "追", "打", "冲", "踹", "扛", "抓")):
        tags.add("action")
    if any(word in text for word in ("长镜头", "一镜", "跟拍")):
        tags.add("oner")
    if any(word in text for word in ("未成年", "少女", "少年", "孩子")):
        tags.add("safety")
    matches = [
        rule for rule in RULES
        if tags.intersection(rule.get("tags") or []) or rule["id"].startswith("grammar")
    ]
    # general rules first, then specific; stable and short.
    matches.sort(key=lambda rule: (0 if "general" in rule["tags"] else 1, rule["id"]))
    return matches[: max(1, min(12, limit))]


def format_rules(beat: dict[str, Any] | None = None, *, mode: str = "", limit: int = 8) -> str:
    rules = rules_for(beat, mode=mode, limit=limit)
    return "\n".join(f"- [{rule['id']}] {rule['title']}：{rule['text']}" for rule in rules)


def format_action_plan(plan: dict[str, Any] | None) -> str:
    if not plan:
        return ""
    lines = [
        f"动作拆解模板：{plan['label']}（至少 {plan['minCoverage']} 个 coverage；{plan['reason']}）",
        "必须按以下顺序覆盖，不要合并成一个 5 秒镜头：",
    ]
    for index, item in enumerate(plan.get("coverage") or [], start=1):
        lines.append(
            f"{index}. [{item.get('function')}] {item.get('shotSize')} / {item.get('camera')}："
            f"{item.get('content')}"
        )
    return "\n".join(lines)


def action_plan_for_beat(beat: dict[str, Any]) -> dict[str, Any] | None:
    plan = detect_action_pattern(beat)
    if not plan:
        return None
    return {
        **plan,
        "text": format_action_plan(plan),
    }
