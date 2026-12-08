# 导演风格库（一导一 MD，按工序切片）

## 它解决什么

同一套导演风格，在三种模型面前需要三种颗粒度：

| 工序 | 谁来用 | 只给什么 | 不给什么 |
|---|---|---|---|
| 导演计划 / 拆镜头 | 文本模型 | **核心风格**一句话 | 摄影机、胶片、滤镜、焦段、调色、英文后缀 |
| 关键帧 / 视频 | 图像 / 视频模型 | 视觉特征 + 调色启示 + 镜头参考 + 英文后缀 | 导演姓名、叙事规则 |
| 调色 | 调色 / 合成 | **调色启示** | 视觉特征、机型 |

把整份风格一次性塞给语言模型，会出现两类问题：

1. 模型把“摄影机 Sony VENICE 2 / 调色降低对比度”当成画面内容写进 coverage，
   导演计划从“怎么拍”变成“怎么调色”；
2. 同一句话在画风预设、导演风格、项目风格圣经里各说一遍，模型只能取中间值，
   2.5D 漫剧会被拉回实拍，或者反过来。

所以库里一份 MD 有九个字段，程序按 `stage` 只取该取的那一段。

## 文件在哪

- 内置库：`提示词包/导演风格库/*.md`（随源码分发，15 位导演）
- 本地覆盖：`<vault>/director_styles/*.md`（同名 `key` 覆盖内置，改词不用改代码）
- 解析器：`darkroom/director_styles.py`
- PDF 导入：`tools/build_director_styles.py`

## 一份 MD 的写法

```markdown
---
key: ang-lee
label: 李安
english: Ang Lee
pack: 导演调色
works: 《卧虎藏龙》《断背山》《少年派》
---

# 李安 · Ang Lee

## 核心风格
东西方柔和色彩融合，温润低反差，自然光诗意氛围感

## 视觉特征
低对比柔和光影，绿色 / 暖棕为主调；东方山水朦胧雾感、西部旷野暖金；
肤色通透温润，无生硬明暗；冷暖缓慢过渡，无强烈色彩冲突

## 调色启示
降低全局对比度，高光柔滚，阴影提亮加浅绿 / 暖棕；避免极端色，色彩过渡平缓自然

## 摄影机
Sony VENICE 2

## 胶片制式
ARRI LogC

## 滤镜
Soft FX 1/2，Skylight 1A

## 焦距
80mm

## 光圈
f/1.8

## 提示词后缀
Ang Lee aesthetic, east-west blended soft color grading, gentle low contrast,
misty natural volumetric light, muted emerald and warm ochre tones,
creamy natural skin, dreamy haze, poetic tranquil atmosphere,
wide natural landscape framing
```

规则：

- **核心风格一句话**。只写气质，不写机型、胶片、滤镜、焦段、调色工具。
- **视觉特征**只写光影、色彩、材质；不重复核心风格，不写构图和人物五官。
- **调色启示**只写调色动作；不重复视觉特征。
- **技术字段**各自独立，不要塞进核心风格。
- **提示词后缀**只写英文，给图像模型；不写中文解释。
- **反向词可选**：只写这一套 look 的负向（例如“不要糖果色、不要死黑”），
  不要写“卡通 / 动漫 / 3D”这类媒介负向——媒介负向归画风预设，写在这里会和
  2.5D 漫剧画风打架；没有就删掉这一行。
- 字段缺失时程序自动跳过，不会拼出 `None` 或空行；但缺 `核心风格` 的条目不会进导演计划。
- **2.5D / 国漫项目**：如果画面被「摄影机 Sony VENICE 2 / 胶片 ARRI LogC」拉向实拍，
  直接删掉该 MD 的「摄影机」「胶片制式」两节；程序会跳过空字段，视觉、调色、滤镜、
  焦段、光圈和英文后缀仍然生效。

## 应用里怎么走

### 02 · 导演计划

卡片工具栏多了 `DIRECTOR / 导演风格` 下拉，值存在
`episode.settings.directorStyle`。选中后，卡片里会显示两段只读预览：

- 导演计划实际收到的：只有核心风格；
- 关键帧/视频实际收到的：视觉 + 调色 + 镜头参考 + 后缀。

生成导演计划 / 拆镜头时：

- `EpisodeService.direct_beat`
- `EpisodeService.breakdown_beat`

两处都只拼：

```
导演风格：{核心风格}
```

并且**不再拼画风预设的长描述**（`统一视觉`）。画风预设继续负责媒介
（2.5D / 国漫 / 水墨），导演风格只负责气质，两者不在同一条提示词里抢同一格。

### 关键帧 / 视频

- `_keyframe_prompt`：在 `画风` 之后追加
  `导演风格（只影响光影、色彩和景深，不改变画风媒材）`，内容是
  视觉特征 + 调色启示 + 镜头参考 + 英文后缀。
- `_scene_prompt` / `_scene_prompt_lean`：只追加视觉特征 + 调色启示，
  不重复机型和后缀（它们在关键帧里已经说过）。
- `_scene_asset_prompt`：场景空镜同样拼一份更短的图像切片。

### 和项目风格圣经同时用时

导演风格和「风格圣经 / 项目风格补充词」都能写色彩与光线，**同一件事只留一个主述**：

- 想用导演的调色：风格圣经的 `promptSuffix` 留空，或用它写导演没覆盖的东西（例如具体场景的材质）。
- 想用项目自己的色板：选一个色彩方向不冲突的导演，或者在导演 MD 里删掉「视觉特征 / 调色启示」。
- 不要让两边同时写“高饱和”和“低饱和”、“暖金”和“冷蓝”；模型不会挑一个听，它会取中间值。

## 新增一位导演

1. 复制 `提示词包/导演风格库/` 里任意一份 MD；
2. 改 front matter 的 `key`、`label`、`english`、`works`；
3. 按九个小节填词；不想写的小节直接删；
4. 重启服务，或直接刷新页面（库按文件 mtime 自动重读）。

不需要改 Python 代码。`vault/director_styles/` 里的同名 `key` 会覆盖内置版本，
适合“只在当前项目改词”。

## 从 PDF 重新导入

```bash
python tools/build_director_styles.py \
  --pdf "…/15 位电影导演调色风格 AI 提示词模板.pdf" \
  --out "提示词包/导演风格库"
```

脚本会：

- 按 `1. 导演（English）` 切块；
- 把 PDF 在句中硬换的行接回去（中文直接接、英文补空格）；
- 校验九个字段是否齐全，缺字段会在 stderr 列出；
- 生成一个 `README.md` 索引。

## 命令行

```bash
python -m darkroom.director_styles list
python -m darkroom.director_styles show ang-lee
python -m darkroom.director_styles compose ang-lee --stage director
python -m darkroom.director_styles compose ang-lee --stage image
python -m darkroom.director_styles compose ang-lee --stage grade
```

`compose` 输出就是应用会拼进提示词的那一段，可以拿去别的模型/脚本里复用。

## 和旧「导演调色」画风包的关系

0.2.0 的 `vault/styles/extra_styles.json` 里可能还有一包 `pack: 导演调色`
（由 `darkroom/stylepack.py` 从 PDF 生成，字段在 PDF 换行处被截断）。
它和本库职责重叠，而且会出现在「画风预设」下拉里，和导演风格下拉打架。

建议清掉：

```bash
python tools/migrate_director_pack.py --vault <vault> --dry-run
python tools/migrate_director_pack.py --vault <vault>
```

只删除 `pack == "导演调色"` 的条目，`视觉风格` 包和其他画风不动；文件会先备份。
