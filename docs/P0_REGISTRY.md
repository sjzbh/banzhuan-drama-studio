# P0 · 资产注册表 v1 状态

- 状态：已完成（后端 / API / CLI / 只读 UI）
- 日期：2026-11-26
- 代码：`darkroom/registry.py`
- 数据库：`vault/registry.sqlite`
- manifest：`vault/registry/manifests/`

## 已完成

- SQLite schema：assets / asset_files / asset_relations / asset_versions / external_refs / registry_seq。
- 内容哈希（SHA-256）与去重；重复导入幂等。
- 许可字段：own / cc0 / cc-by / authorized / unknown。
- 版本与快照：更新资产时递增版本，保存快照。
- 关系：人物→参考图、图片→人物、视频→图片/人物、剧集→人物。
- 旧 vault 导入：人物卡、图片、视频、提示词、剧集、章节、资产卡。
- API：stats / assets / detail / import / export。
- CLI：`python -m darkroom.registry --vault <vault> import|stats|list|show|export`。
- UI：顶栏「注册表」弹层，统计、筛选、详情、导入、导出。
- 测试：`tests/test_registry.py` + `test_09c_asset_registry`。

## 真库导入结果

```text
assets: 83
files: 118
bytes: 10,171,627
type: image 35 / prompt 32 / character 14 / chapter 1 / episode 1
license: own 82 / unknown 1
relations: 49
```

未知许可的 1 条是上传的原剧参考图（`i0029`），这是预期行为；交付项目必须在 P5 质量门禁中拦掉。

## 已知限制

- 只索引现有文件，没有把新导入文件复制进 `registry/blobs/`（P0 先保留路径引用）。
- 列表上限 500；manifest 当前取前 500 条（真库 83 条，暂不受影响）。
- 关系类型是基础集合；后续补 `variant_of`、`used_by_shot`、`style_of`。
- 没有交付 profile / private profile 的物理隔离（P5）。
- 没有相似图去重（只按 SHA 精确去重）。
- 没有图片/视频内容预览接口；UI 当前显示文件清单，不显示缩略图。

## 下一步 Sprint 1

1. 资产列表分页 + 全量 manifest（去掉 500 上限）。
2. registry blob 导入：新文件复制进 `registry/blobs/<sha>`。
3. 关系编辑/补全：`variant_of`、`used_by`、`style_of`。
4. 交付/私用 profile 的 vault 隔离骨架。
5. 角色 Bible（P1）：三视图/表情/服装组生成。
