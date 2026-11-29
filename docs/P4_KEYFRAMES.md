# P4 · 关键帧候选与首帧状态

- 状态：已完成（候选生成、评分、首/尾帧、视频首帧注入、UI）
- 日期：2026-11-26
- 代码：`darkroom/pipeline.py`、`darkroom/http_api.py`、`web/assets/app.js`

## 已完成

- `POST /api/episodes/{id}/keyframes/generate`：按镜头生成 1–4 张候选。
- 候选写入：
  - `scene.keyframeCandidates`
  - `scene.keyframeImageIds`
  - `scene.keyframePrompt`
  - `scene.keyframeStatus`
- 候选评分：色板接近度 0–1 + `scoreNote`，明确不是人脸相似度。
- `POST /api/episodes/{id}/scenes/{sceneId}/keyframe`：
  - `first` → `firstFrameImageId` + `firstFrameKind=keyframe`
  - `last` → `lastFrameImageId`
  - `key` → 两者
- 视频生成批量路径和长镜头路径都会把 `firstFrameImageId` 作为 Seedance `image_path`。
- 提示词区分：
  - `firstFrameKind=chain`：上一镜最后一帧，必须无缝续接；
  - `firstFrameKind=keyframe`：本镜关键帧，锁起始画面，动作继续推进。
- `validate_scenes` 检查首帧/已选关键帧图片是否存在。
- UI：分镜卡「关键帧 N ↗」打开候选弹层；可生成、设首帧、设尾帧。
- 测试：`test_09g_keyframe_candidates`；全套 117。

## 设计取舍

- 候选不会自动成为首帧，必须人工确认，避免“评分最高但脸不对”的候选直接进入视频。
- 评分只用色板接近度，因为本地没有 CLIP/人脸 embedding；这是诚实的弱评分，不假装做人脸识别。
- 关键帧和长镜头衔接帧共用 `firstFrameImageId`，但用 `firstFrameKind` 区分语义，避免把关键帧误写成“上一镜最后一帧”。
- 关键帧图片作为普通图片资产进入库，仍可用裁剪/调色/LUT 等后处理。

## 已知限制

- 候选评分不评估脸/身份/手部，最终仍需人工看。
- 生成候选不自动复用角色 Bible 的多视图，只带当前场景参考组（最多 4 张）。
- 尾帧目前只存 `lastFrameImageId`，未参与视频生成；长镜头由 ffmpeg 抽帧决定。
- 关键帧生成与视频生成是两次独立付费调用。
- 没有自动连续性审计（人物/服装/光线跨镜对比）——这是 P5 质量门禁的一部分。

## 下一步 P5

1. 质量门禁：身份/风格/许可/时长。
2. headless API：无 UI 批处理。
3. 失败重试、成本统计。
4. 交付/私用 profile 隔离。
