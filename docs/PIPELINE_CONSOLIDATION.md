# 流程收敛决策（2026-12-24）

> 状态：已定。来源：系统性流程审核（beads `banzhuan-19r.1`）。
> 目的：结束 v1 主程序、v2 关键帧驱动脚本、提示词包 S0–S6 三套流程并存的局面。

## 背景

审核时仓库里同时存在三套流程，且互相否定：

| | v1 主程序（app 默认） | v2 `产线/manju_v2` | 提示词包 S0–S6 |
|---|---|---|---|
| 拆分单位 | 事件 beat（连续句段） | 按镜/按关键帧 | 语义 beat（一次意图变化，一句可 1–4 beat） |
| 镜头时长 | 4–15s，clip 时长 = 镜头时长 | 帧距定时，5s 素材剪 0.5–2s | 0.4–2.5s |
| 生成单位 | 镜头（文字 prompt + 可选首尾帧） | 关键帧（F0→FA→FB→FC） | 镜头卡 + 六库取用 |
| 表演来源 | 提示词动作描述 | 帧差（反射延迟、完成度） | 状态→参数表 |
| 状态记忆 | 无 | 无 | 局面账本 |
| 落地 | 完整产品 | 1 个镜的脚本 | 文档 + 提示词 |

三套并存导致：节奏、时长、表演三件事各说各话；文档与代码多源漂移；团队/用户不知道以哪套为准。

## 决策

### D1. 时长：生成时长与剪辑时长解耦

- **生成时长**由模型约束决定（Seedance 4–15s），仍然是 `scene.duration` 与调度预算。
- **剪辑时长**是创作节奏，记录在 `scene.useWindow = {start, end}`（可低至 0.2s，建议 0.4–2.5s）。
- 合成按 `useWindow` 裁剪 video/audio；配音、字幕按 `scene_play_seconds()` 推进。
- 没有 `useWindow` 时保持旧行为（整段都播）——向后兼容。
- 运动曲线（`motion.motion_curve`）在分镜生成成功后自动量窗，写 `motionCurve/motionWindow`；
  `motionAutoWindow` 默认关，手工窗口永不被覆盖（`useWindowSource="manual"`）。
- **取消**「镜头计划时长就是生成时长」的单一假设；`timing.shot_floor()` 的下限 4s 只约束生成，
  不再约束成片节奏。

代码：`darkroom/timing.py`、`darkroom/voice.py::scene_play_seconds`、`darkroom/drama/render.py::compose`。
状态：已落地（`banzhuan-19r.2`、`banzhuan-19r.3`）。

### D2. Beat：两级 beat，事件层保留，语义层补齐

- **事件 beat**（现有 `analyze`）是**预算/叙事层**：负责 targetDuration、拆集、事件状态变化、
  strategic 重排。不废除。
- **语义 beat**（提示词包 S1）是**表演/镜头层**：一个 beat = 一次意图变化，一句可拆 1–4 个，
  纯反应单列，必须带「停顿」列；停顿必须由某镜头承担（提示词包 S2 铁律）。
- 语义 beat 作为事件 beat 的子结构落地（`beats[].semanticBeats[]` 或等价字段），
  由导演/拆镜消费；不另起一套集级预算。
- 提示词包的 S1/S2 规则是语义 beat 的规格来源，不再是独立流程。

状态：已落地（`banzhuan-19r.5`，见 [`docs/SEMANTIC.md`](SEMANTIC.md)）。

### D3. 关键帧链：v2 成为主流程的正式阶段

- 主程序已有 keyframe 独立实体、`link_prev_last_frame`、生成链；缺的是 v2 的
  **共享中间帧（FB）+ 帧距定时 + 一镜多段 + 剪窗**。
- 目标形态：一镜 = 2–3 个关键帧（F0 空镜母版 → FA 首帧 → FB 中间帧 → FC 尾帧），
  相邻段共享帧；帧距（0.5s / 1.5s）就是表演时长；每段生成 4–15s，成片用 `useWindow` 剪出帧距。
- `产线/manju_v2` 冻结为**参考实现与实验场**，不再新增功能；能力逐步迁入主程序。

状态：已落地（`banzhuan-19r.4`，见 [`docs/KEYFRAME_CHAIN.md`](KEYFRAME_CHAIN.md)）。

### D4. 提示词包 S0–S6 与六库的归属

| 提示词包 | 归属 | 备注 |
|---|---|---|
| S0 全书扫描建库 | 现有 `analyze` + 资产卡 + 世界观卡 | 人物卡补「状态切换」「习惯动作」「禁用」 |
| S1 拆节拍 | 语义 beat（D2） | 停顿列、纯反应、局面变化 |
| S2 导演计划 | `direct_beat` 的覆盖规则 | 同场机位 ≤3、停顿归属、头部方案 |
| S3 拆镜头 | `breakdown_beat` | 正落到镜头卡 |
| S4 写镜头语言 | 拆镜提示词 + 状态→参数表 | 六字段、禁词、完成度、状态依据 |
| S4/局面账本 | `darkroom/situation.py`（`banzhuan-qa2.1`，已落地） | 集内按拍持久状态；跨章见 `banzhuan-qa2.3` |
| S5 资产匹配生成 | 现有生成链 + 关键帧 | — |
| S6 校验回填 | `quality.py` / `qa.py` / `taste` / 镜头库（待建） | 返工率、复用率指标进评测（`banzhuan-0y4.*`） |

- **六库**：人物库/物品库已在资产库有等价物；背景库按机位存 → 场景图 JSON（`banzhuan-2g7.3`）；
  动作库三层 → 合并进导演 KB / pose 库（后续 issue）；镜头库 → 复用记录（后续 issue）。
- 「外挂 Excel/表格」的过渡做法作废。

### D5. 唯一真源与优先级

- **运行时真源 = `darkroom/` 代码与提示词常量**；`流程/`、`提示词包/`、`docs/` 是规格与说明。
  冲突时以本决策 + 测试为准，并回头修文档。
- 迁移顺序：时长模型（已完成）→ 局面账本 → 语义 beat → 关键帧链产品化 → 场景图/资产治理。
  不并行铺开。

## 影响

- 已关闭的旧流程假设：`4s 镜头下限 = 成片节奏`、`clip 时长 = 镜头时长`、`提示词包是另一套独立流程`。
- 文档更新：`docs/SHOT_TIMING.md`、`docs/MOTION.md`、`docs/ARCHITECTURE.md`。
- 所有后续 issue 以本文件为准。
