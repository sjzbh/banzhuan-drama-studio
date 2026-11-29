# P2 · Style Bible + LUT 状态

- 状态：已完成（后端 / API / UI / 合成 LUT）
- 日期：2026-11-26
- 代码：`darkroom/style_bible.py`
- 数据：`vault/style_bible.json`（全局）；`vault/style_bibles/<项目>.json`（项目覆盖）
- LUT：`vault/luts/*.cube`

## 已完成

- 风格板：`boardImageIds`，记录 3–5 张风格参考图，只做记录/预览，不当身份参考。
- 色板：`#RRGGBB` 列表，进入 prompt suffix。
- 补充提示词：`promptSuffix`，进入人物图 / Bible / 分镜提示词。
- 负面库：`negativeTerms`，追加到反向约束。
- LUT：上传 `.cube`，校验 `LUT_3D_SIZE`，保存到 `vault/luts/`。
- 项目覆盖：`projectId` 写入 `style_bibles/<id>.json`，读取时合并全局。
- 合成：每镜 scale/pad 后加 `lut3d=file=...:interp=trilinear`，只影响成片，不改写原图。
- UI：顶栏「风格」弹层：名称、画风、色板、prompt suffix、负面词、风格板上传/删除、LUT 上传、开关、保留预览。
- 测试：`tests/test_style_bible.py`、`tests/test_e2e.py::test_09e_style_bible`。

## API

```http
GET  /api/style-bible?projectId=
PUT  /api/style-bible
POST /api/style-bible/upload-lut
```

## 合成滤镜

```text
[0:v]scale=1280:720...,pad=...,setsar=1,fps=24,
lut3d=file='C\:/.../luts/style-xxxxxxxx.cube':interp=trilinear[v0]
```

- Windows 路径用正斜杠 + 转义冒号。
- LUT 在 scale/pad 之后、concat 之前应用，所有镜头一致。
- 字幕在 LUT 合成之后单独烧录，避免字幕被 LUT 偏色。

## 已知限制

- LUT 只影响最终视频；已有图片/缩略图不重新调色。
- LUT 强度没有单独参数；要弱化需另做混合节点。
- 风格板目前只是记录，不会作为图像参考传给 Seedream；真正锁风格需要后续的 style reference 槽位或 LoRA。
- 项目覆盖目前以 API/数据为主，UI 默认编辑全局；项目选择后续补。
- 合成时 LUT 文件不存在/非法会直接报 ffmpeg 错，已通过上传校验尽量提前拦截。

## 下一步 P3

1. 资产 ID 分镜：LLM 输出 cast/scene/prop/style/LUT ID。
2. shot schema 校验：资产存在/许可/时长。
3. UI 资产选择与替换。
4. 禁止自由文本漂移。
