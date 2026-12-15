# 配音提示卡 · 网络参考资料汇编

> 2026-12-11 · 为「选角 → 逐句表演 → 句内语速 → 定稿」这一层找的可参考卡片。
> 每条都标了来源，末尾有「映射到本工坊」的改动清单。

---

## 0. 来源清单

| # | 来源 | 类型 | 最有价值的部分 |
|---|---|---|---|
| S1 | [火山方舟 Seed-Audio 1.5 提示词指南](https://docs.volcengine.com/docs/ark/seed-audio-1-5-prompt-guide?lang=zh) | 官方（在用引擎） | prompt 骨架、行内时间码、speech_rate 范围、按输出时长计费 |
| S2 | [火山方舟 ark-cli 音频执行文档](https://github.com/volcengine/ark-cli/blob/b16731d20d84dcd169dbf61124bc7e274132a265/skills/arkcli-gen/references/audio.md) | 官方 CLI | 最小骨架原文、「角色画像写具体」、「先 5–10 秒验证」、参考音频边界 |
| S3 | [varg character-passport voice.md](https://github.com/varghq/skills/blob/55ac28d4b4f336f9235df38d1d7aa639e4bec942/character-passport/references/voice.md) | 社区实测 | **voice line 五字段**、wpm/停顿/音高数字表、「模型听词不听数字」 |
| S4 | [novel2voice EdgeTTS 标注公式](https://github.com/jangviktor-web/novel2voice/blob/main/references/edge-tts-annotation-guide.md) | 开源工作流 | **角色音色库表**（类型→音色/rate/pitch/style）、断句停顿表、群杂/诗词规则 |
| S5 | [FatOtter radio-drama skill](https://github.com/FatOtter/project-jupiter/tree/master/.opencode/skills/radio-drama) | 开源广播剧流程 | 声线速查表、**性别混乱的显式规则**、pause 数值表、分段生产 |
| S6 | [Google 音频标签实测目录](https://github.com/GoogleCloudPlatform/cxas-scrapi/blob/18dbfd99d3318b0e34504a2a635d0d7c8df664d4/.agents/skills/cxas-composite-voice-agent-optimizer/references/empirical_tags_catalog.md) | 厂商实测 | 标签分层（非语音声/风格/停顿/情绪）、停顿标签毫秒数、标签不要连用 |
| S7 | [character-bible 模板](https://github.com/xixihhhh/ai-short-drama-skill/blob/main/skills/dramake/assets/templates/en/character-bible.md) | 开源模板 | Voice 段字段清单（含「禁止共用参考」） |

---

## 1. 角色声音卡（选角卡）

### 1.1 S2 官方 prompt 骨架（Seed-Audio，直接用）

```text
<场景与空间> ＋ <角色画像：年龄感/声线/情绪/语速> ＋ <台词原文> ＋ <音效与BGM的出现时机> ＋ <收束方式>
```

官方要点（S2）：
- 角色画像要具体：`年轻女性、偏中低音、轻微沙哑、克制、语速偏慢`；**「好听」「高级」对模型无效**。
- 需要精确起止时用行内时间码：`[1.2s:3.0s]“你听见了吗？”`。
- 多角色用 `@音频1` / `@音频2` 按参考音频顺序绑定，绑定后每句台词都指明说话人。
- `speech_rate` 整数 `[-50, 100]`；`pitch_rate` `[-12, 12]`；均只对文生语音/参考生成有效。
- 参考音频边界实测 `[1.8, 30.2] s`、≤15 MB；按 `[2, 30] s` 准备更稳。
- 先 5–10 秒短 prompt 验证角色与结构，再拉长；**按输出时长计费**。

### 1.2 S3 voice line 五字段（跨模型通用，实测过）

```text
Pace:    <整体 wpm>；<停顿落在哪>
Pitch:   <低/中低/中/高>，<质感：沙哑/气声/鼻音/清亮/砂砾>，<能量>
Accent:  <语言背景>+<地区>+<阶层/环境>；<2-3 个可听的发音特征>
Verbal habit: <一句口头禅/标签/小动作>，附一句例句
Default emotion: <说话时的底色>，<压着什么>，<从不做什么>
```

S3 的关键结论：
- **模型跟着「词」走，不跟着「数字」走**：写 `slow` 有用，写 `0.9×` 不一定；数字用来**验收**，不指望模型执行。
- 停顿量级：短 <200ms（逗号）/ 中 200–1000ms（句号、省略号）/ 长 >1s（思考）。
- 音高参考：成年男 90–155 Hz，女 165–255 Hz。
- 语速参考：日常 150 wpm；有声书 150–160；新闻 168；电话（含停顿）196。
- **先定声音再拍画面**（voice before picture），否则口型、表演全要返工。

### 1.3 S4 角色音色库表（中文、按类型分配）

| 角色标记 | VoiceID | 基础 rate | 基础 pitch | 专属情绪 style | 声线定位 |
|---|---|---|---|---|---|
| 【旁白】 | 叙事音色 | 0% | 0 | calm / poetry-reading | 中立客观、写景、诗词 |
| 【主角名】 | 对应音色 | ±X% | ±X Hz | cheerful/angry/gentle | 少年/中年/老者 |
| 【老年配角】 | 老年男声 | −10% | −4 Hz | fearful 压抑 | 长老、老太爷 |
| 【中年稳重女性】 | 中年女声 | −5% | −2 Hz | gentle | 主母、管事 |
| 【孩童群杂】 | 童声 | +15% | +3 Hz | chat 活泼 | 小妖、小孩 |
| 【官方人物】 | 播报男声 | −7% | −3 Hz | newscast 庄重 | 官员、播报 |
| 【温和长者】 | 长者音色 | −5% | +1 Hz | gentle 舒缓 | 隐士、老仙 |
| 【暴躁中年男】 | 粗粝男声 | −6% | −1 Hz | angry | 莽汉、反派 |
| 【温婉女性配角】 | 温婉女声 | −4% | −2 Hz | affectionate | 夫人、闺秀 |
| 【慌张小兵/群杂】 | 少年音色 | +8% | +2 Hz | fearful | 兵卒、差役 |
| 【市井粗犷龙套】 | 方言音色 | +10% | −2 Hz | chat | 百姓、散兵 |

规则（S4）：**一个角色永久绑定一行，全书统一音色**。

### 1.4 S5 性别混乱的显式规则（**直接对应张角女声**）

S5 踩过的坑：VoiceDesigner 在「只写中低音域、没写性别」或「写了年龄数字」时会生成错误性别。

他们的修法（提示词级）：
```text
成熟女性，女性声线，女性音域，不要低于女性音域范围。
四五十岁的女性声音，有力量感……
普通话，女性，中音偏低但绝对不能是男声，必须是女性音色。
```
关键经验：**「女性」至少出现 3 次，并明确写「不能是男声」**；反过来男角色就写「男性/不能是女声」。

> 我们用 `speaker://` 音色 ID 时，模型不会自己纠错——所以这道护栏要落在**选卡 + prompt 角色画像**两处：
> ① 卡上的音色 ID 必须按性别选；② 导演提示词里再写一遍「男性，中年，低沉，不能是女声」。

---

## 2. 逐句表演卡（每句一张）

结合 S3/S6 与工坊现有的 `performance` 字段：

```json
{
  "line": "至难得者，民心也。今民心已顺，若不乘势取天下，诚为可惜。",
  "speaker": "张角",
  "intent": "劝进：把抢天下说成顺天应人",
  "listener": "张宝 / 众弟子",
  "subtext": "表面讲民心，实际在下决心",
  "direction": "低沉而坚决，不喊，像在压着众人往前走",
  "emotion": {"angry": 0.2, "calm": 0.5},
  "pace": "前慢后快",
  "volume": "normal",
  "emphasis": ["民心也", "取天下"],
  "nonverbal": ["轻轻顿杖"],
  "pauseBefore": 0.15,
  "pauseAfter": 0.2,
  "segments": [
    {"text": "至难得者，民心也。", "rate": 0.92},
    {"text": "今民心已顺，若不乘势取天下，", "rate": 1.08},
    {"text": "诚为可惜。", "rate": 0.98}
  ]
}
```

S6 的标签分层可以直接借用（英文标签、方括号、**不要两个标签连用**）：

| 层级 | 标签 | 用途 |
|---|---|---|
| 非语音声 | `[sigh]` `[chuckles]` `[gasp]` `[clears throat]` `[uhm]` | 换气、叹气、冷笑 |
| 风格 | `[whispers]` `[deadpan]` `[sarcasm]` `[shouting]` | 气声、冷淡、讥讽 |
| 停顿 | `[short pause]`≈250ms `[medium pause]`≈500ms `[long pause]`≈1000ms | 精确到毫秒的节奏 |
| 情绪 | `[positive]` `[anger]` `[anxiety]` `[determination]` | 情绪底色 |

用法：`[pacing tag] + 文本 + [expressive tag] + 文本 + [pause tag] + 文本`；标签只写英文关键词，但能控制中文文本。

> 注意：这些标签是 Gemini/Google TTS 的语法，**Seed-Audio 不一定认**。用在 Seed-Audio 上时，把标签翻译成中文自然语言（官方示例就是自然语言：「重音依次落在'一起''推'俩处，'推'字发音拖长」）。

---

## 3. 句内语速（分段）卡

### 3.1 停顿分级（S4 / S5 两套，取并集）

| 场景 | S4 建议 | S5 建议 |
|---|---|---|
| 句内短换气（，） | 0.25 s | 0.4–0.6 s |
| 单句结束（。！？） | 0.6 s | — |
| 角色切换 | 1.0 s | 0.5–0.8 s |
| 情绪转折 | — | 1.0–1.5 s |
| 幕间/大段落 | 1.5 s | 2.0–2.5 s |
| 极度震撼 | — | 3.0 s |

S5 的硬约束：**段间停顿不要低于 0.4 s，否则会吞音**。

### 3.2 工坊现有实现（可直接用，不必重造）

- `speech.py` 已有 `CPS_SLOW 3.9 / CPS_NORMAL 4.9 / CPS_FAST 6.0`（字/秒）与标点停顿权重。
- `speech.py::normalize_segments()`：分句必须能拼回原句，rate 夹在 0.85–1.4，平均倍率 <0.98 的方案直接拒绝（防止整句被拖慢）。
- `speech.py::segment_note()`：把分段倍率写成人话提示词，例如
  `语速按分句走：「至难得者，民心也。」0.92×（慢半拍）；「今民心已顺，若不乘势取天下，」1.08×（略快）；… 不是整句匀速，分句之间自然换气，句尾不拖。`
- `pipeline.py::plan_line_pacing()`：已经有「让文本模型断句 + 配速」的完整实现（写 `dialogue[].segments` 与 `pacingSource: ai`），ep0008 里就有 `segments` + `pacingModel: deepseek-flash` 的成品数据。
- **缺口**：`voice.build_plan()` 没读 `dialogue[].segments`，整条 TTS 链路只吃一个标量 `rate`。

### 3.3 三条落地路线（按可控度/成本排）

| 路线 | 做法 | 成本 | 可控度 |
|---|---|---|---|
| A. 单请求 + 自然语言分段提示 | 把 `segment_note()` 塞进 Seed-Audio 的 prompt（它本来就接受"某几个字放慢/加重/拖长"这种指令） | **不变**（每句 1 次） | 低——实测基本无效 |
| B. 分段合成 + 拼接 | 每段一次请求，按目标 rate 合成，再用 pause 拼 | ×段数（豆包约 60 s/次） | 高，可精确到段 |
| C. 折中 | 默认 A；只对"情绪转折/长句"标记的句子走 B | 略增 | 高（关键句） |

**2026-12-11 实测结论（9 次真实调用，详见 [`VOICE-RATE-EXPERIMENT.md`](VOICE-RATE-EXPERIMENT.md)）：**
- 温和的分段提示（`0.75×（慢半拍）`）**没有改变句内比例**：第一段占比 28.0% → 28.0%，只是整句 +3.4%。
- 强措辞（「前半句放得很慢…后半句明显加快」）能改比例（28%→34%），但**把 4 个停顿压成 1 个**、总时长 −25%，不能用来配镜头。
- `speech_rate` 参数不单调：0.75/1.0/1.25× 实测 3.24/3.00/3.40s。
- 所以：**要确定性的句内语速，用 B（分段合成 + atempo）**；A 只适合情绪提示，不适合「把某几个字放慢」。

落地开关：设置页「句内语速 / SEGMENT MODE」= `prompt`（默认）/ `split`。

---

## 4. 定稿总表（正式配音前的那一页）

把「角色 × 音色 × 语速曲线 × 预计时长 vs 镜头时长」摊在一张表上，确认后才允许整集配音：

| 句 | 角色 | 音色（性别✓） | 分段语速 | 预计 | 镜头 | 结论 |
|---|---|---|---|---|---|---|
| v003 | 张角 | 男中低 · 道门 | 0.92 / 1.08 / 0.98 | 4.7 s | 6.0 s | 放得下 |
| v018 | 皇甫嵩 | 男中 · 官腔 | 1.0 / 1.12 | 5.2 s | 4.0 s | **超 1.2 s，需拆句** |

S3 的「voice before picture」+ S4 的「一个角色永久绑定一行」+ S5 的「分段生产、局部重录」共同支持一个结论：
**先定选角与语速曲线，再合成；合成只负责执行，不负责决定。**

---

## 5. 映射到本工坊的改动清单

| 层 | 现状 | 要加的东西 | 参考 |
|---|---|---|---|
| 声音卡 | engine + 音色 ID + 参考音频 | `voiceGender`（男/女/中性）、声线五要素（音高/质感/能量/口音/语速基线）、口头禅、默认情绪、禁止共用 | S1/S2/S3/S4/S7 |
| 选角 | 无 | 按 cast `people`（男/女 × 年龄带）+ 角色定位推一个**推荐音色**，人工确认；性别不符直接红标 | S4/S5 |
| 逐句 | 单 rate + performance | 接 `dialogue[].segments`；表演卡展示分段条，可改、可一键"按情绪重排" | S3/S6 |
| 合成 | 只发一个 `speech_rate` | 路线 A：分段 note 进 prompt；路线 B/C：分段合成 + 拼接 | S1/S2 |
| 定稿 | 无闸门 | `voicePlan.locked`：总表确认后才允许整集配音；未定稿先报警 | S3/S4/S5 |

---

## 6. 一份可直接抄的「角色声音卡」（中文版）

```yaml
角色: 张角
类型: 男性中年 / 道门首领 / 反派野心家
people: [男性中年]          # cast 已有，用来做性别校验
音色: {engine: doubao-api, speaker: <男声 ID>, gender: male}
声线:
  音高: 中低（男声 100–130 Hz）
  质感: 略沙、气声少、字头重
  能量: 收着说话，发号施令时才放
  口音: 普通话；文白夹杂，偶尔文言腔
语速基线: 慢（≈4.2 字/秒）；喊话段落可到 5.5
口头禅: 「汝等」——对弟子说话时才用
默认情绪: 压抑的坚决；压着狂热，不笑
禁止: 女声、少年音、轻佻、播报腔、拖尾音
参考授权: 自有干声（如用演员，需书面授权）
禁止共用: 与张宝/张梁不共用同一参考音频
```

---

## 7. 引用（原始链接）

- S1 https://docs.volcengine.com/docs/ark/seed-audio-1-5-prompt-guide?lang=zh
- S2 https://github.com/volcengine/ark-cli/blob/b16731d20d84dcd169dbf61124bc7e274132a265/skills/arkcli-gen/references/audio.md
- S3 https://github.com/varghq/skills/blob/55ac28d4b4f336f9235df38d1d7aa639e4bec942/character-passport/references/voice.md
- S4 https://github.com/jangviktor-web/novel2voice/blob/main/references/edge-tts-annotation-guide.md
- S5 https://github.com/FatOtter/project-jupiter/tree/master/.opencode/skills/radio-drama
- S6 https://github.com/GoogleCloudPlatform/cxas-scrapi/blob/18dbfd99d3318b0e34504a2a635d0d7c8df664d4/.agents/skills/cxas-composite-voice-agent-optimizer/references/empirical_tags_catalog.md
- S7 https://github.com/xixihhhh/ai-short-drama-skill/blob/main/skills/dramake/assets/templates/en/character-bible.md
