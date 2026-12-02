# 基调层（Tone Layer）设计

> 2026-11-29 · 设计稿
> 目标：让工坊能改「整体基调」——不是画风，而是演法、语速、声音、镜头、剪辑、光色、音乐共同形成的**这部戏是什么味道**；并且允许单场偏移，但偏不出这个味道。
>
> **2026-11-29 已落地第一版**：`darkroom/tone.py`、季书/分集字段、场景提示词、关键帧、delivery、breakdown 规则、API、前端「基调」面板、compose 的 BGM/ducking。实现清单与用法见文末 §15。

---

## 0. 一句话结论

**能改，但不能靠一个「风格」开关。**

现在工坊的「风格」只决定画面长什么样；「演法」被一条写死的「生活化、收着演」条款锁住了。要做的是把基调从提示词里的散句，升级成一条**独立的、跨模态的、可继承 / 可偏离 / 可验收的数据层**：

```text
成片基调 = 作品主基调（home）
         + 集/弧曲线（curve）
         + 场/镜偏移（delta）
         + 翻译（文本 / 表演 / 镜头 / 剪辑 / 光色 / 配音 / 音乐）
         + 校验（Tone Critic）
```

主基调只定义「家域」；场景只写「偏移量」；所有偏移都有**上限、坡度、回岸和残留**。这样「权谋剧里松一口气」才不会变成「换了一部甜宠」。

---

## 1. 现状：基调被锁在哪

先把话说准。工坊现在不是「没有风格」，而是**只有画面风格，没有表演/声音风格**。

| 位置 | 现在做什么 | 对基调的影响 |
|---|---|---|
| `darkroom/styles.py` | 12 个画风预设（semi / cel / guoman / korean / cg3d / gag3d / ink / …） | 只管画面质感、色彩、笔触 |
| `darkroom/gag.py` + `docs/COMEDY.md` | 一个喜剧变形子系统，用「反向条款」替换「收着演」 | 唯一的先例，但它是**二元开关**，不是连续基调 |
| `darkroom/pipeline.py` `_scene_prompt`（约 5695–5729） | 台词统一写「生活化、接近日常说话，不要播音腔、舞台腔、朗诵腔；不要吼叫、哭喊、拖长音」；表演统一写「以克制、生活化为准」 | 不管什么题材，演法都被压到「自然主义正剧」 |
| 同上 `dialogue[].delivery` | 字段存在，但大量为空；空了就落到「自然、轻声」 | 声音情绪基本不受控 |
| `darkroom/pipeline.py:813` | breakdown 规则写死「delivery 只写生活化的语速、自然停顿、气息和轻微重音……默认收着说」 | 连分镜阶段就把「欢快/调情/压迫」挡在门外 |
| `darkroom/pipeline.py` `_keyframe_prompt`（约 1767） | 只锁身份、空间、画风；没有基调对表情/光线/色彩的约束 | 关键帧和视频的「味道」可能不是一回事 |
| `darkroom/pipeline.py` `compose`（约 6082） | 只做拼接、字幕、LUT；没有独立的 BGM 轨、没有混音、没有 ducking | 声音层只有对白和环境声，没有「配乐基调」 |
| `darkroom/season.py:76` | 季书的 `tone` 只有 `keywords / visual / pace` 三格 | 进了 `_season_prompt_block` 也只是两行提示，约束力很弱 |

**结论：**

- 换画风，不会改变「演成什么样」。
- 开喜剧，只是允许夸张，不等于整部戏的基调对了。
- 甜宠会演成「克制正剧」；权谋的放松场，要么太丧，要么一松就甜；悲怆场面缺少「重量」的声音和镜头支撑。
- 声音是最弱的一环：Seedance 原生音频每次都重新生成，音色、语速、情绪跨镜不稳定；工坊目前没有音色锚、没有逐句情绪、没有可测量的配音参数。

---

## 2. 设计原则

1. **基调是关系，不是形容词。**
   「欢快」只有在「前面压得够重」时才成立。系统要保护**对比**，不是把每一场都调到最开心。

2. **主基调定义家域，场景只写偏移。**
   场景不允许直接写 `tone: 甜宠`。它只能写「相对主基调，明暗 +0.15、温度 +0.12、重量 −0.10」，并且被家域上限夹住。

3. **所有偏移都要能回岸。**
   偏移不是目的，是波浪。每个偏移场都要有 `return`（几镜回到 home）和 `residual`（回去时留下什么）。

4. **翻译成物理事实，不写情绪形容词。**
   这是工坊 S4 的既有铁律：模型不理解「欢快」，但理解「语速快半拍、句尾上扬、笑只到眼角、说完停 0.3 秒、机位不动」。基调层必须输出后者。

5. **声音和画面分开控制。**
   画面 4–15 秒一个镜头，声音却跨镜头连续。配音、环境、音乐要有自己的「锚」和「曲线」，不能指望每一镜的视频模型自己接上。

6. **软校验，不硬闸门。**
   参照 `docs/VISION_CHECK.md` 的经验：情绪识别只能做 warning，不能做「必须等于某个词」的硬门禁。

### 2.1 为什么不能只写形容词

「欢快」在模型那里不是一个可执行参数：它可能被读成「笑」、读成「高饱和」、读成「快剪」，也可能什么都不做。同一个词，在甜宠里是「笑到眼角、语速快半拍」，在权谋里是「嘴角提 30%、不出声」——**形容词没有刻度，也没有上限**。

所以基调层必须做两次翻译：

```text
作者的词（欢快 / 肃杀 / 沉重）
  → 六轴刻度（可比较、可夹取、可验收）
  → 物理事实（句尾半音、动作完成度、镜长、色温、dB）
```

第一次翻译解决「可操作」，第二次翻译解决「模型能执行」。这也是工坊 S4 既有铁律的延伸：**不写情绪形容词，写能拍出来的东西**。

---

## 3. 数据模型

### 3.1 三层

