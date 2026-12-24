# 关键帧链：共享中间帧、帧距定时与一镜多段（KEYFRAME_CHAIN）

> 代码：`darkroom/keyframe_chain.py`、`darkroom/drama/render.py`、`darkroom/voice.py`　测试：`tests/test_keyframe_chain.py`
> 来源：流程收敛决策 D3（[`docs/PIPELINE_CONSOLIDATION.md`](PIPELINE_CONSOLIDATION.md)）、v2 `产线/manju_v2` 参考实现

## 它解决什么问题

主流程原来一镜只生成一条视频：生成 4–15 秒，成片里要么整段播，要么靠 `scene.useWindow`
手工剪一截。v2 验证过的做法是「关键帧链」：

- 一镜拆成 2–3 个关键帧（首帧 → 中间帧 FB → 尾帧）；
- **相邻段共享同一个中间关键帧**：FB 同时是上一段的尾帧和下一段的首帧，不重复出图，
  切点两边是同一帧，人物位置/构图/光线不会跳；
- 每段单独生成 4–15 秒，成片按**帧距**（常用 0.5s / 1.5s）剪出表演时长；
- 一段可以是主链，也可以是独立切镜（cut-in，如 FD1→FD2）。

## 数据模型

关键帧沿用 `scene.keyframes[]`，新增可选字段 `frameSeconds`：

| 字段 | 说明 |
|---|---|
| `keyframeId` | 关键帧编号（如 `kf-s1-0`） |
| `imageId` | 图片素材 id |
| `role` | `first` / `event` / `last`（`key`、`middle`、`plate` 归一到 `event`） |
| `frameSeconds` | 这一帧相对上一帧的**帧距 / 表演时长**，0.2–2.5 秒；作为目标关键帧时，段没填就继承它 |

分段落在 `scene.segments[]`：

| 字段 | 必填 | 说明 |
|---|---|---|
| `segmentId` | 自动 | 段编号，默认 `seg-1`… |
| `fromKeyframeId` | 是 | 起始关键帧（也接受别名 `from`） |
| `toKeyframeId` | 是 | 目标关键帧（也接受别名 `to`）；不能与起始相同 |
| `prompt` | 否 | 本段动作与运镜（也接受 `动作` / `提示词`） |
| `duration` | 自动 | **生成时长** 4–15 秒，默认 5（视频模型约束） |
| `frameSeconds` | 自动 | **剪辑时长 = 帧距** 0.2–2.5 秒；未填继承目标关键帧的 `frameSeconds`，再退回 1.0（也接受 `frameDistance` / `帧距`） |
| `useWindow` | 否 | 显式剪辑窗口 `{start, end}`（也接受 `use`）；不填时默认取生成片段**尾部** `frameSeconds` 秒 |
| `useWindowSource` | 自动 | `manual` / `motion`；显式窗口时记录 |
| `status` / `providerTaskId` / `videoFile` … | 自动 | 生成任务与产物字段，编辑时首尾关键帧没变会保留 |

**生成时长与剪辑时长彻底分离**：`duration` 给模型，`frameSeconds` 给成片；
合成/配音/字幕都按段剪完后的时长相加。

## 生成

`POST /api/episodes/{id}/scenes/{sceneId}/segments/generate`（服务方法
`generate_scene_segments`）：

1. 校验每段首尾关键帧存在、有图片、首尾不同；
2. 每段用 `fromKeyframeId` / `toKeyframeId` 的图片作为 Seedance 首尾帧建任务，
   时长取段 `duration`；
3. 段提示词 = 镜头/角色/画风底座 + 本段动作 + 帧距说明；
4. 相邻段共享中间关键帧时，后一段首帧直接复用同一张图片；
5. 轮询（`poll_scenes`）按段落盘 `segment-XX-<段号>-<take>.mp4`，整镜全段成功才把
   `scene.status` 置为 `succeeded`；任意一段失败整镜失败。

`generate_scenes` 会自动跳过配置了 `segments` 的镜头，避免重复建单段任务。

## 合成与配音

- `compose` 把每段当成独立片段：按 `segment_window()` 裁剪后 `concat`，
  一镜多段与普通单段镜头可以混排；
- 无显式 `useWindow` 时按帧距取片段尾部（目标关键帧是动作结果，结果落在段尾）；
- `voice.scene_play_seconds` / `scene_cut_seconds` 对有分段的镜头返回各段剪窗之和，
  配音与字幕按同样节奏推进。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/episodes/{id}/scenes/{sceneId}/segments` | 分段计划 + 校验结果 + 关键帧（含 `shared` / `frameSeconds`） |
| `PUT` | `/api/episodes/{id}/scenes/{sceneId}/segments` | 整表替换（`{segments: [...]}` 或直接数组） |
| `POST` | `/api/episodes/{id}/scenes/{sceneId}/segments` | 按 `segmentId` upsert 单段 |
| `DELETE` | `/api/episodes/{id}/scenes/{sceneId}/segments/{segmentId}` | 删除一段 |
| `POST` | `/api/episodes/{id}/scenes/{sceneId}/segments/generate` | 给该镜所有待生成分段建任务 |

关键帧的 `frameSeconds` 通过现有接口维护：
`POST /api/episodes/{id}/scenes/{sceneId}/keyframes` 传 `frameSeconds`，
`PUT /api/episodes/{id}/keyframes/{keyframeId}` 传 `frameSeconds`（传空清除）。

## 校验（`validate_chain`）

- **errors**：引用了不存在的关键帧、首尾相同、分段编号重复；
- **warnings**：相邻段没有共享关键帧（切点会跳）、被引用的关键帧还没有图片；
- `sharedKeyframes`：被两段以上引用的关键帧，即共享中间帧。

`list_segments` 返回的 `validation` 与 `segments`（计划视图，含
`fromImageId/toImageId/duration/frameSeconds/useWindow/cutSeconds/sharedFrom/sharedTo`）
用于前端/测试直接检查。

## 边界

- 关键帧**出图**流程不变（仍走现有 `generate_keyframes` / `add_keyframe`）；
  共享中间帧只是被两段引用同一张图，不自动补画。
- 分段默认按帧距剪尾部；需要更精细的切点时可显式写 `useWindow`（后续可接运动曲线自动量窗）。
- `产线/manju_v2` 冻结为参考实现，不再新增功能。
