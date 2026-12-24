# 零成本 Animatic 预演（ANIMATIC）

> 代码：`darkroom/animatic.py`　CLI：`tools/animatic.py` / `python -m darkroom.animatic`
> 入口：`EpisodeService.animatic(episode_id)` / `animatic_state` / `confirm_animatic` /
> `update_animatic_timeline` / `add_animatic_comment` / `review_animatic` / `export_animatic`
> 流程卡：`web/assets/modules/film.js`（「06 预演」）
> 测试：`tests/test_animatic.py`、`tests/test_animatic_flow.py`、`tests/test_animatic2.py`

在花任何图片/视频/配音额度之前，先用现有分镜元数据把整集的节奏、景别和对白预演一遍：
每镜一张分镜卡，再按成片时长串成整集预览。**不调用任何付费 API**，只读本地
episode JSON、图片库和已有素材。预演接在「分镜」之后、「关键帧 / 视频」之前，
可以要求先人工确认预演，再放行付费生成。

Animatic 2.0 进一步加入：

- **时间线手调**：按镜头覆盖预演时长、2.5D 运镜与转场，保存到 `episode.animaticEdits`；
- **2.5D 预览**：HTML 幻灯片用 CSS Ken Burns 运镜/淡入叠化；ffmpeg MP4 用
  `zoompan` + `concat` 生成带运镜/淡入转场的 H.264 预览；
- **预演音轨**：复用 `voicePlan` 已就绪台词（或 `scene.dialogue[].audioFile`）的本地 WAV，
  纯 Python 混成 24k 单声道 `audio.wav`，可嵌入 HTML 或混入 MP4；
- **逐镜批注与审看**：按镜头/时间点记录批注，提交「审看通过 / 要求修改」结论（绑定 digest）；
- **NLE 导出**：每次生成同步写出 OTIO / FCPXML / EDL / 镜头表 CSV，也可在预演未过期时重新导出。

## 输出

默认写到 `vault/animatic/<episodeId>/`（可用 `--out` 指定）：

```text
vault/animatic/ep0001/
  cards/01-s1.png      每镜一张 1280×720 分镜卡
  cards/02-s2.png
  preview.mp4          有 ffmpeg 时的 2.5D 整集预览（24fps H.264，可带 AAC 音轨）
  preview.html         离线 HTML 幻灯片（始终生成；含 2.5D 运镜/转场与音轨，无 ffmpeg 时回退）
  audio.wav            预演音轨（仅部署过本地台词 WAV 时生成；24k 单声道 PCM16）
  timeline.otio        OpenTimelineIO 时间线（Timeline.1 JSON）
  timeline.fcpxml      FCPXML 1.9 简化时间线
  timeline.edl         CMX3600 EDL（24fps 非丢帧）
  shotlist.csv         镜头表（时间码、景别、运镜、转场、人物、地点、台词、批注数）
  animatic.json        稳定 manifest（无时间戳，字段见下）
```

- **分镜卡**（Pillow）：景别、运镜、机位（`staging`）、时长/剪窗、转场、声音、人物、
  场景、动作/画面/字卡、对白；已有首帧（其次关键帧/尾帧）图片会按 16:9 裁切嵌入，
  没有图片时用文字占位卡；底部带全片时间线。
- **整集预览**：有 ffmpeg 时按镜头 `-loop 1` 输入，对每镜用
  `scale → zoompan → setsar/format` 做 2.5D 运镜（推近/拉远/左右摇/上下摇），
  `fade`/`dissolve` 加淡入，再由 `concat` 串成 `preview.mp4`
  （fps=24、yuv420p、libx264、faststart；有 `audio.wav` 时映射为 AAC 128k）。
  没有 ffmpeg、显式 `--no-video` 或 ffmpeg 执行失败时，自动回退为 `preview.html`
  并在 `preview.fallbackReason` / `warnings` 里说明原因。
- `preview.html` 是自包含离线幻灯片：自动按每镜时长推进，支持空格播放/暂停、
  ←/→ 切镜、进度条与时间码；按 `motion` 播放 CSS Ken Burns 动画、`fade`/`dissolve`
  做淡入；有音轨时提供 `<audio id="voice-track">` 并尽量与时间线同步；不引用任何外部 CDN。