```text
Tone Bible（作品/季）
  ├─ home        主基调的六个轴 + 家域上下限
  ├─ excursion   允许单场偏移的最大幅度
  ├─ never       这部戏绝对不能出现的味道
  ├─ anchors     2–4 个「这就是这部戏」的参考片段/图/句
  └─ voice       默认音色策略、配乐策略

Tone Curve（集/弧）
  ├─ points      按场次/时间的目标值（张力、呼吸、钩子）
  ├─ peaks       本集允许的几个情绪峰值
  ├─ contrast    相邻场的对比带（太低=平，太高=跳）
  └─ budget      本集累计偏移预算

Tone Delta（场/镜/句）
  ├─ function    建立 / 升级 / 揭示 / 爆发 / 喘息 / 收束 / 钩子
  ├─ delta       六轴偏移量（只写差值）
  ├─ ramp        几镜完成偏移（1–3）
  ├─ hinge       承载转折的动作/物件
  ├─ residual    偏移结束后留下的痕迹
  └─ invariants  偏移过程中保持不变的东西（镜头/色温/音乐动机）
```

### 3.2 六个轴

全部 0–1，0.5 为中性。不要一上来给作者 12 个滑杆；**6 个轴 + 预设**就够用。

| 轴 | 0 端 | 1 端 | 它主要改变什么 |
|---|---|---|---|
| `bright` 明暗 | 阴郁 / 悲 / 压迫 | 明亮 / 喜 / 暖 | 台词温度、笑点、光比、音乐调式、声音亮度 |
| `energy` 能量 | 静 / 缓 / 沉 | 动 / 快 / 炸 | 语速、动作幅度、剪辑率、运镜、鼓点 |
| `control` 控制 | 弱 / 被压 / 退让 | 强 / 主导 / 压迫 | 机位高低、构图占比、语气肯定度、动作朝向 |
| `warmth` 温度 | 冷 / 疏 / 公事 | 暖 / 亲 / 调情 | 距离、目光停留、微笑、呼吸、近讲感 |
| `weight` 重量 | 轻 / 飘 / 游戏 | 重 / 实 / 血 | 镜长、低频、静音、去饱和、暴力/死亡的克制 |
| `stylization` 表演幅度 | 收着 / 生活化 | 夸张 / 舞台 / 漫画 | 动作完成度、表情幅度、变形/符号、跳切 |

> 这六个轴和心理学里的 valence–arousal–dominance 是同一套骨架，只是把「亲疏」和「轻重」单独拆出来，便于影视翻译。

### 3.3 十二个「基调色」预设

预设不是死值，是**家域**。作者选一个，再微调 2–3 个轴。

| 预设 | bright | energy | control | warmth | weight | stylization | 一句话 |
|---|---:|---:|---:|---:|---:|---:|---|
| 甜宠轻喜 | .78 | .55 | .42 | .85 | .22 | .55 | 轻、暖、近，笑到眼角 |
| 沙雕狂欢 | .85 | .85 | .50 | .60 | .18 | .95 | 快、怪、响，允许变形 |
| 热血爽文 | .60 | .86 | .72 | .42 | .55 | .62 | 硬、快、向前压 |
| 权谋肃杀 | .28 | .42 | .78 | .22 | .78 | .22 | 冷、慢、静，话少而重 |
| 悲怆沉重 | .14 | .24 | .30 | .34 | .95 | .18 | 暗、慢、空，声音先塌 |
| 悬疑压迫 | .30 | .52 | .62 | .20 | .72 | .28 | 藏、等、逼近 |
| 治愈日常 | .66 | .32 | .38 | .82 | .28 | .32 | 软、慢、生活痕迹 |
| 暧昧拉扯 | .56 | .38 | .48 | .86 | .38 | .40 | 近、轻、停顿多 |
| 冷峻纪实 | .32 | .40 | .60 | .30 | .62 | .18 | 不修饰、不解释 |
| 荒诞黑色 | .36 | .58 | .55 | .28 | .58 | .78 | 冷幽默、突然见血 |
| 狂欢庆典 | .88 | .88 | .55 | .70 | .25 | .80 | 满、亮、群像 |
| 史诗庄严 | .45 | .55 | .80 | .35 | .85 | .45 | 大、慢、仪式感 |

每个预设还要带三条「never」：

- 甜宠：不许播音腔、不许冷脸、不许长静默、不许低饱和丧乐。
- 沙雕：不许长镜头、不许沉重低频、不许正剧式停顿。
- 热血：不许撒娇、不许拖长音、不许软绵绵的腰。
- 权谋：不许大笑、不许环绕、不许满屏暖黄、不许叠词。
- 悲怆：不许俏皮话、不许快切、不许高饱和、不许欢快配乐。
- 悬疑：不许解释性台词、不许暖光、不许喜剧音效。

### 3.4 JSON 形状

```json
{
  "tone": {
    "key": "权谋肃杀",
    "home": {
      "bright": 0.28, "energy": 0.42, "control": 0.78,
      "warmth": 0.22, "weight": 0.78, "stylization": 0.22
    },
    "excursion": {
      "bright": 0.18, "energy": 0.20, "control": 0.12,
      "warmth": 0.18, "weight": 0.15, "stylization": 0.10
    },
    "floor": {
      "bright": 0.10, "energy": 0.20, "control": 0.55,
      "warmth": 0.08, "weight": 0.55, "stylization": 0.10
    },
    "ceiling": {
      "bright": 0.46, "energy": 0.62, "control": 0.90,
      "warmth": 0.40, "weight": 0.92, "stylization": 0.32
    },
    "never": ["大笑", "环绕", "满屏暖黄", "叠词"],
    "anchors": [
      "第 3 集：雪夜对坐，茶凉了也没人添",
      "第 7 集：主角笑着说‘没事’，镜头停在他握紧的手上"
    ],
    "voice": {
      "defaultRate": 0.92,
      "defaultPitch": -1.5,
      "breath": 0.25,
      "music": "低频 drone + 单件弦乐，少鼓"
    }
  },
  "scenes": [
    {
      "id": "s12",
      "tone": {
        "function": "喘息",
        "delta": {
          "bright": 0.15, "energy": -0.10, "control": -0.10,
          "warmth": 0.15, "weight": -0.15, "stylization": 0.05
        },
        "ramp": 2,
        "hinge": "他把刀收回鞘，坐下，给自己倒茶",
        "residual": "笑过之后，他看了一眼门口",
        "invariants": ["机位仍是固定", "色温不变", "低频 drone 不撤"]
      }
    }
  ]
}
```

