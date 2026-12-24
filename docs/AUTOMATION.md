# 自动化流水线

目标：给使用者的是程序，不是手工点击器。人工只在两个地方保留最终把关：**启动任务**和**B站发布**；中间的叙事顺序、导演 coverage、拆镜、质量门禁由程序自动决定。

## 文本自动流程

```text
叙事重构（AI 决定是否乱序）
→ 导演计划（知识库 + 动作模板）
→ 拆镜头（一镜一主动作）
→ 质量门禁（preflight）
```

接口：

```http
POST /api/automation/run
{
  "episodeId": "ep0001",
  "stages": ["narrative", "director", "breakdown", "quality"],
  "allowPaid": false
}
```

CLI：

```bash
python -m darkroom.automation --vault <vault> --episode ep0001 \
  --stages narrative,director,breakdown,quality --json
```

- `narrative`：调用 AI 叙事分析；AI 自动应用屏幕顺序，不弹人工确认。
- `director`：逐节拍生成导演计划；知识库和动作模板自动注入。
- `breakdown`：逐节拍拆镜头；动作 coverage 不足时程序补足。
- `quality`：跑质量门禁，返回 `ready/errors/warnings`。

## AI 叙事自动决策

- AI 推荐 `keep / cold_open / group_flashback / intercut` 时，自动按推荐顺序重排。
- AI 推荐 `split_beat`（同一节拍里现在+回忆）时，自动模式**不擅自拆内容**，保留原顺序，并在 `narrativePlan.autoDecision=keep_mixed_beat` 记录原因。
  - 这不是“让人来选”，而是自动模式在内容安全边界上选择不重排。
  - 如果将来需要，可以给自动模式加“先自动拆 mixed 节拍，再重排”的独立阶段；目前不静默改内容。
- 所有决策写入 `episode.narrativePlan`，可事后审计，但不需要人工点确认。

## 付费阶段

自动化默认不产生图片/视频费用。需要时显式打开：

```json
{
  "episodeId": "ep0001",
  "stages": ["prepare_cast", "keyframes", "video"],
  "allowPaid": true,
  "maxPaidActions": 12
}
```

- `prepare_cast`：准备角色参考图。
- `keyframes`：每个缺候选的分镜生成 2 张关键帧。
- `video`：提交分镜视频任务；自动化**不等待远程完成**，需要后续轮询/下载。
- `compose`：合成成片；要求所有选中分镜已完成。
- `delivery`：质量门禁通过后生成交付包。

开启 `requireAnimaticConfirm`（全局设置或单集覆盖）时，`keyframes` / `video` 阶段会在
创建任何任务/产生任何费用之前做 Animatic 预检：没有与当前分镜一致且已确认的预演会直接
`ValueError`（HTTP 400），提示去「06 预演」生成并确认。`prepare_cast`、`compose` 不受此闸门限制。

`maxPaidActions` 是事后计数保护；真正的硬预算还需要在调用前预检。当前文档如实说明。

## 人工保留项

即使用自动模式，以下仍建议人工确认：

- 启动付费批量生成；
- B站发布/版权/封面；
- 最终成片是否达到你的审美标准。

但“是否乱序、怎么拆破门抢人、镜头是否过载”不再需要人逐步点按钮。

## 当前限制

- 视频任务异步：自动流程只负责排队，不自动等待/下载；需要后续 task 轮询。
- mixed 节拍不自动拆；自动模式保守保留原顺序。
- 质量门禁是规则/元数据检查，不做人脸 embedding/逐帧审核。
- 自动叙事依赖 DeepSeek 文本 Key；失败会退回规则分析并记录 warning。
- 没有真正意义上的“无人值守”视频完成等待；这是下一步。
