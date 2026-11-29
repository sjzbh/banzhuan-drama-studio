# 工坊 · AI 漫剧流水线设计文档

- 版本：0.1（设计稿）
- 日期：2026-11-26
- 当前代码库：`G:\harness\banzhuan-drama-studio`
- 交付对象：**软件本身**，交给 B 站「大肥鱼」使用
- 私用线：《瞒不住了，绝世魔女竟是个纯爷们》后续，仅供本人观看，**不交付、不发布、不进入交付资产包**

---

## 0. 摘要

工坊的目标不是“做一个能出图的提示词框”，而是：

> **一条以数据资产为核心、AI 驱动、质量可验收的漫剧生产流水线软件。**

它要能把剧本、人物、场景、道具、风格、关键帧、分镜视频、字幕、配音、调色组织成可复用的资产，并让 AI 在这些资产之间做规划和生成，而不是每个镜头重新写提示词。

交付给大肥鱼的是**软件**，不是某一部漫剧。大肥鱼用它生产自己的项目。

私用线是同一套软件上的一个**隔离项目**，不进入交付物；版权与发布边界见第 12 节。

---

## 1. 目标与非目标

### 1.1 交付目标

1. 本地优先、可离线保存数据的漫剧生产软件。
2. 以资产库为地基，提示词只是生产资产的手段之一。
3. AI 负责规划、生成、候选筛选、质量检查；人负责确认关键资产与例外。
4. 能稳定产出可剪辑的漫剧中间产物：人物设定、场景板、关键帧、分镜视频、字幕、调色成片。
5. 提供 API / CLI，供大肥鱼或其他代理无界面调用。
6. 可安装、可升级、可备份、可迁移，不绑定单一模型厂商。

### 1.2 现阶段非目标

1. 不做完整的 3D DCC（Blender/UE 编辑器）。
2. 不做 B 站自动投稿、账号运营、版权采购。
3. 不承诺“一键生成电影级成片”。
4. 不把“提示词文库”当成唯一一致性方案。
5. 不把私用续作的资产、截图、LoRA 打进交付包。

### 1.3 成功标准

第一版交付（P0–P5）满足：

- 一条 3–6 分钟的测试漫剧，从剧本到成片全程走软件。
- 同一角色跨 20 个镜头，人工抽检不出现明显换脸。
- 同一场景跨镜头，色温、光线、陈设不出现明显跳变。
- 所有使用素材有来源与许可记录。
- 大肥鱼可通过 API 创建项目、跑任务、取成片，不依赖人工点 UI。
- 任务失败可重试，成本可统计，质量报告可追溯。

---

## 2. 当前系统与差距

### 2.1 已有

- Python 3.10 本地 HTTP 应用 + 原生 JS 前端 + Markdown/JSON vault。
- 章节分析 → 节拍 → 导演计划 → 分镜 → 角色参考图 → Seedance 视频 → ffmpeg 合成。
- 人物卡、场景卡、道具卡、资产卡、参数工坊、风格预设、画风版本。
- Seedream 5.5 图像、Seedance 2.5 视频、DeepSeek 文本。
- 101 个自动化测试，PyInstaller 打包，自写安装器。

### 2.2 关键差距

| 差距 | 影响 |
| --- | --- |
| 没有真正的资产注册表 | 资产散落在文件与人物卡里，缺许可、版本、关系、去重 |
| 没有角色多视图/表情/服装组 | 单张参考图无法覆盖跨镜头 |
| 没有 Style Bible / LUT | 角色、场景、镜头之间色温与质感不统一 |
| 分镜仍以自由文本为主 | 模型每次重新解释，资产 ID 没有真正锁住 |
| 没有候选评分与质量门禁 | 漂移只能靠人眼发现 |
| 没有 headless API / 任务队列 | 大肥鱼无法稳定调用 |
| 没有本地模型后端 | 无法接 LoRA / IP-Adapter / ControlNet |
| 没有交付/私用数据隔离 | 私用 IP 资产有进入交付包的风险 |

---

## 3. 设计原则