### 3.5 弧级换家（Arc Override）

长篇里有些段落不是「单场偏移」，而是「整段换家」：友人被害后的 2–3 集，主基调本身要更重；一个大反转之后，整部戏可以比以前更冷。这时不要用场景 delta 硬撑，而是给这个弧段一个 `home` 覆盖：

```json
{
  "arc": {
    "range": "v2c03–v2c08",
    "home": {"bright": 0.16, "energy": 0.30, "control": 0.55, "warmth": 0.25, "weight": 0.88, "stylization": 0.18},
    "why": "友人被害，主角第一次失手",
    "returnAt": "v2c09 第一场",
    "returnBridge": "他在墓前把刀擦干净，重新系好",
    "absoluteFloor": {"bright": 0.08, "weight": 0.95}
  }
}
```

规则：

- 弧级 home 只覆盖这一段；`returnAt` 必须写，且要有一场「回岸戏」。
- 弧级 home 仍受作品的 `absolute floor/ceiling` 约束：甜宠可以有一段黑暗弧，但不能变成血腥片。
- 弧级换家是「整段变重」，不是「每场都写 delta」；否则预算会爆。
- 回岸不是「恢复原样」，而是「带着这段经历回到原样」：用同一个动作/物件/音乐动机把观众接回来。

---

## 4. 偏移算法：家域 + 上限 + 坡度 + 回岸

### 4.1 目标值

```python
target[axis] = clamp(home[axis] + delta[axis], floor[axis], ceiling[axis])
```

场景只能写 `delta`，不能写 `home`。这是硬规则。

### 4.2 场景功能 → 默认偏移

| 功能 | bright | energy | control | warmth | weight | stylization |
|---|---:|---:|---:|---:|---:|---:|
| 建立 | 0 | −0.05 | +0.05 | 0 | 0 | −0.05 |
| 升级 | −0.05 | +0.10 | +0.05 | −0.05 | +0.05 | 0 |
| 揭示 | −0.10 | +0.05 | +0.10 | −0.05 | +0.10 | −0.05 |
| 爆发 | −0.15 | +0.25 | +0.10 | −0.10 | +0.10 | +0.05 |
| 喘息 | +0.15 | −0.10 | −0.10 | +0.15 | −0.15 | +0.05 |
| 收束 | +0.05 | −0.10 | 0 | +0.10 | −0.05 | −0.05 |
| 钩子 | −0.20 | +0.10 | +0.05 | −0.10 | +0.15 | 0 |

这张表是**建议值**，作者可以改；但改完仍要过下面的预算和坡度。

### 4.3 预算

- 单集累计 `sum(abs(delta)) ≤ 2.5`（六轴平均偏移约 0.4）。
- 单集「峰值场」≤ 3 个；峰值之间至少隔 2 个场。
- 相邻场的 `bright / energy / warmth / weight` 跳变 ≤ 0.25；超过就要加过渡场或拆镜。
- 一场偏移后，2 场内至少有一轴回到 `home ± 0.05`。
- 相邻场对比带：`0.12 ≤ |target - previous| ≤ 0.35`。低于 0.12 是平，高于 0.35 是跳。

### 4.4 坡度与回岸

一个偏移场不是「整场都变」，而是：

```text
前 60%：还在旧基调里（给观众一个坐标）
中 30%：混着（hinge 动作/物件把两种味道接起来）
后 10%：落到新基调（但不越 ceiling）
```

`ramp` 是镜头数，不是秒数。2 镜是最稳的：第一镜给「松」的信号，第二镜才允许笑。

`residual` 是回岸时留下的东西：笑过之后看一眼门口、茶还热着、音乐尾音没散。它让观众知道「刚才的松是真的，但世界没变」。

`invariants` 是偏移过程中不变的东西：同一个机位、同一个色温、同一个音乐动机。变了，观众会觉得换了一部戏；不变，观众会觉得「还是这个世界，只是喘了口气」。

### 4.5 你举的那个例子，算出来是这样

**权谋剧 · 主基调 0.28 / 0.42 / 0.78 / 0.22 / 0.78 / 0.22**

```text
喘息场 delta：+0.15 / −0.10 / −0.10 / +0.15 / −0.15 / +0.05
target：       0.43 / 0.32 / 0.68 / 0.37 / 0.63 / 0.27
```

- 明暗从 0.28 到 0.43：亮了，但没到甜宠的 0.78。
- 温度从 0.22 到 0.37：近了，但没到甜宠的 0.85。
- 控制从 0.78 到 0.68：松了，但仍然是「他在掌控局面」。
- 重量从 0.78 到 0.63：轻了，但没到「游戏」。
- 表演幅度 0.27：可以笑，但不能演成喜剧。

**同样的「喘息场」放到甜宠剧（0.78 / 0.55 / 0.42 / 0.85 / 0.22 / 0.55）：**

```text
target：0.93 / 0.45 / 0.32 / 1.00 / 0.07 / 0.60
```

明暗接近满、温度拉满、重量几乎为零——这才是「不设防地撒糖」。

**同一张 delta 表，落在两个 home 上，出来是两种戏。** 这就是「主基调 + 局部偏移」的全部秘密：不是场景写了什么，而是它**从哪儿出发、被什么夹住**。

> 如果你觉得权谋的 0.43 还是太沉，那不是 delta 不够，是 home 选错了。把权谋的 home 调到 0.45，它就不再是权谋；要更亮，应该换预设（比如「冷峻纪实」或「悬疑压迫」），而不是把偏移开到越界。**偏移不能用来偷偷换类型。**

---

## 5. 翻译表：每个轴落到工坊的哪个字段

### 5.1 总表

