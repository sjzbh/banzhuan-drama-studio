# 运动曲线（MOTION）

> 代码：`darkroom/motion.py`　测试：`tests/test_motion.py`　CLI：`tools/motion_curve.py`
> 接入：`ShotScorer.score_scene(with_motion=True)` → `grade_shot` 的「运动」门

## 它解决什么问题

镜头语言层能管住构图、景别、轴线，管不住视频模型的这一部分：

- 首尾帧之间，模型把变化推到段尾，**前 3 秒几乎静止**；
- 一条 5 秒片段，实际只有 1.2 秒能用（`产线/manju_v2` 的 `use` 窗口就是这么手量出来的）；
- 同一句提示词，两次生成的动作起点可能差 2 秒——这不是提示词能修的。

这就是「同一镜头语言、成片效果不同」的那部分残差，应该由**成片检查**负责，而不是继续加到提示词里。

## 怎么量

```
ffmpeg 抽帧（默认 8fps，宽 128，灰度）
    → 相邻帧平均灰度差（0–255）
    → 基线 = 最低 40% 的中位数
    → 阈值 = 基线 + max(0.8, 动态范围 × 18%)
    → 连续 2 帧超过阈值才算动作开始（滤掉单帧噪声）
    → 强运动结束后用软阈值（基线 + max(0.4, 6% 动态)）找「落定」，最多延后 1 秒 / 20%
```

输出：

| 字段 | 含义 |
|---|---|
| `onset` | 动作开始（秒） |
| `strongEnd` | 强运动结束 |
| `end` | 含落定（尘土、衣角、烟）的结束 |
| `stillHead` / `stillTail` | 头尾静止秒数 |
| `activeRatio` | 强运动占全片比例 |
| `usableRatio` | 建议 use 窗口占全片比例 |
| `suggestedUse` | `[onset−0.3, end+0.2]`，已夹在片长内 |
| `lateOnset` | 起点落在后 40%（且不早于 1.2 秒） |
| `notes` | 人话结论，例如「前 3.5s 几乎没动，这段是白生成的」 |

## 真实数据（EP0001-S01）

同一组镜头，手记 vs 本工具：

| 片段 | 手记 | 工具 | 建议 use |
|---|---|---|---|
| SEG1 破门 | 破门在 3.7–4.7s，取尾段 2 秒 | onset 3.50 / end 4.38 / 可用 28% | `[3.20, 4.58]` |
| SEG2 尘土+入画 | 前 1.5s 完成，之后静止 | onset 0.00 / end 0.88 / 可用 22% | `[0.00, 1.08]` |
| SEG3 反应 | 反应在 2.5–4.5s，取 2.8–4.0 | onset 2.88 / end 3.50 / 可用 23% | `[2.58, 3.70]` |

两条结论一致：**5 秒里只有 1–1.5 秒是有效画面**。差别在于工具把「落定」也算进 `end`，并且给出可直接落盘的窗口。

## 用法

```powershell
# 单条视频
python tools\motion_curve.py 产线\manju_v2\work\EP0001-S01\segments\SEG1.mp4 --spark

# 整个镜头：逐段量，打印建议 use
python tools\motion_curve.py --shot 产线\manju_v2\shots\ep0001_s01_breakin.json --spark

# 把建议写回 shot JSON（先备份 .bak）
python tools\motion_curve.py --shot 产线\manju_v2\shots\ep0001_s01_breakin.json --write

# 全片评分时顺带量运动（慢一些：每条成片多解一次帧）
python tools\score_shots.py ep0002 --motion
```

`--write` 只改 `segments[].use` 和 `segments[].note`（note 写成「实测：动作 a–b，取 c–d」），
不动关键帧、提示词和别的字段。

## 判据

| 情况 | 结论 |
|---|---|
| `lateOnset` | 动作起点在后 40%：「按整条计费，实际只有尾部能用」 |
| `usableRatio < 30%` | 有效时长不足：缩短段长，或把动作写进 `entryState` |
| `moving=False` 且 `expectsMotion` | 这一镜写了动作但整段没动：`grade_shot` 判 B |
| `moving=False` 且没有动作 | 空镜/静止镜头，不判 |
| 尾部 `/stillTail > 0.8s` | 可剪掉，不产生额外成本 |

评分里只降等级、不降到 F：运动不对是「这条要重跑」，不是「这张脸不能用」。

## 接入点

