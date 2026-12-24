# 黄金集离线回归（GOLDEN REGRESSION）

> 代码：`darkroom/golden.py`　CLI：`tools/golden_regression.py`　数据：`tests/golden/`
> 测试：`tests/test_golden.py`　CI：`.github/workflows/ci.yml` → `Golden set offline regression`

固定输入、固定输出，用一组最小「黄金集」把漫剧产线里最容易悄悄退化的指标钉住：

- **成本**：估算花费、生成/可用秒数、元/可用秒、每分钟成片、重抽与返工率；
- **质量门**：preflight / delivery 的 `ready`、`errors`、`warnings`、各门状态、问题码计数；
- **身份命中**：镜头评级 A/B/C/F、身份可用线命中率、景别与镜头语言是否匹配；
- **可用窗口**：运动曲线 → 动作起点、有效占比、建议 `useWindow`、晚起手标记；
- **关键帧**：首尾帧一致性结论与分数、画风色板接近度；
- **镜头契约与连续性账本**：每镜契约摘要（来源/景别/焦段/运镜/时段/问题码）、账本行，以及
  时段跳/换装/道具/轴线/锚点/首尾帧漂移计数。

只读本地文件，**不调用任何付费 API**，也不依赖 ffmpeg、OpenCV、人脸模型或视觉模型，可在 CI 直接跑。

## 运行

```bash
# 人读报告 + 与 expected.json 比对；通过退出 0，指标回归退出 1
python3 tools/golden_regression.py

# 只输出稳定 JSON 报告（stdout 可直接被脚本解析）
python3 tools/golden_regression.py --json

# 指定其它黄金集目录 / 期望文件
python3 tools/golden_regression.py --golden tests/golden --expected tests/golden/expected.json

# 只打印当前报告，不比对（调整阈值或样本时先看这个）
python3 tools/golden_regression.py --json --no-check
```

退出码：`0` 全部一致；`1` 与期望指标有差异（差异列表写到 stderr）；`2` 运行或读取失败。

报告不含时间戳，同一份 fixture 重复运行得到逐字节一致的 JSON。

## 黄金集目录

```text
tests/golden/
  fixture/                   最小 vault（复制到临时目录后跑真实服务）
    settings.json            vision_audit=false（保证不触网），costPrices 留空走默认价
    characters/0001-织雪.md
    images/0001-织雪定妆.*   人物参考图 + sidecar
    images/0002-雨夜面包店首帧.*
    episodes/ep-golden.json  2 个镜头：s1 单镜 + useWindow，s2 一镜两段 frameSeconds=1.0
    costs/ledger.jsonl       6 条固定事件：关键帧图×3、视频×4（含 1 次重抽）、配音×1
  frames/                    固定 PNG：同帧/局部变化/整体漂移 + 色板命中/偏离
  costs.json                 成本回归的 episodeId
  quality.json               质量门回归的 episodeId 与 mode
  scoring.json               8 个身份/评级样本（含镜头语言文本与期望景别）
  motion.json                5 条固定运动曲线
  keyframes.json             首尾帧对比与色板打分样本
  expected.json              期望指标（支持精确值、`{"min","max"}` 区间、按 id 对齐列表）
```

当前黄金集锚定的基线：

| 项 | 指标 |
|---|---|
| 成本 | 花费 ¥30.84；生成 20.00s → 可用 3.50s；元/可用秒 ¥8.8114；每分钟成片 ¥528.69；重抽 1 次 / 返工率 25.0%；片段 3/3 |
| 质量门 | preflight `ready=true` errors 0 / warnings 1（`unknown_license`）；delivery `ready=false` errors 4（`missing_final` / `scene_not_rendered` / `unknown_license` / `video_missing`） |
| 身份/评级 | 8 镜：A=1 B=3 C=2 F=2；身份命中 4/7（57.1%）；景别匹配 8/8 |
| 可用窗口 | `late_action` onset 3.75s、usable 23%、`lateOnset=true`；`still` / `noise_spike` 不判运动 |
| 关键帧 | `identical` 一致；`detail_change` 有差异（最差格 <0.88）；`drift` 差异大（<0.68）；色板命中 100 / 偏离 48.2 |
| 镜头契约 | 2 镜均为推断契约（0 错 0 警）；账本 2 行；`s1` 中景 35mm `push_in` `night`，`s2` 中近景 50mm `unknown`；无跨镜漂移 |

## 期望文件与比对规则

`expected.json` 与报告同构，但只写需要钉住的字段：

- 字典：**子集比对**，期望里没写的字段不比较；
- 数字：绝对容差 `1e-4`；`true/false` 不与 `1/0` 混用；
- 区间：`{"min": 0.9, "max": 1.0}` 用于会受 Pillow 版本影响的图像分数；
- 列表：元素是带 `id` 的对象时**按 id 对齐**并校验 id 集合一致，否则按下标逐个比较。

这样图像分数允许不同 Pillow 版本的微小舍入差，而成本/评级/运动/质量门/镜头契约的计算值保持精确回归。

## 只读保证

`run_regression()` 每次都把 `fixture/` 复制到临时目录再构造 `Config/Library/EpisodeService/QualityGateService`：

- 质量门体检会写 `quality/<episodeId>.json`；
- `EpisodeService.get()` 可能补全 cast/asset 映射并回写 `episode.json`。

这些写入都落在临时目录，仓库里的 `tests/golden/` 不会被改动；`tests/test_golden.py`
会对比运行前后的文件哈希，防止回归脚本污染黄金数据。

## 如何更新黄金集

1. 明确是**有意的口径变化**（例如成本单价调整、评级阈值变化、增加新样本），不是为了让测试变绿；
2. 先跑 `python3 tools/golden_regression.py --no-check` 看报告变化；
3. 修改 `expected.json` 里对应指标（优先用区间或阈值表达可接受范围）；
4. 跑 `python3 -m unittest tests.test_golden -v` 与 `python3 tools/golden_regression.py`。

当前黄金集是随仓库提交的最小固定夹具：字段结构与数值口径对齐真实产线输出，但不在 Git
里存付费生成的大媒体文件。若要把某次真实脱敏产出的 `episodes/*.json`、`ledger.jsonl`
或 `scores/*.json` 换进来，保持同样的目录结构和 `expected.json` 形状即可。

## 边界

- 不验证人脸模型的真实检出率（需要 OpenCV + ONNX 模型）；身份维度用 `grade_shot()`
  的纯函数输入样本回归，模型推理由本地 `tools/score_shots.py` 单独跑。
- 不验证 ffmpeg 抽帧/合成（`motion_curve()` 需要视频）；可用窗口用 `analyze_curve()`
  的固定曲线回归，端到端视频由带 ffmpeg 的测试覆盖。
- 成本是账本估算口径；真实账单对账仍需人工导入。
- 它抓的是「指标口径与算法行为」回归，不替代人工抽检与盲评。