1. **资产优先**：先有可复用资产，再谈生成。提示词是资产的生产工具，不是资产本身。
2. **资产 ID 驱动**：镜头引用 `CHAR/LOOK/SCENE/PROP/STYLE/LUT`，不引用大段自由描述。
3. **内容寻址**：文件按 SHA-256 存储，记录不可变；资产版本可追溯。
4. **AI 编排、人审例外**：AI 做规划、生成、评分、重试；人只确认关键资产与失败样本。
5. **本地优先**：数据在本地 vault；云端只做推理，不成为唯一存储。
6. **后端可替换**：Seedream/Seedance 是当前实现，未来可换 ComfyUI、LoRA、其他视频模型。
7. **质量门禁**：没有通过一致性/许可/时长检查的产物，不进入成片。
8. **交付与私用隔离**：交付 profile 与 private profile 分开，资产和密钥不混用。
9. **可复现**：项目带 lockfile，记录资产版本、模型、提示词、参数、LUT、成本。
10. **先窄后宽**：先做单角色、单场景、单集闭环，再扩多角色、多集、多季。

---

## 4. 总体架构

```text
┌─────────────────────────────────────────────────────────────┐
│ UI / API / CLI（大肥鱼、人工审核、项目看板）                 │
├─────────────────────────────────────────────────────────────┤
│ Orchestrator：任务队列 / 重试 / 预算 / 质量门禁 / 日志        │
├──────────────┬──────────────┬──────────────┬────────────────┤
│ Asset        │ Story/Shot   │ Image        │ Video / Post   │
│ Registry     │ Planner      │ Generator    │ Generator      │
│ 资产库       │ 剧本分镜     │ 关键帧       │ 图生视频/合成  │
├──────────────┴──────────────┴──────────────┴────────────────┤
│ Provider 层：Seedream / Seedance / DeepSeek / 本地 ComfyUI   │
├─────────────────────────────────────────────────────────────┤
│ 存储层：vault / registry.sqlite / blobs / exports / logs     │
└─────────────────────────────────────────────────────────────┘
```

### 4.1 数据流

```text
小说/剧本
  → 节拍与镜头规划（LLM）
  → 资产需求清单（角色/场景/道具/风格）
  → 资产库查询/生成/补齐
  → 镜头引用资产 ID
  → 关键帧生成（候选 + 评分）
  → 图生视频（首帧/尾帧/运镜）
  → 合成 / LUT / 字幕 / 配音
  → 质量报告 / 成片 / 项目 manifest
```

### 4.2 运行模式

- `local-ui`：当前桌面 UI，适合创作者。
- `headless`：API/CLI，适合大肥鱼与批处理。
- `private`：私用 profile，独立 vault，禁止导出到交付包。

---

## 5. 数据资产模型

### 5.1 Asset 核心字段

```text
id            资产编号，如 AST-000123 / CHAR-0007 / LOOK-0007-03
type          character / look / expression / pose / scene / prop /
              style / lut / motion / audio / keyframe / shot / video
name          人类可读名称
subtype       可选细分
files[]       {role, path, sha256, mime, width, height, duration}
preview       缩略图/预览
source        generated / imported / downloaded / captured / 3d-render
provider      模型或工具名
license       CC0 / CC-BY / 自有 / 授权 / 未知
author        作者/来源
source_url    来源链接
tags[]        检索标签
embedding     文本/图像向量（可选）
relationships {derivedFrom, variantOf, usedBy, hasPart, references}
version       语义版本或递增版本
status        draft / review / approved / deprecated
created/updated
notes
```

### 5.2 关系图

- `Character` 1–N `Look`
- `Look` 1–N `Expression` / `Pose` / `ReferenceImage`
- `Scene` 1–N `Shot`
- `Shot` N–N `Character / Look / Scene / Prop / Style / LUT`
- `Style` 1–N `StyleBoard` / `Palette` / `NegativeLibrary`
- `Project` 1–N `Episode` 1–N `Shot` 1–N `Take`
- `Job` 记录输入资产、模型、参数、输出、成本、错误

### 5.3 存储

```text
vault/
  registry.sqlite          # 索引、关系、版本、许可、任务
  registry/
    blobs/<sha256>/...     # 内容寻址文件
    manifests/             # 资产 manifest / 项目 lockfile
  assets/                  # 旧资产卡兼容层
  characters/              # 人物卡
  images/                  # 图片
  videos/                  # 视频
  episodes/                # 项目
  exports/<job>/           # 成片、报告、清单
  logs/
```

- 旧文件不迁移也能用；registry 只做索引与引用，不复制大文件。
- 新导入资产进 `blobs`；旧资产按路径登记，计算哈希。
- 项目 lockfile 记录每个资产的 `id@version + sha256`，保证复现。

### 5.4 许可与来源