| 位置 | 作用 |
|---|---|
| `scoring.score_scene(..., with_motion=True)` | 有成片时量曲线，写进 `row["motion"]` |
| `scoring.score_episode(..., with_motion=True)` | 批量评分时逐镜量 |
| `grade_shot` | 「运动」门：`lateOnset` 或可用 <30% → B |
| `tools/motion_curve.py` | 单条 / 整镜 / 写回 use 窗口 |
| `tools/score_shots.py --motion` | 报告里多一列 onset / 可用占比 |
| `poll_scenes` → `_attach_motion_windows()` | 主程序分镜生成成功后自动量窗（锁外跑，失败不拖垮生成） |

## 主程序里的自动量窗

分镜视频下载完成后，`poll_scenes` 会在锁外对每个新视频跑一次运动曲线：

- `scene.motionCurve`：紧凑摘要（onset / end / stillTail / usableRatio / notes…，不存整条曲线）；
- `scene.motionWindow`：建议窗口 `{start, end, source, reason}`（`choose_use_window`；
  该集最后一镜带落定，中间镜切在强动作结束）；
- 全局设置 `motionAutoWindow`（默认 **关**）：打开且这一镜没有手工窗口时，自动把
  `source == "auto"` 的建议写进 `scene.useWindow`（`useWindowSource="motion"`）；
- 手工窗口（`useWindowSource="manual"`，来自 `PUT /api/episodes/{id}/scenes/{sid}/window`）
  永远不会被自动建议覆盖；
- 没有 ffmpeg、抽帧失败或视频无效时静默跳过，不改变分镜状态。

## 接进 manju_v2 的 edit 阶段

`产线/manju_v2` 的 `--stage edit` 现在默认自动裁，不再手填 `use`：

```powershell
cd 产线\manju_v2
python run_pipeline.py --shot ep0001_s01_breakin --stage edit --dry-run   # 只看窗口
python run_pipeline.py --shot ep0001_s01_breakin --stage edit             # 真剪
python run_pipeline.py --shot ep0001_s01_breakin --stage edit --manual-use  # 回旧行为
```

优先级：**自动窗口 > shot JSON 的 `use` > 整段**。裁切规则：

| 镜头 | 起点 | 终点 |
|---|---|---|
| 第一条 | 强动作起点前 0.1 秒（先建立空间） | 强动作结束 + 0.05 秒 |
| 中间镜头 | **切进动作 0.2 秒**（第一帧就已经在动） | 强动作结束 + 0.05 秒 |
| 最后一条 | 同上 | 含落定（尘土/衣角）+ 0.05 秒 |

「强动作」用阈值 ×1.8 判，尘土和衣角的慢速漂移不算——那是切点前停顿的主要来源。
最短窗口 0.35 秒（动作片段的正常长度），所有窗口都夹在真实片长内。

EP0001-S01 的实测演进：

| 版本 | 成片 | 问题 |
|---|---|---|
| 手填窗口 | 4.70s | 三处 0.2–0.4s 静止尾巴 |
| 自动 + 0.3/0.2 前后摇 | 3.46s | 切点仍带落定，反应镜先给 0.3s 平静脸 |
| 切在强动作结束 | 2.76s | 强动作阈值偏松，SEG2 多留 0.3s 尘土 |
| 强动作结束 + 切进动作 | **1.88s** | 无静止尾巴；反应镜第一帧已在动 |

注意：`subtitles` 的时间轴按源片段写、裁切后自动换算（见 [timeline.py](../darkroom/timeline.py)），
字幕不再需要跟着改。

## 标定与边界

- **阈值是相对的**：基线取最低 40%，阈值跟动态范围走，所以手持微晃、胶片颗粒不会把整条判成「一直在动」。
- **低频运动测不到**：烟、雾、极慢推镜的灰度差可能低于 0.8；这类镜头会显示「整段无运动」，但画面其实在动。需要时把 `DIFF_FLOOR` 调到 0.4，代价是噪声误报变多。
- **剪辑点算运动**：片段内部如果有硬切，会被算成一次动作；本工具假设一条片段只有一个动作（和 `一镜一主动作` 一致）。
- **空镜不判**：`moving=False` 只有在 `expectsMotion=True`（这一镜写了 `action`）时才降级。
- **不替代人工**：它告诉你「哪 1.2 秒在动」，不告诉你「这 1.2 秒好不好看」。表演、构图、节奏仍然要人审。