| 轴 ↑ | 台词 / 文本 | 表演（S4 物理事实） | 镜头 | 剪辑 | 光色 | 声音 / 配音 |
|---|---|---|---|---|---|---|
| `bright` ↑ | 句尾上扬、允许玩笑、少用否定、称呼变亲 | 嘴角/眼角先动；笑只到 30–50%；动作完成度 70–100% | 近景、暖光、高调、柔光 | 2–4 秒、反应镜多 | 色温 +200~400K、饱和 +5~10% | 大调、木管/拨弦、房间混响短；声音亮、尾音上扬 |
| `energy` ↑ | 短句、打断、感叹、少停顿 | 动作幅度 80–100%、完成度 100%、呼吸快 | 手持、跟拍、推近、低机位 | 1.5–3 秒、跳切、J-cut | 高对比、硬光、边缘光 | 鼓点、低频、环境声密；语速快 5–15% |
| `control` ↑ | 陈述句、少解释、停顿压人 | 下巴抬、视线压、动作朝对方、完成度 100% | 低机位、中心构图、占画幅大 | 长 hold、少切 | 侧光/顶光、暗部、硬阴影 | 低频 drone、静音、近讲、音量稳 |
| `warmth` ↑ | 第二人称、称呼变化、短句+停顿 | 距离近、目光停留、呼吸可见、手指小动作 | 近景、浅景深、过肩、平视 | 3–5 秒、慢切 | 暖色、逆光、柔焦、低对比 | 气声、近讲、慢 5%、尾音软 |
| `weight` ↑ | 少台词、短句、沉默、书面词 | 动作慢、肩沉、眼神空、完成度 60–70% | 固定、远景、负空间、俯拍 | 长镜、黑场、静音 | 去饱和、冷灰、硬光、低 key | 低频、无声、耳鸣、混响长 |
| `stylization` ↑ | 夸张台词、拟声词、重复句 | 动作幅度 100%、变形/Q 版/符号、定格 | 广角、跳轴、特写、荷兰角 | 快切、定格、升格 | 高饱和、平光、漫画符号 | 卡通音效、夸张呼吸、音高跳 |

### 5.2 权谋 · 喘息场（可直接拼进 `_scene_prompt`）

```text
【本场基调】主基调：权谋·肃杀（明 0.28 / 能 0.42 / 控 0.78 / 温 0.22 / 重 0.78 / 演 0.22）。
本场偏移：明 +0.15、能 −0.10、控 −0.10、温 +0.15、重 −0.15、演 +0.05；上限：明 ≤0.46、温 ≤0.40、演 ≤0.32。
翻译：可以松一口气，不可以撒糖。
- 台词：句尾最多上扬半度；允许一句打趣，说完停半拍；不许叠词、撒娇、拖长音。
- 表演：肩线放下两厘米；嘴角单侧提 30% 即收；笑不出声；动作完成度 70%，不做大动作。
- 镜头：仍用固定机位或极慢推；不许环绕、升格、甩镜；景别只从中景到中近景。
- 光色：色温 +150K，饱和 +5%；主光方向不变；不许满屏暖黄。
- 声音：环境声不变；音乐只留一件乐器（低音提琴拨弦），音量 −18dB；不许换欢快主题。
- 剪辑：本场可多用 0.5 秒反应镜；切点仍落在动作完成点，不许跳切。
【对比锚】像「紧绷的弦松了半寸」，不像「换了一个世界」。
```

### 5.3 甜宠 · 日常场

```text
【本场基调】甜宠·轻喜（明 0.78 / 能 0.55 / 控 0.42 / 温 0.85 / 重 0.22 / 演 0.55）。
翻译：轻、暖、近，笑到眼角。
- 台词：语速快半拍，句尾上扬；允许叠词、抢话、说完自己先笑；不许播音腔、不许冷脸。
- 表演：距离半步内；目光在对方脸上多停半拍；笑到眼角；手指有小动作；动作完成度 100%，但不夸张。
- 镜头：近景/中近景为主；浅景深；过肩或侧向双人；允许轻微手持。
- 光色：暖色、逆光、柔焦；色温 +300K；高光柔。
- 声音：近讲、气声、音量偏小；语速 +8%；句尾上扬；音乐轻拨弦/木琴，−16dB。
- 剪辑：2–4 秒；反应镜多；切点落在笑/停顿上。
【对比锚】像「两个人在同一个房间里说悄悄话」，不像「舞台上演给观众看」。
```

### 5.4 悲怆 · 余波场

```text
【本场基调】悲怆·沉重（明 0.14 / 能 0.24 / 控 0.30 / 温 0.34 / 重 0.95 / 演 0.18）。
翻译：声音先塌，人再塌。
- 台词：少；短句；允许不说话；不许解释性长句；不许哭喊。
- 表演：肩沉、手垂、眼神空；呼吸浅；动作完成度 60%；不擦泪，让泪自己停。
- 镜头：固定、远景、负空间；不许推近脸部；不许环绕。
- 光色：去饱和、冷灰、低 key；保留一处暖色（遗物/灯）。
- 声音：环境声留空；低频；远处一声；音乐只留单件弦乐或无声。
- 剪辑：长镜；黑场；不许快切。
【对比锚】像「房间突然变大」，不像「有人在演悲伤」。
```

---

## 6. 声音专项：这是当前最弱、也最该先补的一环

### 6.1 现状

- 工坊用 Seedance 的 `generateAudio` 生成原生音频；对白、环境、语气都交给视频模型。
- `dialogue[].delivery` 大量为空；空了就落「自然、轻声」。
- 跨镜音色不锁：同一角色在 5 个镜头里可能像 5 个人。
- 没有 BGM、没有混音、没有 ducking；`compose` 只拼接对白轨。
- 没有可测量的配音参数：音高、语速、能量、停顿比都拿不到。

### 6.2 三档方案

