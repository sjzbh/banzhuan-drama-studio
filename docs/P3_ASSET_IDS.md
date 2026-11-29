# P3 · 资产 ID 分镜状态

- 状态：已完成（场景/道具/角色/画风/LUT 快照、校验、API、UI 标签）
- 日期：2026-11-26
- 代码：`darkroom/pipeline.py`、`darkroom/http_api.py`

## 已完成

- 场景卡：`SCN-0001`
- 道具卡：`PRP-0001`
- 角色卡：`CAST-0001`（集内快照；真实人物卡仍用 `c0007`）
- 每镜写入：
  - `assetRefs`：完整快照
  - `sceneAssetId`
  - `propAssetIds`
  - `castRefs`：`name / assetId / characterId / lookId`
  - `styleId`
  - `lutId`
- 镜头提示词附加“镜头资产快照：…，只允许这些资产出现”。
- `validate_scenes`：
  - 场景资产不存在 → error
  - 道具资产不存在 → error
  - 角色已绑定但人物卡不存在 → error
  - 角色尚未 prepare → warning
  - 画风快照与当前剧集不一致 → `style_asset_mismatch` error
- 角色 prepare 后会回填该角色在所有镜头的 `castRefs.characterId / lookId`。
- API：`GET /api/episodes/{id}/assets`
- UI：分镜卡显示 `SCN / PRP / 角色 / LOOK / STYLE / LUT` 标签。

## 设计取舍

- LLM 仍输出“角色名 / 场景名 / 道具名”，由应用在拆镜头时解析成稳定 ID。这样模型不需要记住内部编号，也不会把编号写错；解析/快照由确定性代码完成。
- 快照保存的是“当时引用的是什么”，所以后续改名/换图不会悄悄改变已确认镜头的含义。
- `lookId` 目前用该角色当前参考图 ID（Bible canonical / 主参考）；未来可升级为独立 `LOOK` 资产。
- `lutId` 使用 LUT 文件名；合成仍读取当前 LUT，方便整体调色重跑。

## 已知限制

- 旧项目/旧镜头没有快照，只有新拆的镜头才有完整 `assetRefs`；旧镜头会按名字校验。
- 场景/道具 ID 是集内稳定 ID，不是跨集全局资产库 ID。
- 角色 `CAST` 是集内快照；真实人物卡仍是 `c0007`。
- 资产许可检查仍未接入 `registry`（P5 质量门禁）。
- UI 目前只显示 ID，不支持直接替换场景/道具/角色；替换需要改节拍或重拆。

## 下一步 P4

1. 关键帧生成：候选 + 评分 + 锁定。
2. 首帧/尾帧、镜头链。
3. 连续性检查。
4. 失败重试与成本统计。
