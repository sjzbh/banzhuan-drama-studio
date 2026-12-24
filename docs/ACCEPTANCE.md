# 交付验收清单

- 版本：`0.1.0`
- 日期：2026-11-26
- 交付对象：创作者本人
- 交付物：板砖漫剧工坊软件（不是某部漫剧）

## 1. 代码与测试

- [x] P0 资产注册表：SQLite/哈希/许可/关系/CLI/API
- [x] P1 角色 Bible：三视图/表情/服装/canonical/LoRA 数据集导出
- [x] P2 Style Bible + LUT：风格板/色板/负面库/合成 LUT
- [x] P3 资产 ID 分镜：SCN/PRP/CAST/LOOK/STYLE/LUT 快照
- [x] P4 关键帧候选：评分/首帧/尾帧/首帧注入
- [x] P5 质量门禁：11 道门（含镜头契约）/交付包/成本/headless
- [x] P6/P7 交付 profile 标记、首次打开向导、包校验
- [x] 全套测试通过（以最后一次 `Ran ... OK` 为准）

## 2. 包检查

```bat
python tools\verify_package.py --root "dist\板砖漫剧工坊-0.1.0\板砖漫剧工坊-0.1.0-便携版\板砖漫剧工坊"
```

必须输出：

```text
PASS: package contains no vault/private data
```

检查项：

- [x] 含 `板砖漫剧工坊.exe`
- [x] 含 `_internal/web/index.html`
- [x] 不含 `vault/`、`images/`、`characters/`、`episodes/`、`chapters/`
- [x] 不含 `.secrets.json`、`settings.json`、`registry.sqlite`
- [x] 不含 API Key
- [x] 不含私用续作素材

## 3. 隔离验收

- [x] 安装包默认不携带任何 vault
- [x] `--profile private` / `--profile delivery` 未指定 `--vault` 时使用不同目录
- [x] 显式 `--vault` 优先
- [x] `profile=private` 项目被交付门禁阻断
- [x] 角色带 `私用/private` 标签被阻断
- [x] 未知许可 delivery 阻断
- [x] 交付包只含成片/字幕/manifest

## 4. 首次打开

- [x] 首次打开向导可见
- [x] 向导不消耗模型额度
- [x] 示例数据可关闭（`--no-seed`）
- [x] 设置页可配 Key，Key 不回显
- [x] 顶栏显示 profile 徽标

## 5. 已知限制（交付时说明）

- LUT 只作用于最终视频，不回头改图片。
- 风格板只是记录，不是图像 style reference。
- 连续性评分只做色板接近度，不做人脸 embedding。
- 交付包是内容交付；软件安装包单独发布。
- 本地无登录鉴权，不能暴露到公网。
- 私用/交付是 profile 目录 + 门禁隔离，不是加密沙箱。

## 6. 签名

- 构建人：
- 构建时间：
- 安装包 SHA256：
- 便携版 SHA256：
- 验收人：
- 验收时间：

