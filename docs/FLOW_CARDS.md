# 漫剧流水线 · 流程桌面

> 2026-11-28 起：工作台从「四个阶段标签页」改成流程卡桌面（16:9 磁贴 + 可拖动/吸附的浮动窗口）；
> 2026-12-24 加入「06 预演」后共十张卡，主线六张：`原文 → 节拍 → 分镜 → 预演 → 视频 → 成片`。
> 2026-12-25 起 06 预演卡同时提供 2.5D Animatic 与 3D 白模片场（Kunpeng Director sidecar）。
> 目标一直是一个：**每一步的产物都能单独摊开看、就地改、单独重跑**，不用在阶段之间来回跳着找。

---

## 1. 桌面长什么样

右侧工作台是一块**桌面**（`.flow-desktop`），规则如下：

- **十张卡 = 十个 16:9 圆角磁贴**，顺序固定，编号即工序顺序。
- 默认排布是 **6 列网格**（`.flow-tiles-inner`），槽位存在 `localStorage` 的 `flowTileSlots.v3`：
  - 第 1 行支线：`导演 02`(1,2)、`角色 03`(1,3)、`世界 04`(1,4)
  - 第 2 行主线：`原文 00`(2,1)、`拆节拍 01`(2,2)、`分镜 05`(2,3)、`预演 06`(2,4)、`视频 08`(2,5)、`成片 09`(2,6)
  - 第 3 行支线：`声音 07`(3,3)
- 磁贴之间画**单向箭头**：主线实线 `原文 → 拆节拍 → 分镜 → 预演 → 视频 → 成片`；支线虚线
  `拆节拍 → 导演`、`分镜 → 角色/世界/声音`，以及 `声音 → 视频` 箭头；非主线区域的连线自动变淡。
  箭头由 JS 在布局后按实际坐标画在 SVG 上（`drawFlowLinks`），窗口缩放会重算。
- 磁贴面上：编号、状态灯、名称、一行说明、这一步的产物数量；右上角是状态，左上角浮一个「下一步」小标签。
- **点磁贴 → 放大成独立浮动窗口**（`.flow-window`）。产物 DOM 是搬进窗口的，不是复制的，所以窗口里改的就是原来那份。
- 窗口可以**拖动**、**贴边吸附**、**全屏**、**收起**；关掉后产物 DOM 搬回磁贴，不丢数据。
- 窗口可以**同时开多个**（比如一边看节拍一边看分镜）。
- 磁贴本身**不放产物内容**，只做入口和状态：所以桌面永远清爽，不会被 17 个镜头卡撑爆。

### 磁贴（16:9）

| 卡 | 编号 | 产物 | 窗口里能做什么 |
|---|---|---|---|
| 原文 | `00` | 已保存章节正文（`episode.chapter`）、分段范围 | 看预览、查看全文 |
| 拆节拍 | `01` | 节拍表 `beats` | 自动叙事+拆镜、叙事重构、补原文段落、按画风重做、按节拍切集、逐拍编辑/重拆 |
| 导演计划 | `02` | 每拍 `beat.director` | 生成缺失的、**逐拍重做**、**手改**（含 coverage 逐行编辑）、跳到该拍镜头 |
| 角色资产 | `03` | `cast` + 定妆参考图 | 手动加角色、准备/重做参考图、进人物卡 |
| 世界资产 | `04` | `locations` / `props` + 空镜 | 出场景图、编辑场景卡与道具卡 |
| 分镜 | `05` | `scenes`：镜头语言、提示词、剧本、关键帧、成片条、对白 | 拆镜头、逐页改、勾选、排序、拖回收站、重拆 |
| 预演 | `06` | Animatic：`vault/animatic/<episodeId>/`：`cards/*.png`、`preview.html` / `preview.mp4`、`audio.wav`、`timeline.otio` / `.fcpxml` / `.edl`、`shotlist.csv`、`animatic.json`；3D 白模：`vault/previs/<episodeId>/`：`project.json`、`meta.json`、`stage.log`、`backups/` | Animatic：生成/重新生成零成本预演（2.5D 运镜/转场 + 音轨）、内嵌播放或另开预览、确认/撤销确认、勾选单集「付费生成前要求确认预演」、逐镜手调时长/运镜/转场、批注增删、审看通过/要求修改、重新导出 NLE/镜头表；3D 白模：生成/打开 3D 舞台（内嵌 iframe 或新窗口）、重建并同步（覆盖前备份）、停止 sidecar |
| 声音 | `07` | 每镜台词时长 / TTS 预演 | 配音与声音预演 |
| 视频 | `08` | 每镜生成状态、成片条、错误 | 生成待生成、单条重试/重生、切主成片、刷新状态、点开预览 |
| 成片 | `09` | `final.mp4`、质量摘要 | 质量门禁/成本、合成、下载 |

