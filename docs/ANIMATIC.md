# 零成本 Animatic 预演（ANIMATIC）

> 代码：`darkroom/animatic.py`　CLI：`tools/animatic.py` / `python -m darkroom.animatic`
> 入口：`EpisodeService.animatic(episode_id)`　测试：`tests/test_animatic.py`

在花任何图片/视频/配音额度之前，先用现有分镜元数据把整集的节奏、景别和对白预演一遍：
每镜一张分镜卡，再按成片时长串成整集预览。**不调用任何付费 API**，只读本地
episode JSON、图片库和已有素材。

## 输出

默认写到 `vault/animatic/<episodeId>/`（可用 `--out` 指定）：

```text
vault/animatic/ep0001/
  cards/01-s1.png      每镜一张 1280×720 分镜卡
  cards/02-s2.png
  preview.mp4          有 ffmpeg 时的整集预览（24fps H.264）
  preview.html         离线 HTML 幻灯片（始终生成；无 ffmpeg 时的回退预览）
  animatic.json        稳定 manifest（无时间戳，字段见下）
```

- **分镜卡**（Pillow）：景别、运镜、机位（`staging`）、时长/剪窗、转场、声音、人物、
  场景、动作/画面/字卡、对白；已有首帧（其次关键帧/尾帧）图片会按 16:9 裁切嵌入，
  没有图片时用文字占位卡；底部带全片时间线。
- **整集预览**：有 ffmpeg 时把卡片按每镜成片时长用 concat demuxer 串成
  `preview.mp4`（fps=24、yuv420p、libx264、faststart）；没有 ffmpeg、显式
  `--no-video` 或 ffmpeg 执行失败时，自动回退为 `preview.html` 并在
  `preview.fallbackReason` / `warnings` 里说明原因。
- `preview.html` 是自包含离线幻灯片：自动按每镜时长推进，支持空格播放/暂停、
  ←/→ 切镜、进度条与时间码，不引用任何外部 CDN。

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

## Manifest 字段

`animatic.json`（与 CLI `--json` 返回一致，CLI 另带 `outputDir`）：

| 字段 | 说明 |
|---|---|
| `schemaVersion` | 1 |
| `episodeId` / `title` | 剧集标识与标题 |
| `totalSeconds` | 所有镜头卡片时长之和 |
| `cardCount` | 参与预演的镜头数（跳过 `selected=false` 与 `trashed=true`） |
| `fps` | 视频预览帧率（24） |
| `preview.mode` | `video`（已生成 mp4）或 `html`（回退幻灯片） |
| `preview.video` / `preview.html` | 相对输出目录的预览文件名（没有为 `""`） |
| `preview.fallbackReason` | 回退原因；正常生成视频为空 |
| `cards[]` | 按成片顺序：`id/order/title/start/end/duration/plannedSeconds/useWindow/timingLabel/shotSize/camera/staging/transition/sound/cast/location/action/visualDetail/readableText/dialogue/previewSource/previewImageId/segments/card` |
| `warnings[]` | 缺首帧汇总、空动作提示、ffmpeg 回退等 |

`cards[].dialogue` 统一规整为 `[{"speaker","line","delivery"}]`（兼容旧版字符串台词）；
`previewSource` 为 `首帧` / `关键帧` / `尾帧` 或空；`segments[]` 含每段
`segmentId / duration / frameSeconds / cutSeconds`。

## 只读与零成本保证

- 只读取 `vault/episodes/<id>.json`、`vault/images/` 与本机图片 sidecar；
  不请求 Seedream / Seedance / DeepSeek / Seed-Audio，也不写入成本账本。
- 输出目录每次重建前会清理旧的 `cards/*.png`、`preview.mp4` 与临时 concat 清单，
  避免上一次的残留视频误导。
- manifest 与卡片像素在固定输入下可重复（测试会对比两次运行的字节）。

## 测试

- `tests/test_animatic.py`：黄金集 fixture 的卡片/时长/对白/首帧嵌入、稳定性、
  HTML 回退、ffmpeg 命令与 concat 时长、ffmpeg 失败回退与清理、真实 ffmpeg 集成
  （有 ffmpeg 时运行，CI 覆盖）、CLI/工具包装器、无图片占位卡与元数据规整、空集。
- 本地无 ffmpeg 时真实视频用例跳过；CI 安装 ffmpeg 后会执行。

## 边界

- 这是**静态分镜预演**：不生成动态运镜、转场动画、字幕烧录或配音；每镜是一张卡片。
- 首帧/关键帧只读取本地已存在图片；没有图片不报错，用文字占位卡。
- 不替代人工节奏审看：卡片时长来自计划或已有素材，真正的镜头运动/表演仍要看生成结果。
- 流程卡里的「付费前确认」与 UI 接入由后续任务（`banzhuan-q76.2`）完成；本模块只提供
  零成本文件产物与 CLI/服务入口。