## 用法

```bash
# 默认输出到 vault/animatic/<episodeId>/；有 ffmpeg 出 preview.mp4 + preview.html
python3 tools/animatic.py --vault <vault> --episode ep0001

# 只出 HTML 幻灯片（跳过 ffmpeg）
python3 tools/animatic.py --vault <vault> --episode ep0001 --no-video

# 指定输出目录 / ffmpeg / 机器可读 JSON
python3 tools/animatic.py --vault <vault> --episode ep0001 \
  --out /tmp/animatic --ffmpeg /path/to/ffmpeg --json

# 模块方式与 Python 入口
python3 -m darkroom.animatic --vault <vault> --episode ep0001 --no-video
```

```python
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library

config = Config(vault)
service = EpisodeService(config, Library(config))
result = service.animatic("ep0001")                 # 有 ffmpeg 走 mp4
result = service.animatic("ep0001", use_ffmpeg=False)  # 只出 HTML
```

CLI 退出码：`0` 成功（包括无 ffmpeg 的 HTML 回退）；`2` 找不到剧集、缺少 Pillow
或无法写入输出目录。`--json` 的 stdout 是纯 JSON（包含 `outputDir`）。

## 时长口径

每镜卡片显示多久，跟成片/成本/配音用同一把尺：

| 镜头状态 | 卡片时长 |
|---|---|
| 单镜有素材 | 实际素材长度（可用 ffprobe 时）按 `useWindow` 裁切；没有素材时回退计划时长 |
| 单镜无素材（计划阶段） | `scene.duration` 按 `useWindow` 夹取；没有 `useWindow` 用计划时长 |
| 一镜多段 `segments` | 各段按帧距（`frameSeconds`）/显式剪窗求和的成片时长；无素材时用段计划时长 |

内部优先调用 `voice.scene_play_seconds(episode, config)`，失败时本地按
`keyframe_chain.segment_plan` / `timing.use_window_seconds` 回退；因此计划阶段的
`totalSeconds` 与成本报告的 `usableSeconds` 一致（例如黄金集 fixture 为 3.50s）。

## Animatic 2.0：时间线、音轨、审看与导出

### 时间线手调（`episode.animaticEdits`）

```json
{
  "durations": {"s1": 2.5},
  "moves": {"s1": "pan_right"},
  "transitions": {"s1": "fade"}
}
```

- 时长范围 `0.1–600s`（`durations`）；运镜可选 `none/push_in/pull_out/pan_left/pan_right/tilt_up/tilt_down`
  （`moves`）；转场可选 `cut/fade/dissolve`（`transitions`）。
- 值为 `null`、`""`、`auto` 或 `reset` 表示清除该镜头覆盖、恢复自动推断。
- 未覆盖时运镜从 `scene.camera` 关键词推断（如「缓慢推近」→ `push_in`），
  转场从 `scene.transition` 推断（淡入/淡出/fade→`fade`，叠化/dissolve→`dissolve`，否则 `cut`）。
- 手调会进入卡片公开字段并改变 `contentDigest`；因此已生成预演与旧确认会变为 `stale`，
  需要重新生成预演后再确认。
- `PUT/POST /api/episodes/{id}/animatic/timeline` 只接受对象字段
  `durations / moves / transitions`，返回最新 `state`。

### 预演音轨

- 优先读取 `episode.voicePlan.lines` 中 `status == "ready"` 的台词（`wav` / `fitWav`
  通过 `voice.line_wav` 定位，时长复用 `line_seconds`）；没有就绪台词时回退
  `scene.dialogue[].audioFile`。
- 只接纳已存在的本地 **24kHz 单声道 PCM16 WAV**；按每镜开头 `HEAD_PAD`、`pauseBefore/After`、
  `overlap` 排进镜头时间窗，用纯 Python `wave` 混成 `audio.wav`（不依赖 ffmpeg，不调用 TTS）。
- 无可用音频时 `audio.mode=silent`、`audio.track=""`，并在 `audio.reason` / `warnings` 说明；
  缺失的台词文件只给一条汇总 warning。