每条资产必须有：

- `license`：CC0 / CC-BY / 自有 / 已授权 / 未知
- `source_url` / `author`
- `license_file` 或截图（可选）

交付项目启动时检查：`license=未知` 的资产不能进入交付成片。私用项目可豁免，但仍在 private profile。

### 5.5 检索

- 结构化：type / tags / license / status / character / scene
- 全文：名称、备注、prompt、字幕
- 向量：文本 embedding + 图像 embedding（CLIP 可选）
- 关系：按角色查所有 look，按场景查所有镜头，按资产查使用位置

---

## 6. 模块设计

### 6.1 Asset Registry（P0）

职责：

- 导入旧人物卡、图片、视频、资产卡、提示词。
- 计算哈希，去重，建立版本。
- 记录许可、来源、标签、关系。
- 提供检索、manifest 导出、项目 lockfile。
- 为所有生成模块提供统一资产 ID。

验收：

- 现有 vault 全部资产可检索。
- 重复文件只保留一个 blob，多条引用。
- 任一资产可回答“从哪来、什么许可、被哪些项目用过”。

### 6.2 Character Bible（P1）

职责：

- 为一个角色生成/导入：正面、侧面、四分之三、背面、3 个表情、2 套服装。
- 选一张 canonical 图作为身份锚点。
- 生成参考图组，供后续镜头使用。
- 导出 LoRA 数据集清单：图片 + 标注 + 触发词 + 许可。

验收：

- 同一角色 8–12 张多视图资产。
- 人工确认 canonical。
- 镜头生成引用整组，而不是单张。

### 6.3 Scene / Prop / Style Builder（P2）

- 场景板：地点、时段、光线、陈设、空镜、机位。
- 道具卡：外形、材质、颜色、状态变化。
- 风格板：3–5 张风格参考、色板、负面词库、LUT。
- 所有产物进 registry，带来源/许可。

### 6.4 Style Bible + LUT（P2）

- 全局风格模板：3D CG/2D/厚涂等，固定 prompt + negative。
- 色板与 LUT：所有图片和视频统一调色。
- 输出 `LUT.cube` 或 ffmpeg 滤镜链，合成时默认应用。
- 提供 before/after 预览与风格相似度评分。

### 6.5 Shot Planner（P3）

- LLM 输出结构化镜头：

```json
{
  "shotId": "sh001",
  "cast": [{"characterId": "C0007", "lookId": "LOOK-0007-03"}],
  "sceneId": "SCENE-0012",
  "propIds": ["PROP-0004"],
  "styleId": "STYLE-001",
  "camera": "中景，缓慢推近",
  "action": "顾青停住，慢慢转身",
  "dialogue": [{"speaker": "顾青", "line": "……"}],
  "duration": 4
}
```

- 校验资产 ID 存在、许可可用、时长预算。
- 不允许把大段自由描述塞回 prompt；自由文本只做补充。

### 6.6 Keyframe Generator（P4）

- 输入资产 ID + 镜头描述。
- 生成 4 张候选；按身份相似度、风格相似度、构图评分。
- 人选一张，锁定为该镜头关键帧。
- 保存 prompt、模型、seed（若有）、参考图、评分、成本。
- 支持首帧/尾帧、局部重绘、角色/背景分离合成。

### 6.7 Video Generator（P4）

- 首帧/尾帧 → 图生视频。
- 镜头链：上一镜尾帧作为下一镜首帧（已有基础）。
- 连续性检查：人物位置、光线方向、服装、道具。
- 失败重试与降级（换模型/缩短/补帧）。

### 6.8 Post（P5）

- ffmpeg 合成、LUT、字幕、音轨、淡入淡出。
- 统一分辨率/帧率/色彩空间。
- 输出成片 + 字幕 + 项目 manifest + 质量报告。

### 6.9 Quality Gates（P5）

自动检查：

- 资产完整性：引用的资产存在、版本匹配、许可合规。
- 身份一致性：脸/角色 embedding 相似度。
- 风格一致性：颜色直方图/CLIP 风格相似度。
- 镜头连续性：首尾帧差异、动作方向、场景跳变。
- 时长/对白/字幕。
- 成本/重试次数。

不通过则阻断或进入人工审核队列。

### 6.10 Orchestrator / API（P5）

- 任务队列：生成、重试、取消、优先级、预算。
- API/CLI 为 headless 使用；UI 只是客户端。
- 事件流/SSE 供大肥鱼显示进度。
- 每个任务有输入 manifest、输出 manifest、日志、成本。

