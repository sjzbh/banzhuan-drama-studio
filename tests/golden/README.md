# 黄金集数据

离线和固定的回归夹具，入口是 `tools/golden_regression.py`，说明见
[`docs/GOLDEN_REGRESSION.md`](../../docs/GOLDEN_REGRESSION.md)。

- `fixture/`：最小 vault（episode、人物卡、图片、成本账本），运行时复制到临时目录，不会被原地修改；
- `frames/`：首尾帧一致性与色板接近度用的固定 PNG；
- `costs.json / quality.json / scoring.json / motion.json / keyframes.json`：各类固定输入；
- `expected.json`：期望指标，支持精确值、`{"min","max"}` 区间、按 id 对齐的列表。

```bash
python3 tools/golden_regression.py            # 跑回归并与 expected.json 比对
python3 tools/golden_regression.py --json     # 输出稳定 JSON 报告
```