- `state.urls.audio` 仅在音轨存在时出现；HTML 会嵌入播放器，MP4 会混入 AAC 音轨。

### 批注与审看

- 批注存于 `episode.animaticComments[]`：`id`（`c-<uuid10>`）、`sceneId`、`time`（秒）、
  `text`（≤1000 字）、`author`（≤60 字）、`createdAt`、`resolved`。`sceneId` 必须属于当前选中分镜，
  可为空表示整集；`time` 不能为负。
- 审看结论存于 `episode.animaticReview`：`decision`（`approved` / `changes_requested`）、
  `note`、`reviewer`、`digest`、`createdAt`。提交时要求预演存在且非 `stale`；
  `state.review.current` 表示该结论对应的 digest 仍与当前 manifest 一致且状态为 `ready/confirmed`。
- 批注与审看不改变 `contentDigest`，也不会让确认失效；它们会写入导出物（OTIO/FCPXML marker、
  EDL note、镜头表 comments 计数），重新导出后同步。

### 导出格式

- **OTIO**（`timeline.otio`）：`Timeline.1` JSON，视频轨 `Track.1` 每镜一个 `Clip.1` +
  `ExternalReference.1`（卡片路径），元数据含 `sceneId/motion/transitionEffect/shotSize/camera`；
  批注写为 track `markers`（`Marker.2`）。
- **FCPXML**（`timeline.fcpxml`）：`fcpxml version="1.9"`，每镜一个 resource asset 与
  `asset-clip`，批注写为 `marker`。
- **EDL**（`timeline.edl`）：CMX3600、`FCM: NON-DROP FRAME`、24fps 时间码；
  每镜一个事件并带 `* FROM CLIP NAME`，镜头批注写 `* NOTE`。
- **镜头表 CSV**（`shotlist.csv`）：列
  `order, sceneId, title, startSec, endSec, durationSec, startTC, endTC, shotSize, camera,
  motion, transition, cast, location, dialogue, comments`。
- 生成预演时自动写四件；`POST /api/episodes/{id}/animatic/export` 在非 `none/stale` 时重新导出并更新
  `manifest.exports`，`stale` 会 400 拒绝。

## Manifest 字段

`animatic.json`（与 CLI `--json` 返回一致，CLI 另带 `outputDir`）：

| 字段 | 说明 |
|---|---|
| `schemaVersion` | 2 |
| `episodeId` / `title` | 剧集标识与标题 |
| `totalSeconds` | 所有镜头卡片时长之和 |
| `cardCount` | 参与预演的镜头数（跳过 `selected=false` 与 `trashed=true`） |
| `fps` | 视频预览帧率（24） |
| `contentDigest` | 预演内容摘要（sha256 前 16 位），用于人工确认与过期检测 |
| `preview.mode` | `video`（已生成 mp4）或 `html`（回退幻灯片） |
| `preview.video` / `preview.html` | 相对输出目录的预览文件名（没有为 `""`） |
| `preview.fallbackReason` | 回退原因；正常生成视频为空 |
| `audio` | `mode`（`voice`/`silent`）、`track`（`audio.wav` 或空）、`duration`、`lines`、`cues[]`（`sceneId/start/end/speaker/text/source`）、`reason` |
| `edits` | 生效的 `episode.animaticEdits` 快照（`durations/moves/transitions`） |
| `exports` | 导出文件名映射：`otio/fcpxml/edl/shotlist` |
| `cards[]` | 按成片顺序：`id/order/title/start/end/duration/plannedSeconds/useWindow/timingLabel/shotSize/camera/staging/transition/sound/cast/location/action/visualDetail/readableText/dialogue/previewSource/previewImageId/segments/motion/motionLabel/motionSource/transitionEffect/transitionLabel/transitionSource/durationSource/card` |
| `warnings[]` | 缺首帧汇总、空动作提示、音轨缺失、ffmpeg 回退等 |

`cards[].dialogue` 统一规整为 `[{"speaker","line","delivery"}]`（兼容旧版字符串台词）；
`previewSource` 为 `首帧` / `关键帧` / `尾帧` 或空；`segments[]` 含每段
`segmentId / duration / frameSeconds / cutSeconds`。`motionSource` / `transitionSource` / `durationSource`
标明该值来自 `override`、`camera`/`text` 推断还是默认；手调时长时 `timingLabel` 会注明「预演手调（原 Xs）」。