### 6.11 UI（P0–P5）

- 资产库：筛选、预览、许可、关系、使用位置。
- 角色 Bible：多视图、表情、服装、canonical。
- 风格 Bible：参考板、色板、LUT、负面库。
- 分镜台：资产 ID 选择、候选图对比、锁定。
- 任务看板：进度、失败、成本、质量报告。
- 私用/交付 profile 切换。

---

## 7. 关键流程

### 7.1 新项目冷启动

```text
新建项目 → 选风格模板 → 建角色（模板/参考图/导入）
→ 建场景/道具 → 生成角色 Bible
→ 章节分析/镜头规划 → 资产补齐
→ 关键帧候选 → 锁定 → 图生视频
→ LUT/字幕/配音 → 质量门禁 → 成片
```

### 7.2 新角色从零建卡

1. 选 `青年男性 / 少年男主 / 少女 / 老年男性` 模板。
2. 生成第一张 canonical 图（可多候选）。
3. 保存为人物卡，写 registry。
4. 生成三视图/表情/服装组。
5. 后续镜头引用该角色 ID，不再找外部参考。

### 7.3 同一角色年龄/性别衍生

- 用 canonical 图做身份参考；
- 年龄/性别参数；
- 生成新形态卡；
- 记录 `derivedFrom`；
- 老年/儿童风格漂移时，用风格板 + 身份图双参考，或人工修。

### 7.4 私用续作

- 独立 `private` vault/profile；
- 只导入本人合法持有的素材；
- 不进入交付 registry；
- 不导出到交付包；
- 不自动投稿 B 站。

### 7.5 大肥鱼使用软件

```text
POST /api/jobs           创建项目/渲染任务
GET  /api/jobs/{id}      查询进度
GET  /api/jobs/{id}/events  SSE
GET  /api/assets         查资产
POST /api/assets/import  导入素材
GET  /api/projects/{id}/manifest 取项目清单
GET  /api/exports/{id}   取成片/报告
```

- Bearer token，本地回环默认。
- 不依赖 UI；UI 只是同一 API 的客户端。
- 交付包不含私用项目与私用资产。

---

## 8. 分阶段路线图

### P0 · 资产注册表 v1（1–2 周）

目标：把现有 vault 变成可检索、可追溯的资产库。

任务：

1. `registry.sqlite` schema：assets / files / relations / versions / licenses / jobs。
2. 内容寻址 blob 存储与哈希去重。
3. 导入人物卡、图片、视频、资产卡、提示词。
4. 许可/来源字段与缺失标记。
5. `GET/POST /api/registry/assets`、`GET /api/registry/assets/{id}`、`POST /api/registry/import`、`GET /api/registry/export`。
6. UI 资产库页：筛选、预览、关系、使用位置。
7. 迁移脚本、备份、测试。

验收：

- 现有资产全部可检索。
- 重复文件只存一份。
- 任一资产可追溯来源/许可/使用项目。
- 不改变现有生成流程。

### P1 · 角色 Bible（2–3 周）

目标：每个主要角色有可复用的多视图资产组。

任务：

1. 三视图/表情/服装生成模板。
2. canonical 选择与锁定。
3. 参考图组接入镜头生成。
4. 导出 LoRA 数据集清单。
5. 质量评分：身份一致性、视图完整性。

验收：

- 1 个角色 8–12 张多视图。
- canonical 人工确认。
- 镜头生成能引用整组参考图。

### P2 · 风格 Bible + LUT（2 周）

目标：角色、场景、镜头放到一起不违和。

任务：

1. 风格参考板、色板、负面库。
2. LUT 生成/导入与 ffmpeg 应用。
3. 图片/视频统一调色。
4. before/after 与风格评分。

验收：

- 同一项目 10 张图色彩/对比度统一。
- 成片默认套 LUT。
- 风格相似度可量化。

### P3 · 资产 ID 分镜（2 周）

目标：镜头不再靠自由文本漂移。

任务：

1. 结构化 shot schema。
2. LLM 输出资产 ID。
3. 校验资产存在/许可/时长。
4. UI 资产选择与替换。

验收：

- 100% 镜头资产 ID 可解析。
- 缺资产时阻断并提示。

### P4 · 关键帧 + 图生视频（3–4 周）

目标：从镜头到可剪视频。

任务：

