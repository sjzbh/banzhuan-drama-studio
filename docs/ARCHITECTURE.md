# 架构（v0.3.0 整改后）

> 流程口径以 [`docs/PIPELINE_CONSOLIDATION.md`](PIPELINE_CONSOLIDATION.md) 为准：
> 生成时长与剪辑时长（`scene.useWindow`）解耦；事件 beat 与语义 beat 两级；关键帧链是主流程正式阶段。

## 1. 目录与职责

```text
server.py
  └─ darkroom/http_api.py        HTTP 传输、静态文件、_handle_api 只做分发
       └─ darkroom/routes/       由 routes/__init__.py 的 ROUTE_TABLE 统一注册
            core.py               health / bootstrap / jobs / settings / taxonomy
            shorts.py             短视频项目
            publish.py            B 站 / 抖音发布通道
            assets.py             提示词、素材、人物卡、LoRA、姿态、图片、任务
            drama.py              漫剧项目、导演/拆镜、场景、配音、预演、合成、门禁
            voice.py              /api/voices*、/api/voice/local-engines*
darkroom/pipeline.py              EpisodeService 组合入口 + 核心存取/公共方法
darkroom/drama/
  common.py                       从旧 pipeline 抽出的常量、提示词与纯函数
  ingest.py                       analyze / replan / split / source scan / triage
  director.py                     direct / critique / audit
  storyboard.py                   breakdown / scriptify / 关键帧 / 首尾帧
  casting.py                      选角、定妆、参考图
  render.py                       场景视频、配音、合成、图形层、换画风
  qa.py                           validate / check / frame_consistency
darkroom/situation.py              局面账本：每场一行（性质→动作幅度），注入导演/拆镜/剧本化/审镜
darkroom/semantic.py               语义 beat（S1）与停顿归属（S2）：挂在事件 beat 下，注入导演/拆镜
darkroom/keyframe_chain.py         关键帧链：共享中间帧、帧距定时与一镜多段（segments 读写/校验/时间）
darkroom/cost.py                   成本账本与单集成本报告：单价/计费秒数、元每可用秒、每分钟成片、返工率
darkroom/golden.py                 离线黄金集回归：固定 fixture → 成本/质量门/身份命中/可用窗口/关键帧/镜头契约指标
darkroom/animatic.py               零成本 Animatic 2.0：分镜卡 + 2.5D ffmpeg/HTML 预览、音轨、时间线手调、批注审看、OTIO/FCPXML/EDL/CSV 导出、contentDigest、确认状态与付费前闸门
darkroom/previs.py                 3D 白模片场（Previs）：分镜/契约 → Kunpeng Director 工程适配、落盘校验、同源保护/备份、Node sidecar 管理
darkroom/shot_contract.py          镜头契约（Shot Contract）+ 连续性账本：推导/规整/生成前校验/生成后漂移/跨镜连续性/提示词锁定块/服务混入
darkroom/reference_pack.py         镜头级参考包（六槽位/指纹/血统/差异）、候选评审（scoring + VLM 复查缓存）、预算账与定向重抽、人工改选追溯
darkroom/vision.py                 视觉复查：VisualAuditor.review_shot（按镜头契约与参考包）、normalize_shot_review / judge_shot_review
darkroom/jobs.py                  JobStore + JobWorker（registry.sqlite / WAL）
darkroom/providers.py             统一请求、错误分类、退避、主备路由
darkroom/routes/manifest.py       自动生成的路由清单（不要手改）
darkroom/mcp_server.py            stdio MCP Server
```

`EpisodeService` 通过混入继承所有阶段方法，调用方仍然只 `from darkroom.pipeline import EpisodeService`；
每个阶段也可以被外部 Agent 通过 MCP 资源/工具间接访问。

## 2. 路由与文档的一致性

- 所有路由都从 `_handle_api` 迁出；新路由只能加到 `darkroom/routes/<domain>.py`。
- `/animatic-media/<episodeId>/...` 由 `http_api.py` 单独分发（不走 JSON API）：
  只允许 `preview.html` / `preview.mp4` / `animatic.json` / `audio.wav` /
  `timeline.(otio|fcpxml|edl)` / `shotlist.csv` / `cards/*.png`，禁止路径穿越；
  `preview.html` 下发最小 CSP（含 `media-src 'self'`），允许同源 iframe 内联播放与音轨。
- `tools/check_api_docs.py` 用 AST 读取路由函数中的 `route` / `method` 约束，
  生成 `darkroom/routes/manifest.py`，并同步 `docs/API.md` 的索引表。
- CI 的 `python tools/check_api_docs.py` 同时校验：
  1. 代码里声明的路由 == manifest；
  2. manifest == `docs/API.md` 的索引表。
  改路由后运行 `python tools/check_api_docs.py --write`，忘了更新文档会直接红。
- `GET /api` 返回的 `API_INDEX` 也直接取自同一份 manifest。

### 2.1 3D 白模片场（Previs）sidecar

- `darkroom/previs.py` 是纯确定性适配器：只读选中镜头，按镜头契约生成
  `vault/previs/<episodeId>/project.json`（人偶/锚点/道具、相机关键帧、动作）与
  `meta.json`（引擎版本、`sourceDigest`、警告、镜头映射）；写入前用 `validate_project`
  按 Kunpeng `inspectDirectorPlan` 同口径校验。