---

## 2. 磁贴上只有三样东西：数量、状态灯、下一步

- **数量**：`4 拍`、`4/4`、`1/2`、`9 镜`、`0/9`、`约 45 秒` 这类。
- **状态灯**：待开始 / 待补 / 就绪 / 生成中 / 失败（灰 / 金 / 绿 / 橙 / 红）。口径见 `renderFlowCards`。
- **「下一步」小标签**：`filmFlowFrontier` 按 原文 → 节拍 → 导演 → 角色 → 分镜 → 预演 → 视频 → 成片 找第一个没过的门槛；世界资产不参与判定（很多项目本来就没有独立场景卡）。
  - 有分镜后先看预演：本集强制确认（单集 `requireAnimaticConfirm` 或全局设置，或还没拉到状态但单集标记为真）且预演未确认时，「下一步」停在 `预演`；
  - 未强制时，若已有与当前分镜一致的预演（`ready`）或已过期（`stale`），且还没有任何视频成功、也没有视频任务在跑，也会先指向 `预演` 提示确认/重做；已有视频或任务在跑则不打扰。
- **预演卡（06）**：摘要显示状态（待预演/待确认/已确认/分镜已变）、镜数、总时长、产出路径 `outputDir`、回退原因与警告；分镜改动后状态变 `stale` 时隐藏旧预览，需重新生成。卡片内按钮：
  - 「生成预演（零成本）↗」/「重新生成预演（零成本）↗」→ `POST /api/episodes/{id}/animatic`（有未保存分镜改动会先保存）；
  - 「确认预演」→ `POST /api/episodes/{id}/animatic/confirm`（带当前 `digest`）；
  - 「撤销确认」→ `DELETE /api/episodes/{id}/animatic/confirm`；
  - 「付费生成前要求确认本集预演」勾选框 → `PUT /api/episodes/{id}` `{requireAnimaticConfirm}`；
  - 预览区：有 `preview.mp4` 时内嵌 `<video>`，否则嵌入 `preview.html` iframe；另有新窗口打开 HTML/视频的链接（带 `?v=<digest>` 防缓存）。
  - 时间线区：逐镜编辑预演时长（0.1–600s）、2.5D 运镜（推近/拉远/左右摇/上下摇）与转场（硬切/淡入/叠化）；保存到 `episode.animaticEdits`，改后旧预演/确认变 `stale`，需重新生成。
  - 批注审看区：选择镜头/整集与时间点添加批注，逐条删除；填写审看说明后点「要求修改」或「审看通过」，结论绑定当前 digest，预演过期后显示「已过期」。
  - 导出区：列出 MP4 / HTML / 音轨 / OTIO / FCPXML / EDL / 镜头表 CSV 链接；「重新导出时间线」会重写导出文件（`stale` 时前端与服务端均拒绝）。
  - 付费闸门：开启后，关键帧/视频/分段视频生成与自动化 `keyframes`/`video` 阶段会在建任务前被 400 拦住。详见 [ANIMATIC.md](ANIMATIC.md)。
  - **3D 白模片场区**：摘要显示工程状态（`none/ready/stale/empty`）、计划/已存镜数与秒数、引擎 Kunpeng Director 与 Node 版本（不可用时显示原因）、舞台地址、工程目录、备份数/最近备份与适配警告；按钮：
    - 「生成 / 打开 3D 舞台 ↗」（就绪时「打开 3D 舞台 ↗」，过期时「按新分镜更新并打开 3D 舞台 ↗」）→ `POST /api/episodes/{id}/previs`；有未保存分镜先保存；同源工程不覆盖；启动或复用 sidecar 后内嵌 iframe（`http://127.0.0.1:<随机端口>/`，带 digest 防缓存）；运行中可「新窗口打开 ↗」；
    - 「重建并同步 ↻」→ `POST /api/episodes/{id}/previs/rebuild`（强制覆盖，旧 `project.json`/`meta.json` 自动备份到 `backups/`，保留最近 10 份）；
    - 「停止 3D 舞台」→ `POST /api/episodes/{id}/previs/stop`（工程文件保留）。
    - 引擎不可用（缺 Node.js 20+ 或内置引擎缺失）时按钮禁用并显示原因；无分镜隐藏。详见 [PREVIS.md](PREVIS.md)。