`contentDigest` 只摘要影响节奏/景别/时长的公开分镜字段，**排除** `card`（卡片图片路径）、
`previewSource`、`previewImageId` 和所有 `_` 开头的内部字段；因此之后补首帧/关键帧重出卡片
不会让确认失效，而改镜头时长、景别、机位、运镜、台词、动作或增删镜头会让确认过期。

## 流程卡与付费前确认

### 流程位置

- 流程桌面（[FLOW_CARDS.md](FLOW_CARDS.md)）里是主线第 6 张卡「06 预演」：
  `原文 00 → 拆节拍 01 → 分镜 05 → 预演 06 → 视频 08 → 成片 09`；
  `导演 02 / 角色 03 / 世界 04 / 声音 07` 为增强支线。
- 流程卡里可以：
  - 生成/重新生成零成本预演（`POST /api/episodes/{id}/animatic`），显示生成中状态；
  - 在卡片内直接播放 `preview.mp4` 或嵌入 `preview.html` 幻灯片，另开新窗口打开预览；
  - 查看摘要：状态、镜数、总时长、产出路径 `outputDir`、回退原因与警告；
  - 确认预演（绑定当前 `contentDigest`）、撤销确认；
  - 勾选/取消单集「付费生成前要求先确认本集预演」（`episode.requireAnimaticConfirm`）；
  - 「时间线」逐镜调整时长/运镜/转场（保存后提示重新生成预演）；
  - 「逐帧批注与审看」添加/删除批注，提交「要求修改 / 审看通过」，查看审看状态是否有效；
  - 导出链接：MP4 / HTML / 音轨 / OTIO / FCPXML / EDL / 镜头表 CSV，以及「重新导出时间线」按钮。
- 分镜卡保存后会重新同步预演状态；分镜改动导致 `stale` 时卡片隐藏旧预览并要求重新生成，
  打开预演窗口时自动刷新状态。

### 状态机

`animatic_state(episode_id)` / `GET /api/episodes/{id}/animatic` 返回：

| `status` | 含义 | 是否阻断付费（开启强制时） |
|---|---|---|
| `none` | 还没生成过预演 | 阻断 |
| `ready` | 预演与当前分镜一致（`digest == currentDigest`），等待人工确认 | 阻断 |
| `confirmed` | 预演与当前分镜一致，且 `episode.animatic.digest == digest` | 放行 |
| `stale` | 分镜已改动，或 manifest 属于别的剧集 / digest 不一致 | 阻断 |

状态对象字段：

| 字段 | 说明 |
|---|---|
| `episodeId` / `status` / `required` / `confirmed` / `blocked` | 标识、状态、是否强制确认、是否已确认、当前是否阻断 |
| `cardCount` / `totalSeconds` | 现有 manifest 的镜数与总时长 |
| `plannedCardCount` / `plannedTotalSeconds` | 按当前分镜计算（还没生成时也可预览计划规模） |
| `digest` / `currentDigest` / `confirmedDigest` | manifest 摘要 / 当前分镜摘要 / 已确认摘要 |
| `confirmedAt` | 最近一次确认时间（ISO 8601），未确认为空 |
| `outputDir` / `manifestPath` | 产出目录（`vault/animatic/<episodeId>`）与 manifest 路径 |
| `preview` | manifest 的 `preview` 摘要（`mode/video/html/fps/fallbackReason`），无 manifest 为 `null` |
| `audio` | manifest 的 `audio` 摘要（无 manifest 为 `null`） |
| `exports` | 存在的导出文件名映射（`otio/fcpxml/edl/shotlist`） |
| `edits` | 当前生效的时间线覆盖（`durations/moves/transitions`） |
| `timeline` | 按当前分镜与覆盖计算的紧凑行：`id/order/title/start/end/duration/plannedSeconds/timingLabel/shotSize/camera/motion/motionLabel/motionSource/transitionEffect/transitionLabel/transitionSource/cast/location/dialogue/durationOverride/motionOverride/transitionOverride` |
| `comments` / `review` | 批注列表；审看结论（含 `current` 是否仍与当前 manifest digest 一致），无审看为 `null` |
| `urls` | 预览 URL：`html`、有视频时 `video`、有音轨时 `audio`、导出文件 `otio/fcpxml/edl/shotlist`（`/animatic-media/<episodeId>/...`） |
| `warnings` | manifest 警告，或当前分镜的计划提示 |

