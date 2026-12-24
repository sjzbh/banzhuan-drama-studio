# 语义 beat 与停顿归属（SEMANTIC）

> 代码：`darkroom/semantic.py`　测试：`tests/test_semantic.py`
> 来源：提示词包 S1「拆节拍」+ S2「导演计划」铁律（见 [`docs/PIPELINE_CONSOLIDATION.md`](PIPELINE_CONSOLIDATION.md) D2）

## 两级 beat

| 层 | 单位 | 负责 | 存在位置 |
|---|---|---|---|
| 事件 beat | analyze 拆的连续句段 | 时长预算、拆集、叙事状态变化 | `episode.beats[]`（原有） |
| 语义 beat | 一次意图变化（一句可 1–4 个，纯反应单列） | 表演、镜头分配、停顿归属 | `beats[].semanticBeats[]`（新增） |

事件 beat 不废除；语义 beat 挂在它下面，由导演/拆镜消费，不另起集级预算。

## 语义 beat 字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `index` | 自动 | 拍内从 1 开始的编号 |
| `line` | 否 | 逐字台词；纯反应为空字符串 |
| `speaker` | 否 | 说话人 |
| `intent` | 否 | 动词开头：通知 / 抬价 / 补刀 / 试探 / 拖时间… |
| `pause` | 自动 | 停顿秒数，0–2.5，默认 0（提示词包建议 0 / 0.2 / 0.4 / 0.6） |
| `turn` | 否 | 局面变化，只标在真正改变局面的那个 beat |
| `reaction` | 自动 | 无台词即为 `true`（纯反应） |
| `duration` | 自动 | 剪辑时长估算：台词 4.5 字/秒 + 停顿，纯反应 0.6s 起，夹在 0.4–8.0s |

也接受中文字段名（`台词 / 说话人 / 意图 / 停顿 / 局面变化 / 纯反应`）作为入参别名。

## 产出与编辑

- **analyze**：`PLAN_SYSTEM_PROMPT` 第 17b 条要求每个有台词的节拍输出 `semanticBeats`，
  JSON schema 带示例（含纯反应与局面转折）；`darkroom/drama/ingest.py` 落盘前用
  `normalize_semantic_beats` 规范化。没有输出的旧项目不补造，保持原样。
- **编辑**：`update_beat`（`PUT/PATCH /api/episodes/{id}/beats/{index}`）接受 `semanticBeats`；
  传空数组会删除该拍的语义 beat 表。

## 导演计划（S2）与停顿归属

导演提示词在语义 beat 存在时注入：

1. 语义 beat 表（每行：台词/说话人/意图/停顿/剪辑时长/局面变化，末行合计）；
2. 约束行：coverage 每项必须写
   - `covers`：覆盖的语义 beat 编号数组；
   - `bearer`：承担，只能填 `说话 / 停顿 / 反应 / 补刀 / 定格`；
   - `headPlan`：头部方案，只能填 `锁死 / 一次位移 / 只对嘴+剪辑`；
   - 有停顿的拍必须指定一个 `bearer="停顿"` 的镜头承担。

落盘时 `_normalize_director` 保留这三项（只写非空字段，旧数据形状不变）。
如果这一拍 `pause > 0` 但模型没指定停顿承担镜头，`ensure_pause_bearer` 会兜底：
优先选第一个 `function=="reaction"` 的 coverage，没有就选最后一镜，把它的
`bearer` 改成 `停顿`，并在 `director.pauseBearer` 记
`{"shot": N, "seconds": 总停顿, "source": "plan" | "auto"}`。
动作模板重建 coverage 后会重新执行同一兜底。

## 拆镜（S3/S4）与下游时长

- 拆镜提示词注入同一张语义 beat 表、`covers/bearer` 约束行，以及
  `停顿承担：第 N 镜承担本场停顿 X 秒`（来自 `director.pauseBearer`）。
- 拆镜返回的每个 shot 可带 `covers` / `bearer`。落盘时：
  - `scene.semanticBeatIndexes`：该镜覆盖的语义 beat 编号（只保留本拍存在的）；
  - `scene.semanticSeconds`：这些语义 beat 的剪辑时长合计；
  - `scene.bearer`：这一镜的承担（归一化后的枚举，空字符串表示未填）。
- `allocate_shot_durations` 在分配余量时把 `semanticSeconds` 作为节奏权重参考；
  单镜 4–15 秒的生成下限、台词语速下限不变。
- 导演预算（`durationBudget`）取 `targetDuration`、台词语速与语义 beat 剪辑时长合计
  三者最大值；语义 beat 合计超过事件拍预算时，导演/拆镜会按更大的预算排镜头。

## 没有语义 beat 时

所有提示词块、约束行、scene 字段都为空/不写，prompt 与旧版本完全一致。