| 档 | 做法 | 控制力 | 成本 | 适合 |
|---|---|---|---|---|
| **L0 提示词 + 音频参考** | 给每个角色 3–8 秒干声参考；Seedance 2.5 支持音频参考，可锁音色/语气；prompt 写具体语速、音高、停顿 | 中 | 低（同一镜生成成本） | 先跑通，所有项目 |
| **L1 本地 TTS + 音频参考** | IndexTTS-2.5 / CosyVoice 3 生成逐句配音（8 维情绪向量 + `emo_alpha` + `duration_factor`），把干声作为 Seedance 的音频参考对口型 | 高 | 中（GPU / API） | 重点剧集、需要「调情/害羞/压抑」的细活 |
| **L2 TTS + 后期对口型** | TTS 后接 LatentSync / MuseTalk 等对口型；完全掌控表演与声音 | 最高 | 高（多一道工序） | 电影级、需要反复改台词 |

**建议：先做 L0（1–2 天），再用 L1 打一部样片。** L0 已经能解决「音色跨镜不像同一个人」和「语速/情绪完全失控」的大半问题。

### 6.3 角色声音卡（Voice Card）

和人物卡的「脸」一样，每个角色要有一张「声音卡」：

```json
{
  "characterId": "c0007",
  "refAudio": "voices/c0007_8s.wav",
  "home": {
    "happy": 0.10, "angry": 0.05, "sad": 0.10, "afraid": 0.05,
    "disgusted": 0.00, "melancholic": 0.15, "surprised": 0.05, "calm": 0.50
  },
  "range": {
    "pitchSemitone": [-2, 3],
    "rate": [0.90, 1.10],
    "breath": [0.10, 0.40],
    "volumeDb": [-4, 2]
  },
  "never": ["播音腔", "娃娃音", "拖长音"]
}
```

逐句：

```text
line_emotion = clamp(char.home + scene.delta_voice + line.delta, char.range)
```

- 有 `delivery` 文本：以文本为准，声音卡只做上下限。
- 没有 `delivery`：由基调层自动填，但必须落在 `char.range` 内。

### 6.4 八维情绪向量怎么从六轴推

IndexTTS-2.5 的情绪向量顺序是：

```text
[happy, angry, sad, afraid, disgusted, melancholic, surprised, calm]
```

一个可用的启发式（不需要训练）：

```python
happy      = 0.9*bright*(1-weight) + 0.3*warmth - 0.2*control
calm       = 0.7*(1-energy) + 0.3*(1-abs(bright-0.5)*2)
sad        = 0.8*weight*(1-bright)
angry      = 0.7*energy*control*(1-warmth)
afraid     = 0.6*(1-control)*weight
melancholic= 0.6*weight*(1-energy)
surprised  = 0.5*energy*(1-control)
disgusted  = 0.3*(1-warmth)*(1-bright)
```

然后每项 **clamp 到 0–1**，再归一化到 `sum ≤ 1.5`；`emo_alpha = 0.35 + 0.45 * deviation`（0.35–0.80）；`duration_factor = 1.15 - 0.30 * energy`（0.85–1.15，能量越高语速越快）。

### 6.5 「害羞 / 调情」怎么落

不要写「害羞」。写成：

```text
音量 −3dB；语速 −5%；句尾上扬 1–2 个半音；换气在关键词前；
笑只到鼻腔，不出声；说完停 0.3 秒；目光先躲再回来。
```

在甜宠里，这些可以全开；在权谋的喘息场里，只允许「句尾上扬半度 + 说完停半拍 + 目光躲一次」，**不许笑出声、不许叠词、不许靠近**。同一个「害羞」，两种上限。

### 6.6 验收指标

用 `librosa` / `parselmouth` 离线算，逐句和角色 home 比：

- `F0 mean`（相对角色基准，半音）
- `F0 range`（情绪起伏）
- `speech rate`（字/秒）
- `RMS energy`（音量）
- `pause ratio`（停顿占比）
- `breathiness`（HNR 或频谱斜率，可选）

再用 `SenseVoice` 做情绪/事件软校验（它支持情感识别），只出 warning。超过 `char.range` 的句子标红，人工抽听。

---

## 7. 工程落点：在这个仓库里改哪

### 7.1 新增 `darkroom/tone.py`

纯 Python，无新依赖，先做「数据 + 解析 + 渲染」，不碰模型。

```python
PRESETS = {...}          # 12 个预设
AXES = ("bright","energy","control","warmth","weight","stylization")
SCENE_FUNCTIONS = {...}  # 7 种功能 → 默认 delta

def resolve(home, delta, floor, ceiling) -> dict: ...
def clamp_delta(home, delta, excursion, floor, ceiling) -> dict: ...
def render_season_block(tone) -> str: ...
def render_scene_block(tone, scene_tone, character_tones=None) -> str: ...
def render_keyframe_block(tone, scene_tone) -> str: ...
def render_delivery(tone, scene_tone, line, char_card=None) -> str: ...
def render_negative(tone, scene_tone) -> str: ...
def voice_vector(tone, scene_tone, char_card=None) -> list[float]: ...
def check_budget(curve) -> list[str]: ...
```

### 7.2 `darkroom/season.py`

- `SEASON_SYSTEM`（约 76 行）的 `tone` schema 从 `{keywords, visual, pace}` 扩成：
  ```json
  {"key":"","home":{},"excursion":{},"floor":{},"ceiling":{},"never":[],"anchors":[],"voice":{}}
  ```
- `_season_context`（约 587 行）已经把 `tone` 传进分集，不用改结构，只要保证新字段透传。
- `_build_one`（约 543 行）把 `toneKey` / `tone` 传给 `episodes.analyze`。

### 7.3 `darkroom/pipeline.py`

| 位置 | 改什么 |
|---|---|
| `_season_prompt_block`（约 516） | 把 `tone.visual/pace` 两行换成完整的 `render_season_block()`：六轴、never、anchors、voice 策略 |
| `_scene_prompt`（约 5514，台词段 5695–5729） | 用 `render_scene_block()` 替换写死的「生活化/克制」；`delivery` 为空时用 `render_delivery()` 填；negative 合并 `render_negative()` |
| `_keyframe_prompt`（约 1767） | 增加 `render_keyframe_block()`：本场的光比、色温、饱和度、表情幅度、构图松紧；仍保留身份/空间锁定 |
| `BREAKDOWN_SYSTEM_PROMPT`（约 813） | 把「delivery 只写生活化……」改成「按本项目基调写 delivery；没有基调时沿用生活化」；在 shot schema 加 `toneDelta` / `toneFunction` |
| `compose`（约 6082） | 增加 BGM 输入：`-stream_loop -1 -i music`、`atrim` 到总时长、`volume`、`sidechaincompress` 以对白为侧链做 ducking、`amix`；保留字幕和 LUT |
| `analyze`（约 3000） | 接收 `tone_key` / `tone`，写进 `episode["settings"]` 和 `episode["tone"]`；没有就保持现状（向后兼容） |

