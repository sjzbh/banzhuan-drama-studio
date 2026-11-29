# 人工参与：口味记忆 + 自动重试

> 2026-11-28 定稿。前提：**不要人工审核，要人工参与；AI 必须能自己跑完。**

---

## 一、流水线里「人」的位置

```
生成候选 → 打分（scoring）→ 视觉判读（vision）→ 自动选片（autopick）
   ↑                                                        │
   │                                          全部不合格？   ↓
   └──────── 自动重试一轮（补「本镜修正」，再出 2 张） ←──────┘
                                                           │
                              人只做三件小事：👍 / 👎 / 改一句 / 换画风
                                                           ↓
                                              taste.json（可读、可改、可清空）
                                                           ↓
                                        下一轮提示词自动带上偏好与反向词
```

没有审批队列。`keyframeError` 只是状态提示，不是「等你点头」。

---

## 二、口味档案 `taste.json`

位置：`<vault>/taste.json`（单文件，人可读）。schemaVersion 2 起按作用域分档：

```json
{"schemaVersion": 2,
 "scopes": {"": {"terms": {}, "bans": {}, ...}, "se0001": {...}}}
```

- 作用域 = `episode.tasteScope`，没有就用 `seasonId`（季 = 一本书的改编单元）；
- **读取是「全局 + 当前书」的合并视图**：全局是底子，书里是这本书的调子；
- **写入只进当前书**：换一本书不会把上一本的口味带过去；
- 清空只清当前这一档（`POST /api/taste {"clear":true,"scope":"se0001"}`），不动别的书。

| 字段 | 含义 | 怎么来的 |
|---|---|---|
| `terms` | 你反复追加的描述 | 改提示词时的新增词 |
| `bans` | 你反复删掉 / 👎 点名的东西 | 删除的正向词、👎 的原因 |
| `styles` | 你实际落地的画风 | 切换画风、👍、「照这张再来」 |
| `feedback` | 👍 / 👎 计数 | 反馈接口 |
| `picks` | 自动选片 / 人工改选 / 推翻次数 | `set_keyframe` |
| `events` | 累计信号数 | 写入时累加 |

规则（刻意做得可解释）：

- **出现 2 次才生效**：一次算手滑，两次算倾向；阈值在 `taste.MIN_COUNT`。
- **30 天半衰**：很久没再出现的偏好权重减半，避免三个月前的口味一直压在头上。
- **进提示词的是短串**：正向偏好最多 3 个词（「习惯偏好（保留这些细节）：…」），
  负向偏好最多 6 个（并进「反向约束」）。没有偏好就不加，绝不污染提示词。

注入点（三条出图路径都带）：

- `EpisodeService._character_image_prompt()` —— 定妆 / 人物图
- `EpisodeService._keyframe_prompt()` —— 关键帧
- `EpisodeService._scene_asset_prompt()` —— 场景空镜

---

## 三、自动重试

`EpisodeService._auto_pick_frames()`：

1. autopick 返回 `imageId` 为空（候选全被视觉审核或评分判掉）；
2. 取 `blocked[].problems` 拼成「本镜修正（上一轮被判不合格的原因…）」；
3. `_retry_keyframe_round()` 按原镜头提示词 + 修正句再出 2 张（默认），
   写回 `scene.keyframeCandidates`，并记 `scene.keyframeRetry = {round, problems, at}`；
4. 重新 autopick；还不行就换下一轮（默认 1 轮，最多 2 轮）；
5. 全部结束仍无合格 → `scene.keyframeError` 留一句状态，不阻塞其它镜头。

开关（设置里可改）：

| 设置 | 默认 | 说明 |
|---|---|---|
| `auto_pick_keyframe` | true | 候选生成后自动选首帧 |
| `vision_audit` | true | 自动选片时再让视觉模型审一遍（需要 DeepSeek Key） |
| `auto_retry_keyframe` | true | 全被否时自动重出一轮 |
| `auto_retry_rounds` | 1 | 重试轮数（上限 2；每轮多花 2 张图） |

---

## 三之二、评分校准（用「人改选」调权重）

自动选片的综合分是 `身份×0.5 + 景别×0.2 + 色板×0.3`，系数是拍的。人每次改选，
其实都在说「我更在意哪一维」：

1. autopick 把当轮候选的评分报告写进 `scene.autoPickReport`
   （每张：等级 / 综合分 / identity / sizeFit / palette）；
2. 人改选时，`set_keyframe` 找出「自动选的那张」与「人选的那张」，
   记一条 pair 到 `<vault>/scoring_calibration.jsonl`；
3. `POST /api/calibration` 拟合：每维算 `human - auto` 平均差，转成最多 ±30%
   的因子，归一化后写进 `<vault>/scoring_weights.json`；
4. autopick 下次排名直接用新权重（等级仍然是第一排序键，权重只影响同级内比较）。

**样本少于 5 对不拟合**——宁可慢，也不让一两票带跑。权重文件删掉即回默认。

## 四、接口

| 方法 | 路径 | 作用 |
|---|---|---|
| POST | `/api/feedback` | `{imageId, verdict: like\|dislike, reasons: [], note}` |
| POST | `/api/images/{id}/vary` | 「照这张再来」：拿这张当参考再出变体 |
| GET | `/api/taste?scope=` | 看这一档（书/全局）学到了什么（含 agreementRate） |
| POST | `/api/taste` | `{"clear": true, "scope": ""}` 清空某一档 |
| GET | `/api/calibration` | 看校准样本数与当前权重 |
| POST | `/api/calibration` | 用已记录的 pair 拟合权重（样本不足会说 insufficient） |

`vary` 的提示词来源按优先级：该镜头的 `keyframePrompt` → 人物卡现拼 →
场景卡描述 + 画风串 → 标题（只有看起来像提示词时才用）。

---

## 五、实测记录（2026-11-28）

1. 同一张图连点两次 👎「塑料感」→ `negativeHint` 变成「塑料感」；
2. 立刻调用「照这张再来」→ 生成的 938 字提示词**末尾自动带上「；塑料感」**，
   出图 `i0181`（红发老师变体，画风与 i0180 一致）；
3. 切画风 → `styles.semi` 计数 +1，`styleBias` 为 `semi`。

也就是说：**一次点赞、一次点踩，就已经改变了下一张图的提示词。**

---

## 五之二、重试失败的软提醒

`_auto_pick_frames` 结束时，如果有镜头重试后仍无合格候选，会往 `episode.autoAlerts` 追加一条 `auto_retry_exhausted`（最多留 20 条），`/keyframes/generate` 的返回里带 `alerts`，UI 用一条 info toast 提示。
**这是提示，不是审批**：它不阻塞任何镜头，也不等你点确认。

## 六、还没做的

- 同一本书内部的「分角色口味」（现在一本书里所有角色共用一档）；
- 校准只调同级排序，不调等级门槛（A/B/C 的阈值仍是固定常数）；
- 校准样本的自动化采集只覆盖「选首帧」，暂未覆盖「删图/重出」。
