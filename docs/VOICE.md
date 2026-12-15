# 配音（VOICE）

> 历史提示：2026-11-29 曾把配音迁出到独立的数字人项目；2026-12-05 起已接回
> 漫剧流水线。当前入口是 06 视频卡的「配音 / VOICE ↗」，实现与数据都在本仓库。

当前状态：

- 声音卡、自动选角、逐句计划、整集配音、单句试配/精修、时长适配、混音与 QC 都已接回。
- 本地 TTS 引擎（IndexTTS / CosyVoice3 / GPT-SoVITS）是可选路径，模型/venv 放在
  用户自己的 `voiceRoot` 或环境变量指向的目录；不要求、也不假设某个固定盘符。
- 默认云端路径是 `doubao-api`（Seed-Audio，共用 ARK Key）。
- 产品边界是「逐字可控配音与音色一致」，不是口型同步；见 [LIPSYNC.md](LIPSYNC.md)。

接口清单见 [API.md](API.md) 中自动生成的索引；详细字段见
[VOICE-DUB.md](VOICE-DUB.md)、[VOICE-CARDS-LIBRARY.md](VOICE-CARDS-LIBRARY.md)。