1. 候选关键帧生成与评分。
2. 首帧/尾帧、镜头链。
3. 连续性检查。
4. 失败重试/降级。
5. 成本统计。

验收：

- 6 镜测试片段可剪。
- 角色/场景无明显跳变。
- 失败可重试并留日志。

### P5 · 质量门禁 + headless API（2–3 周）

目标：大肥鱼可无人值守调用。

任务：

1. 质量指标与门禁。
2. 任务队列、事件流、预算。
3. API/CLI、token、manifest。
4. 交付 profile 与私用 profile 隔离。

验收：

- 大肥鱼 API 创建项目→渲染→取成片。
- 质量报告可读。
- 私用资产不进入交付包。

### P6 · 本地模型后端（可选，3–6 周）

目标：身份/风格一致性再上一档。

任务：

1. ComfyUI 适配器。
2. LoRA 训练/加载（角色/风格）。
3. IP-Adapter / ControlNet（姿势/构图）。
4. 3D 基础资产（MakeHuman/VRoid/Blender）渲染三视图。

验收：

- 同一角色 LoRA 使身份评分提升。
- ControlNet 能锁姿势/构图。
- 不破坏现有 API 后端。

### P7 · 交付与运维（1–2 周）

目标：软件可交给人用。

任务：

1. 安装器/便携版/升级/回滚。
2. 用户文档、管理员文档、API 文档。
3. 数据备份/迁移/恢复。
4. 许可清单、第三方声明。
5. 大肥鱼交接与验收。

验收：

- 全新机器可安装并跑通示例项目。
- 数据可备份恢复。
- 交付包不含私用项目。

---

## 9. 质量门禁与指标

| 指标 | 说明 | 建议阈值 |
| --- | --- | --- |
| `identity_similarity` | 角色脸/图 embedding 与 canonical 相似度 | ≥ 0.80 |
| `style_similarity` | 与风格板相似度 | ≥ 0.85 |
| `color_delta` | 场景/镜头色温、饱和度偏差 | 项目内定义 |
| `continuity_score` | 首尾帧/动作/光线连续性 | 人工抽检 + 自动 |
| `missing_asset_rate` | 镜头引用缺失资产比例 | 0 |
| `license_unknown_rate` | 许可未知资产比例（交付） | 0 |
| `job_success_rate` | 任务成功率 | ≥ 90% |
| `cost_per_minute` | 每分钟成片成本 | 项目预算内 |
| `human_reject_rate` | 人工淘汰率 | 持续下降 |

门禁原则：

- 缺资产、许可未知、时长超预算：**阻断**。
- 身份/风格低于阈值：进入候选重试或人工审核。
- 私用项目可放宽许可门禁，但必须在 private profile。

---

## 10. API / CLI 草案

### 10.1 REST

```http
POST /api/jobs
{
  "type": "episode.render",
  "projectId": "ep0001",
  "options": {"quality": "standard", "budget": 20}
}

GET /api/jobs/{id}
GET /api/jobs/{id}/events
POST /api/jobs/{id}/cancel

GET /api/registry/assets?type=character&q=织雪
POST /api/registry/import
GET /api/registry/assets/{id}
GET /api/projects/{id}/manifest
GET /api/exports/{jobId}
```

### 10.2 CLI

```text
darkroom asset import <path> --license CC0
darkroom asset list --type character
darkroom project render <project> --budget 20
darkroom job status <id>
darkroom export <job>
```

### 10.3 认证

- 本地回环默认免认证；局域网/远程必须 Bearer token。
- token 存在 `vault/.secrets.json`，不返回前端。
- 交付给大肥鱼时单独生成 token，可撤销。

---

## 11. 测试与验收

- 单元：registry schema、哈希、许可、版本、关系、API schema。
- 集成：导入旧 vault、生成资产、引用资产、manifest。
- E2E：剧本→镜头→关键帧→视频→合成（假 provider）。
- 回归：固定资产包 + golden 输出 + 指标阈值。
- 迁移：旧 vault 升级、回滚、备份恢复。
- 安全：路径越界、token、私用/交付隔离。
- 性能：1 万资产检索、批处理队列。

---

## 12. 风险与合规

