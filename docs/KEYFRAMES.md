# 关键帧：独立素材，映射到镜头首帧

> 2026-11-27 改造。原设计里关键帧是「镜头的附属物」（`scene.keyframeImageId`），
> 现在改成「独立素材 + 映射到某个首帧所属的镜头」。

> 一镜多段（共享中间帧 + 帧距定时）见 [`docs/KEYFRAME_CHAIN.md`](KEYFRAME_CHAIN.md)。

---

## 一、为什么改

原结构：

```
scene
 └─ keyframeImageId      选定的关键帧（绑死在 scene 上）
 └─ keyframeCandidates[] 候选池
```

问题：关键帧跟着 scene id 走，拖动镜头顺序等于换了一套素材，重排必须重出图。

新结构：

```
keyframe（独立素材）
  sceneId  ── 映射到哪个镜头（首帧）
  role     ── first / event / last
  order    ── 镜头内的先后
  event    ── 这个镜头后必定发生的事
```

**首帧代表镜头，关键帧是「这个镜头后必定发生的事件」。**

---

## 二、数据结构

```json
{
  "keyframes": [
    {
      "keyframeId": "kf-s1-0",
      "imageId": "i0027",
      "sceneId": "s1",
      "role": "first",
      "order": 0,
      "event": "星瑕坐在舱内，低头看窗外",
      "prompt": "",
      "created": "2026-11-27T15:40:00+08:00"
    },
    {
      "keyframeId": "kf-s1-1",
      "imageId": "i0026",
      "sceneId": "s1",
      "role": "event",
      "order": 1,
      "event": "老师把气泡水推到星瑕面前",
      "created": "2026-11-27T15:40:10+08:00"
    }
  ]
}
```

### role 语义

| role | 含义 | 用途 |
|---|---|---|
| `first` | 镜头代表帧（首帧） | 视频起始帧、时间线缩略图 |
| `event` | 镜头后必定发生的事件 | 视频中间节点、事件说明 |
| `last` | 尾帧 | 首尾帧驱动 |

规则：
- 一个镜头**最多一个 `first`**
- 设置新 `first` 时，旧的自动降级为 `event`
- 删除 `first` 后，剩余的第一个自动提升为 `first`（保证每个镜头都有代表帧）

---

## 三、兼容与迁移

`_migrate_keyframes()` 在 `EpisodeService.get()` / `list_keyframes()` 时自动跑，幂等：

| 情况 | 行为 |
|---|---|
| `scene.keyframes` 不存在 | 用 `keyframeImageId` 或 `firstFrameImageId` 生成一条 `role=first` |
| `scene.keyframes` 是空数组 `[]` | **明确表示没有关键帧，不再从旧字段复活** |
| `scene.keyframes` 有内容 | 补全 `keyframeId` / `order` / `sceneId`，并保证只有一个 `first` |

旧字段仍会同步回写（`_sync_scene_keyframe_fields`）：

- `keyframeImageIds[]` — 所有关键帧的图 id
- `firstFrameImageId` — 首帧
- `lastFrameImageId` — 尾帧
- `keyframeImageId` — **保留「最后选中的那张图」语义，不再被首帧覆盖**

> 踩过的坑：迁移最初用 `firstFrameImageId` 兜底，导致删光关键帧后下次读又被“复活”出一条。
> 修复方式：空数组视为“明确没有”，不再迁移。

---

## 四、API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/episodes/{id}/keyframes` | 整集关键帧（含 scenes），按镜头 index 排序 |
| POST | `/api/episodes/{id}/scenes/{sceneId}/keyframes` | 新增关键帧（`imageId` / `role` / `event` / `prompt`） |
| PUT | `/api/episodes/{id}/keyframes/{keyframeId}` | 改 `event` / `role` / `imageId` / `prompt` |
| DELETE | `/api/episodes/{id}/keyframes/{keyframeId}` | 删除（并重排 order） |
| POST | `/api/episodes/{id}/scenes/{sceneId}/keyframes/reorder` | 镜头内重排（`keyframeIds`） |
| POST | `/api/episodes/{id}/scenes/{sceneId}/keyframe` | 旧接口，选中某图当首帧/事件（内部写 keyframes） |

出图仍然是 `POST /api/episodes/{id}/keyframes/generate`：生成候选池，选中后由 `set_keyframe` 落成 keyframe 资产。

---

## 五、前端展示

镜头卡（`renderFilmScenes`）里新增一条**关键帧事件链**：

```
[首帧缩略图]  [E1 缩略图]  [E2 缩略图]   ← 横向滚动
 首帧          事件1        事件2
 星瑕坐在舱内   老师推水     星瑕接过
```

- 首帧 chip 高亮（金色边框）
- 每个 chip 显示角色标签（首帧 / E1 / E2）与事件文字（最多两行）
- 点击 chip 打开原来的关键帧面板（复用 `data-film-keyframes`）

样式见 `web/assets/styles.css` 末尾的 `.film-scene-keyframes` / `.film-kf-chip`。

---

## 六、还没做的

- [ ] **横向时间线视图**：现在事件链是「每个镜头卡片内」的一条，还不是整集的连续时间轴
- [ ] **拖动关键帧改顺序**：后端 `reorder` 已就绪，前端还没接拖拽
- [ ] **候选池与关键帧的关系**：目前是「生成候选 → 选中才成为 keyframe」，也可以改成「生成即入素材库」
- [ ] **场景卡**：用户提出的「角色与场景」阶段里的场景资产还没建
