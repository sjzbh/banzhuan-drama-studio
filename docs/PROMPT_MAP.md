# 提示词地图（2026-12-03）

工坊里会「拼提示词」的地方一共 **10 个出图点 + 4 个出视频点 + 3 个给文本模型的点**。
这份文档只回答三件事：每一处由谁拼、每个格子归谁、还有没有残留。

复跑体检：

```
python tools/audit_prompt_residue.py            # 打印
python tools/audit_prompt_residue.py --strict   # 有命中返回 1
```

体检用一份合成人物卡 + 一镜分镜，在临时库里把下面每一条都真拼一遍，只读、不花钱。

---

## 1. 出图点位（Seedream）

| # | 点位 | 代码 | 输入层 | 现状 |
|---|---|---|---|---|
| 1 | 人物定妆·文生图 | `pipeline._character_image_prompt` | 卡外观 + 年龄/性别守卫 + 画风段 + 项目风格 + 比例 + 固定尾句 + 反向 | ✅ 尾句唯一的 owner |
| 2 | 人物定妆·图生图 | `pipeline._character_reference_prompt` | 卡外观 + 守卫 + 参考一致性 + 画风段 + 反向 | ✅ 不带构图/背景/棚光 |
| 3 | 人物卡面板出图 | `http_api._generate_image` | 有 prompt 用 prompt；没有就转 1/2 | ✅ 2026-12-03 起不再自己拼 |
| 4 | 参数工坊预览/出图 | `http_api._lab_preview/_lab_generate` + `lab.compose_fields` | 参数拆项 + 画风段 + 渲染参数（默认档已空） + 反向 | ✅ 默认档不再写背景/光/皮肤 |
| 5 | 换装 / 三视图 | `http_api`（kind=view/outfit） | 卡外观 + 守卫 + 全身构图 + `PROPORTION_FULL` + `style_visual_line` + 反向 | ✅ 白底与全身是有意为之 |
| 6 | 表情特写 | `http_api`（kind=expression） | 1 的文本 + 一句「表情：X」插在反向之前 | ✅ |
| 7 | 场景空镜 | `pipeline._scene_asset_prompt` | 地点描述 + `style_scene_line` + 空镜约束 + 反向 | ✅ |
| 8 | 关键帧 | `pipeline._keyframe_prompt` | 12 条通用条款 + 场景 + cast 行 + 画风 + 反向 | ✅ cast 行已剥表情/朝向 |
| 9 | 关键帧·事件 | `pipeline._keyframe_asset_prompt` | 事件两句 + 8 | ✅ |
| 10 | 短视频首帧 | `shorts._image_prompt` | imagePrompt + 比例 + `style_visual_line` + cast + 反向 | ✅ |
| — | 「照这张再来」 | `http_api._vary_prompt` | 复用存下来的 `keyframePrompt` / 重拼人物卡 / 场景卡 | ⚠️ 见 §6.4 |
| — | 前端预览 | `web/assets/app.js` `characterSeedreamPrompt` / `characterReferencePrompt` | 与 1/2 同源，字符串手工同步 | ⚠️ 见 §6.5 |

## 2. 出视频点位（Seedance）

| # | 点位 | 代码 | 组成 | 现状 |
|---|---|---|---|---|
| 11 | 分镜·完整 | `pipeline._scene_prompt` | 素材绑定 + 项目风格圣经 + staging 景别 + 空间/动作/机位规则 + 角色视觉锁定 + 对白 + 画风 + 反向 | ✅ 规则里的项目专属词已泛化 |
| 12 | 分镜·lean | `pipeline._scene_prompt_lean` | 场景 + 景别 + 本镜 + 对白 + 约束 + 画风 | ✅ 不带反向（另有原因） |
| 13 | 分镜·开梗 | 12/11 + `gag.py` | 喜剧条款与 2D 符号只在开梗时追加 | ✅ 不再写进画风段 |
| 14 | 短视频视频 | `shorts._video_prompt` | 首帧继承 + 动作 + 不切镜 | ✅ |

## 3. 文本模型点位（不直接出图，但会写「画风」字样）

| # | 点位 | 代码 | 说明 |
|---|---|---|---|
| 15 | 章节拆解 | `pipeline` 里的 system prompt | 要求模型写 face/hair/body 时不带画风词；示例里还留着本项目的人名（§6.3） |
| 16 | 季上下文 | `season._season_context` | 把 `style_visual()` 交给文本模型做叙事参考 |
| 17 | 视觉审计 | `vision.LOOK_PROMPT` | 只提取可见外形，不评价画风 |

---

## 4. 归属表：一个格子只有一个主人

| 格子 | 主人 | 写在哪 |
|---|---|---|
| 媒材（2.5D / CG / 赛璐璐 / 水墨…） | 画风预设 `visual` + `anchor` | `darkroom/styles.py` |
| 质感（皮肤、发丝、布料） | 画风预设 `character` | 同上 |
| 五官、骨相、年龄、肤色、发型、服装 | 人物卡 | `characters/*.md` |
| 表情、脸朝向 | **镜头**（不是人物卡） | 动作提示词里用 `strip_pose()` 剥掉卡上的残留 |
| 画幅、背景、棚光、去水印 | `CHARACTER_SHEET_TAIL`（定妆） / staging（分镜） | `darkroom/styles.py` |
| 反向词 | 画风预设 `negative` + 项目反向补充 + 口味黑名单 | 三处拼接，同一句里不再重复 |
| 项目风格/色板 | `StyleBible.prompt_suffix()` | `darkroom/style_bible.py` |

