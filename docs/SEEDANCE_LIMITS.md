# Seedance 输入约束（实测）

> 2026-11-27 实测，模型 `doubao-seedance-2-5-260628`（plan 通道）。
> 每条都附了上游原文，便于以后对文档。

## 1. 首帧/尾帧 不能和 参考图 混用

```
The parameter `content` specified in the request is not valid:
first/last frame content cannot be mixed with reference media content.
```

- **代码**：`providers.py::create_video_task`
- **修复**：有首帧/尾帧时不再发送 `reference_image`；`pipeline.py` 的两个调用点
  （`generate_scenes`、`_start_scene_task`）也改成「首帧已锁定人物、服装与空间」，
  不再拼「图片N 是角色X 的参考组」。
- **含义**：首帧图本身就是用参考图生成的，身份已经锁在图上。这不是妥协，
  是上游强制的一致性模型——**一致性来自图，不来自文本**。

## 2. 有首帧时 ratio 必须 "adaptive"

```
The parameter ratio specified in the request is not valid.
For first-frame or first-last-frame generation, the output ratio follows the first-frame image.
```

- **修复**：`create_video_task` 里，只要有首帧/尾帧，`ratio` 一律发 `adaptive`。
- **含义**：想让成片是 16:9，就得让首帧图本身是 16:9。

## 3. 真人脸输入被拦（本轮最关键的发现）

```
The request failed because the input image 'content[1]' may contain real person.
（中文：输入图片可能包含真人，请您更换后重试。错误码 InputImageSensitiveContentDetected.PrivacyInformation）
```

官方文档确认：Seedance 2.0 / 2.5 **都不接受**直接上传含真人人脸的参考图或视频。
三条合规路线是：同账号可信产物、预置虚拟人像（`asset://`）、已认证真人素材。

**实测结果**：

| 首帧图 | 画风 | 结果 |
|---|---|---|
| `i0121`（星瑕舱内） | 真人写真 `photo` | ❌ may contain real person |
| `i0100`（2.5D CG 测试图） | 2.5D / CG | ✅ 任务创建成功 |

**对项目的影响（重要）**：

- 本集 `styleKey = photo`，所有角色定妆图、关键帧都是真人写真 → **一张都进不了视频接口**。
- 库里旧的测试片全是动画/2.5D 风，而角色卡是真人风 —— 两边本来就对不上，
  所以「角色一致性」怎么调提示词都不会好。
- 评分器之前标的 `styleHint`（跨画风）不是误报，是真实的数据错配。

**结论**：要做视频，画风必须换成非写实预设（`semi` 2.5D 漫剧半写实 / `guoman` 国漫半厚涂 等；`cgcine` CG 电影感的画风提示词已清空待补，选中它等于不带任何画风词），
并且**角色卡要在同一个画风下重做**，不能复用 photo 的卡。

## 复现方式

```powershell
python tools\score_shots.py --status          # 环境
python tools\ab_prompt_mode.py ep0002         # dry-run 看计划
```

单条验证（会花钱）：

```python
client.create_video_task("...", model=..., image_path=<一张图>, duration=4, ratio="adaptive")
```

- 被拒的请求在创建阶段就失败，不产生视频费用；
- 通过的任务会计费（4s ≈ ¥6）。
