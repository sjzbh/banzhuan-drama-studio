# 成本核算（COSTS）

> 代码：`darkroom/cost.py`　CLI：`tools/cost_report.py`　测试：`tests/test_cost.py`
> 账本：`vault/costs/ledger.jsonl`　API：`GET /api/costs?episodeId=`、`GET /api/episodes/{id}/costs`

## 记什么

每条账本事件仍是 append-only JSONL，保留旧字段（`at / kind / provider / model / units / episodeId / sceneId / label`）；
新增的 `metadata` 字段：

| 字段 | 说明 |
|---|---|
| `unitPrice` | 记账时的单价（元） |
| `amountYuan` | 这次调用的估算金额（元） |
| `seconds` / `billableSeconds` | 视频计费秒数（生成请求时长，4–15s） |
| `estimated` | 没有显式秒数、回退默认时长估算的标记 |

**单价单位**（`settings.costPrices`，元）：

| kind | 单位 | 内置默认价 | 说明 |
|---|---|---|---|
| `image` | 元/张 | `0.25` | Seedream 约估 |
| `video` | 元/秒 | `1.5` | 与 `VIDEO_PRICE_PER_SECOND_YUAN` 一致（720p 约 ¥7.56/5s） |
| `audio` | 元/次 | `0.09` | Seed-Audio 约估 |
| `text` | 元/次 | `0.0` | 文本调用默认不估算 |

设置示例（`PUT /api/settings` 或 `vault/settings.json`）：

```json
"costPrices": {"image": 0.3, "video": 1.6, "audio": 0.1}
```

只接受非负数，未知 kind 会被丢弃；没有覆盖的 kind 用内置默认价。
新事件把写入时的单价与金额锁在 `metadata` 里，之后改设置不会改写历史账。

## 单集成本报告

`GET /api/episodes/{id}/costs` 或 `EpisodeService.cost_report(episode_id)` 返回：

| 字段 | 说明 |
|---|---|
| `generatedSeconds` | 本集视频生成秒数合计（各镜/各段请求时长之和） |
| `usableSeconds` | 可用秒数：已合成取 `finalDuration`；否则按 `useWindow` / 一镜多段帧距 / 实际素材时长之和（没有素材时回退计划时长） |
| `finalSeconds` | 最终成片时长（没有成片时等于 `usableSeconds`） |
| `yuanPerUsableSecond` | 元/可用秒 = 总花费 ÷ 可用秒数 |
| `yuanPerMinute` | 每分钟成片成本 = 元/可用秒 × 60 |
| `usableRatio` | 剪辑利用率 = 可用秒数 ÷ 生成秒数 |
| `video.attempts` | 视频生成尝试次数（按账本 `units`） |
| `video.rerolls` | 重抽次数：同一目标（`sceneId`，分段为 `sceneId:segmentId`）第 2 次及以后的尝试 |
| `video.reworkRate` | 返工率 = 重抽次数 ÷ 尝试次数 |
| `video.usableClips` / `plannedClips` | 已有视频文件的片段数 / 应有片段数（分段按段计） |
| `spend.totalYuan` / `spend.byKind` / `spend.byProvider` | 估算花费合计与分类 |
| `billable.videoSeconds` | 计费视频秒数（新事件用请求时长；旧事件回退 `default_video_duration`） |
| `estimatedEvents` | 账本里按当前配置估算的旧事件条数 |
| `pricing` | 本次报告生效的单价表 |

`GET /api/costs?episodeId=` 的旧字段 `events / totals / byProvider / recent` 保持不变，
新增 `spend / billable / pricing / estimatedEvents`。

## CLI

```bash
python3 tools/cost_report.py --vault <vault> --episode ep0001
python3 tools/cost_report.py --vault <vault> --episode ep0001 --json
```

输出示例：

```text
ep0001 成本报告 · 成本测试集
  调用 5 次：video 4 / image 3
  估算花费 ¥30.75（video ¥30.00 / image ¥0.75）
  生成 20.00s → 可用 3.50s ｜ 剪辑利用率 17.5%
  元/可用秒 ¥8.79 ｜ 每分钟成片 ¥527.14
  视频尝试 4 次，重抽 1 次，返工率 25.0%，可用片段 3/3
```

只读账本与 episode JSON，不生成、不花钱。

## 向后兼容

- 旧账本事件没有 `amountYuan / unitPrice / seconds` 时照常可读：按读取时生效的
  `costPrices` 计算，视频缺秒数时按 `default_video_duration` 估算，并计入 `estimatedEvents`。
- 旧字段语义不变（`totals` / `byProvider` 仍是 `units` 计数）；短视频 `cost_summary`
  继续用 `metadata.seconds` 统计 `videoSeconds`。
- 生成调用（按镜、按段、长镜头链、短视频镜头）在记账时写入实际请求秒数。

## 边界

- 金额是**估算/对账**口径，不是账单导入；套餐/渠道折扣/失败退款不在账本里体现。
- 重抽靠账本 `sceneId` 分组推断：手工删除账本或不同 `sceneId` 命名会低估重抽次数。
- 可用秒数在未合成时是计划/剪窗数；成片后以 `finalDuration` 为准。
- 固定黄金集里的成本指标回归见 [GOLDEN_REGRESSION.md](GOLDEN_REGRESSION.md)。