确认写入 `episode.animatic`：

```json
{
  "digest": "0123456789abcdef",
  "cardCount": 2,
  "totalSeconds": 3.5,
  "confirmedAt": "2026-12-24T10:00:00+08:00",
  "episodeId": "ep0001"
}
```

确认前校验：必须有 manifest；`digest`（如传）必须与现存 manifest 的 `contentDigest` 一致；
预演必须至少有一张可确认的分镜卡（场景为空、全部隐藏或移入回收站会拒绝）；
分镜改了（`stale`）会拒绝并提示重新生成。

### 强制设置

- 全局：`settings.requireAnimaticConfirm`（默认 `false`），设置弹窗
  「付费生成前要求确认预演」可改，`PUT /api/settings` 也接受该布尔键。
- 单集覆盖：`episode.requireAnimaticConfirm`（显式 `true/false`）优先于全局设置；
  `PUT /api/episodes/{id}` 接受该键。
- 开启后，以下入口会在创建任何任务/产生任何费用之前抛出 `ValueError`
  （HTTP 400，`{"error": "..."}`），文案以
  `生成前需要已确认的 Animatic 预演（<动作>）：` 开头，并提示去「06 预演」生成确认：
  - `generate_keyframes` / `generate_keyframe_asset`（动作「生成关键帧」）
  - `generate_scenes`（「生成视频」）、`generate_chain`（「生成长镜头视频」）、
    `generate_scene_segments`（「生成分段视频」）
  - 自动化阶段 `keyframes` / `video`（动作「自动化阶段 ...」，仅在 `allowPaid=true` 时预检）
- 闸门只拦付费的图片/视频入口；`prepare_cast`、场景/道具空镜、本地免费 `compose`
  不拦（避免本地合成和资产准备被误伤）。
- 质量门（[P5_QUALITY_HEADLESS.md](P5_QUALITY_HEADLESS.md)）新增「预演 / ANIMATIC」门（现质量门共 11 道，含镜头契约与连续性账本）：
  - 该集强制确认时：`none → animatic_missing`、`stale → animatic_stale`、
    `ready → animatic_unconfirmed`（均为 error，阻断 preflight/delivery）；`confirmed` 通过。
  - 未强制确认时：`stale` 与 `ready` 只产生 warning，`none` 不产生 issue。

### API 与预览 URL

| 方法与路径 | 说明 |
|---|---|
| `GET /api/episodes/{id}/animatic` | 返回 `{"animatic": state}`（只读，不落盘） |
| `POST /api/episodes/{id}/animatic` | 生成预演；body 可带 `{"noVideo": true}` 跳过 ffmpeg、或 `{"ffmpeg": "/path"}`；返回 201 `{"animatic": state, "result": manifest + outputDir}` |
| `POST /api/episodes/{id}/animatic/confirm` | 确认预演；body `{"digest": "<contentDigest>"}`（省略则确认当前 manifest）；返回 `{"animatic": state}` |
| `DELETE /api/episodes/{id}/animatic/confirm` | 撤销确认（删除 `episode.animatic`）；返回 `{"animatic": state}` |
| `PUT/POST /api/episodes/{id}/animatic/timeline` | 保存时间线手调；body 可含 `durations/moves/transitions` 对象（空值/`auto` 清除）；返回 `{"animatic": state}` |
| `POST /api/episodes/{id}/animatic/comments` | 添加批注；body `{"sceneId","time","text","author"}`；返回 201 `{"comment": ..., "animatic": state}` |
| `DELETE /api/episodes/{id}/animatic/comments/{commentId}` | 删除批注；返回 `{"animatic": state}` |
| `POST /api/episodes/{id}/animatic/review` | 提交审看结论；body `{"decision": "approved"\|"changes_requested", "note", "reviewer"}`；返回 `{"animatic": state}` |
| `POST /api/episodes/{id}/animatic/export` | 重新导出 OTIO/FCPXML/EDL/镜头表（`none/stale` 返回 400）；返回 `{"exports","urls","animatic"}` |
| `GET /animatic-media/{episodeId}/preview.html` | 离线 HTML 幻灯片（`no-store`，最小 CSP：允许内联脚本、`media-src 'self'` 与 `frame-ancestors 'self'`） |
| `GET /animatic-media/{episodeId}/preview.mp4` | 整集预览视频（支持 Range / HEAD） |
| `GET /animatic-media/{episodeId}/audio.wav` | 预演音轨（`audio/wav`，`no-store`） |
| `GET /animatic-media/{episodeId}/animatic.json` | manifest（`no-store`） |
| `GET /animatic-media/{episodeId}/timeline.(otio\|fcpxml\|edl)` / `shotlist.csv` | NLE/镜头表导出文件（对应 MIME，`no-store`） |
| `GET /animatic-media/{episodeId}/cards/<name>.png` | 分镜卡图片（`no-store`） |