| 风险 | 影响 | 应对 |
| --- | --- | --- |
| 现有 IP 续作版权 | 不能公开发布 | 私用 profile；交付软件不含该 IP 资产 |
| 免费素材许可不清 | 交付侵权 | 许可字段 + 交付门禁；只用 CC0/CC-BY/自有 |
| 模型漂移 | 角色不一致 | canonical + 候选评分 + 参考组 + LoRA |
| 供应商锁定 | 成本/可用性 | Provider 接口；本地后端可选 |
| 成本失控 | 预算超支 | 预算、候选上限、dry-run、成本报告 |
| 存储膨胀 | 磁盘 | 哈希去重、缩略图、归档策略 |
| AI 自欺 | 指标好看但难看 | 人工抽检 + 盲评 + 外部样片 |
| 私用资产混入交付 | 法律风险 | profile 隔离、导出白名单、CI 检查 |

**边界：**

- 交付给大肥鱼的是软件，不是《瞒不住了》的续作。
- 续作只在本人的 private profile 中使用，不发布、不交付、不打包。
- 若要在 B 站公开发布续作，需另行取得版权方授权。

---

## 13. 交付与运维

- 安装器/便携版：PyInstaller + 现有安装器。
- 数据目录：`%LOCALAPPDATA%\PromptDarkroom\...`，不随安装目录。
- 升级：原地覆盖，保留 vault；迁移脚本。
- 备份：registry + blobs + projects + manifests。
- 日志：任务、模型、成本、错误；不含密钥。
- 版本：软件版本 + registry schema 版本 + project lockfile 版本。

---

## 14. 近期冲刺（建议从 P0 开始）

### Sprint 0（3–5 天）

1. 设计 registry.sqlite schema 与迁移策略。
2. 实现 `darkroom/registry.py`：资产 CRUD、哈希、blob、关系、版本。
3. 导入现有 vault 的人物卡/图片/视频/资产卡/提示词。
4. 命令行 `darkroom registry import` / `list`。
5. 单测 + 旧 vault 备份。

### Sprint 1（3–5 天）

1. API：`/api/registry/assets`、`/api/registry/import`、`/api/registry/export`。
2. UI 资产库页：筛选、许可、关系、使用位置。
3. 导出 manifest / lockfile。
4. 迁移回归与性能测试。

### Sprint 2（1–2 周）

1. 角色三视图/表情/服装生成。
2. canonical 锁定与参考组。
3. 接入镜头生成。
4. 导出 LoRA 数据集清单。

---

## 附录 A · 免费/可授权资产来源

> 使用前逐项确认许可证；交付项目只允许 CC0 / CC-BY / 自有 / 明确授权。

- MakeHuman：开源 3D 人体基础模型  
  https://makehumancommunity.org/
- VRoid Studio：免费 3D 二次元角色  
  https://vroid.com/studio
- Blender：开源 3D 软件  
  https://www.blender.org/
- Mixamo：免费动作库（按 Adobe 条款使用）  
  https://www.mixamo.com/
- Poly Haven：CC0 HDRI / 贴图 / 模型  
  https://polyhaven.com/
- ambientCG：CC0 材质  
  https://ambientcg.com/
- Kenney：CC0 游戏资产/音效  
  https://kenney.nl/
- Freesound：CC 音效/环境声  
  https://freesound.org/
- Wikimedia Commons：公共领域/CC 图片  
  https://commons.wikimedia.org/
- Hugging Face：模型/数据集，逐项看 license  
  https://huggingface.co/

## 附录 B · 术语

- **Asset**：可复用资产，带来源/许可/版本。
- **Canonical**：一个角色的主参考图，后续都以它为身份锚点。
- **Bible**：角色/场景/风格的多视图与规范集合。
- **LUT**：调色查找表，统一色彩。
- **LoRA**：小型模型权重，训练后锁定角色/画风。
- **IP-Adapter**：用参考图作为图像提示词。
- **ControlNet**：用姿势/线稿/深度约束构图。
- **ComfyUI**：节点式本地生成工作流。
- **Quality Gate**：不达标的产物不能进入成片。

---

## 15. 决策记录（待确认）

1. P0 是否先做 registry，而不是继续调参数工坊？建议：是。
2. 交付 profile 与 private profile 是否用两个独立 vault？建议：是。
3. 是否在 P1 就引入 3D 基础资产（MakeHuman/VRoid）？建议：P1 先做 2D/2.5D 多视图，P6 再上 3D。
4. 是否立即接 ComfyUI/LoRA？建议：P0–P5 不接；P6 可选。
5. 是否把 B 站投稿做成软件功能？建议：不做；交付软件只产出成片与清单，投稿由使用者自行决定。
