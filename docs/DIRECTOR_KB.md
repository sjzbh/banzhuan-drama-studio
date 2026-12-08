# 导演知识库与动作拆解

- 代码：`darkroom/director.py`
- 注入节点：导演计划（`direct_beat`）、拆镜头（`breakdown_beat`）、镜头生成（`_scene_prompt`）
- 可见入口：漫剧页「导演知识库 ↗」、节拍卡「动作拆解模板」

## 它解决什么问题

原来的拆镜头节点会写很漂亮的镜头语言，但没有强制检查：

- 一个 5 秒镜头里是否塞了多个主动作；
- 角色是否先出现在画面里，还是被“凭空生成”；
- 家具/椅子/门的位置是否连续；
- 机位在真实空间里有没有落脚点；
- 对话是否被写成舞台腔、用力过猛。

现在知识库和动作模板在**调用导演/拆镜头 LLM 之前**注入，并在导演 coverage 不足时由程序补足最低结构。

## 规则节选

| ID | 规则 |
|---|---|
| `grammar-180` | 180 度轴线、视线方向、左右关系 |
| `grammar-30` | 相邻镜头至少约 30 度或景别差 |
| `coverage-establish` | 先建立空间，再发生动作 |
| `coverage-one-action` | 一镜一主动作 |
| `coverage-cut-on-action` | 动作中剪辑、动作/反应 |
| `continuity-layout` | 门/桌/椅/窗/家具位置固定 |
| `camera-physical` | 机位必须可落地，不航拍/穿墙/穿门 |
| `coverage-entrance` | 入画/出画必须有物理入口 |
| `dialogue-coverage` | 对话用过肩/单人/反应镜头 |
| `dialogue-natural` | 生活化说话，不舞台腔/播音腔 |
| `long-take-motivation` | 长镜头运动必须有动机 |
| `safety-minors` | 未成年角色安全表达 |

## 动作模式

### 破门抢人 / 掳走

识别词：破门、踹、踢开、抢、掳、抄起、扛、夹住、带走……

最低 4 个 coverage：

1. **establishing**：先建立房间/家具/两个被抢角色的初始位置，门关着。
2. **action**：门被踹开，老师从门口入画；被抢角色仍在原位。只完成破门。
3. **action**：老师控制第一个角色，第二个仍在画面。只完成第一次控制。
4. **action**：控制/扛起两人，向门口移动，不冲出楼道。

程序会在 LLM coverage 少于 4 个、或第一个不是 establishing 时，用模板补足或重建 coverage。拆镜头 LLM 仍负责写具体动作、光线、表演；模板只保证结构不塌。

### 追逐 / 逃跑

最低 3 个 coverage：建立追逐关系与路线 → 一次空间阻隔/转折 → 结果/反应。

### 冲突 / 打斗

最低 3 个 coverage：建立站位与距离 → 一次明确攻防 → 结果/反应。

## 和镜头生成的关系

拆出的每个镜头仍会走 `_scene_prompt`，运行时再追加：

- 本镜起始状态；
- 角色必须从第一帧起可见，不能先空椅再生成角色；
- 空间/家具锁定；
- 一镜一主动作；
- 物理机位；
- 生活化表演。

所以即使 LLM 的 `videoPrompt` 有遗漏，最后送 Seedance 的提示词仍有硬约束。

## 生成前警告

`validate_scenes` 会给出：

- `empty_room_with_cast`：有角色却写空椅/空房 → **error，生成前直接拦住**；
- `camera_path_implausible`：航拍/高位下压/穿墙/穿门 → warning，建议改；
- `too_many_actions`：5–6 秒镜头里多个主动作 → **error，生成前直接拦住**。

前两项不能带着旧提示词硬生成；先重拆/改镜头语言，或生成包含人物和空间的关键帧。

## 使用流程

对已经存在的项目：

1. 找到「破门抢人」这个节拍。
2. 点节拍卡上的「重拆」。
3. 重拆时会自动识别动作模式、补足 4 镜 coverage，再让 LLM 写镜头语言。
4. 逐镜生成关键帧，关键帧必须包含房间和人物初始位置。
5. 设为首帧，再生成视频。
6. 质量门禁检查。

不需要重新分析整章。只重拆受影响的节拍。

## 和导演风格库的分工

- 本文的导演知识库（`darkroom/director.py`）管**结构**：轴线、景别差、一镜一动作、
  空间连续、机位物理、对话覆盖。它是硬规则，和具体导演无关。
- `提示词包/导演风格库/` + `darkroom/director_styles.py` 管**气质**：核心风格、
  视觉特征、调色启示、机型/胶片/滤镜/焦段/光圈、英文后缀。它按工序切片：
  导演计划只拿核心风格一句；关键帧/视频才拿技术字段。详见 `docs/DIRECTOR_STYLES.md`。

两者可以同时开：导演计划节点会先拿到导演风格的核心句，再拿到本文的镜头语法规则；
不会把机型或调色词塞进 coverage。

## 参考来源

这些规则是对经典镜头语法的摘要，不是原文复制：

- [Thompson & Bowen, *Grammar of the Shot* (PDF)](https://moodle.fspac.ubbcluj.ro/pluginfile.php/62941/course/overviewfiles/Roy%20Thompson%2C%20Christopher%20J.%20Bowen-Grammar%20of%20the%20Shot%2C%20Second%20Edition%20%282009%29.pdf?forcedownload=1)
- [180 度角原则（维基百科）](https://zh.wikipedia.org/wiki/180%E5%BA%A6%E8%A7%92%E5%8E%9F%E5%88%99)
- [Bowen, “Will It Cut? Shooting for Editing”, *Grammar of the Shot*](https://www.taylorfrancis.com/chapters/mono/10.4324/9781003257356-5/cut-shooting-editing-christopher-bowen)

## 边界

- 知识库不是自动导演；它约束结构和物理连续性，不替你决定这场戏好不好看。
- 动作模板是保守的最低 coverage；如果创作者要更风格化的长镜头，可以在模板之上合并/重写，但不能让一个 5 秒镜头承担四个主动作。
- 表演/台词语气仍需要人工审片；提示词只能降低“用力过猛”的概率。