`/animatic-media/` 只允许上列文件名与 `cards/*.png`，禁止 `..` 与路径分隔符，
其他文件一律 404。

## 只读与零成本保证

- 只读取 `vault/episodes/<id>.json`、`vault/images/`、本机图片 sidecar 与已有本地台词 WAV；
  不请求 Seedream / Seedance / DeepSeek / Seed-Audio/TTS，也不写入成本账本。
- 输出目录每次重建前会清理旧的 `cards/*.png`、`preview.mp4`、`audio.wav`、临时 concat 清单，
  以及旧的四种导出文件，避免残留文件误导。
- 音轨混音纯 Python 完成；导出 OTIO/FCPXML/EDL/CSV 也只在本地写文件。
- manifest 与卡片像素在固定输入下可重复（测试会对比两次运行的字节）。

## 测试

- `tests/test_animatic.py`：黄金集 fixture 的卡片/时长/对白/首帧嵌入、稳定性、
  HTML 回退、2.5D ffmpeg 命令（zoompan/concat/淡入/无音轨时不加 `-c:a`）、
  ffmpeg 失败回退与清理、真实 ffmpeg 集成（有 ffmpeg 时运行，CI 覆盖）、
  CLI/工具包装器、无图片占位卡与元数据规整、空集。
- `tests/test_animatic_flow.py`：digest 排除视觉字段、`none → ready → confirmed →
  stale → ready → confirmed` 生命周期、错误 digest / 空分镜 / 缺 manifest 校验、
  全局设置与单集覆盖、付费生成入口闸门（不创建任务、不写账本）、质量门 11 道门状态、
  自动化付费阶段闸门，以及 HTTP 路由、`/animatic-media/` 预览/CSP/路径越权防护与
  设置/单集覆盖接口。
- `tests/test_animatic2.py`：运镜/转场推断、时间线覆盖校验与清除、手调使确认/审看过期、
  批注增删与审看生命周期、音轨混音与缺失音频静音回退、HTML 2.5D/音轨输出、
  OTIO/FCPXML/EDL/CSV 导出与重新导出、导出 stale 拒绝，以及新 HTTP 路由、
  静态导出/音轨分发与 CSP `media-src`。
- 本地无 ffmpeg 时真实视频用例跳过；CI 安装 ffmpeg 后会执行。

## 边界

- 2.5D 运镜与转场是**对静态分镜卡的模拟预演**（CSS/ffmpeg zoompan/fade），不是镜头实拍运动；
  不生成字幕烧录，也不合成新配音（音轨只复用已有本地 TTS WAV）。
- 首帧/关键帧只读取本地已存在图片；没有图片不报错，用文字占位卡。
- 不替代人工节奏审看：卡片时长来自计划或已有素材，真正的镜头运动/表演仍要看生成结果；
  批注与审看是导演/制片协作记录，不自动触发重生成。
- 确认闸门默认关闭，需要全局设置或单集勾选后才会拦住关键帧/视频生成；
  它不阻止本地合成，也不替代质量门对资产/许可/身份的检查。
