# P5 · 质量门禁 / 交付 / 成本 / Headless 状态

- 状态：已完成（门禁、交付包、成本账本、headless CLI、UI）
- 日期：2026-11-26
- 代码：`darkroom/quality.py`、`darkroom/cost.py`、`darkroom/headless.py`、`darkroom/shot_contract.py`

## 质量门禁

共 11 道门：

1. **项目 / PROFILE**：私用项目、私用角色标签阻断。
2. **角色身份 / IDENTITY**：人物卡、参考图、旧画风。
3. **资产 / ASSETS**：场景/道具/角色快照。
4. **风格 / STYLE**：画风快照、LUT。
5. **镜头契约 / SHOT CONTRACT**：契约结构/枚举校验、显式 staging 几何；生成后参数漂移
   （景别/运镜冲突/staging 与契约矛盾）。错误阻断，警告可见。详见 [SHOT_CONTRACT.md](SHOT_CONTRACT.md)。
6. **许可 / LICENSE**：参考图/参考组许可；未知许可 preflight 警告，delivery 错误。
7. **连续性 / CONTINUITY**：首帧/关键帧/契约绑定帧存在、首尾帧一致性，以及连续性账本的
   跨镜时段跳/换装/道具易手/轴线翻转/场景锚点漂移（只读计算，不写回账本）。
8. **时长 / DURATION**：分镜时长、总时长偏差。
9. **预演 / ANIMATIC**：开启 `requireAnimaticConfirm`（全局设置或单集覆盖）时，
   要求存在与当前分镜一致且已确认的 Animatic 预演：`none → animatic_missing`、
   `stale → animatic_stale`、`ready → animatic_unconfirmed` 均为 error（阻断）；
   `confirmed` 通过。未强制时 `stale/ready` 只警告，`none` 不报。详见
   [ANIMATIC.md](ANIMATIC.md)。
10. **表情 / EXPRESSION**：喜剧集（gag3d）的表情软检查（只警告，需要视觉模型）。
11. **交付 / DELIVERY**：交付模式下分镜视频、最终成片、未知许可与私用项目检查。

交付模式额外：

- 每个分镜必须 `succeeded` 且有视频文件。
- 必须存在最终成片。
- 未知许可、私用项目直接阻断。

结果：

- `ready`、`errors`、`warnings`、`gates[]`、`issues[]`
- `shotContractChecks`（镜头契约检查项/问题）与 `continuityChecks`（连续性账本条目/各类跳变计数）
- 报告写入 `vault/quality/<episodeId>.json`
- 有错误时 API 返回 422，但报告仍返回

## 交付隔离

- 项目 `profile=private/internal/私用` → 阻断。
- 角色标签含 `private / 私用 / 个人 / 不交付` → 阻断。
- 未知许可参考图 → delivery 阻断。
- 交付包只包含：
  - `final.mp4`
  - `subtitles.srt`（如有）
  - `manifest.json`（含质量报告、文件哈希、许可）
- 输出：`vault/delivery/<episodeId>/` + `<episodeId>.zip`
- 这是**内容交付包**；软件安装包仍由 `dist`/installer 单独产出，两者不混。

## 成本账本

- `vault/costs/ledger.jsonl`
- 记录：时间、kind、provider、model、units、episodeId、sceneId、label，以及记账时的
  单价/金额/计费秒数（`metadata.unitPrice / amountYuan / billableSeconds`）
- 接入：
  - 手动图片
  - 参数卡图片
  - Bible 图片
  - 角色定妆
  - 关键帧
  - 分镜视频（批量 + 长镜头 + 一镜多段，按请求秒数计费）
- `GET /api/costs?episodeId=` 返回 totals/byProvider/recent，以及 spend/billable/pricing。
- `GET /api/episodes/{id}/costs` / `python tools/cost_report.py` 输出单集报告：
  生成/可用秒数、元/可用秒、每分钟成片、重抽次数与返工率。