### 7.4 `darkroom/http_api.py`

- `POST /api/episodes/analyze`：接受 `toneKey`、`tone`（可选）。
- `PUT /api/episodes/{id}`：接受 `tone`、`toneKey`，并对场景 `toneDelta` 做 clamp。
- `POST /api/episodes/{id}/compose`：接受 `musicId` / `musicGain` / `ducking`（可选）。
- 参照 `gagEnabled` 的处理方式（约 780 / 799 / 1093 行），保持同样的布尔/字符串兼容写法。

### 7.5 `web/`

新增「基调」面板：

- 顶部：12 个预设卡片（带 5 秒锚片段/锚图）。
- 中部：6 个滑杆，标出 `home` 和允许区间（阴影带）；不要给 12 个滑杆。
- 下部：场景列表，每场只给 3 个「更亮 / 更暖 / 更松」的快捷偏移，以及一个「锁在家域」按钮。
- 右侧：「试听」——用当前声音卡合成一句；「试看」——用当前基调生成一张关键帧。
- 曲线视图：本集 target vs measured；红标越界/跳变。

### 7.6 `tests/test_tone.py`

- `clamp` 边界：delta 超出 excursion 时被夹住。
- `home` 不被场景改写。
- 权谋喘息场的 target 不超过 ceiling。
- 甜宠喘息场的 target 接近 ceiling。
- `voice_vector` 和为 0 时不崩。
- 没有 `tone` 时，渲染结果与旧行为完全一致（向后兼容）。

---

## 8. 验收：Tone Critic

### 8.1 文本 critic

读「本集场次表 + 台词 + 表演 + 镜头」，按六轴打分（0–1），并检查：

- 本场 target 是否落在 `floor/ceiling` 内。
- 相邻场跳变是否 ≤ 0.25。
- 本集峰值是否 ≤ 3。
- 是否有 `never` 命中。
- 偏移场是否有 `hinge` / `residual` / `invariants`。

输出 warning，不硬挡。每条给「哪一场、哪一轴、差多少、建议往哪改」。

### 8.2 视觉 critic

- 关键帧：色温、饱和、对比、HSV 均值；与基调锚图的 CLIP/embedding 距离。
- 镜头：平均镜长、切点密度、运动幅度（光流）。
- 与目标曲线对照，标出「这场看起来比目标更甜/更丧」。

### 8.3 声音 critic

- 逐句 F0 / rate / energy / pause，和角色 home 比。
- SenseVoice 情绪软校验。
- 跨镜同一角色的音色相似度（embedding）——低于阈值就提示「换参考音频/重生成」。

### 8.4 人眼

盲测：同一场做 3 个版本（current / target / target+20%），让 5–10 个人选「哪一版最像这部戏」。这是唯一能验证「味道」的办法。

---

## 9. 路线图

### P0 · 让基调能进提示词（1–2 天）

- 新增 `darkroom/tone.py`：12 预设、六轴、clamp、render。
- 注入 `_scene_prompt` 的台词/表演段；`_keyframe_prompt` 的光色/表情段。
- `delivery` 为空时自动填。
- 不做 UI；用 JSON 手改验证。
- 产出：同一集 3 场，current vs tone 两版对比。

### P1 · 让作者能调（3–5 天）

- 季书 `tone` 扩展；分集继承。
- 场景 `toneDelta` + clamp + 预算。
- 「基调」面板（预设 + 6 滑杆 + 场景快捷偏移）。
- 文本 critic + 报告。
- 产出：一部 3–5 分钟样片，A/B 盲测。

### P2 · 让声音可控（约 1 周）

- 角色声音卡；L0 音频参考接进 Seedance。
- IndexTTS-2.5 适配器（可选）；逐句情绪向量 + `emo_alpha` + `duration_factor`。
- 配音指标（F0/rate/energy/pause）+ 报告。
- 产出：同一角色 5 镜音色一致；「害羞/压抑」两句可对比。

### P3 · 让整部戏有曲线（1–2 周）

- 集/弧曲线编辑器；峰值/对比/回岸检查。
- BGM：ACE-Step / MusicGen 生成床，或授权曲库；`compose` 加 ducking。
- 视觉 critic；批量 A/B；锚片段库。
- 产出：一季 3 集的基调曲线 + 自动报告。

---

## 10. 先例与研究：哪些能借，哪些不能

### 10.1 叙事 / 情绪曲线

