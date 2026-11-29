# P1 · 角色 Bible 状态

- 状态：已完成（后端 / API / UI / 导出）
- 日期：2026-11-26
- 代码：`darkroom/bible.py`
- 数据：`vault/bibles/<characterId>.json`
- 导出：`vault/exports/lora/<characterId>/` 与 `<characterId>-lora.zip`

## 已完成

- 视图槽：front / side / three_quarter / back
- 表情槽：calm / smile / angry / sad / surprised
- 服装槽：default / alternate，自定义服装描述
- canonical 身份锚点：写入人物卡 `baseImageId`
- 参考组：canonical + 已有视图，最多 4 张
- 镜头生成：canonical 优先；单角色镜头自动带上 Bible 视图参考组
- `dryRun` 只返回 prompt 与参考组，不扣额度
- LoRA 数据集导出：图片 + `metadata.jsonl` + `manifest.json` + README + 许可说明
- UI：人物卡「角色 Bible · 三视图/表情/服装」弹层
- 测试：`tests/test_bible.py`、`tests/test_e2e.py::test_09d_character_bible`

## Prompt 结构

**视图**
```text
[角色外观]。
[年龄/性别护栏]
角色设定图，全身/七分身，白色背景，[正面/侧面/四分之三/背面]视图；
同一角色，保持脸型、五官比例、发型、发色、身材和固定服装一致；
[3D 国漫风格]。
反向约束：…
```

**表情**
```text
[角色半身定妆 prompt]
同一角色的正面半身特写，表情：平静/微笑/…
反向约束：…
```

**服装**
```text
[角色外观]。
[年龄/性别护栏]
同一角色换装：[新服装]；保持脸/发/身材一致；全身/七分身；
[3D 国漫风格]。
反向约束：…
```

## 已知限制

- Bible 生成是一张一张调用；生成四视图需要 4 次额度。
- 生成新视图后，已经准备好的 cast 需要重新 prepare 才会把新参考组带进镜头。
- 参考组上限 4 张；多角色场景优先每人 canonical，不叠加视图。
- LoRA 数据集只负责导出，不训练；训练需要 ComfyUI/SD 环境。
- 许可：导出器只记录 `own`；使用前仍需确认训练/发布权利。

## 下一步 P2

1. Style Bible：全局风格板、色板、负面库。
2. LUT：统一图片/视频调色。
3. 风格相似度评分与 before/after。