打开旧项目时，会自动把「下一步」那张卡展开成窗口，省一次点击；换项目或保存分镜后会同步刷新预演状态（含 3D 白模工程状态）。

---

## 3. 窗口与吸附

### 打开 / 关闭

- 点磁贴：新建窗口，产物 DOM 搬进 `.flow-window-body`，磁贴加 `.is-open`（描红 + 显示「已展开」）。
- 已经开着：只把窗口提到最前，不再新建。
- `×` 或 `Esc`（关最上层那个）：产物 DOM 搬回磁贴。
- 换项目：所有窗口先关掉，再打开新项目的「下一步」。

### 拖动与吸附

- 按住**标题栏**拖：窗口跟手，松手落在哪里就是哪里。
- 拖到**桌面右侧**时，按纵坐标分区显示吸附预览和顶部小标签：
  - 上 1/3 → **右上**（四分之一）
  - 中 1/3 → **右半屏**
  - 下 1/3 → **右下**（四分之一）
- 左侧同样有 左上 / 左半屏 / 左下；拖到顶部中间是**全屏**。
- 标题栏右侧固定按钮：`右半` `右上` `右下` `⛶`（全屏/还原）`×`。
- 拖动一个已经吸附的窗口时，会先还原成普通窗口尺寸再跟手（Windows 同款行为）。
- 桌面尺寸变化时，吸附中的窗口跟着重算，浮窗只做边界收拢。

---

## 4. 重试的语义（和上一版一致）

| 动作 | 影响范围 | 调模型 | 旧产物 |
|---|---|---|---|
| 重做节拍 | 整章节拍 | 文本 | 覆盖节拍；镜头需再拆 |
| 重做某一拍导演计划 | 单拍 `director` | 文本 | 覆盖该拍 director；镜头保留（仍是旧 coverage 拆的） |
| 手改导演计划 | 单拍 `director` 可读字段 | 不调 | 打 `humanEdited`，模型标记保留 |
| 重拆某一拍 | 该拍镜头 | 文本 | 旧镜头与成片进回收站，可还原 |
| 重做角色参考图 | 单角色当前画风 | 图片 | 旧画风图保留 |
| 重试/重生一场视频 | 单镜 | 视频 | 重生会替换该镜主成片，旧片进回收站 |
| 生成/重新生成预演 | 整集 | 不调（本地 Pillow/ffmpeg/Python） | 重建 `vault/animatic/<episodeId>/`（含音轨与四种导出）；分镜或时间线改动后旧预演变 `stale`，需重新生成并确认 |
| 手调时间线 | 单镜 | 不调 | 写 `episode.animaticEdits`；进入 digest，旧预演/确认/审看变 `stale`/过期 |
| 批注/审看 | 单集/单镜 | 不调 | 写 `episode.animaticComments` / `episode.animaticReview`（审看绑定 digest） |
| 重新导出时间线 | 整集 | 不调 | 重写 OTIO/FCPXML/EDL/CSV；`stale` 时拒绝 |
| 确认/撤销预演 | 整集 | 不调 | 写/删 `episode.animatic`（绑定 `contentDigest`） |
| 生成/打开 3D 舞台 | 整集选中镜头 | 不调（本地 Node sidecar） | 无工程→创建 `project.json`/`meta.json`；同源且非强制→不覆盖舞台改动；分镜已变→先备份再重建；复用已运行 sidecar |
| 重建并同步 3D 舞台 | 整集选中镜头 | 不调 | 强制按当前分镜重建；旧 `project.json`/`meta.json` 备份到 `backups/<时间戳>/`（最多 10 份） |
| 停止 3D 舞台 | 该集 sidecar | 不调 | 仅结束 Node 进程，`vault/previs/<episodeId>/` 工程与备份保留 |
| 合成漫剧 | 选中且已完成镜头 | 不调（本地 ffmpeg） | 覆盖 `final.mp4` |

