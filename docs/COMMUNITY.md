# 冷启动与收录 PR 清单

当前状态（2026-12-16）：

- 演示视频：75 秒成片已上传 Release（`banzhuan-demo-v0.3.0.mp4`），录制说明见
  [DEMO.md](DEMO.md)；
- 公开仓库：`main` 与 `v0.3.0` tag 已推送，Release 三平台资产齐全，CI 通过；
- About / topics：已补 `manju`、`comic-drama`、`ai-short-drama`、`mcp`；
- 外部收录 PR（等待维护者审核）：
  - [awesome-ai-drama #5](https://github.com/DU8866-nice/awesome-ai-drama/pull/5)
  - [awesome-ai-short-drama #9](https://github.com/PAMPAS-Lab/awesome-ai-short-drama/pull/9)
  - [awesome-manyu #5](https://github.com/TWO-ICE/awesome-manyu/pull/5)

## 推荐顺序

1. 录制 60–90 秒演示并上传到 Release Assets；
2. push `main` 与 `v0.3.0` tag，确认 CI 全绿、Windows/macOS 包上传；
3. 更新仓库 About / topics（`manju`, `comic-drama`, `seedance`, `seedream`, `mcp`）；
4. 再提交收录 PR，避免清单收录一个没有可运行发布物的仓库。

## 可直接改写的 PR 文案

> 板砖漫剧工坊（Banzhuan Drama Studio）是一个 MIT 许可、本地优先的小说转漫剧
> 工作台：章节 → 节拍/导演分镜 → 人物定妆 → Seedream/Seedance 视频 → 独立配音 →
> ffmpeg 合成 → 质量门禁；数据是 Markdown + JSON，带持久化 SQLite 任务队列与
> 轻量 stdio MCP Server。附 Windows/macOS 便携包与 60–90 秒演示。

已投递目标：

- `DU8866-nice/awesome-ai-drama`
- `PAMPAS-Lab/awesome-ai-short-drama`
- `TWO-ICE/awesome-manyu`

## 反馈循环

- 用 issue 模板收集真实失败；
- 每月把高频问题收敛成一条“从导入到成片”的可复现路径；
- 不再把未验证的“已支持”写进 README；口型、配速等边界写实测结论。