改东西时只动对应的那一格：

- 换画风 → 只改 `style_presets[...]`，然后 bump `STYLE_REVISIONS`；
- 改定妆构图 → 只改 `CHARACTER_SHEET_TAIL`（前端那份要一起改，见 §6.5）；
- 卡上写五官 → 不要写「写实电影感」「二次元」这类画风词（`strip_style_words` 会清，但会留空壳）。

---

## 5. 本轮修掉的（2026-12-03）

1. **参数工坊的第二套背景/光**：`background/light/skinDetail/eyeHighlight` 的默认档写的是
   「纯白色无缝背景 / 柔和棚拍光 / 皮肤细腻，轻微纹理 / 眼睛有自然高光」，和
   `CHARACTER_SHEET_TAIL` 的中性灰背景、画风段的「无毛孔」正面对撞。默认档改成「跟随画风」（空串）。
2. **卡上的表情/朝向被当成身份**：`face` 里的「表情平静，嘴角自然不笑，正面，头部正对镜头」
   会进分镜和关键帧，和「回头看向门口」打架。新增 `styles.strip_pose()`，只在动作提示词里剥。
3. **水印/文字 说 2–3 次**：正向收尾、反向列表、约束行各一遍。现在只由反向列表说一次。
4. **上一个项目的剧情写进通用条款**：「老师抱起空气」「桌面上的报名表」「空椅只能是被抱走角色原本坐的」——
   这些是调试《魔女学院》那一集时留下的，任何新剧每一镜都在被执行。已泛化。
5. **画风串里媒材说两遍**：「2.5D 半写实漫剧的画面…；2.5D 半写实的场景：…」。`scene` 不再重复媒材，锚点说一次就够。
6. **三视图/换装没带媒材锚点**：用的是 `preset['visual']`，没带 `anchor`；改成 `style_visual_line()`。
7. **参数工坊负向里的部位词**：「长睫毛」「圆脸」——圆脸已经在年龄护栏里，长睫毛是部位词会跟画风抢同一格。删了。
8. **前端/手改提示词绕过了年龄性别守卫**：人物卡面板拼的提示词里没有「年龄与体型按卡片…」「性别按卡片…」，
   而这正是「男卡出女脸」「成年卡出娃娃」最后一道闸。现在服务端在 `/api/generate/image` 统一补：
   缺哪句补哪句，已有的不重复加，两条路径都生效。

## 6. 还没改的（以及为什么）

**6.1 基调层的光 vs 画风段的光**。`tone.py` 会按场给「色温 / 硬光 / 高调」，
和画风段的「柔和轮廓光、低对比」是同一格。这是**有意的覆盖**（基调就是要压过基础光），
但模型只会取中间值。真要修，得让画风段在基调存在时退成「基础光比：…」，属于设计改动，先记着。

**6.2 关键帧里景别说两遍**：「机位与景别：中景…」（作者写的）和「景别锁定：中景（腰/胯以下出画）」
（staging 算的）。两者通常一致，不一致时应该以 staging 为准——但这需要一个「谁赢」的规则，没有贸然改。

**6.3 章节拆解的示例是本项目的人名**：system prompt 里用「星瑕·变身后」「捆绑式招生」做例子。
影响的是文本模型，不是出图；换成通用例子要重写 few-shot，容易掉准确率，先留着。

**6.4 「照这张再来」会重放旧画风**：`_vary_prompt()` 第一步直接复用存下来的 `keyframePrompt`。
画风 bump 之后，旧镜头的提示词里还是旧画风段（semi rev 7 的「眼睛大而圆长」就在里面）。
建议给 `keyframePrompt` 存一个 `styleRevision`，和当前不一致时改走重拼，而不是原样重放。

**6.5 前端预览是第二份实现**：`web/assets/app.js` 的 `characterSeedreamPrompt()` 手抄了 1/2 的拼装逻辑。
尾句已经对齐（注释里写了「与 CHARACTER_SHEET_TAIL 一字不差」），年龄/性别守卫 2026-12-03 起由服务端兜底，
但「项目风格 / 主色板」和「人体比例」仍然只有服务端版本才有——也就是说，从人物卡面板出图时，
这两句不会出现。彻底的办法是让 `/api/styles` 带上尾句和比例，让前端只做预览；这一轮没动，因为要改前端打包。

**6.6 参数工坊手选背景时会和尾句叠一层**。默认档「跟随画风」已经不写背景了，但如果你在参数工坊里
手选「浅灰 / 浅米」，那句 `浅灰色无缝背景` 会以「渲染参数」的形式追加在 `CHARACTER_SHEET_TAIL` 的
`干净中性灰背景` 后面——两个背景。要根治得让定妆尾句可参数化（`_character_image_prompt(tail=...)`），
这一轮没做，因为改动面比看上去大（图生图、换装、前端预览都吃这份尾句）。

---

## 7. 改了之后怎么验

```powershell
python -m unittest discover -s tests          # 406 条
python tools/audit_prompt_residue.py --strict # 0 命中才返回 0
```

出图验法：拿同一张卡、同一段人物内容，只换风格锁，看背景/构图/媒材是否跟画风档走，
而不是被卡上的词拖走。上一轮的对照见 `_work/画风对照-20261203.jpg`。