- 单价可在设置 `costPrices` 覆盖（元）：image=元/张、video=元/秒、audio=元/次、text=元/次。
- 旧账本事件照常可读（按当前配置估算并计入 `estimatedEvents`）。
- 详见 [COSTS.md](COSTS.md)。

## Headless

```bash
python -m darkroom.headless --vault <vault> --episode ep0001 --mode preflight --json
python -m darkroom.headless --vault <vault> --episode ep0001 --mode delivery --deliver
```

- 预检未通过退出码 2。
- 无 UI，适合 cron/脚本。

## UI

漫剧页新增「质量门禁 / 成本」：

- preflight/delivery 切换
- 十一道门状态、错误/警告列表
- 成本 totals
- 门禁通过后可生成交付包

## 黄金集离线回归

`python tools/golden_regression.py` 读取 `tests/golden/` 的固定 fixture（最小 vault +
账本 + 运动曲线 + 首尾帧/色板图片），在临时目录里跑真实服务并输出稳定报告：

- 成本：估算花费、生成/可用秒数、元/可用秒、每分钟成片、重抽与返工率
- 质量门：preflight / delivery 的 ready、errors、warnings、各门状态与问题码
- 身份命中：镜头评级 A/B/C/F、身份可用线命中率、景别与镜头语言匹配
- 可用窗口：运动曲线 → onset / usableRatio / suggestedUse / lateOnset
- 关键帧：首尾帧一致性结论/分数与色板接近度
- 镜头契约与连续性账本：每镜契约摘要、账本行与时段/换装/道具/轴线/锚点/首尾帧漂移计数

不调用付费 API、不依赖 ffmpeg / OpenCV / 视觉模型，CI 会直接执行；详见
[GOLDEN_REGRESSION.md](GOLDEN_REGRESSION.md)。

## 测试

- `tests/test_quality.py`：preflight/delivery、私用阻断、交付拒绝、成本账本
- `tests/test_shot_contract.py`：镜头契约/连续性账本、质量门第 5 门与连续性路由、首尾帧漂移
- `tests/test_reference_pack.py`：参考包六槽位/指纹/差异、预算上限、VLM 复查规范化与缓存降级、候选评审排序、定向重抽、人工改选追溯与 HTTP 路由
- `tests/test_animatic_flow.py`：预演门（强制/非强制的 missing/unconfirmed/stale）
- `tests/test_cost.py`：单价/计费秒数账本、单集成本报告、CLI
- `tests/test_golden.py`：黄金集稳定报告、只读 fixture、与 `expected.json` 比对及回归失败退出码
- `tests/test_e2e.py::test_09h_quality_and_costs`：API 门禁、成本、交付拒绝

## 已知限制

- 许可检查依赖 `registry` 已导入；未导入时按 unknown 处理。
- 视频/关键帧许可默认 own，没有逐帧素材授权链。
- 连续性检查包含首帧/关键帧/首尾帧与镜头契约规则（时段/换装/道具/轴线/锚点），
  不做人脸/服装像素级相似度。
- 参考包/候选评审的 VLM 复查只依据单张候选图 + 契约 + 参考包，不替代人工审美选择；
  未配置 DeepSeek Key 或调用失败时自动回退到评分（详见 [REFERENCE_PACK.md](REFERENCE_PACK.md)）。
- 交付包只含成片/字幕/manifest，不含角色图、分镜素材或训练数据。
- 没有远程 API 鉴权；headless/REST 仅限本机。
- 私用/交付隔离是数据/门禁级，不是物理双 vault；P7 可做独立 profile 目录。

## 下一步 P6/P7

1. 可选本地 ComfyUI 后端（LoRA/IP-Adapter/ControlNet）。
2. 交付 profile 的物理目录隔离。
3. 使用者的安装包/首次启动/示例项目。
4. 最终文档、验收清单、版本冻结。


