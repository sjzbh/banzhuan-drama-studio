# 3D 白模片场（Previs）

「06 预演」卡里除了 2.5D 的 Animatic 2.0，还有一块 **3D 白模片场**：把当前分镜的
机位、演员站位、场景锚点、道具和动作意图转成可旋转查看的白模场景，由内置的
[Kunpeng Director](https://github.com/pengfeiqiao/kunpeng-director)（MIT，0.2.0）
本地 sidecar 提供舞台界面。用来在花一分钱生成关键帧/视频之前，先确认「人在哪、
机器放哪、镜头往哪推、轴线有没有翻」。

> 边界：这是**白模走位/机位预演**，不是神经世界模型，也不会直接出成片。它不替代
> Animatic 2.0 的节奏/音轨/批注审看，也不替代真实视频生成。

## 依赖与硬件

| 项 | 要求 |
| --- | --- |
| Node.js | **20+**（开发机验证 v22.22.2）；预构建产物已 vendor，不需要 `npm install` |
| 显卡 | 不需要 NVIDIA 独显/大显存；Apple M1 Pro / 32GB 验证通过，普通浏览器 WebGL 即可 |
| ffmpeg | 仅 Kunpeng 舞台内导出 MP4 时需要；生成/打开白模舞台、浏览器内截帧不需要 |
| 网络 | sidecar 只监听 `127.0.0.1` 的随机端口，不访问远程服务 |

Node 探测顺序：`PrevisService(node_bin=...)` → 环境变量 `BANZHUAN_PREVIS_NODE` →
`PATH` 里的 `node` → 常见安装路径（`/opt/homebrew/bin/node`、`/usr/local/bin/node`、
Windows 的 Program Files）。版本低于 20 时 3D 白模片场区域会显示不可用原因，其余流程照常。

## 怎么用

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

## 数据目录

```text
vault/previs/<episodeId>/
  project.json            交给 Kunpeng 的工程（元素 / 计划 / 镜头 / 动作 / 相机关键帧）
  meta.json               适配器元信息：schemaVersion、generator、engine、sourceDigest、
                          sceneCount、totalSeconds、scenes[镜头映射]、warnings
  stage.log               当前/最近一次 sidecar 的 stdout+stderr
  history.json            （可选）Kunpeng 舞台自己写的历史记录
  backups/<时间戳>/        覆盖前的 project.json / meta.json 备份，最多保留最近 10 份
```

`episodeId` 若包含路径符号或非法字符，目录名会退化为 `ep-<sha1 前 8 位>`，不会越出
`vault/previs/`。

### 同源保护与备份

`sourceDigest` 是对「适配器代际（`GENERATOR`）+ 适配后的整份工程（忽略时间戳字段）」做 SHA-256 的
前 32 位。以下条件全部满足且非强制重建时**不重写文件**，保护舞台改动：

- `project.json` 与 `meta.json` 都存在且可解析；
- `meta.episodeId` 相同；
- `meta.sourceDigest` 相同；
- `meta.generator == "darkroom.previs/1"` 且 `schemaVersion == 1`。

任何一项不满足都算 `stale`，下次打开/重建会先备份再覆盖。`state` 状态：

| 状态 | 含义 |
| --- | --- |
| `empty` | 当前集没有选中镜头，无法预演 |
| `none` | 没有可用的已生成工程 |
| `ready` | 工程存在，且与当前分镜 digest 一致 |
| `stale` | 工程缺失一半、损坏、digest 不一致或引擎代际变化（分镜已改） |

## HTTP API

| 方法与路径 | 作用 | 成功 | 不可用时 |
| --- | --- | --- | --- |
| `GET /api/episodes/{id}/previs` | 只读状态：工程状态、计划镜数/时长、引擎/Node 探测、舞台运行信息 | 200 `{previs}` | 未知剧集 404 |
| `POST /api/episodes/{id}/previs` | 生成/同步工程（默认不覆盖同源工程）并确保 sidecar 启动；body 可带 `{force}` | 201 `{previs, build}` | 503 `{error, previs}` |
| `POST /api/episodes/{id}/previs/rebuild` | 强制按当前分镜重建（覆盖前备份），复用或启动 sidecar | 200 `{previs, build}` | 503 `{error, previs}` |
| `POST /api/episodes/{id}/previs/stop` | 停止该集 sidecar（保留工程文件） | 200 `{previs}` | — |

`build` 字段：`{written, skipped, reason(created|rebuilt|unchanged), digest, backup}`。
`previs.stage`：`{running, url, port, pid}`。返回的 `previs` 与 GET 同构。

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
- 启动命令：`KUNPENG_DIRECTOR_HOME=<vault/previs/<id>> node <...>/mcp-server.js --http <随机回环端口>`，
  stdin 关闭、日志写入 `stage.log`，就绪探测 `GET /api/health`（15 秒超时）。

## 测试

```bash
# 需要带 Pillow 的 Python（项目其他测试同样依赖 Pillow）
/opt/homebrew/bin/python3.14 -m unittest tests.test_previs -v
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

测试不调用外网、不依赖 ffmpeg，也不向真实 vault 写入。