- 同 `sourceDigest`（且 generator/schema 相同）不覆盖已有 `project.json`，保护舞台内改动；
  分镜变动或 `force` 重建前把旧 `project.json`/`meta.json` 备份到 `backups/<时间戳>/`（保留 10 份）。
- `PrevisService`（挂在 `AppContext.previs`）探测 Node.js 20+ 与
  `vendor/kunpeng-director/dist/mcp-server.js`，按需在随机回环端口启动
  `node .../mcp-server.js --http <port>`（`KUNPENG_DIRECTOR_HOME=vault/previs/<episodeId>`），
  轮询 `/api/health` 就绪；同一集复用进程，`stop` 路由与 `server.py` 的
  `finally: context.stop_previs()` 负责清理。sidecar 只绑定 `127.0.0.1`。
- 路由：`GET/POST /api/episodes/{id}/previs`、`POST .../previs/rebuild`、`POST .../previs/stop`；
  `PrevisUnavailable`（缺引擎/Node 版本低/启动失败）返回 503。
- 首页 CSP 增补 `frame-src http://127.0.0.1:*`，只允许 06 预演卡内嵌本机舞台 iframe；
  `vendor/kunpeng-director/` 随包分发并附带 MIT 与第三方依赖许可证，细节见
  [`docs/PREVIS.md`](PREVIS.md)。

## 3. 持久任务队列

`registry.sqlite` 使用 WAL；`jobs` 表包含：

| 列 | 用途 |
| --- | --- |
| `job_id` | 本地稳定 id |
| `kind` | `library_video` / `episode_scene` / `short_video` |
| `idempotency_key` | 防止页面轮询、重启恢复重复入队 |
| `status` | `queued/running/succeeded/failed/cancelled` |
| `provider_task_id` | Seedance 任务号，重启后续接的锚点 |
| `retry_count` / `max_retries` | 错误重试计数与上限 |
| `poll_count` | 未完成任务被查询的次数 |
| `payload` / `result` | 只存本地 ID 和摘要，不存 Key/媒体 |
| `error_code` / `error` | 与 Provider 错误分类同口径 |
| `next_run_at` | 下一次可领取时间（抖动退避/轮询间隔） |

Worker 是 `server.py` 启动的独立线程：

1. 启动时把上次进程遗留的 `running` 改回 `queued`；
2. 扫描 `vault/tasks/*.json`、`vault/episodes/*.json`、`vault/shorts/*.json` 中
   未完成的 Seedance 任务，按幂等键补齐 jobs；
3. 每轮领取 `queued` 且到时间的任务，调用对应服务的刷新/收片逻辑；
4. 未完成就 `defer` 延迟再查；超时/上游 5xx 走带抖动退避；配额、内容审核、鉴权
   直接给出错误码，不再无限重试。

前端不再依赖“页面还在轮询”才能收片：`GET /api/jobs`、`GET /api/jobs/{id}` 可随时
查询；关闭页面或重启后 Worker 自动续接。`BANZHUAN_JOB_WORKER=0` 只用于让 API
测试显式控制轮询时序。

## 4. Provider 错误与主备

`darkroom/errors.py` 定义 `quota_exhausted / content_blocked / timeout /
auth_error / upstream_unavailable / invalid_request / provider_error`，并带
`retryable` 标记。`providers.with_backoff()` 只重试可重试错误：
指数退避 × 随机抖动。设置项：

- `retry_max_attempts`（1–6）
- `retry_base_delay`（秒）
- `text_provider` / `text_fallback_provider`
- `image_provider` / `image_fallback_provider`

Agent Plan 的额度/鉴权失败仍会先回退普通方舟 Key；超时与上游 5xx 在重试耗尽后
也可回退，普通图片/文本通道则通过主备 Router 切换。主备同名会被设置归一化丢弃。

## 5. 前端模块

`web/index.html` 只用 `<script type="module" src="/assets/app.js">`；`app.js` 只是入口：

```text
modules/utils.js       纯工具
modules/store.js       api() + 全局 state/常量
modules/ui.js          toast/modal/bootstrap/chrome
modules/library.js     素材库、人物卡、提示词、设置、分类、素材包
modules/film.js        漫剧流水线、首尾帧/图形层、工作台衔接、06 预演（Animatic + 3D 白模舞台）
modules/voice.js       配音台
modules/events.js      事件绑定
modules/workbench.js   LoRA / 姿态 / 工作台
modules/boot.js        init()
modules/shorts-*.js    短视频台
```

模块依赖由脚本从旧单文件的顶层声明自动生成 import/export；重复的旧顶层函数
（后者覆盖前者）只保留最终生效版本。CI 用
`node --experimental-vm-modules tools/check_frontend_modules.mjs` 链接并求值整张
模块依赖图（无浏览器），再配合 `node --check`。

## 6. MCP

`python -m darkroom.mcp_server --vault <vault>` 用 stdio JSON-RPC 提供：

- 工具：`list_prompts/get_prompt`、`list_characters/get_character`、
  `list_episodes/get_episode`、`analyze_chapter`、`update_episode`、
  `run_quality_gate`、`list_jobs`、`get_vault_summary`；
- 资源：`banzhuan://vault/summary`、`banzhuan://episodes`、`banzhuan://jobs`、
  `banzhuan://episodes/{id}`、`banzhuan://prompts/{id}`、`banzhuan://characters/{id}`。

它复用本地 `Config/Library/EpisodeService/QualityGateService/JobStore`，不启动 HTTP
服务，也不需要额外依赖。
