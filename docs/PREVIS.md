# 3D 白模片场（Previs）

「06 预演」卡里除了 2.5D 的 Animatic 2.0，还有两块 **3D 白模片场**，都由内置的
[Kunpeng Director](https://github.com/pengfeiqiao/kunpeng-director)（MIT，0.2.0）
本地 sidecar 提供舞台界面：

1. **分镜白模**：把当前分镜的机位、演员站位、场景锚点、道具和动作意图转成可旋转
   查看的白模场景（`darkroom/previs.py`）。
2. **原文世界白模**：**不需要先拆分镜**，直接以章节原文为输入推断场景区域、人物、
   道具、路人和节拍，摆出一个可让机位在世界里运动的 3D 白模场景；路人沿各自
   路线持续行走，机位按推镜/跟拍/上摇/环绕等运动（`darkroom/previs_world.py`）。
   如果「05 分镜」已有选中的分镜场景，则**优先消费分镜及其镜头契约**（时长、台词/
   字幕、动作、景别/角度/焦段/运镜、角色可见性、道具、地点）驱动白模；没有分镜时
   再回退到纯原文语义推断。
   同一套工程还能导出**带章节标题、镜头信息、主演/路人角标与原文片段字幕的 MP4
   预演视频**（`darkroom/previs_video.py`），并可在「08 视频」卡里本机生成、预览、
   下载（不调用 Seedance、零费用）。

用来在花一分钱生成关键帧/视频之前，先确认「场景长什么样、人在哪、机器放哪、
镜头往哪走、路人怎么动、轴线有没有翻」。

> 边界：这是**白模走位/机位预演**，不是神经世界模型，白模视频也不是最终 AI 成片。
> 它不替代 Animatic 2.0 的节奏/音轨/批注审看，也不替代真实视频生成。

## 依赖与硬件

| 项 | 要求 |
| --- | --- |
| Node.js | **20+**（开发机验证 v22.22.2）；预构建产物已 vendor，不需要 `npm install` |
| 显卡 | 不需要 NVIDIA 独显/大显存；Apple M1 Pro / 32GB 验证通过，普通浏览器 WebGL 即可 |
| 浏览器 | 看舞台用本机浏览器；导出视频用 Playwright 驱动的本机 Chrome/Chromium |
| Pillow | 导出视频叠加标题/字幕时需要（`pip install pillow`；项目测试同样依赖 Pillow） |
| ffmpeg | 可选：只用于视频编码。没有 ffmpeg 时，macOS 自动改用系统 AVFoundation（`swiftc` + `tools/previs_encode.swift`） |
| 网络 | sidecar 只监听 `127.0.0.1` 的随机端口，不访问远程服务；白模推断与导出均不调用付费 API |

Node 探测顺序：`PrevisService(node_bin=...)` → 环境变量 `BANZHUAN_PREVIS_NODE` →
`PATH` 里的 `node` → 常见安装路径（`/opt/homebrew/bin/node`、`/usr/local/bin/node`、
Windows 的 Program Files）。版本低于 20 时 3D 白模片场区域会显示不可用原因，其余流程照常。

视频导出相关环境变量：`BANZHUAN_CHROME` / `BANZHUAN_PREVIS_BROWSER` 指定浏览器可执行
文件（默认自动找 macOS/Windows/Linux 的 Chrome/Chromium/Edge/Brave，再回退 Playwright
自带浏览器）；`BANZHUAN_CJK_FONT` 指定中文字体（默认 macOS 用 Hiragino Sans GB，
Linux 找 Noto CJK / 文泉驿，Windows 找微软雅黑/黑体）。

## 怎么用

### 按分镜的 3D 白模

1. 在「05 分镜」保存好要预演的镜头（只读取选中镜头，回收站和未选中的不参与）。
2. 打开「06 预演」→ **3D 白模片场** 区域。摘要会显示工程状态（`未生成 / 已就绪 /
   分镜已变 / 无镜头`）、镜数/总时长、引擎与 Node 版本、舞台地址、备份数。
3. 点 **「生成 / 打开 3D 舞台 ↗」**（已有就绪工程时按钮变成「打开 3D 舞台 ↗」；
   分镜已改时变成「按新分镜更新并打开 3D 舞台 ↗」）：
   - 还没有工程 → 生成 `project.json` / `meta.json` 并启动 sidecar；
   - 已有同源工程 → 不覆盖你在舞台里改过的内容，直接复用/启动 sidecar；
   - 分镜已改（状态 `stale`）→ 重新生成（旧工程先备份）再启动；
   - 舞台已在运行 → 复用同一进程。
   成功后卡片内嵌 iframe 显示 3D 舞台，也可以点「新窗口打开 ↗」。
4. 在舞台里旋转视角、看机位与走位。舞台内的保存会写回 `project.json`（同目录下
   Kunpeng 还会写 `history.json`）。
5. 分镜再改后状态会变为 `stale`；摘要、按钮文案和舞台下方提示都会提醒当前显示的
   可能是旧工程。点 **「重建并同步 ↻」** 强制按最新分镜重建（或点上面变成
   「按新分镜更新并打开」的主按钮）；**覆盖前自动备份**旧 `project.json` / `meta.json`。
   保存分镜后前端会重新渲染预演卡并提示旧工程已过期。
6. 点 **「停止 3D 舞台」** 结束该集的 Node sidecar（工程文件保留，下次可直接再开）。
   服务退出时也会自动清理所有 sidecar 进程。

### 原文世界白模（只要章节原文）

在同一个「06 预演」卡的下方 **「原文世界白模（只要章节原文 · 场景 / 机位运动 / 路人）」**
区域操作，完全不依赖已保存的分镜：

1. 保证该集有章节原文（`vault/chapters/<集>.md`，或剧集 JSON 的 `chapter` 字段）。
2. 点 **「生成 / 打开 原文世界舞台 ↗」**：后端读取章节原文（有结构化节拍/角色/地点/
   道具时一并参考，没有就直接从原文推断）→ 生成原文世界工程 → 启动独立的
   `chapter-world` 舞台（与分镜白模的进程和目录互不干扰）。
   - 同源保护与分镜白模一致：摘要没变不覆盖舞台里的改动，原文变化状态变 `stale`，
     覆盖前自动备份到 `world/backups/<时间戳>/`（最多保留最近 10 份）。
   - 摘要显示镜数、总时长、场景区域、路人数量、备份数、舞台地址。
   - **「按最新原文更新并打开 ↻」** 强制按最新原文重建并打开。
   - **「停止原文世界舞台」** 只停止原文世界 sidecar，保留 `world/` 工程文件。
3. 舞台里的内容：
   - **控制来源**：有「05 分镜」选中场景时优先按分镜契约控制（`meta.controlSource =
     "storyboard"`，`storyboardSceneCount` 为消费的分镜数）；否则按章节原文推断
     （`controlSource = "chapter-text"`）。摘要、字幕与动作都会跟随选中分镜变化，
     分镜改动会让工程变 `stale`。
   - **场景区域**：按原文/分镜识别的集市、长街、魔女协会、工业园等区域，用白模摊位、
     房屋、路灯、协会塔、高炉等静态元素搭出来（同一区域只建一次，多镜共用）。
   - **机位运动**：每个镜头至少起止两个相机关键帧，长街行走/协会远景等使用 3 个以上
     关键帧走弧线；镜头契约同时写 `cameraMove`（如 `push_in / track / tilt_up / orbit`）
     与 Kunpeng 运镜（`push / tracking / tilt-up / orbit`）及 `cameraEnd`。有镜头契约时
     优先采用契约里的景别、角度、焦段、运镜与时长。
   - **路人运动**：按启用的场景从固定路线模板挑选路人（集市/长街/广场各有路线与行走
     速度，靠原文有无对应区域决定人数，demo 为 8 名），每个镜头给可见路人设置
     `walk` 动作，带从/到路径与时长，镜头之间连续移动。
   - **角色与道具**：主角/配角/商贩/报童用不同颜色人偶区分，`world.lead` 与
     `world.castRoles` 标注主演/配角/摊主/报童；镜头始终跟随主演（`primaryElementId`
     指向主演），**不会把路人当成主角**。道具（黑面包、铜鹿、显示面板、报纸、步行机等）
     摆到对应区域，并随节拍/契约进入可见状态与动作。
   - **动作与字幕对齐**：原文推断下字幕按语义拍分配（不再按字符数平均切），镜头里
     “接过面包/递出面包”会先播 `receive` / `hand-over` 再让主演 `walk` 离场，避免
     开头 0 秒就跑开；有分镜动作（`action.main`）时优先采用分镜动作。

#### 白模控制（逐镜覆盖走位 / 机位 / 动作 / 道具 / 路人）

在「06 预演」原文世界白模区域下方展开 **「白模控制（逐镜覆盖走位 / 机位 / 动作 /
道具 / 路人）」**：

- 选择要控制的分镜，按需填写五类字段；留空字段沿用「05 镜头契约」或原文推断。
- 点 **「保存白模控制」** 写入 `scene.previs`（`PUT /api/episodes/{id}/scenes/{sceneId}/previs`），
  世界工程随即标记为 `stale`；点上方 **「按最新原文更新并打开 ↻」** 重建即可看到覆盖效果。
- 点 **「清除本镜覆盖」** 删除该镜的 `previs`，恢复按镜头契约 / 原文推断。
- 覆盖是可选的逐镜控制层，不需要另起一套控制流程，也不调用付费 API。

### 导出白模化的章节原文视频

两种入口：**08 视频卡**（本机后台任务，不调用 Seedance、零费用）和命令行。

#### 08 视频卡（工作台内）

打开某集 → 「08 视频」卡 → **「原文世界白模视频（章节原文 / 分镜契约 · 本机生成 · 零费用）」**：

1. 点 **「生成白模视频 ↗」**：调用 `POST /api/episodes/{id}/previs/world/video`，
   后端在后台线程按当前原文/已勾选分镜契约生成工程、启动原文世界舞台、逐帧截取、
   叠加字幕并编码到 `vault/previs/<集>/world/video.mp4`；状态落盘在
   `vault/previs/<集>/world/video.json`。
2. 卡片显示阶段进度条（截帧 0–80% / 叠加 80–92% / 编码 92–100%），可点
   **「停止生成」** 取消；同一集重复点击会复用正在运行的任务，不会并发渲染。
3. 成功后卡片内直接出现 `<video>` 预览与文件大小/时长/分辨率/编码器信息，可点
   **「下载 MP4 ↓」** 或播放；页面刷新/重开工作台会恢复上次状态（服务重启时残留的
   `running` 会标记为失败，提示重新生成）。
4. 媒体通过 `/previs-media/<集>/video.mp4` 提供（支持 `Range` 断点播放/拖动、`HEAD`），
   只允许读取该集 `world/video.mp4`，会拒绝路径穿越与其它文件。
5. 不调用 Seedance、不扣费；失败时保留上一版已成功成片。

#### 命令行

命令行（不需要先开工作台，脚本会自己重建并临时启动原文世界舞台）：

```bash
# 完整导出：场景 + 机位运动 + 路人 + 字幕（1920x1080 / 24fps / H.264 MP4）
/opt/homebrew/bin/python3.14 tools/previs_video.py \
  --vault /path/to/vault --episode ep0001 \
  --out out/previs/ep0001-世界白模.mp4

# 先导 5 秒预览；--no-captions 不叠加字幕；--labels 保留舞台人物/道具标签
python tools/previs_video.py --vault vault --episode ep0001 --out preview.mp4 --max-seconds 5
```

也可以直接用模块：`python -m darkroom.previs_video --vault ... --episode ... --out ...`。

导出流程：

1. `PrevisService.open_stage(episode_id, force=True, mode="chapter-world")` 重新生成
   原文世界工程并启动本机 sidecar；
2. Playwright（无头本机 Chrome/Chromium）打开舞台，点击舞台顶栏自带的「导出」；
3. 拦截舞台的 `/api/render/jobs` 协议：把逐帧 `POST .../frames/<n>` 的 PNG 直接写入
   本地帧目录（不真正执行舞台的 MP4 编码，因此**不要求舞台有 ffmpeg**）；舞台导出
   弹窗范围会校验是否覆盖全片（`0 .. 总帧数-1`），`--max-seconds` 通过模拟「达到预览
   帧数上限」提前截断；
4. Pillow 给每帧叠加：左上角章节标题 + `镜号/总镜数 · 镜头标题 · 景别 · 运镜`、
   右上角 `原文世界白模 · 主演 <主演名> · 路人 N 人` 角标（没有主演时退回
   `原文世界白模 · 路人 N 人` / `原文世界白模`）、底部最多两行的原文片段字幕
   （`--no-captions` 跳过；找不到中文字体时给 warning 不阻断）；
5. 编码：优先 `ffmpeg`（`libx264 / crf 20 / yuv420p / +faststart`）；macOS 没有
   ffmpeg 时用 `swiftc -O tools/previs_encode.swift` 编译一次 AVFoundation 编码器
   （缓存在系统临时目录，按源码 mtime 增量重编）输出 H.264 MP4；
6. 结束时停止本次启动的 sidecar 并清理临时帧目录。

其他参数：`--workdir <dir>` 指定帧目录并在结束后保留（`<workdir>/frames/frame-00000.png`），
`--keep-frames` 保留临时帧目录，`--timeout` 为逐帧截取超时（默认 1800 秒），`--quiet`
关闭进度输出。成功时最后一行输出 JSON 结果（`outPath / width / height / fps / frames /
durationSec / captions / labels / encoder / sceneCount / title / chapterTitle / capture /
overlay / warnings / workDir`）。

限制：

- 舞台前端导出固定按 **24fps** 计算，因此 `--fps` 目前只能为 24；
- 分辨率跟随剧集画幅（16:9 → 1920×1080，9:16 → 1080×1920，4:3 → 1440×1080，
  1:1 → 1080×1080）；
- 逐帧截取依赖本机浏览器 WebGL 渲染，60 秒成片约几分钟；建议先用 `--max-seconds`
  导小样检查镜头和字幕，再导全片；
- 成片是白模预演视频，不含配音/配乐；人物/道具标签默认关闭（`--labels` 可开）。

## 数据目录

分镜白模与原文世界白模使用**独立目录与独立 sidecar**（stage key 分别为 `<集>` 与
`<集>::world`），互不覆盖：

```text
vault/previs/<episodeId>/
  project.json            分镜白模工程（元素 / 计划 / 镜头 / 动作 / 相机关键帧）
  meta.json               适配器元信息：schemaVersion、generator、engine、sourceDigest、
                          sceneCount、totalSeconds、scenes[镜头映射]、warnings
  stage.log               分镜白模当前/最近一次 sidecar 的 stdout+stderr
  history.json            （可选）Kunpeng 舞台自己写的历史记录
  backups/<时间戳>/        分镜白模覆盖前的 project.json / meta.json 备份，最多保留最近 10 份
  world/                  原文世界白模（不先拆镜也能生成）
    project.json          原文推断的世界工程（区域/道具/角色/路人/镜头/机位关键帧/动作）
    meta.json             额外含 mode:"chapter-world"、adapter:"darkroom.previs.world/1"、
                          chapterTitle、sourceDigest、scenes、world（zones/cast/props/
                          passersby/passerCount/beats…）、warnings
    stage.log             原文世界 sidecar 日志
    history.json          （可选）舞台历史
    backups/<时间戳>/     原文世界工程覆盖前备份，最多保留最近 10 份
    video.json            08 视频卡白模视频状态（状态/进度/开始结束时间/尺寸/URL/错误）
    video.mp4             上次成功生成的白模预演视频（先写 video.tmp.mp4 再原子替换）
```

`episodeId` 若包含路径符号或非法字符，目录名会退化为 `ep-<sha1 前 8 位>`，不会越出
`vault/previs/`。

### 同源保护与备份

`sourceDigest` 是对「适配器代际 + 适配后的整份工程（忽略时间戳字段）」做 SHA-256 的
前 32 位（分镜白模代际 `darkroom.previs/1`，原文世界白模代际
`darkroom.previs.world/1`，并额外包含原文哈希、推断出的节拍/角色/道具）。以下条件
全部满足且非强制重建时**不重写文件**，保护舞台改动：

- `project.json` 与 `meta.json` 都存在且可解析；
- `meta.episodeId` 相同；
- `meta.sourceDigest` 相同；
- `meta.generator` / `meta.mode` 与对应模式一致且 `schemaVersion == 1`。

任何一项不满足都算 `stale`，下次打开/重建会先备份再覆盖。状态：

| 状态 | 含义 |
| --- | --- |
| `unavailable` | （仅原文世界）当前集没有章节原文或节拍，无法推断 |
| `empty` | （仅分镜白模）当前集没有选中镜头，无法预演 |
| `none` | 没有可用的已生成工程（原文世界仍会返回按原文推断的计划镜数/时长与路人摘要） |
| `ready` | 工程存在，且与当前原文/分镜 digest 一致 |
| `stale` | 工程缺失一半、损坏、digest 不一致或引擎代际变化（原文/分镜已改） |

## HTTP API

分镜白模：

| 方法与路径 | 作用 | 成功 | 不可用时 |
| --- | --- | --- | --- |
| `GET /api/episodes/{id}/previs` | 只读状态：分镜白模 + `world` 原文世界白模状态（工程状态、计划镜数/时长、引擎/Node 探测、舞台运行信息）+ `mode`（分镜为空且原文世界可用时为 `chapter-world`） | 200 `{previs}` | 未知剧集 404 |
| `POST /api/episodes/{id}/previs` | 生成/同步分镜白模工程（默认不覆盖同源工程）并确保 sidecar 启动；body 可带 `{force}` | 201 `{previs, build}` | 503 `{error, previs}` |
| `POST /api/episodes/{id}/previs/rebuild` | 强制按当前分镜重建（覆盖前备份），复用或启动 sidecar | 200 `{previs, build}` | 503 `{error, previs}` |
| `POST /api/episodes/{id}/previs/stop` | 停止该集分镜白模 sidecar（保留工程文件） | 200 `{previs}` | — |

原文世界白模：

| 方法与路径 | 作用 | 成功 | 不可用时 |
| --- | --- | --- | --- |
| `POST /api/episodes/{id}/previs/world` | 按章节原文生成/同步原文世界工程（默认不覆盖同源工程）并启动/复用原文世界 sidecar；body 可带 `{force}` | 201 `{previs, build}` | 无原文/无引擎 503 `{error, previs}`，未知剧集 404 |
| `POST /api/episodes/{id}/previs/world/rebuild` | 强制按最新原文重建（覆盖前备份），复用或启动原文世界 sidecar | 200 `{previs, build}` | 503 `{error, previs}` |
| `POST /api/episodes/{id}/previs/world/stop` | 只停止原文世界 sidecar（保留 `world/` 工程文件） | 200 `{previs}` | — |
| `GET /api/episodes/{id}/previs/world/video` | 读取原文世界白模视频状态（`status: none/running/succeeded/failed/cancelled`、`progress{phase,done,total,percent}`、时长/分辨率/帧数/场景数/大小、`url`、`error`） | 200 `{video}` | 未知剧集 404 |
| `POST /api/episodes/{id}/previs/world/video` | 启动本机后台白模视频任务；body 可带 `{captions=true, maxSeconds=0, timeout=1800}`（`maxSeconds` 0–600）。重复请求复用运行中任务 | 202 `{video, started:true}`；已有任务 200 `{video, started:false}` | 无原文/参数非法 400，未知剧集 404 |
| `POST /api/episodes/{id}/previs/world/video/stop` | 取消该集正在运行的白模视频任务（保留上一版成片） | 200 `{video}` | 未知剧集 404 |

单镜白模控制（写入 `scene.previs`，修改后对应原文世界工程变 `stale`）：

| 方法与路径 | 作用 | 成功 | 不可用时 |
| --- | --- | --- | --- |
| `GET /api/episodes/{id}/scenes/{sceneId}/previs` | 读取该镜白模控制覆盖与 `hasOverride` | 200 `{episodeId, sceneId, previs, hasOverride}` | 未知剧集/分镜 404 |
| `PUT/POST /api/episodes/{id}/scenes/{sceneId}/previs` | 校验并保存该镜覆盖；body 可为覆盖对象或 `{previs: ...}`；空对象清除 | 200 `{episode, sceneId, previs, hasOverride}` | 校验失败 400 `{error}`，未知剧集/分镜 404 |
| `DELETE /api/episodes/{id}/scenes/{sceneId}/previs` | 清除该镜白模控制覆盖 | 200 `{episode, sceneId, previs:{}, hasOverride:false}` | 未知剧集/分镜 404 |

白模媒体文件：

- `GET/HEAD /previs-media/<slug>/video.mp4`：读取该集 `vault/previs/<slug>/world/video.mp4`，
  支持 `Range`（206/416）、`Content-Type: video/mp4`、`Accept-Ranges: bytes`；
  `<slug>` 只允许 `[A-Za-z0-9._-]{1,80}`（不含 `.`/`..`），文件名只能是 `video.mp4`，
  其它路径一律 404，非 GET/HEAD 405。

`build` 字段：`{written, skipped, reason(created|rebuilt|unchanged), digest, backup}`。
`previs.stage`：分镜白模舞台 `{running, url, port, pid}`；`previs.world.stage`：原文世界
舞台（同结构），原文世界的构建结果在 `previs.world.build` 与响应顶层 `build` 都有一份。
`previs.world` 还包含 `available / status / stale / plannedSceneCount /
plannedTotalSeconds / sceneCount / totalSeconds / scenes / world / warnings / backups /
latestBackup / outputDir`。返回的 `previs` 与 GET 同构。

页面 CSP 在 `_security_headers` 中加入了 `frame-src http://127.0.0.1:*`，只允许嵌入
本机回环端口的 3D 舞台，不放开外部 iframe。

## 分镜 → 白模的适配规则（`darkroom/previs.py`）

所有规则是确定性的（不调模型、不花钱），同一份分镜得到同一份 `sourceDigest`。

### 元素

- **人偶（mannequin）**：只为选中镜头里实际出场的角色注册；有 `characterId` 时
  `identitySource="workshop"`，否则 `"temporary"`。身高取 `heightM`（默认 1.68m），
  颜色按角色 ID 稳定哈希。1 人居中，2/3 人对称站位，更多人物使用固定安全槽位并溢出排布。
- **场景锚点**：取自镜头契约的 `location.anchors`（最多 8 个），按名称分类到
  门 / 窗 / 柜台 / 桌 / 墙 / 通用物体，放到固定舞台槽位（`ENV_SLOTS`）。没有锚点但
  有地点名时，补一面该地点的默认背景墙并在 `meta.warnings` 提示；两者都没有则只有人物与道具。
- **道具**：契约道具 + `scene.propAssetIds` 映射到的道具名，放到 `PROP_SLOTS` 或溢出槽位。

### 机位、景别与焦距

- `contract.cameraAngle` → 相机位置与目标高度：平视 / 俯拍 / 仰拍 / 顶拍 / 侧面 /
  过肩 / 背面 / 主观视角，各有安全机位；无人物时目标点后移并保持 ≥2.6m 距离。
- `contract.shotSize` → `shotScale` 与目标高度：大远景/远景/全景/中全景/中景/中近景/
  近景/特写 → `extreme-wide / wide / full / medium-full / medium / medium-close /
  close-up / extreme-close-up`。
- `contract.focalLengthMm` + 画幅 → 垂直 FOV（36mm 等效传感器高度，clamp 8°–110°）。
- 运镜映射：

  | 镜头契约 `cameraMove` | Kunpeng `cameraMove` |
  | --- | --- |
  | `fixed` | `static` |
  | `push_in` | `push` |
  | `pull_out` | `pull` |
  | `pan_left` | `pan-left` |
  | `pan_right` | `pan-right` |
  | `tilt_up` | `tilt-up` |
  | `tilt_down` | `tilt-down` |
  | `track` | `tracking` |
  | `handheld` | `handheld` |

  每种运镜生成起止/中间相机关键帧与 `cameraEnd`（静态两帧重合；手持四帧轻微晃动），
  相机高度始终 ≥0.3m，目标点高度 ≥0.2m。

### 动作

- 从契约 `action.main` + 镜头标题 + 动作文本做关键词匹配（取文本中最早命中的规则）：
  推门/开门 → `open-door`；接过/接住 → `receive`；递给/交给 → `hand-over`；
  走进/走向/离开 → `walk`；抬头 → `look-up`；低头/俯身 → `look-down`；
  回头/回望 → `look-back`；看向/凝视 → `look-at`；无命中时，有对白且有演员 →
  `speak`，否则有演员 → `idle-breathe`。
- 仅给该镜第一位出场人物生成一个动作片段；移动类动作带从/到路径（默认从镜头左前方
  进入站位，离开/走出等文本改为离开站位），时长按镜头时长裁剪。舞台里还可以继续用
  Kunpeng 的动作库调整。

### 时间线

- 每个选中镜头对应一个 Kunpeng shot：`startSec` 顺序累加，`durationSec` 取
  `scene.duration → contract.durationSec → 3.0`（缺失或 <0.25s 会给 warning 并修正），
  shot id 默认沿用 scene id（非法/冲突时生成 `shot-NN`），景别/焦段/原运镜/动作/警告
  写进 `meta.scenes` 便于溯源。

### 落盘前校验

`validate_project` 在 Python 侧先做一轮与 Kunpeng `inspectDirectorPlan` 同口径的检查：
重复元素 id、未知元素类型/动作/运镜、人偶必需字段、镜头时长、相机入地、FOV 范围、
动作元素缺失/越界/速度过快/移动过短、关键帧越界、相机与可见元素距离 <0.65m（碰撞）、
可见元素两两水平距离 <0.42m（重叠）。不通过直接拒绝写入（`ValueError`）；通过后舞台
的 `/api/project` 还会返回上游自己的 `health.project_issues / plan_issues`。

## 原文 → 世界白模的推断规则（`darkroom/previs_world.py`）

确定性规则，不调模型；同一份原文 + 结构化资料得到同一份 `sourceDigest`。

### 输入与可用性

- 原文来源：`EpisodeService.chapter_text(episode_id)`（优先 `vault/chapters/<集>.md`，
  回退剧集 JSON 的 `chapter` 字段），并拼上剧集元数据；若原文为空但剧集已有节拍
  （`beats`），也视为可用。
- 章节标题：从原文首行 `第N章 …` 提取（`chapterTitle`），没有则用剧集标题。
- 若剧集已有 `characters / locations / props / beats` 结构化信息，会与原文一起参与；
  **只有纯原文时也能完整推断**。

### 场景区域（zones）

- 关键词识别五类区域：`market`（集市/市场/摊位/面包摊/摊贩）、`street`（长街/主街/大街/
  街道/街头/石板路/道路）、`association`（魔女协会/协会塔/高塔）、`industrial`
  （工业园/炼金高炉/抽取塔/地脉/高炉）、`generic`（房间/屋内/酒馆/旅店/森林等室内外通用）。
- 每个区域只建一次（多镜共用），各有固定白模布局：集市（摊位、遮阳棚、麻袋、货箱、
  招牌、驮兽、门柱与人群）、长街（两侧房屋、路灯、报摊、立柱）、协会（高塔、广场、
  门廊）、工业园（厂房、高炉、管道、烟囱等）、通用（背景墙/广场）。
- 区域优先级只影响展示次序；**文本分类按关键词在段落中最早出现的位置判定**，
  避免“长街尽头是魔女协会”被误判为长街。

### 节拍与镜头模板

- 无结构化节拍时，把原文按空行/小节切段；短段合并，**相邻段落区域不同就提前拆拍**；
  超过约 260 字的长段按句切；纯原文切块超过 5 块时再等分合并到最多 5 拍（结构化节拍
  不受此限）。每拍推断区域、出场人物、
  道具与时长权重，并根据区域/角色/道具套用镜头模板：
  集市首拍（含摊主）→ `establish / dialogue / leave`；长街尾拍 → `approach / final`；
  步行机+面板 → `mech / panel`；报纸+报童 → `news / walk`；其余长街 → `roam [walk]`；
  集市 → `establish [dialogue]`；协会 → `wide_assoc / medium_assoc`；
  工业园 → `wide_ind / medium_ind`；通用 → `wide_generic / medium_generic`。
- 时长按模板权重把 `targetSeconds`（默认 `targetSeconds` 或 10 秒 × 拍数）分到每个
  镜头，每镜 ≥0.25 秒；目标时长不足以容纳全部镜头时会自动延长并给出 warning，
  总时长与目标误差在 0.01 秒内。

### 角色、道具与路人

- **角色**：优先从剧集 `characters` 与节拍 `characters` 收集，否则从原文匹配常见姓名/
  身份词（摊主→`vendor`、报童→`newsboy`、妇人/老妇、少女/主角→`lead` 等）；最多
  4 人，主角/配角/摊主/报童用不同颜色人偶，身高按身份推断。
- **道具**：优先剧集/节拍 `props`，否则从原文关键词提取（黑面包、铜鹿/铜币、显示面板、
  报纸、魔导步行机等），按类型映射白模形状（箱体/墙片/圆柱）并摆到对应区域：
  集市摊板上的面包与铜鹿、长街上的面板/报纸/步行机。
- **路人**：按启用的场景区域从固定模板里挑路人（集市 2 条道、长街左右两道、通用广场
  两条步道；没有匹配路线时可为 0 名，demo 集市+长街共 8 名），每人有名字、路线标签、
  行走速度（0.65–1.25 m/s）与初始相位，生成 `mannequin` 元素。每个镜头给所有路人生成
  `walk` 动作（从/到沿各自路线计算，超出镜头时长按速度裁剪），并把当前路人都加入
  可见集合；动作时间不重叠、速度 ≤6 m/s。

### 分镜契约优先控制（`animatic.selected_scenes`）

当剧集已有「05 分镜」的选中场景（`animatic.selectedScenes`，跳过未选中与回收站场景），
原文世界白模按分镜场景而不是原文拍模板生成镜头：

- **场景与顺序**：按选中分镜的场景顺序建镜头，`sourceSceneId` 记录来源；场景数、
  时长与起止时间以分镜为准（缺 `durationSec`/契约时回退推断并给 warning）。
- **镜头契约**：通过 `contract_of` 读取 `scene.contract`（写进 `meta` 的
  `contractSource: explicit|inferred`），消费时长、台词（`dialogue`/`action.main` 进入
  字幕）、动作关键词（指向/抬手/争执/走向/接过/递出等映射到 Kunpeng 动作）、景别
  （`shotSize` → `shotScale`）、角度、焦段、运镜（`cameraMove` → 引擎 `push/tracking/
  tilt-up/orbit` 等）、角色可见性（`characters/cast` 过滤）、道具与地点。
- **角色与主演**：仍由原文/剧集角色表解析成 `cast-*` 元素，分镜里点名的角色可见，
  未点名的隐藏；主演的 `primaryElementId` 始终是主角，分镜动作覆盖时同时移除其他
  角色不匹配的 `receive/hand-over` 模板动作。
- **digest 与过期**：分镜 spec 纳入 `sourceDigest`，场景改动、增删或切换选中都会让
  已生成工程变 `stale`；隐藏/删除（回收站）的场景不参与、也不影响 digest。
- **回退**：没有 `animatic.selectedScenes` 时，完全按下一节的原文语义推断。

### 白模控制覆盖（`scene.previs`）

每个分镜可以带一个可选的 `previs` 对象（由「06 预演 → 白模控制」编辑，或经
`PUT/POST /api/episodes/{id}/scenes/{sceneId}/previs` 保存）。优先级：
**`scene.previs` > 「05 分镜」镜头契约 > 原文推断**。保存前严格校验（未知字段、
类型或范围错误都会拒绝且不改动已存数据），读取时若发现手工改坏的数据会忽略该镜
覆盖并在 `meta.warnings` 中写明「白模控制已忽略」。

```json
{
  "blocking": {
    "莉娜": {"start": [2.0, -4.0], "end": [4.0, -6.0], "facing": [0.0, -1.0]}
  },
  "camera": {
    "position": [1.0, 2.0, -1.0],
    "target": [0.0, 1.4, 0.0],
    "endPosition": [1.5, 2.2, -2.0],
    "endTarget": [0.0, 1.4, 0.0],
    "fov": 40,
    "focalLengthMm": 50,
    "cameraMove": "pull_out",
    "shotSize": "特写",
    "cameraAngle": "low_angle"
  },
  "actions": [
    {"actor": "莉娜", "action": "receive", "startSec": 0.3, "durationSec": 1.0},
    {"actor": "莉娜", "action": "walk", "startSec": 1.5, "durationSec": 2.0, "from": [2.0, -4.0], "to": [4.0, -6.0]}
  ],
  "props": {
    "黑面包": {"visible": false, "position": [1.0, 1.2, 2.0], "rotationY": 45}
  },
  "passers": {"visible": true, "count": 4, "speedScale": 1.0}
}
```

字段与作用：

- `blocking`：`{角色名: {start?: [x,z], end?: [x,z], facing?: [x,z]}}`（x/z 范围 ±200）。
  `start` 设为镜头起点站位，`facing`（缺省时用 `end`）为朝向目标点；`end` 与起点不同且
  该角色没有显式移动动作时，自动追加整镜 `walk`（距离不足 0.15m 不追加，速度按引擎上限
  裁剪）。走位点名的角色会强制在本镜可见。
- `camera`：起止机位/目标 `position/target/endPosition/endTarget`（`[x,y,z]`，y 0.2–60）、
  `fov`（10–120）、`focalLengthMm`（8–300，优先于 FOV）、`cameraMove`
  （`fixed/push_in/pull_out/pan_left/pan_right/tilt_up/tilt_down/track/handheld`）、
  `shotSize`（大远景/远景/全景/中全景/中景/中近景/近景/特写）、`cameraAngle`
  （`eye_level/high_angle/low_angle/over_shoulder/pov/side/back/top_down`）。提供
  `camera` 后用两帧 `source:"previs"` 关键帧（0 秒与镜头结束）替换原机位；未填的起止
  点沿用原机位首帧，未填 `cameraMove` 时起止一致为 `fixed/static`，否则为 `track/tracking`。
- `actions`：显式动作数组（最多 24 条），每条 `actor + action` 必填，可选
  `startSec`（0–600）、`durationSec`（0.05–600）、`from/to`（`[x,z]`）。会先移除这些
  角色原有的模板 / 分镜契约动作，再按顺序追加；移动类动作自动补路径偏移。未知角色被忽略。
- `props`：`{道具名: {visible?, position?: [x,y,z], rotationY?}}`（y 0–30，朝向 -720–720）。
  `visible` 覆盖该镜道具显隐，`position/rotationY` 覆盖摆放；步行机（mech）被显式摆放后
  不再走模板自动位移动画。
- `passers`：`visible`（`false` 隐藏本镜所有路人）、`count`（0–24 整数，截取启用路人列表
  前 N 名）、`speedScale`（0.1–3.0，缩放行走速度）。被隐藏的路人元素状态保持不可见。
- 被覆盖的分镜会在 `meta.scenes[]` 标记 `previsControlled: true`、`previsFields` 与完整
  `previs`，镜头 `notes` 追加「白模控制覆盖」，并在 `plan.summary` / `meta.previsOverrideCount` /
  `world.previsOverrideCount` 统计覆盖镜数；覆盖内容进入 `sourceDigest`，改动会让已生成
  工程变 `stale`，重建时同样先备份。未选中的、回收站分镜的 `previs` 不参与构建和 digest。

### 原文推断的机位与动作

- 每个镜头模板给出起止/中间机位与目标点（推镜、跟拍、上摇、环绕、右摇等），生成
  2–4 个 `cameraKeyframes` 与 `cameraEnd`；相机高度 ≥0.3m、与可见元素距离 ≥0.65m、
  相邻镜头避免轴线翻转（`plan_issues` 为空）。
- 部分镜头还会给主角/摊主/报童/步行机加 `speak / receive / hand-over / read / walk /
  look-at` 等动作（同一元素动作时间不重叠），并控制道具在各镜的可见状态（如面板只在
  召唤镜可见）。`leave` 模板会先播 `receive/hand-over`，再让主演 `walk` 离开，
  不再从 0 秒就离开。
- 原文片段按语义拍对齐字幕（`_split_beat_captions`/`_split_captions`，去掉章节标题行，
  每段最多约 64 字），每镜字幕只取对应拍的内容，写入 `meta.scenes[].caption`，视频
  导出时叠加；首拍不再固定套 `establish/dialogue/leave` 全套动作。
- 路人（`passer-*`）与角色（`cast-*`）是分离的元素集合；`world.lead` 记录主演，
  `world.castRoles` 记录每个角色的身份（`lead/vendor/newsboy/...`），每一镜的
  `primaryElementId` 都指向主演。

## 引擎与许可证

- 内置目录：`vendor/kunpeng-director/`，来源 commit
  `1c629c943f533271ba64a9c13437b23ab65ce6c9`，原样复制 `dist/mcp-server.js` 与
  `dist/web/`，未改上游源码。
- 许可证：上游 MIT（`vendor/kunpeng-director/LICENSE`，Copyright (c) 2026 Qiaopengfei）。
- 第三方依赖：`THIRD_PARTY_NOTICES.md` 列出打包进预构建产物的 MCP SDK、zod、ajv、
  React、three.js、lucide-react 等版本与许可证，全文在 `vendor/kunpeng-director/licenses/`。
- 打包：三份 PyInstaller spec 会把整个 `vendor/kunpeng-director/` 放进应用资源目录
  `vendor/kunpeng-director/`（`_internal` 内），运行时通过 `config.project_root` 定位；
  仍要求用户机器安装 Node.js 20+（不随包分发 Node 二进制）。
- 启动命令：`KUNPENG_DIRECTOR_HOME=<vault/previs/<id>[/world]> node <...>/mcp-server.js --http <随机回环端口>`，
  stdin 关闭、日志写入对应目录的 `stage.log`，就绪探测 `GET /api/health`（15 秒超时）。

## 测试

```bash
# 需要带 Pillow 的 Python（项目其他测试同样依赖 Pillow）
/opt/homebrew/bin/python3.14 -m unittest tests.test_previs tests.test_previs_world tests.test_previs_video -v

# 可选：真实舞台 + Playwright 浏览器导出 0.5 秒小样（需 Node 20+、Chrome、Playwright）
BANZHUAN_TEST_BROWSER_EXPORT=1 /opt/homebrew/bin/python3.14 -m unittest tests.test_previs_video.BrowserExportIntegrationTests -v
```

`tests/test_previs.py` 覆盖：

- 黄金集适配输出（元素/机位/FOV/景别/运镜/动作/关键帧/摘要/digest 稳定性）；
- 显式契约覆盖、未选中/回收站过滤、空镜头与 warning/默认背景墙、多人多道具布局；
- Python 侧结构校验（重复 id、非法运镜、相机入地、动作越界/缺失、碰撞、重叠）；
- 写入生命周期（同源跳过保护舞台改动、分镜变化重建并备份、force 备份、仅保留 10 份、
  损坏/缺失文件状态）；
- Node/引擎探测（版本 <20、缺失 Node、缺失引擎、真实 `default_engine_path` 存在）；
- mock sidecar 生命周期（启动参数与环境变量、复用、停止、重启、提前退出/超时清理）；
- HTTP 集成（真实临时 vault + 假 Key + `BANZHUAN_JOB_WORKER=0`）：GET 状态、404、
  首页 CSP `frame-src`、真实 Node 可用时 POST/复用/强制重建备份/停止、舞台
  `/api/health` 与 `/api/project` 无 issues（无 Node 20+ 时条件跳过真实 sidecar 一段）。

`tests/test_previs_world.py` 覆盖：

- 黄金 demo 原文推断：10 镜/60 秒/4 区域/58 元素、`validate_project == []`、镜头模板标题、
  路人 walk 动作与路线、多关键帧机位、角色/道具可见性、确定性 digest；
- 语义字幕与动作对齐：首拍字幕/动作、`receive → walk` 离场时序、主演/角色分工；
- 分镜契约优先控制：时长/字幕/动作/景别/角度/焦段/运镜/角色可见性/道具、未选与
  回收站过滤、digest 变化与 stale、缺契约/时长回退推断；
- 白模控制覆盖 `scene.previs`：严格校验/舍入与非法输入拒绝、五类覆盖优先于镜头契约
  （走位/自动 walk、机位关键帧与焦段优先、动作替换、道具显隐位置朝向、路人显隐数量）、
  非法已存覆盖忽略并 warning、覆盖进入 digest 与 stale/备份、未选/回收站隔离、
  服务层 roundtrip/清除/不变式、HTTP GET/PUT/POST/DELETE 与 400/404、前端编辑器标记；
- 纯原文（无结构化字段）推断：3 拍/7 镜/24 秒覆盖集市/长街/协会，角色/道具/新闻镜头；
- 原文缺失 unavailable、字幕清洗与折行；
- `world_state` 生命周期（none → created → unchanged → rebuilt+备份 → stale → 改写）、
  损坏/缺文件 stale、备份计数；
- `PrevisService` 原文世界独立目录/独立 stage key/复用进程/强制重建/只停对应舞台/
  `stop_all` 清理所有 key/章节原文回退；
- HTTP 集成（真实临时 vault）：GET 含 world 状态、POST 201、再次 skipped、rebuild 备份、
  stop、真实 Node 可用时舞台 `/api/project` 10 镜 58 元素且 `project_issues`/
  `plan_issues` 为空（无 Node 20+ 时条件跳过）；
- 前端标记（入口 id、函数名、接口路径）。

`tests/test_previs_video.py` 覆盖：

- 字幕折行/导出范围解析/镜头时间定位/帧排序与 PNG 头读取/字体与浏览器查找/总时长；
- 模拟舞台 `/api/render/jobs` 协议（创建任务、逐帧 PNG、完成、删除、预览限帧 409、
  非法 JSON/帧号/非 PNG/未知任务）；
- Pillow 叠加层（标题/角标/字幕位置、按镜头切换、进度回调、角标主演/路人文案、缺字体/
  缺 scenes/坏帧/缺 Pillow 的错误与 warning）；
- ffmpeg 命令与 Swift AVFoundation 回退（命令构造、Swift 二进制缓存、失败/缺编码器/
  输出非法 MP4 报错）；
- CLI 参数与输出、进度节流、`render_video` 编排（预览限帧、无字幕、stage_url、
  workdir/keep_frames 清理、错误路径停止舞台与清理临时目录）；
- `WorldVideoService`：成功落盘/URL/sizeBytes/去重、进度权重与持久化、失败/取消/
  上一版保留、残留 running 与缺失成片恢复、参数校验、`stop_all`；
- 08 视频路由与 HTTP/媒体集成（真实临时 vault + 假 Key + `BANZHUAN_JOB_WORKER=0`）：
  GET/POST/stop、启动参数校验、持久化 succeeded 状态、`/previs-media` Range/HEAD/
  路径穿越与 405、前端标记与 API 文档同步；
- 真实舞台 + 浏览器导出仅在设置 `BANZHUAN_TEST_BROWSER_EXPORT=1` 时运行（默认跳过）。

测试不调用外网、不依赖 ffmpeg、不向真实 vault 写入；白模/导出测试需要带 Pillow 的
Python，真实 sidecar 与浏览器集成段在对应依赖缺失时自动跳过。