| 来源 | 能借什么 | 注意 |
|---|---|---|
| [The emotional arcs of stories are dominated by six basic shapes](https://rd.springer.com/article/10.1140/epjds/s13688-016-0093-1)（Reagan et al., EPJ Data Science 2016） | 六种基本情绪弧（fall / rise / fall-rise / rise-fall / rise-fall-rise / fall-rise-fall），可直接做季/集的曲线模板 | 它是长篇叙事统计，不是镜头级；用来定「集曲线」而不是「单场」 |
| [Short Drama Emotion Curve](https://skillhub.360.com/skills/beermanzz/short-drama-emotion-curve)（社区技能） | 60–90 秒单集的 Setup / Confrontation / Crisis / Hook；虐点/爽点节奏；「压得越深，弹得越高」 | 偏投流短剧；精品向要放宽 |
| [AI Storyboard Director v5.2](https://github.com/62656456/ai-storyboard-director-v5.2) | **十二情绪 → 镜头**的物理信号表（悲伤=肩沉/中近景/缓推；压抑=下颌紧/固定/切点延后……）；「情绪锚在大身体信号上，不锚在微表情」；漫剧/竖屏节奏 | 它是分镜提示词工程，不是运行时系统；可把它的表搬进 `tone.py` 的翻译层 |
| [ManjuForge](https://github.com/mengxiujie/ManjuForge)（[AtomGit 镜像](https://gitcode.com/gcw_LRlig9U4/manjuforge)，MIT-0） | 结构化输出里带「情绪标注 / 配音文案」；3 秒钩子、层次情绪递进 | 它解决「剧本结构」，不解决「主基调 + 局部偏移」；可借字段设计，不借实现 |
| [ByteDance Comic Drama Generator](https://github.com/bytedance/agentkit-samples/tree/main/python/02-use-cases/comic_drama_gen)（Apache-2.0） | 8 步流水线、STYLE_ANCHOR、多题材、质量评分 | 同样没有基调层；它证明「工业化管线」缺的不是画面，是味道控制 |

### 10.2 声音 / 配音

| 来源 | 能借什么 | 注意 |
|---|---|---|
| [IndexTTS（IndexTTS-2.5）](https://github.com/index-tts/index-tts) | 零样本音色克隆；**8 维情绪向量** `[happy, angry, sad, afraid, disgusted, melancholic, surprised, calm]`；`emo_alpha` 控制强度；`duration_factor` 0.5–2.0 控语速；情绪参考音频 | License 是 bilibili Model Use License，商用要单独确认；GPU 需求 |
| [CosyVoice](https://github.com/FunAudioLLM/CosyVoice)（CosyVoice 3） | instruct 控制语言/方言/**情绪/语速/音量**；流式、低延迟；中文强 | 需要试它的「情绪指令」对细颗粒度（害羞/压抑）是否够稳 |
| [Seed-VC](https://github.com/Plachtaa/seed-vc) | 零样本声音转换，保留原表演的韵律/停顿，只换音色 | 适合「先找人录一版情绪对的干声，再转成角色音色」；License 需确认 |
| [SenseVoice](https://github.com/FunAudioLLM/SenseVoice) | 情感识别 + 音频事件检测，做配音验收 | 只做软校验，不做硬闸门 |

### 10.3 视频 / 情感控制

| 来源 | 能借什么 | 注意 |
|---|---|---|
| [EmoWorld: A Decoupled Affective Field for Controllable Emotional Video Generation](https://arxiv.org/abs/2608.06231)（2026） | 把**全局氛围 / 语义情感线索 / 时间演进**拆成三层分别控制；在 Wan2.2 上做 steering | 它是模型内部 steering，工坊接不了；但这三层和我们「Bible / Delta / Curve」一一对应，是理论背书 |
| [Seedance 2.5](https://replicate.com/bytedance/seedance-2.5/api/schema) | 原生音频、30 秒内、图像/视频/音频参考；[音频参考指南](https://seedance-ai.hk/zh-cn/blog/seedance-2-5-music-mv/) 明确「8–20 秒音频参考锁节拍与情绪；3–8 秒干声锁口型/语气」 | 工坊现在只用了图像参考；音频参考是 L0 的关键。**以官方 API 文档为准，先用 12 秒片段验证，再全量** |
| [MusicGen](https://arxiv.org/abs/2306.05284)（Meta，NeurIPS 2023） | 文本/旋律条件生成音乐；可做「基调床」 | 权重 CC-BY-NC，商用交付要换 ACE-Step 或授权曲库 |
| [ACE-Step 1.5](https://github.com/ace-step/ACE-Step-1.5)（MIT） | 本地音乐生成，可商用；适合按基调批量出 30–60 秒床 | 质量/风格稳定性要自测；人声歌曲不建议 |

### 10.4 一句话总结这些先例

- **有「情绪标签」的（ManjuForge、短剧情绪曲线）**：解决「这一场是什么情绪」，不解决「整部戏是什么味道、场景能偏多少」。
- **有「情绪控制」的（IndexTTS、CosyVoice、EmoWorld）**：解决单个模型的情绪参数，不解决跨镜头/跨模态的一致性。
- **有「工业化管线」的（ByteDance Comic Drama Generator）**：解决生产流程，不解决味道。
- **工坊的差异化**：把「家域 + 偏移 + 翻译 + 校验」做成一条跨模态的基调层。这是目前这些项目都没做的。

---

## 11. 风险与边界

1. **提示词对 Seedance 的控制力有限。**
   微表情、语气这些细颗粒度，视频模型不一定照做。所以声音要走 TTS/音频参考，不能只靠 prompt。

2. **跨镜音色漂移。**
   原生音频每镜重生成，音色会变。必须用「声音卡 + 参考音频」锁住；没有参考音频，就不要承诺「同一角色跨 10 镜声音一致」。

3. **过度参数化。**
   12 个滑杆没人会用。坚持「预设 + 6 轴 + 场景 3 个快捷偏移」。

4. **基调不是越亮越好。**
   权谋的喘息场之所以好看，是因为它**没有**变成甜宠。系统要保护对比，不是最大化局部快乐。

5. **音乐/字体/参考图的授权。**
   交付项目只允许 CC0 / CC-BY / 自有 / 明确授权；MusicGen 权重是 CC-BY-NC，不能直接进交付包；IndexTTS 的 License 也要单独确认。

6. **评审主观。**
   Tone Critic 只做 warning；最终靠盲测。不要用「情绪必须等于某个词」做硬门禁——`VISION_CHECK.md` 已经证明会误杀。

---

## 12. 最小可行实验（建议先做这个）

**选一部现成的剧，3 场戏，做两版。**

- 剧：`入室抢劫般的招生`（偏喜剧/荒诞）或 `长兄赠我余温`（偏甜/暧昧）或 `冷于冰`（偏权谋/沉重）。三部各选一部更好。
- 场：
  1. 建立场（定味道）
  2. 喘息场（最容易「一松就甜」）
  3. 爆发/悲怆场（最容易「一重就闷」）
- 版本：
  - A：现状（生活化克制）
  - B：基调层（home + delta + 翻译）
- 评：
  - 盲测 5–10 人：「哪一版更像这部戏？哪一版更像同一部戏里的这一场？」
  - 声音：F0 / rate / pause 对比。
  - 镜头：平均镜长、色温、饱和度对比。

**如果 B 在「喘息场」明显更好，但在「建立场」过火，说明 home 选高了；如果 B 在「爆发场」不够重，说明 weight 的翻译还不够。** 这一轮就能把预设校准到可用。

---

## 13. 附：和现有 `gag` 的关系

- `gag` 是「视觉变形能力」：方块头、Q 版、白眼、符号。它解决「这一秒好不好笑」。
- 基调层是「整部戏的味道」：语速、语气、镜头、光色、音乐。它解决「这部戏是不是这个味道」。
- 两者可以叠加：`stylization` 高 + `gagEnabled` 开 = 沙雕；`stylization` 低 + `gagEnabled` 关 = 正剧。
- 冲突时：**基调层管上限，gag 管手段**。基调说「本场表演幅度 ≤0.32」，gag 就不能把整场变成 Q 版；只能在单镜里做一个 0.5 秒的笑点，然后收回来。

---

## 14. 参考链接

- EmoWorld：<https://arxiv.org/abs/2608.06231>
- IndexTTS：<https://github.com/index-tts/index-tts>
- IndexTTS2 论文：<https://arxiv.org/abs/2506.21619>
- CosyVoice：<https://github.com/FunAudioLLM/CosyVoice>
- CosyVoice 2 论文：<https://arxiv.org/abs/2412.10117>
- Seed-VC：<https://github.com/Plachtaa/seed-vc>
- SenseVoice：<https://github.com/FunAudioLLM/SenseVoice>
- MusicGen：<https://arxiv.org/abs/2306.05284>
- ACE-Step 1.5：<https://github.com/ace-step/ACE-Step-1.5>
- Seedance 2.5 API：<https://replicate.com/bytedance/seedance-2.5/api/schema>
- Seedance 2.5 音频参考指南：<https://seedance-ai.hk/zh-cn/blog/seedance-2-5-music-mv/>
- 情绪弧论文：<https://rd.springer.com/article/10.1140/epjds/s13688-016-0093-1>
- 短剧情绪曲线：<https://skillhub.360.com/skills/beermanzz/short-drama-emotion-curve>
- AI Storyboard Director v5.2：<https://github.com/62656456/ai-storyboard-director-v5.2>
- ManjuForge：<https://github.com/mengxiujie/ManjuForge>
- ByteDance Comic Drama Generator：<https://github.com/bytedance/agentkit-samples/tree/main/python/02-use-cases/comic_drama_gen>

---

## 15. 已实现（2026-11-29 第一版）

### 15.1 新增 / 修改

| 文件 | 内容 |
|---|---|
| `darkroom/tone.py`（新增） | 12 个预设、六轴、`coerce_tone` / `scene_target`、`season_block` / `scene_block` / `keyframe_block` / `delivery_for` / `negative_for`、`voice_vector` / `voice_params`、`budget_check` / `curve` / `summary` |
| `darkroom/pipeline.py` | `analyze` 接收 `tone_key/tone`；季块、场提示、关键帧、lean 提示、breakdown 规则接入；`update` 支持 `tone/toneKey/scene.tone/musicFile`；`compose` 支持 BGM + sidechain ducking；`_public` 返回 `toneSummary` |
| `darkroom/season.py` | 季书 schema 增加 `tone`；创建/更新/拆集继承；季书扫描后自动归一化 `bible.tone` |
| `darkroom/http_api.py` | bootstrap 返回 `tones`；`GET /api/tones`；季/分集接口接收 `toneKey/tone` |
| `web/index.html` + `web/assets/app.js` + `styles.css` | 「TONE / 基调」下拉、看板「基调」按钮、预设 + 六轴 + 目标曲线 + 场景功能/强度 + BGM 的面板 |
| `tests/test_tone.py`（新增） | 23 条：预设、clamp、权谋/甜宠对照、渲染、hinge/残留、voice、预算、pipeline、update、BGM 合成 |

### 15.2 兼容性

- 没有 `tone` / `toneKey` 的项目：`tone_for_episode()` 返回 `None`，所有渲染函数返回空串，原有提示词与成片行为不变。
- 已有的 `gagEnabled` 继续有效；基调与 gag 可叠加，基调管上限、gag 管单镜手段。
- 旧项目第一次打开时不会自动加基调；需要在「基调」面板里选一个预设，或 `PUT /api/episodes/{id}`。

### 15.3 API 示例

```http
PUT /api/episodes/ep0001
{
  "tone": {"key": "intrigue", "home": {"bright": 0.28, "energy": 0.42, "control": 0.78, "warmth": 0.22, "weight": 0.78, "stylization": 0.22}},
  "scenes": [
    {"id": "s12", "tone": {"function": "喘息", "scale": 1.0}}
  ],
  "musicFile": "music/intrigue-drone.wav",
  "musicGainDb": -18,
  "musicDucking": true
}
```

```http
POST /api/episodes/analyze
{"title": "...", "chapter": "...", "toneKey": "sweet", "styleKey": "semi"}
```

### 15.4 已知边界

- 配音仍是 Seedance 原生音频；`voice_vector` / `voice_params` 已经算好，但还没有接 IndexTTS / CosyVoice、也没有把音频参考传给 Seedance（L0/L1 待接）。
- 视觉 critic、集/弧曲线编辑器还没做；`budget_check` 已经在 `toneSummary.warnings` 里出提示。
- BGM 只接受 `vault/music/` 下的本地文件；没有上传 UI、没有自动选曲。
- 预设值是起始校准，不是绝对值；需要用真实剧集做 A/B 再调。

### 15.5 建议的下一步

1. 用一部现成剧的 3 场戏（建立 / 喘息 / 爆发）做 current vs tone 的盲测，校准预设。
2. 接 L0：给主要角色录 3–8 秒干声，作为 Seedance 音频参考；`voice_params` 写进 delivery。
3. 接 L1：IndexTTS-2.5 / CosyVoice 3 生成逐句配音，再把干声喂给 Seedance。
4. 做视觉 critic：关键帧色温/饱和/表情幅度与目标轴对照，只出 warning。