服务端对应：`POST /api/episodes/{id}/replan`、`POST .../beats/{i}/direct`（`force` 重做）、`PUT .../beats/{i}`（带 `director` 手改）、`POST .../beats/{i}/breakdown`（`force` 重拆）、`POST .../cast/{i}/prepare`、`GET/POST .../animatic`、`POST/DELETE .../animatic/confirm`、`GET/POST .../previs`、`POST .../previs/rebuild`、`POST .../previs/stop`、`POST .../scenes/generate`、`POST .../compose`。细节见 [API.md](API.md)。

---

## 5. 代码入口

| 位置 | 内容 |
|---|---|
| `web/index.html` | `.flow-desktop` → `.flow-tiles`（10 个 `.flow-tile`，每个含 `.flow-tile-face` + `.flow-tile-body`）+ `.flow-window-layer` + 吸附预览层 |
| `web/assets/modules/film.js` | `FLOW_CARDS` / `FLOW_DEFAULT_SLOTS`（`FLOW_SLOT_KEY="flowTileSlots.v3"`）/ `FLOW_EDGES` / `openFlowWindow` / `closeFlowWindow` / `startFlowWindowDrag` / `applyFlowSnap` / `flowSnapZone` / `drawFlowLinks` / `renderFlowCards` / `filmFlowFrontier`；预演卡 `filmAnimaticInfo` / `renderFilmAnimatic` / `renderFilmAnimaticTimeline` / `renderFilmAnimaticReview` / `syncFilmAnimaticState` / `refreshFilmAnimatic` / `generateFilmAnimatic` / `confirmFilmAnimatic` / `clearFilmAnimaticConfirm` / `setFilmAnimaticRequire` / `saveFilmAnimaticTimeline` / `addFilmAnimaticComment` / `deleteFilmAnimaticComment` / `reviewFilmAnimatic` / `exportFilmAnimatic`；3D 白模 `filmPrevisInfo` / `renderFilmPrevis` / `syncFilmPrevisState` / `refreshFilmPrevis` / `openFilmPrevis` / `stopFilmPrevis`；分镜卡的参考包徽标 `refPackChip`（参考包 ID / 最优等级 / 评审过期标记）；以及各卡产物的 `renderFilm*` |
| `web/assets/modules/store.js` | `state.film.animatic` / `state.film.animaticBusy` / `state.film.previs` / `state.film.previsBusy` |
| `web/assets/modules/events.js` | 预演卡事件绑定：生成/确认/撤销/要求确认、时间线 change 委托、批注增删、审看结论与重新导出；3D 舞台打开/重建/停止（`#film-previs-open` / `#film-previs-rebuild` / `#film-previs-stop`） |
| `web/assets/modules/library.js` | 设置弹窗「付费生成前要求确认预演」`#setting-require-animatic-confirm` |
| `web/assets/modules/voice.js` | `saveFilmStoryboard` 保存分镜后同步刷新 Animatic 与 3D 预演状态；质量门弹窗说明十一道门（含镜头契约与连续性）；`openKeyframeModal` 的首/尾帧参考包面板（槽位/预算/评审摘要、刷新绑定/评审候选/按评审定向重抽按钮、候选评分徽标与改选追溯） |
| `web/assets/styles.css` | 文件末尾「流程桌面 · FLOW DESKTOP」段：`.flow-desktop`、`.flow-tile*`（6 列网格）、`.flow-links`、`.flow-window*`、`.flow-snap-*`；预演卡 `.film-animatic-*` 与 3D 白模区 `.film-previs-*` / `.film-previs-frame`；关键帧参考包面板 `.keyframe-refpack*` / `.kf-grade` / `.kf-problem` |
| `darkroom/animatic.py` | 预演生成、`content_digest`、`state`、`confirmation_record`、`require_confirmed`、`merge_edits`、`plan_audio`、`_build_audio_track`、`comment_record`/`delete_comment`、`review_record`、`export_otio`/`export_fcpxml`/`export_edl`/`export_shotlist_csv`/`write_exports`、2.5D HTML/ffmpeg 渲染 |
| `darkroom/pipeline.py` | `animatic` / `animatic_state` / `confirm_animatic` / `clear_animatic_confirm` / `guard_animatic` / `update_animatic_timeline` / `add_animatic_comment` / `delete_animatic_comment` / `review_animatic` / `export_animatic`、`update` 接受 `requireAnimaticConfirm` |
| `darkroom/routes/drama.py` | `GET/POST /api/episodes/{id}/animatic`、`POST/DELETE .../confirm`、`PUT/POST .../timeline`、`POST .../comments`、`DELETE .../comments/{id}`、`POST .../review`、`POST .../export`；`GET/POST /api/episodes/{id}/previs`、`POST .../previs/rebuild`、`POST .../previs/stop` |
| `darkroom/previs.py` | 3D 白模适配（人偶/锚点/道具/相机关键帧/动作）、`validate_project`、`write_project`（同源保护 + 备份）、`state`、`PrevisService`（Node 20+ 探测、sidecar 启动/复用/停止、健康检查） |
| `darkroom/http_api.py` | `/animatic-media/` 静态预览/音轨/导出分发与最小 CSP（含 `media-src 'self'` 与 `frame-src http://127.0.0.1:*`）；`AppContext.previs` 与 `stop_previs()`；设置键 `requireAnimaticConfirm` |

