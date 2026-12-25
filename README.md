# 板砖漫剧工坊 · Banzhuan Drama Studio

[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB)
![Version](https://img.shields.io/badge/version-0.3.0-blue)

本地优先的 **提示词 × 影像 × 人物卡 × 漫剧 / 短视频流水线**。数据是可手改的
Markdown + JSON + 本地媒体，服务只监听本机；换电脑时拷走 `vault/` 即可。

![工作台](docs/screenshots/workbench.png)

## 3 分钟跑通最小 Demo

要求：Python 3.10+、`ffmpeg`（合成漫剧/短视频时需要，加入 PATH）。
想用「06 预演」里的 3D 白模片场，再装 Node.js 20+（其余功能不需要；白模预演本身不要求独显）。

```bash
git clone https://github.com/sjzbh/banzhuan-drama-studio.git
cd banzhuan-drama-studio
python -m pip install -r requirements.txt
python server.py
```

打开 <http://127.0.0.1:8765/>。首次启动会生成示例 `vault/`；想空库启动加
`--no-seed`，换数据目录加 `--vault <目录>`，不自动开浏览器加 `--no-browser`。

**不配 Key 也能先验证“不是壳子”：**

```bash
python -m unittest discover -s tests -p "test_*.py"   # Fake Ark / Fake DeepSeek，600+ 条
```

**接真实模型：** 打开「设置」，填火山方舟 ARK API Key（出图/视频）和 DeepSeek
API Key（或把文本供应商切到方舟）。Agent Plan Key 可选，主通道额度/鉴权失败
会被自动回退或切换到设置的备通道。

**一条最小流程（界面从左上到右下）：**

1. 「漫剧」→ 导入一章小说 → **分析**：得到角色与节拍。
2. 确认节拍 → 逐拍 **导演** → **拆镜**（可打开“同场自动衔接”）。
3. 角色 **准备定妆** → 在 05 分镜给每镜锁首帧。
4. 06 视频 **生成待生成**；Seedance 是异步任务，关页面或重启后由持久 Worker 继续收片。
5. （可选）配音：生成计划 → 定稿 → 整集配音；合成时用 `tts_post` 替换原声。
6. **合成** 成片 → **质量门禁** → 交付包（ffmpeg 本地合成，不调用模型）。

> **成片声音边界**：Seedance 生成的声音不保证逐字准确；配音层提供**逐字可控
> 配音与音色一致**，不承诺口型同步。口型模型的独立路线见
> [docs/LIPSYNC.md](docs/LIPSYNC.md)。

## 演示视频与下载

- 75 秒真实全流程演示视频：[点击播放](https://github.com/sjzbh/banzhuan-drama-studio/releases/download/v0.3.0/banzhuan-demo-v0.3.0.mp4)；
  镜头表与录制说明在 [docs/DEMO.md](docs/DEMO.md)。演示项目是真实已完成项目
  「长兄赠我余温 · 重制」，从章节到质量门禁再到真实成片的界面与成片都来自实际数据。

  [![75 秒演示视频](docs/demo-poster.jpg)](https://github.com/sjzbh/banzhuan-drama-studio/releases/download/v0.3.0/banzhuan-demo-v0.3.0.mp4)

- Windows / macOS 便携版：[全部 Release](https://github.com/sjzbh/banzhuan-drama-studio/releases/latest)。
  Windows 包内置 ffmpeg；许可证与源码获取说明见
  [packaging/FFMPEG-NOTICE.txt](packaging/FFMPEG-NOTICE.txt)。
- 仓库只含 MIT 代码与轻量文字示例；人物素材包、模型、成片、演示素材属于
  **重资产扩展包**，按发布说明单独提供，不进入 Git 主历史。

## 3D 白模片场（Previs）

「06 预演」卡除了 2.5D Animatic，还接入内置的 **Kunpeng Director**（MIT，已 vendor 预构建产物）：

- **分镜白模**：按当前分镜的镜头契约自动摆出人物白模、场景锚点、道具、机位与运镜关键帧，
  在本地 `127.0.0.1` sidecar 的 3D 舞台里零成本看走位/轴线。
- **原文世界白模**：不用先拆分镜，直接以章节原文推断场景区域、角色、道具、路人与节拍，
  机位在白模世界里推拉摇移，路人沿路线持续行走；「05 分镜」有选中场景时优先按分镜
  与镜头契约控制（时长/台词/动作/景别/角度/焦段/运镜/可见性/道具），没有就回退原文
  语义推断；字幕按语义拍对齐，主演/配角/路人分别标注。需要单独控制时，可在「06 预演 →
  白模控制」按镜覆盖走位/机位/动作/道具/路人（`scene.previs`，优先级高于镜头契约）。
- **白模视频导出**：在「08 视频」卡点「生成白模视频」即可在本机后台生成、预览和下载
  MP4（不调用 Seedance、零费用）；也可用 `tools/previs_video.py` 用 Playwright 驱动
  舞台逐帧导出，Pillow 叠加章节标题/镜头信息/主演与路人角标/原文片段字幕，编码
  H.264 MP4（ffmpeg 优先，macOS 无 ffmpeg 时用系统 AVFoundation），例如：
  `python tools/previs_video.py --vault vault --episode ep0001 --out out/previs/ep0001-世界白模.mp4`。

不改同源工程、覆盖前自动备份；不调用任何付费 API。要求 Node.js 20+；导出视频另需
Playwright + 本机 Chrome/Chromium 与 Pillow（ffmpeg 可选）。详见 [docs/PREVIS.md](docs/PREVIS.md)。

## v0.3.0 做了什么

- **不再丢收片**：`registry.sqlite` 增加 `jobs` 表（WAL），后台 Worker 统一轮询
  Seedance 视频/分镜/短视频任务；浏览器只查持久状态，重启后自动续接。
- **单文件拆开**：`http_api.py` 的路由迁到 `darkroom/routes/{core,shorts,publish,assets,drama,voice}.py`；
  `pipeline.py` 按阶段拆到 `darkroom/drama/{ingest,director,storyboard,casting,render,qa}.py`；
  前端 `app.js` 拆成 `web/assets/modules/` 下的原生 ES Modules。
- **Provider 弹性**：统一 `quota_exhausted / content_blocked / timeout / auth_error`
  分类，超时/5xx 带抖动指数退避，设置页可配文本与生图主备供应商。
- **用词与版本收口**：版本统一到 0.3.0；整集配音固定常规模式，`split` 只作为
  单句「精修」；作者本机的盘符绝对路径已从源码/文档移除。
- **MCP 入口**：`python -m darkroom.mcp_server` 把素材库、人物卡、漫剧项目、质量门禁
  与任务队列暴露给 Claude Code / Codex / Cursor 等外部 Agent（见下）。
- **发布门禁**：Linux CI 强制 `compileall`、`unittest`、`node --check`、前端模块图校验、
  路由/文档漂移检查；打包 workflow 先跑同一个 test job。

## 接入外部 Agent（MCP）

```json
{
  "mcpServers": {
    "banzhuan": {
      "command": "python",
      "args": ["-m", "darkroom.mcp_server", "--vault", "D:\\my-gongfang\\vault"],
      "cwd": "D:\\my-gongfang"
    }
  }
}
```

启动的是 stdio 服务，不需要另开 HTTP 端口。工具覆盖：`list_prompts / get_prompt`、
`list_characters / get_character`、`list_episodes / get_episode`、
`analyze_chapter`、`update_episode`、`run_quality_gate`、`list_jobs`、
`get_vault_summary`；资源包括 `banzhuan://episodes/{id}` 等。写操作会真实修改
`vault/`，`analyze_chapter` 还可能调用文本模型，使用前请自己确认。

## 仓库地图

```text
server.py / desktop.py / launcher.py   本地服务与桌面入口
darkroom/
  http_api.py                          HTTP 传输 + 静态文件（不再新增路由块）
  routes/                              core / shorts / publish / assets / drama / voice
  drama/                               ingest / director / storyboard / casting / render / qa
  providers.py / errors.py             模型通道、错误分类、退避与主备路由
  jobs.py                              SQLite 持久任务队列与 Worker
  previs.py                            3D 白模片场：分镜契约 → Kunpeng 工程、校验、备份与 sidecar
  previs_world.py                      原文世界白模：原文 → 场景/角色/道具/路人/机位关键帧
  previs_video.py                      白模原文视频导出：逐帧截取、字幕叠加、ffmpeg/Swift 编码、08 卡后台任务
  mcp_server.py                        外部 Agent 的 stdio MCP Server
web/assets/
  app.js + modules/                    主工作台 ES Modules
  shorts.js + modules/shorts-*.js      短视频台 ES Modules
tests/                                 Fake Ark / Fake DeepSeek 回归测试
docs/                                  API、配音、连续性、打包、长版说明
packaging/                             便携版构建与 ffmpeg 许可说明
tools/previs_video.py                白模原文视频导出 CLI（tools/previs_encode.swift 为 macOS 编码回退）
vendor/kunpeng-director/               内置 3D 白模片场预构建产物（MIT + 依赖许可证）
```

## 开发与校验

```bash
python -m compileall -q darkroom server.py tests tools/check_api_docs.py
python -m unittest discover -s tests -p "test_*.py"
find web -name "*.js" -exec node --check {} \;
node --experimental-vm-modules tools/check_frontend_modules.mjs
python tools/check_api_docs.py          # 改了路由后加 --write 更新 manifest + API.md 索引
```

新增代码的硬规则：**不写一次性 `patch_*.py` 字符串替换脚本**；新功能落到明确模块，
路由改 `darkroom/routes/`，流水线改 `darkroom/drama/`，前端改 `web/assets/modules/`。

## 更多文档

- [HTTP API 与自动生成的索引](docs/API.md)
- [镜头契约与连续性账本](docs/SHOT_CONTRACT.md)
- [镜头级参考包与候选评审闭环](docs/REFERENCE_PACK.md)
- [3D 白模片场（Previs）与 Kunpeng 接入](docs/PREVIS.md)
- [Animatic 2.0 零成本预演](docs/ANIMATIC.md)
- [整体架构与任务队列](docs/ARCHITECTURE.md)
- [配音边界与口型路线](docs/LIPSYNC.md)
- [75 秒演示视频脚本与录制说明](docs/DEMO.md)
- [长版功能说明](docs/README-FULL.md)

## License

代码以 [MIT](LICENSE) 发布。内置的 Kunpeng Director 预构建产物为 MIT
（见 [vendor/kunpeng-director/LICENSE](vendor/kunpeng-director/LICENSE)，
依赖清单与全文见 [vendor/kunpeng-director/THIRD_PARTY_NOTICES.md](vendor/kunpeng-director/THIRD_PARTY_NOTICES.md)）。
FFmpeg 二进制是独立程序，按 GPLv3 分发，见
[packaging/FFMPEG-NOTICE.txt](packaging/FFMPEG-NOTICE.txt)；资产/模型/生成内容的
许可由发布包逐项说明，不默认授予再分发权。