旧版「卡片列表」用的 `.flow-card` / `.flow-stack` 样式还留在 `styles.css` 里，但已经没有 DOM 用到，可以删。

---

## 6. 已知边界

- 窗口位置/吸附状态**不持久化**：刷新页面后回到「下一步」那张卡先展开。
- 窗口数量不设上限，但每张卡只有**一个**窗口（再点同一张卡是提到最前）。
- 磁贴的 16:9 是硬比例；窗口默认也是 16:9，但可以拖成任意尺寸或吸附成半屏/四分之一。
- 视频卡把全部镜头一次列出、不分页；镜头很多时在窗口里滚动。分页仍只属于分镜卡。
- 预演卡做的是 2.5D 分镜预演（静态卡片 + 推拉摇移/淡入模拟 + 已有台词音轨），不替代真实镜头运动与人工节奏审看；批注/审看只记录意见，不自动触发重生成；付费前确认默认关闭，需要全局设置或单集勾选后才会拦截关键帧/视频生成，不拦本地合成。
- 3D 白模片场是确定性白模走位/机位预演（不是神经世界模型，不直接出片），需要本机 Node.js 20+；只读取选中镜头且不调用付费 API；舞台覆盖重建会备份最近 10 份；舞台内导出 MP4 才需要 ffmpeg，不装 ffmpeg 不影响打开与查看白模；内置引擎许可证与依赖见 `vendor/kunpeng-director/` 与 [PREVIS.md](PREVIS.md)。
- 手改导演计划不会自动重拆镜头；改完要自己点「重拆」。
- 拖动用的是 Pointer Events；触摸屏可用，但小屏上吸附按钮会收起（只保留关闭）。
