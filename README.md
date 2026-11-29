# 板砖漫剧工坊 · Banzhuan Drama Studio

[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)

一个本地优先的**提示词 × 影像 × 视频 × 人物卡 × 漫剧流水线**工作台。按序号把提示词存成可手改的 Markdown 文件，用多维分类和本地混合检索快速找到它，在中间的纸面上直接修改，然后一键送到 **Seedream** 出图；选一帧影像作为首帧，再把提示词交给 **Seedance** 生成视频。人物卡把同一个角色的脸、服装、表演方式、参考图和提示词留在同一个档案里；流水线则把一章小说拆成角色、分镜、场景视频，最后在本机用 ffmpeg 合成一段漫剧。

当前示例库：**32 条原创示例提示词 · 5 张人物卡 · 20 张程序化占位样张 · 10 个可扩展分类维度**。占位图明确标注 `SAMPLE / 程序化占位`，不是 AI 生成结果，也不是第三方图片。

![检索台](docs/screenshots/workbench.png)

> 界面截图使用内置程序化占位样张；真实调用 Seedream / Seedance 需要配置自己的火山方舟 API Key，章节分析默认需要 DeepSeek API Key。

## 下载（免安装）

不想装 Python 的话，直接下打包版（[全部版本](https://github.com/sjzbh/banzhuan-drama-studio/releases/latest)）：

| 平台 | 文件 | 说明 |
| --- | --- | --- |
| Windows x64 | `banzhuan-studio-0.1.0-Windows-x64.zip` | 解压双击 exe，已内置 ffmpeg |
| macOS 苹果芯片 | `banzhuan-studio-0.1.0-macOS-arm64.zip` | 首次右键 →「打开」放行 |
| macOS Intel | `banzhuan-studio-0.1.0-macOS-x64.zip` | 同上；合成漫剧需 `brew install ffmpeg` |
| Android | — | 暂无安装包：这是本地 Python 服务 + 浏览器界面，需要移植，见 [packaging/README.md](packaging/README.md#为什么没有-android)。现在可以用手机浏览器连电脑上的服务 |

打包版**没有代码签名**：Windows 首次运行会出 SmartScreen「未知发布者」，macOS 会被 Gatekeeper 拦一次；两个包里的 `使用说明.txt` 都写了怎么放行。

想改代码或自己构建，看下面的「30 秒启动」。打包说明在 [packaging/README.md](packaging/README.md)。

## 移动端（Android）

Android 版正在做技术方案，还没有安装包：

- [技术选型](docs/ANDROID.md)：Chaquopy 内嵌 Python + WebView 壳 + FFmpegKit，对比了 BeeWare / Kivy / 原生重写 / PWA
- [架构设计](docs/ANDROID-DESIGN.md)：工程结构、启动时序、Python ↔ Kotlin 桥、数据与后台任务
- [实施计划](docs/ANDROID-PLAN.md)：里程碑、工期、风险、测试与发布

过渡方案：手机浏览器连电脑上的服务，或 Termux 里直接跑（见 [packaging/README.md](packaging/README.md#为什么没有-android)）。

---

## 目录

- [30 秒启动](#30-秒启动)
- [界面与工作流](#界面与工作流)
- [漫剧流水线](#漫剧流水线)
- [为什么叫「板砖漫剧工坊」](#为什么叫板砖漫剧工坊)
- [检索与 RAG](#检索与-rag)
- [分类系统](#分类系统)
- [种子工作流：Seedream + Seedance](#种子工作流seedream--seedance)
- [文件结构与备份](#文件结构与备份)
- [HTTP 接口](#http-接口)
- [开源项目调研与取舍](#开源项目调研与取舍)
- [测试](#测试)
- [安全与限制](#安全与限制)
- [License](#license)

---

## 30 秒启动

要求：Windows / macOS / Linux，Python **3.10+**，[Pillow](https://python-pillow.org/)（生成缩略图与程序化样张）和 [pypdf](https://pypdf.readthedocs.io/)（解析 PDF；其它文档格式不依赖额外库）。使用“合成漫剧”还需要本机 `ffmpeg` 与 `ffprobe` 在 PATH 中；只使用检索、出图和人物卡不需要 ffmpeg。

```powershell
git clone https://github.com/sjzbh/banzhuan-drama-studio.git
cd banzhuan-drama-studio
python -m pip install -r requirements.txt

# 方式一：双击 start.bat
# 方式二：
.\start.ps1

# 方式三：
python server.py
```

然后打开 **http://127.0.0.1:8765/**。默认只监听本机回环地址，不会把档案暴露到局域网。

首次启动会自动创建 `vault/`：

```text
vault/
  prompts/          0001-放学后的窗边.md ...
  characters/       0001-林见夏.md ...
  images/           0001-放学后的窗边.jpg + 同名 .json 元数据
  thumbs/           缩略图
  videos/           Seedance 成片 + 同名 .json
  tasks/            Seedance 任务状态
  episodes/         漫剧项目 JSON + 每场视频 / 最终成片
  taxonomy.json     分类维度与分类值
  settings.json     模型与接口地址（不含密钥）
  .secrets.json     API Key（仅本机，不入库、不返回给浏览器）
  .seeded           示例库标记
```

常用参数：

```powershell
python server.py --port 8766                  # 换端口
python server.py --host 127.0.0.1             # 默认；改成 0.0.0.0 前先看“安全与限制”
python server.py --vault D:\my-prompt-vault   # 自定义数据目录
python server.py --no-seed                    # 空库启动
python server.py --no-browser                 # 不自动打开浏览器
```

想恢复内置示例库：关闭服务，备份并删除 `vault/`，重新启动即可。

---

## 界面与工作流

### 01 · 检索台

![工作台](docs/screenshots/workbench.png)

四栏，从左到右：

1. **档案索引**：`人群 / 画风 / 镜头 / 场景 / 光线 / 情绪 / 画幅 / 构图 / 用途 / 年代` 十个维度，支持多值组合筛选。计数是“当前检索条件下的可用数量”。
2. **快速检索**：输入自然中文或英文关键词。左侧结果带缩略图、分类与序号，点击切换。
3. **提示词纸面**：中间米白纸面上的正文可以直接修改，自动保存（约 1.6 秒防抖），也可以 `Ctrl/⌘ + S` 手动保存。标题、分类、标签、反向提示词、拍摄备注都可编辑。
4. **出图台**：当前提示词的关联影像、画幅、模型、Seedream 生成按钮；选中的首帧可直接送进 Seedance。

`RAG 参考` 会从本地索引取回语义上邻近的提示词，作为修改或重组提示词的参考。

### 02 · 影像档案

![影像档案](docs/screenshots/archive.png)

- 接触印相式图墙，按序号 / 入库时间 / 相关度排序。
- 图片与关联提示词一起被检索：找“雨夜、女性青年、霓虹”，也会命中关联了这些词的影像。
- 右侧检查器可看大图、关联提示词、分类、来源和已生成视频；点击图片进入全屏预览。
- 关联提示词在这里也能直接修改并保存。
- 选中一帧，可以直接用这帧作为 Seedance 的首帧。

### 03 · 分类词典

![分类词典](docs/screenshots/taxonomy.png)

新增维度或分类值后，检索台的筛选器会立即出现新项，不需要改代码。也可以直接改 `vault/taxonomy.json`，刷新页面后会重新载入。

### 04 · 人物卡

![人物卡](docs/screenshots/characters.png)

- 每人一张可手改的 `.md` 人物档案：姓名、人群、标签、一句话、**脸 / 头发 / 身材 / 上装 / 下装 / 鞋袜 / 配饰**、性格与表演、背景、备注。原文没写到的项可以留空，不会被“未描写/普通”占位。
- **定妆拆项**：`FACE` 只写脸型/五官/肤色/年龄感，`HAIR` 只写发色/长度/发型，`BODY` 只写身高/体型/体态；服装拆成 `TOP` 上装、`BOTTOM` 下装、`SOCKS` 袜子、`SHOES` 鞋子、`ACCESSORIES` 配饰。生成角色图时按 `头发，上装，下装，鞋袜，配饰，脸。身材` 组合；一句话、表演、背景、备注都不进定妆提示词。原文里的动作、处境、关系、情绪、比喻（如“被绑架”“被绑后衣着凌乱”“丢进人群不显眼”）不要写进这些字段。
- **身份码**：姓名、人群、脸、身材会生成一个 `CHR-XXXXXXXX` 身份码，点击即可复制。发型、服装、发饰、参考图和分镜变化都不会改变身份码；改脸或身材才会生成新码。**定妆字段里不要写画风词**——画风由项目预设决定；旧卡里的画风词可以在人物卡里一键移除。
- **旧卡迁移**：旧版给人的是一段 `APPEARANCE` 散文。新版本会在人物卡里显示旧描述，并提供“按旧描述拆成脸/发/身材/上装/下装/鞋袜/配饰”；填好后旧描述不再进入新的定妆提示词。
- **同角色变装**：用已有关键参考图作为 Seedream 5.5 的 `image` 参考，只换服装、发饰与配饰，脸和身体保持不变。变装只使用**同一画风**的定妆图作身份参考；生成结果自动加入同一人物卡，并带 `造型:<名字>` 标签。
- **自动流水线（P6）**：漫剧页「自动叙事 + 拆镜」或 `POST /api/automation/run` / `python -m darkroom.automation`，自动完成：AI 叙事排序 → 导演计划（知识库+动作模板）→ 拆镜头 → 质量门禁。叙事顺序由 AI 自动应用；mixed 节拍自动保守保留原顺序并记录原因。付费图片/视频阶段需显式 `allowPaid`，默认不产生费用。文档：[AUTOMATION.md](docs/AUTOMATION.md)。
- **叙事时间线（P6）**：漫剧页「叙事重构 ↗」先分析节拍是现在/回忆/混合，再推荐保持原文、回忆前置、回忆集中或现在/回忆交错。AI 只给方案，人确认后才改变节拍和已有镜头顺序；不改台词、不重新生成视频。混合节拍会建议先拆再排，回忆/现在用色温、画幅、颗粒等视觉处理区分。API：`POST /api/episodes/{id}/narrative-plan`、`narrative-apply`。
- **导演知识库 / 动作拆解（P6）**：给导演节点注入镜头语法规则（180 度轴线、30 度/景别差、先建立空间、一镜一主动作、动作中剪辑、空间连续、物理机位、对话覆盖、自然表演、长镜头动机、未成年安全）。识别「破门抢人 / 追逐 / 冲突」时自动给最低 coverage 模板；LLM 少拆时程序补足。漫剧页「导演知识库 ↗」可看规则，节拍卡会显示「动作模板」。对旧项目，找到问题节拍点「重拆」即可应用新结构；不需要重分析整章。
- **质量门禁 / 交付 / 成本（P5）**：漫剧页「质量门禁 / 成本」跑 9 道门：项目 profile、身份、资产、画风、许可、连续性、时长、表情（喜剧集软检查）、交付；交付模式还要求所有分镜视频和最终成片存在。错误阻断、警告可见。项目可设 `profile=private` 禁止交付；角色带 `私用/private` 标签也会被拦。通过后交付包只含 `final.mp4`、字幕和 manifest，未知许可/私用内容不会进入。成本账本只记调用次数不记价格。headless：`python -m darkroom.headless --vault <vault> --episode ep0001 --mode delivery --deliver`。
- **关键帧候选（P4）**：分镜卡点「关键帧」生成 1–4 张单帧候选，带色板接近度评分；选一张设为首帧/尾帧后，视频生成会把它作为 Seedance 首帧。提示词区分「长镜头衔接帧」和「本镜关键帧」：前者要求无缝续接，后者只锁起始画面、不锁动作。候选进入图片库，不改写原视频。
- **资产 ID 分镜（P3）**：拆镜头时把名字解析成 `SCN / PRP / CAST` 卡片 ID，并在每个镜头保存 `assetRefs` 快照（场景、道具、角色、画风、LUT）。镜头提示词会明确“只允许这些资产出现”。生成前检查场景/道具/角色资产是否存在；角色尚未准备时是 warning，画风快照不一致则直接报错。`GET /api/episodes/{id}/assets` 可取整集资产清单。
- **风格圣经（P2）**：顶栏「风格」固定全片风格：风格板（3–5 张参考图，只记录不锁身份）、色板、补充提示词、负面库和 LUT。`promptSuffix` 会进入角色图、Bible 和分镜提示词；`negativeTerms` 追加反向约束；`.cube` LUT 在 ffmpeg 合成时套用，不改写原图。项目可以单独覆盖全局风格，LUT 只影响成片。
- **角色 Bible（P1）**：人物卡里点「角色 Bible · 三视图/表情/服装」，生成正面 / 侧面 / 四分之三 / 背面，再补表情和备用服装；结果自动进入人物卡。选一张设为 **canonical（身份锚点）** 后，Bible 参考组会用于后续生成：canonical 优先，单角色镜头最多再带 3 张视图参考。可导出 `vault/exports/lora/<角色>-lora.zip`，含 `metadata.jsonl`、manifest、README 和许可说明。生成四视图会消耗 4 次 Seedream 额度，建议先预览 prompt。
- **参数工坊（脸 / 发 / 服饰）**：人物卡里点「参数工坊 · 脸/发/服饰」，按年龄阶段、性别、脸宽、脸长、下颌、脸颊、眉毛粗细/眉形、眼睛大小/眼型/瞳色、鼻梁/鼻头、唇形/唇色、肤色/腮红、发色/发长/刘海/发型/发质/发饰、服装预设、背景/光线/皮肤质感/眼神光逐项调节。每个选项只对应一句可检查的提示词片段，右侧实时预览完整提示词。可以上传一张原图作参考，再把结果生成成**一张新人物卡**；也可以勾选「只建卡，不生成图」先铺参数矩阵，不消耗图片额度。**人物卡页的「从模板建卡」不需要基础卡和外部参考图**：选青年男性 / 少年男主 / 少女 / 老年男性预设，生成第一张图后，这张图自动成为新卡的身份锚点，后续变装、年龄变化都从它衍生，不必每部新剧重新找参考角色。新卡会复制基础卡的故事字段，标签里写 `参数实验 / LAB / 源自:基础卡`，备注里保存完整参数 JSON，便于以后复现。
- **按画风定妆**：同一个角色可以分别保存「2.5D 半写实」「日漫赛璐璐」「水墨国风」等多组定妆图；每张图记录自己的 `styleKey`，人物卡详情会按画风分组显示。生成角色图时选择画风，只会新增/更新该画风的定妆，不覆盖其他画风。流水线只复用当前集画风对应的那张参考，接错了画风会直接标红拦住，而不是悄悄拿旧图开拍。
- **流水线复用**：分析章节时会先按 identityCode / 姓名匹配已有角色卡；命中后只回填**当前画风**的定妆图，不再请求新的角色图。没有当前画风定妆的角色才进入准备阶段；切换画风后角色会被标记为「画风待重做」，可单个重做或一键批量重做。当前匹配是文本身份码匹配，不是人脸向量检索；改脸/身材会生成新的身份码。
- **同角色多形态**：性转、变身、易容、年龄突变这类「同一个人、不同外形」的角色，分析时会拆成多条 cast（如 `星瑕·变身前` / `星瑕·变化后（待揭晓）`），各自建人物卡、各有独立身份码与参考图；节拍和分镜按 `formChangeAt` 自动引用对应形态。原文没写到变身后的外形时，在分析框的「改编设定」里写一句（如“主角喝下药水后变成女生”），模型会输出 `原文尚未描写，待补：` 的占位卡，等你在人物卡里补外形。
- **选择主参考**：同一画风的参考图按人物卡里的顺序排列，第一张有效图就是流水线和变装在该画风下的主参考。把某个造型拖到第一位，下一部同画风漫剧就会优先使用它；变装完成后也可以直接点“设为主参考”。
- 点击封面或参考图缩略图会打开**大图预览**；在大图里可以直接“在影像档案中查看”或打开原始文件。影像档案里点击大图也会进入同一种预览。

![同角色变装](docs/screenshots/wardrobe-variant.png)
- 参考图是**角色身份锚点**，不是视频首帧。生成新剧情时，参考图只锁定脸、发型、发色、体型与固定服饰，开场画面和动作由新场景提示词决定。
- **生成角色图**：直接调用 **Seedream 5.5**（`doubao-seedream-5-5-261028`），把脸 / 头发 / 身材 / 上装 / 下装 / 鞋袜 / 配饰按 `头发，服装细项，脸。身材` 的顺序拼成可编辑提示词，再加画风预设与反向词；一句话、表演、背景、备注都不进定妆图。旧画风词会自动剥离。生成结果落盘后自动加入该人物卡的对应画风定妆。
- **生成新场景视频**：选中同一画风人物的 1–4 张参考图，写一个新场景（人物会重新出现在这个场景里，而不是从图片开始），送进 Seedance 2.5 的 `reference_image` 模式；视频归档在人物卡下。
- 操作按钮：生成新场景视频、生成角色图、复制人物描述、写进一条新提示词。
- 实际使用时，同一角色只选同一版本的发型/服装参考图；不要把不同版本的角色图一起作为身份参考，否则模型会收到互相冲突的视觉锚点。
- 从检索台打开一条关联了人物的提示词时，标题下方会出现人物卡入口，能双向跳转。
- 人物卡检索按姓名、标签、人群、外观和背景一起匹配。
- **注意区分**：影像档案里的“用这帧生成视频”仍是首帧模式；人物卡里的“生成新场景视频”是身份参考模式。两者不是同一件事。

![人物卡生成角色图](docs/screenshots/character-generation.png)

![人物卡参考图大图预览](docs/screenshots/character-lightbox.png)

### 05 · 漫剧流水线

![漫剧流水线](docs/screenshots/film.png)

把一章小说粘贴进来，或把 **TXT / DOCX / MD / ODT / RTF / HTML / PDF** 文件直接拖进左侧的虚线框。右侧工作台是一张**流程桌面**：八个 **16:9 圆角卡片**按 `00 原文 / 01 拆节拍 / 02 导演计划 / 03 角色资产 / 04 世界资产 / 05 分镜 / 06 视频 / 07 成片` 的顺序铺开，卡片之间用单向箭头标出先后；卡面写着这一步的产物数量和状态，标着「下一步」的那张就是当前该动手的地方。点一张卡，它会放大成一块**独立的浮动窗口**：窗口可以拖动、可以贴到桌面右半屏 / 右上 / 右下（拖动到右侧边缘会出现吸附预览和「右半屏 / 右上 / 右下」提示，标题栏也有同样三档按钮），检查、就地改、重做都在窗口里；关掉窗口，产物回到卡里，不会丢。文件在本地服务里解析成纯文本，不写入 `vault`；旧版二进制 `.doc` 会提示先用 Word 另存为 `.docx`。拖入多个文件会按顺序拼成一章。卡片可以随时收起，收起不丢状态。

**原文仓库**：设置 →「原文仓库 / CHAPTER SOURCE FOLDER」决定点击「拖入章节文件解析」时打开的文件夹。留空时使用数据目录里的 `vault/chapters`；也可以填绝对路径（如 `G:\小说\原文`）或相对 `vault` 的路径。这个路径写在 `vault/settings.json` 里，**不随软件安装位置变化**；拖动文件导入仍然可用，点击则打开原文仓库浏览器，不会把原文复制到安装目录。导入后的正文仍按原来的方式写入 `vault/chapters`，方便追溯。

1. **逐句扫描 + 章节节拍规划（DeepSeek）**：先把章节按标点切成带编号的句子（S1、S2…），再按连续句子范围划分节拍。场景/地点/焦点人物切换时开新节拍；同一场景、同一焦点的长段保持为一个节拍，用 `estimatedShots` 表示内部镜头数。节拍包含 `sentenceStart / sentenceEnd / sourceText / summary / intent / dialogue / setting / location / props`。其中 `sourceText` **只用于人工追溯**（找出问题视频对应哪段原文），不会进入导演、拆镜头、剧本化或人物卡提示词；`intent` 写戏眼/潜台词/关系变化，`dialogue` 只放原文引号内逐字台词，`location` / `props` 指向同一次扫描汇总出来的场景卡/道具卡。人物、场景、道具都会带 `evidence`（支撑句子编号），同一角色/地点/物品在全章的描写合并成一条，只做追溯。
2. **场景卡与道具卡**：同一次扫描还会把全章“同一地点”的描写合并成 `locations`（时间、内外景、空间与陈设、光线），把“同一物品”的描写合并成 `props`（外形、材质、颜色、状态）。这些卡在「04 世界资产」卡里列出；拆镜头和视频提示词会把对应场景/道具卡拼进去，保证同一场景的光线、陈设和同一道具的外形不漂移。
3. **导演 coverage**：为每个节拍单独生成 `purpose / audienceTakeaway / revealOrder / focusObject / mustShow / mustNotDo / coverage`。这一层先决定“观众先看什么、后看什么”，而不是直接写画面；只读 summary / intent / dialogue / setting / location / props，**不读原文**。新地点第一镜强制是 establishing，且不会完成主角动作；同一节拍内所有镜头保持 `setting` 一致。镜头语言要表达意图，不是把原文逐句翻译成画面；比喻、修辞、心理活动、抽象评价不要画成字面物体（例如“捆绑式招生”用搂抱/扛走/夹在腋下带走来表达受胁迫，而不是绳子）。
4. **逐节拍拆镜头**：确认导演计划后，按 coverage 的 function 和 actionKey 拆成 1–4 个镜头，记录景别、运镜、动作、声音、转场、纯视觉 `prompt` 和**逐句对白**（说话角色、台词、语气）。同样不读原文；动作和表演从 intent / summary / dialogue / setting 与导演 coverage 提炼。整章镜头全部保留，「05 分镜」卡每页只显示 6 个，逐页生成。已有镜头若不符合当前导演计划，可在节拍卡上点 **“重拆”**：旧镜头及其成片进回收站，新镜头按当前 coverage 重建。
5. **Critic 校验**：拆完镜头后自动做一次场记审核：首镜是否建立空间、有没有提前完成后面的动作、actionKey 是否重复、上一镜 exitState 是否能接下一镜 entryState、台词是否过长、画面是否把意图写成字面物体。发现问题只回修镜头，不重新做导演；补细节时从 coverage / intent / dialogue 提炼，不回到原文。
6. **角色卡与身份参考**：优先按 `identityCode` / 姓名匹配已有角色卡，并只回填**当前画风**的定妆图；命中后不会请求新的角色图。没有当前画风定妆的角色，才调用 Seedream 5.5 按该画风生成 1 张角色设定图；换画风后旧画风的图会保留，新画风另建一组，不会把写实脸偷偷带进国漫。人物定妆只用脸 / 头发 / 身材 / 服装细项，不用原文、表演或背景。参考图只负责身份，不决定首帧。
7. **LLM 剧本化**：保留原镜头提示词，同时生成一份带场景/动作/台词/表演/镜头的 `script`，以及一份只含可见画面与运镜的 `videoPrompt`。剧本化只读角色拆项、分镜、所属节拍的 summary / intent / dialogue / setting / 场景卡 / 道具卡，**不读章节原文**；台词只能来自输入 dialogue，不新增。生成视频时使用 `videoPrompt`，不会把台词字卡或剧本格式塞给 Seedance。
8. **分镜视频**：「06 视频」卡按镜头列出生成状态与成片条，每场把相关角色的参考图作为 `reference_image` 送进 Seedance 2.5，默认 5 秒 / 720p / 16:9（单镜基准可选 4–15 秒，画幅可选 9:16）。卡上的「生成待生成」只挑**已勾选且未完成**的镜头；失败的那一条可以在行内单独重试，已成功的可以「重生成本场」。对话镜头会把角色和台词写进提示词；新项目默认开启“环境声音 / 对白”，只有手动关闭才静音。已有片段仍需重新生成才会补声。Seedance 的语音是生成式的，逐字准确度不保证；要求严格对口型/逐字台词时，后续应改用独立 TTS 声轨。任务创建后逐条查询并下载到本地，卡上的「刷新生成状态」可以手动催一次。
9. **本地合成**：用本机 ffmpeg 把已生成分镜统一为 1280×720 或 720×1280、24fps，拼接成 `final.mp4`。有音轨时时长对齐后保留 AAC 音频；无声片段会补静音轨；整部都无声时才输出无声成片。勾选「字幕」时，服务端把每个镜头的台词组装成 `subtitles.srt`，再用 ffmpeg 烧进成片（白字黑边、底部居中，按镜内字数比例分配时间）。这一步不调用云端，也不产生 API 费用。

**提示词分层**：
- **人物卡**：`HAIR，WARDROBE，FACE。BODY` + 画风预设 + 反向词。只回答“这个人长什么样、穿什么”，不回答“他现在在干什么、为什么”。原文、表演、背景、备注都不进定妆图。
- **节拍**：`sourceText` 只做人工追溯；`summary` 给剧情，`intent` 给戏眼/潜台词/关系变化，`dialogue` 给逐字台词。镜头提示词只读后三者，不读原文。
- **镜头语言**：先理解 intent，再设计可见动作、距离、姿态、权力关系和环境；不是把原文逐句转成图片。台词只逐字保留输入 dialogue，不新增；比喻/修辞/心理活动不画成字面物体。

**集与时长预算**：

- **多章一集**：一次拖入多个文件时，工作台把每份文件作为一章提交，服务端保留章界（`chapters`），规划节拍时不跨章合并；计划摘要会显示「N 章合并」。总字数上限仍是 30,000。
- **一章多集**：节拍表确认后点 **「按节拍切集」**，把当前节拍按顺序切成 2–4 集（API 可到 8 集）。每集是独立项目，沿用母版的人物卡与参考图，母版保留为**系列母版**；原项目的镜头与成片不动，也不调用模型。需要精确切点就用 API 的 `beatRanges`。
- **时长预算**：节拍的 `targetDuration` 是这一拍的总秒数预算，不是建议值。导演 coverage 与拆镜结果都会按它归一（每镜仍夹在 4–15 秒），节拍卡显示「实拆 Xs（+N）」，偏差 ≥5 秒标红。内容确实装不下时（如 5 秒预算拆了 3 镜，4 秒下限 = 12 秒），按可执行的下限生成并报告偏差，而不是静默超时。

**画风预设**：`STYLE / 画风预设` 有 12 种，默认是 **2.5D 漫剧半写实**（对标《瞒不住了，绝世魔女竟是个纯爷们》的 AI 漫剧画风：日系 2.5D 半写实脸 + 大眼多层虹膜 + 厚涂分组发丝 + 暖调低饱和 + 轻微轮廓光 + 手绘感半厚涂背景；旧版「3D 国漫高模 2.5D」已经退场）。另有国漫半厚涂、日漫赛璐璐、韩漫厚涂、3D 国漫三渲二、**3D 国漫喜剧**、水墨国风、复古连环画、Q 版沙雕、写实电影感、真人写真，以及**只留选项、画风提示词待补**的 CG 电影感。预设不只是改一行 `visualStyle`：它会同时改写人物设定图、关键帧、场景空镜、分镜视频提示词和反向词，并带一句「这是动画的一帧、不是实拍影像」的媒材锚点——否则「PBR / 电影级光影 / 浅景深」会被模型读成摄影简报，出成实拍级场景板。画风提示词为空时，各出图路径会跳过对应片段，不会留下「画风：。」这种空壳。默认预设按卡片年龄与性别加护栏：成年角色必须成年骨骼，少女/萝莉形态保留少女比例，男主不会因为“清秀/大眼”被画成女孩；这两种情况都不会退化成皮克斯玩具。季项目和剧集都存 `styleKey`；人物卡按画风分别保存定妆图（`风格锁` 记录主画风），换画风不会覆盖旧画风，也不会拿旧画风的参考图开拍。切换画风后角色会显示「画风待重做」，在「03 角色资产」卡里单个或批量重做即可；已生成的镜头需要重拆或重生成才会换画风。预设提示词本身改版时也会提高 `styleRevision`，旧定妆自动标成待重做，不会继续拿旧脸当参考。**3D 国漫喜剧**（`gag3d`）只管画面；喜剧变形是独立软开关（`settings.gagEnabled`，默认关，漫剧页勾选框）。打开后放开夸张表演，场景文本里出现「缩小 / 方块头 / 白眼」等关键词会生成变形提示词，角色卡写「随地大小变」会补一行能力锁定；词表、触发词与实测见 `docs/COMEDY.md`。

**成片 Take 与映射**：每个镜头和每条成片都有稳定的 12 位数字 ID。一个镜头可以保留多条 Take，其中一条是主成片。镜头卡里可以直接拖动 Take 标签到另一个镜头，改变映射；目标镜头原来的主成片会自动进入废片回收站。拖动镜头左侧的 `⋮⋮` 手柄到回收站，会把镜头连同其成片一起放入回收站；回收站里的条目可以还原。镜头卡之间也可以拖动排序。

**生成前体检**：点生成前会先跑一次检查：缺参考图、角色不在角色表、台词镜头没绑角色、画面镜头带台词、单镜超过 4 个角色、时长不在 4–15 秒、**角色参考图不是当前画风**都会阻断并说明原因；画风词残留、节拍缺原文、镜头提示词写了别的画风、一次选太多镜（建议先试跑 2–3 镜）只提示不阻断。检查不通过不会创建任何 Seedance 任务，也不花钱。

**镜头语言几何检查**：景别不再按「中近景＝占画面 60% 以上」这种常数写，而是先算机位距离、两人间距、中间物（餐桌/吧台/栏杆/车窗…）和画幅，再推合法景别、头高区间与遮挡预算。两人相距 2.5m 以上还要求中近景同框、双人用近景/特写、吧台后拍特写，都会在**生成前**按 error 拦住；靠文字推断出来的问题只报警告。有问题的镜头在卡片右上角显示「构图 N」徽标，点开就是「镜头语言」抽屉。首帧生成后还会量头高与头顶留白（L1）：偏松、偏紧或切头的关键帧不会被自动选为首帧。规则、阈值与标定方法见 [docs/STAGING.md](docs/STAGING.md)。

**运动曲线（L2）**：分镜生成后，可以量出动作在第几秒才开始、有几个秒真能用。`python tools\motion_curve.py --shot 产线\manju_v2\shots\<镜头>.json` 逐段给出 `use` 窗口（`--write` 直接写回，先备份），配合 `tools\score_shots.py --motion` 在评分里多一列。实测 EP0001-S01 的三条 5 秒片段，合计只用得上两秒左右——这就是「变化被推到段尾」的量化证据。规则见 [docs/MOTION.md](docs/MOTION.md)。

**成本闸门**：节拍规划和拆镜头都只调用文本模型；角色图、分镜视频、合成分别需要点击、确认后才会发生。分镜视频只生成「已勾选且未完成」的镜头。

**进度与文件**：刷新页面或重启服务后，流水线会自动打开最近一个项目。每场成功的分镜视频保存在 `vault/episodes/<项目>/scene-XX.mp4`，只在流水线项目里播放，不会混进 `vault/videos` 的角色动态；合成后的成片是同一目录下的 `final.mp4`。

> 章节分析默认走 **DeepSeek 官方 API**（`https://api.deepseek.com`，默认模型 `deepseek-flash`），与方舟的 Seedream / Seedance Key **分开存储**。首次使用在设置里填入 **DeepSeek API Key**；图片和视频仍然使用方舟 Key。也可以把 TEXT PROVIDER 切到“火山方舟文本模型”，但那个模型需要先在方舟控制台开通。流水线不会回退到本地规则假装成 AI 分镜。
>
> DeepSeek Key 在 [platform.deepseek.com/api_keys](https://platform.deepseek.com/api_keys) 申请；接口格式见 [DeepSeek API 文档](https://api-docs.deepseek.com/quick_start/your_first_api_call)。
>
> ![接口与密钥设置](docs/screenshots/settings.png)
>
> **常见报错：生成角色图时提示 “API Key 无效 / The API key format is incorrect”**。人物图走 Seedream、分镜视频走 Seedance，用的是 **ARK API KEY**；DeepSeek 的 `sk-...` Key 不能填到 ARK API KEY 字段。两者必须是两把不同的 Key。如果两把填成同一串，设置页会显示 “KEY CONFLICT”，流水线页也会提示。重新把方舟控制台的 API Key 填到 **ARK API KEY / 图像与视频** 字段即可，DeepSeek Key 保持不动。
>
> **分析章节卡住 / 进度不动**：如果 Windows 安全软件（如 360）只信任原安装路径，从新目录启动的 exe 可能被拒绝写入 `vault`。旧版会在临时文件名上反复重试，看起来像卡死；现在会直接报“无法写入 / Permission denied”。遇到这个提示，把安装目录（或 `vault` 数据目录）加入安全软件白名单，或者用原来的安装路径覆盖升级，不要另开一个目录运行。

### 分类值编辑浮层

![分类浮层](docs/screenshots/category-picker.png)

---

## 为什么叫「板砖漫剧工坊」

**板砖**是砌墙的料：一块块搬得动、换得掉、码得起来。这个工具里的每条提示词、每个人物卡、每个场景、每一镜视频，都是这样一块砖——单看只是素材，码在一起才成片。

**漫剧**是要砌出来的东西：一章原文 → 角色 → 分镜 → 镜头 → 成片。

**工坊**是干活的地方，不是展厅：检索、编辑、生成、归档都在同一张工作台上完成，工具在伸手够得着的位置，不藏在第三层菜单里。

至于「显影」这一步：素材先在工坊最里面的小屋冲洗，然后才轮到砖上墙。

名字换了，做法没换。这个工具关心的是**素材之间的关系**，而不是把更多按钮堆到一个页面上：

- 一条提示词不是一行字符串，而是**文字 + 分类 + 标签 + 关联影像 + 动态片段 + 人物卡**；
- 每条内容都有可追溯的序号与磁盘文件；
- 检索、编辑、生成、归档发生在同一张工作台上，不来回跳转；
- Seedream 生成结果只有先下载进本地档案，才算“完成”——不依赖会过期的远程 URL；
- API Key 永远只在服务端，浏览器只知道“已配置 / 未配置”。

---

## 检索与 RAG

检索完全在本地完成，不下载模型、不出网：

- **BM25**：中文单字 + 二元组，英文词与轻量复数归一；
- **字段加权**：标题 > 分类/标签 > 正文 > 备注 > 反向提示词；
- **字符哈希向量**：256 维，与 BM25 做融合；
- **分类别名扩展**：搜“女孩”会同时命中“少女”，搜“海边”会扩展“海岸”；
- **自适应相关度下限**：避免一个共享汉字把整个库都算作命中；
- **分面计数**：某一维度的筛选不会把自己的计数清零，方便继续叠加分类。

同一套索引提供三个出口：

- 可视化快速检索；
- 编辑器的 “RAG 参考” 邻近提示词；
- `GET /api/rag?q=...` 返回可直接喂给外部 LLM 的 **context pack**（检索到的提示词正文 + 分类 + 引用编号）。

> 这里实现的是 RAG 的 retrieval 侧：本地混合检索 + 可复用的上下文包。没有内置大模型，也不会偷偷调用在线 embedding；如果需要真正的向量语义检索，可在 `darkroom/search.py` 的向量阶段接入自己的 embedding 服务。

---

## 分类系统

默认维度与值：

| 维度 | 值 |
| --- | --- |
| 人群 | 少女、少年、女童、男童、女性青年、男性青年、女性中年、男性中年、女性老人、男性老人 |
| 画风 | 漫画风、真人风、Q版、水彩绘本、国风工笔、3D渲染、像素艺术、胶片摄影 |
| 镜头 | 特写、半身像、全身像、环境人像、俯拍、低角度、过肩镜头、广角 |
| 场景 | 城市夜景、自然旷野、室内、雨幕、海岸、幻想空间 |
| 光线 | 黄金时刻、逆光、伦勃朗光、霓虹、柔光、低调黑金 |
| 情绪 | 安静、元气、孤独、神秘、温柔、坚定 |
| 画幅 | 1:1、3:4、4:3、16:9、9:16 |
| 构图 | 中心构图、三分法、对称构图、框架构图、留白 |
| 用途 | 角色设定、场景概念、海报、分镜、头像 |
| 年代 | 当代、复古、近未来、架空古代 |

“分类词典”页面可以添加新维度/分类值。一个提示词在同维度下可多选；跨维度筛选按 **AND**，同维度多值按 **OR**。

新增分类值不需要迁移数据库：分类写在每个提示词文件里，检索索引在读取时动态构建。

---

## 种子工作流：Seedream + Seedance

### 配置火山方舟

点击右上角齿轮（或“接口设置”）：

- ARK Base URL：默认 `https://ark.cn-beijing.volces.com/api/v3`
- Seedream 模型：`doubao-seedream-5-5-261028`（Seedream 5.5，可改；旧模型仍保留在下拉列表）
- Seedance 模型：`doubao-seedance-2-5-260628`（可改；账号可用的模型可在设置中切换）
- API Key：粘贴你自己的方舟 Key

也可以使用环境变量（优先级高于页面保存的密钥）：

```powershell
$env:ARK_API_KEY = "your-ark-key"
python server.py
```

API Key 只写在服务端 `vault/.secrets.json`，不会出现在页面 HTML、API 响应或日志里。不要把它填进提示词或提交到 git。

### Seedream：提示词 → 图片

1. 选中或新建提示词，写清楚主体、动作、环境、镜头、光线、材质。
2. 在右侧出图台选择模型与画幅，点击“生成影像”。
3. 服务端会请求方舟，下载生成结果，压缩缩略图，生成 sidecar 元数据，写入 `vault/images/` 并自动关联到当前提示词。
4. 结果只在成功落盘后才回报给前端；远程临时 URL 不会成为档案的一部分。

### Seedream 5.5：人物卡 → 角色图

1. 打开 **人物卡 → 生成角色图**。
2. 提示词已经根据人物的外观、发型、服装、表演与一句话自动拼好，可以继续修改。
3. 模型默认选择 `doubao-seedream-5-5-261028`，画幅默认 3:4；也可以手动换成别的 Seedream 模型和画幅。
4. 生成成功后，图片自动进入影像档案，并追加到该人物卡的参考图列表。需要换封面时，到“管理参考图”里重新调整第一张。

也可以通过接口调用：

```json
{
  "characterId": "c0001",
  "prompt": "角色参考图……",
  "model": "doubao-seedream-5-5-261028",
  "size": "1728x2304"
}
```

### Seedance 路线 A：单张图片 → 首帧视频

适合“我就想让这一张图开始动起来”的场景，例如给一张已经定稿的海报或镜头画面加运动。

1. 在出图台或影像档案里选一帧影像。
2. 点击“用首帧生成视频” / “用这帧生成视频”。
3. 写下运动提示词，或使用“缓慢推近 / 环绕半周 / 风吹发丝 / 雨丝落下”等快捷片段。
4. 选择 4–15 秒时长、480p/720p/1080p、画幅与是否生成声音。
5. 创建任务后，页面每约 5 秒查询一次状态；成功后自动下载 MP4、生成元数据、挂到该影像的 `MOTION` 区域。

这条路线会**固定开场构图**，因此提示词里使用“以首帧为准”是合理的。

### Seedance 路线 B：人物卡 + 新场景 → 角色一致的剧情视频

这才是人物卡的用途：**身份参考，不是首帧模板**。视频从一个全新的镜头开始；角色的脸、发型和服装来自 `reference_image`，动作、场景与运镜来自场景提示词。

1. 打开人物卡，点“生成新场景视频”。
2. 选择 1–4 张同一版本的身份参考图。参考图只锁定人物身份，不决定第一帧。
3. 写新场景，例如：“傍晚的旧教学楼走廊，她抱着书包向前走，听见身后有人叫她，脚步慢下来，回头看向镜头。镜头从侧后方缓慢跟拍，最后停在中近景。”
4. 服务端把参考图以 `role: reference_image` 发送给 Seedance 2.5，而不是 `first_frame`。生成的视频归档到该人物卡的 `MOTION / 角色场景视频` 区域。
5. 同一个角色卡、同一组身份参考图和同一段身份标记，可以在不同剧情、不同模型之间复用。

**关闭弹窗不会取消任务，但请保持这个页面与本地服务开启**，轮询和落盘需要它。若页面关闭，上游任务可能已经完成，但本地不会自动收片。任务文件保存在 `vault/tasks/`，可据此排查。

### 真实 API 费用

示例库和测试都不调用真实收费接口。只有你在设置里配置了 Key 并点击生成时才会请求火山方舟；费用以你自己的方舟账号为准。

---

## 文件结构与备份

### 资产注册表（P0）

顶栏「注册表」实现 P0 资产索引：

- 数据：`vault/registry.sqlite`（索引、许可、哈希、版本、关系）
- manifest：`vault/registry/manifests/`
- 只读索引现有 `characters/`、`images/`、`videos/`、`prompts/`、`episodes/`、`chapters/`、`assets/`，**不移动、不改写**原文件。
- 图片 `source=seedream` 记为自有；上传图默认 `unknown`，交付门禁会拦。
- 支持人物→参考图、图片→人物、视频→图片/人物、剧集→人物关系。
- API：`GET /api/registry/stats|assets|assets/{id}`、`POST /api/registry/import`、`GET /api/registry/export`。
- 命令行：`python -m darkroom.registry --vault <vault> import|stats|list|show|export`。

### 提示词文件

`vault/prompts/0001-放学后的窗边.md`：

```markdown
# 放学后的窗边

编号: p0001
序号: 0001
分类-人群: 少女
分类-画风: 漫画风
分类-镜头: 半身像
分类-场景: 室内
分类-光线: 柔光
分类-情绪: 安静
分类-画幅: 3:4
分类-构图: 三分法
分类-用途: 角色设定
分类-年代: 当代
标签: 教室, 放学后, 赛璐璐, 窗光, 青春
收藏: 1
来源: 示例库 · 原创编写
图片: i0001

## 提示词

……

## 反向提示词

……

## 备注

……
```

可以直接用任意文本编辑器改。`分类-` 后面是维度名，值是英文逗号/中文逗号分隔的多值。`图片` 是影像 ID。

**序号是文件名排序的唯一依据**；新增时取当前最大序号 + 1。删除后不重排，避免旧链接错位。

### 人物卡文件

`vault/characters/0001-林见夏.md`：

```markdown
# 林见夏

编号: c0001
序号: 0001
人群: 少女
标签: 十七岁, 青灰短发, 旧校服
参考图: i0001, i0002
关联提示词: p0001
收藏: 1
创建: ...
更新: ...

## 一句话

把心事折进纸船，放进雨后的排水沟。

## 外观特征

……

## 服装配饰

……

## 性格与表演

……

## 背景设定

……

## 备注

……
```

可以直接改。参考图、关联提示词用逗号分隔的 ID；第一张参考图是封面。人物卡不会复制图片本身，只保存链接。

### 影像元数据

每张图片旁边有同名 JSON（例如 `0001-放学后的窗边.json`），包含分类、标签、来源、模型、尺寸、关联提示词、视频 ID 等。图片本体和缩略图分开存放，删掉缩略图也只需重新加载即可再生成。

### 备份/迁移

直接复制整个 `vault/`（包括 `.secrets.json` 如果不介意密钥一起搬）即可换机器。不要只复制图片不复制 JSON，后者承担检索元数据。

---

## HTTP 接口

启动后访问 **http://127.0.0.1:8765/api** 可以看到 API 索引；完整字段和示例见 [docs/API.md](docs/API.md)。

几个核心接口：

```text
GET  /api/prompts?q=雨夜+霓虹&f=人群:女性青年&sort=relevance
POST /api/prompts
PUT  /api/prompts/{id}
DELETE /api/prompts/{id}

GET  /api/characters?q=短发&people=少女
POST /api/characters
POST /api/characters/{id}/looks
POST /api/characters/{id}/looks/design
GET  /api/wardrobe/scenes
GET|PUT|DELETE /api/characters/{id}

GET  /api/images?q=海边&f=画风:水彩绘本
POST /api/images/upload
PATCH /api/images/{id}

POST /api/generate/image
POST /api/generate/video
POST /api/generate/character-video
GET  /api/video/tasks/{taskId}
POST /api/documents/extract
POST /api/episodes/analyze
GET  /api/episodes
GET|PUT /api/episodes/{id}
POST /api/episodes/{id}/scriptify
POST /api/episodes/{id}/cast/{index}/prepare
POST /api/episodes/{id}/scenes/generate
POST /api/episodes/{id}/scenes/poll
POST /api/episodes/{id}/compose

GET  /api/rag?q=...
GET|PUT /api/settings
GET  /api/taxonomy
POST /api/taxonomy/dimensions
POST /api/taxonomy/values
```

例：直接调用 Seedream（服务端会落盘并归档）：

```powershell
$body = @{
  promptId = "p0001"
  prompt   = "电影感人像，黄昏海岸，85mm，胶片颗粒"
  model    = "doubao-seedream-5-5-261028"
  size     = "1728x2304"
} | ConvertTo-Json

Invoke-RestMethod http://127.0.0.1:8765/api/generate/image `
  -Method Post -ContentType "application/json" -Body $body
```

---

## 开源项目调研与取舍

我先搜索并比对了以下开源项目：

| 项目 | 与本需求的关系 | 结论 |
| --- | --- | --- |
| [orangewoker/ai-prompt-library](https://github.com/orangewoker/ai-prompt-library)（AI-Lib，MIT） | 最接近：自托管图文素材库、分类搜索、图文绑定、生图、密钥服务端保存；有 Web/Windows/扩展/ComfyUI | 产品结构值得借鉴，但栈是 Docker + FastAPI + React + 账号体系，没有 Seedance，分类是有限层级；直接改会继承大量不相关依赖 |
| [ComfyAssets/ComfyUI_PromptManager](https://github.com/ComfyAssets/ComfyUI_PromptManager) | 提示词标签、搜索、图像画廊、收藏、面板 | ComfyUI 插件，不适合作为独立桌面素材库 |
| [jsh135790/AIGC-Gallery](https://github.com/jsh135790/AIGC-Gallery)（GPL-3.0） | 本地 AI 图片管理、提示词库、PNG 元数据 | 浏览器本地为主，不处理服务端生图和视频任务 |
| [EddieTYP/image-prompt-library](https://github.com/EddieTYP/image-prompt-library)（AGPL-3.0） | 本地优先提示词库、React + SQLite | 许可与栈都不适合直接派生到当前需求 |
| [chrysogonus/prompt-maker-studio](https://github.com/chrysogonus/prompt-maker-studio)（Apache-2.0） | 提示词模板、版本、MCP | 偏文本提示词工程，不含图片/视频素材流 |

取舍：**没有为了“套壳开源”而引入一个方向不匹配的重型项目**。本实现参考了 AI-Lib / PromptManager 的信息架构（图文绑定、分类抽词、密钥只留服务端），但代码、UI、检索与 Seedance 流程是为这个需求重新写的，因而只依赖 Python 标准库 + Pillow，双击即可启动。若你更希望严格 fork 某个项目，我可以按你的选择把交互层迁移到对应基座。

参考资料：

- [火山方舟 Seedream 图片生成 API](https://docs.volcengine.com/docs/ark/image-generation-api?lang=zh)
- [火山方舟 Seedance 视频生成任务 API](https://docs.volcengine.com/docs/ark/create-video-generation-task-api?lang=zh)
- Seedance curl 请求参考：<https://github.com/lovensky1992-wk/seedance-video/blob/main/references/curl-api-reference.md>
- 项目自身的开源调研记录：[docs/open-source-research.md](docs/open-source-research.md)

---

## 测试

```powershell
cd banzhuan-drama-studio

# 静态检查
python -m compileall -q darkroom server.py
node --check web\assets\app.js

# API 端到端（本地假 Ark，不花钱）
$env:PYTHONIOENCODING = "utf-8"
python -m unittest discover -s tests -v
```

测试覆盖：示例库生成、混合检索、提示词磁盘 CRUD、图片上传与检索、人物卡 CRUD/搜索/关联、身份码、人物卡出图与自动回挂参考图、同角色变装参考图、按场景设计服装/发型/发饰（20 个场景各 2–3 套、出浴/睡衣/日常/礼服/古风/儿童与未标注性别的保守回退、option 切换与越界回退）、Seedream 图片落盘、Seedance 首帧模式与 `reference_image` 参考模式、DeepSeek 文本通道（本地兼容假服务）、节拍规划、导演 coverage、逐节拍拆镜头、Critic 回修、逐句对白、工作台分页、12 位数字 Take 映射、拖动改映射/回收站、剧本化双层提示词、角色参考图自动匹配、多场景任务轮询、音频开关、混合音轨 ffmpeg 合成、文档拖入抽取、MP4 落盘与 Range 响应、分类扩展、密钥不泄露。

场景造型（按场景补服装、发型、发饰）的说明在 [docs/WARDROBE.md](docs/WARDROBE.md)。

浏览器 UI 流程测试（可选，需要本机 Edge 和调试端口）：

```powershell
# 1. 启动假 Ark
python tools\mock_ark.py --port 8790

# 2. 用临时 vault 启动一份隔离的 App
$env:ARK_API_KEY = "ui-test-key"
$env:PYTHONIOENCODING = "utf-8"
python server.py --no-browser --port 8766 --vault "$env:TEMP\pdr-ui-vault"

# 3. 配置到假 Ark，然后启动带远程调试的 Edge
#    chrome://flags 不需要；用 --remote-debugging-port=9222 启动
node tools\ui_flow.mjs
```

`tools/ui_flow.mjs` 会验证搜索自动选中、分面筛选、自动保存、分类添加、新建/删除、Seedream 出图、Seedance 任务完成与视频元素出现，并保存截图到 `ui-flow-shots/`。

人物卡 UI 自检（不需要 API Key；使用另一个隔离端口）：

```powershell
$env:PYTHONIOENCODING = "utf-8"
python server.py --no-browser --port 8767 --vault "$env:TEMP\pdr-cast-ui"
node tools\ui_cast_check.mjs
```

---

## 安全与限制

- **只在本机使用**。默认绑定 `127.0.0.1`，没有登录系统。改成 `0.0.0.0` 前请自行加反向代理与认证。
- API Key 明文保存在本机 `vault/.secrets.json`，这是本地单人工具的取舍；不要把整个 `vault/` 或截图上传到公开仓库。
- 所有第三方生成内容都要遵守对应模型/平台的使用条款；示例中的儿童角色均为安全的儿童绘本/角色设定语境，禁止用于不当内容。
- **拖入的文档只在本地解析**；只有你点击“分析章节”时，解析后的正文才会发送给章节分析提供方（默认 DeepSeek 官方 API；切到 Ark 时才发往方舟）。角色图与分镜视频的请求走火山方舟。不要让不可信的第三方页面直接调用本地 API。
- DeepSeek Key 与方舟 Key 分开保存在本机 `vault/.secrets.json`；页面只显示“是否已配置”，不会返回 Key 或掩码。DeepSeek Key 也可以通过环境变量 `DEEPSEEK_API_KEY` 提供。
- 文档解析有 20 MB 文件上限和 400,000 字符抽取上限；PDF 只读取文字层，不做扫描 OCR；旧版 `.doc` 不解析。
- 本地 RAG 目前是 BM25 + 字符向量，不等于神经网络语义检索；真正的 embedding 可接在 `darkroom/search.py`。
- Seedance 与漫剧流水线的收片依赖页面轮询；没有实现服务端后台任务队列。关闭页面后上游任务可能继续，但本地不会自动下载分镜。
- 漫剧流水线的角色卡和分镜质量取决于文本模型与章节信息；它在每道收费闸门前都会停下来等你确认，不是一个“点一次自动烧完额度”的黑盒。
- **Seedance 版权/内容审核拦截**：如果上游返回 `output video may be related to copyright restrictions`，该场会标记为失败，不会卡在“生成中”。点“重试本场”前先改写动作、镜头与特效，删除作品名、标志性台词和可识别设定；同样的提示词重复提交通常仍会被拦。
- 当前合成是**本地拼接**：保留 Seedance 音轨，但字幕、精确配音、复杂转场和封面不在 MVP 内。剧情内匾额/石碑文字可以写进提示词（`readableText`），字幕/水印仍然禁止；关键文字建议后期叠字。
- 生成角色图和分镜视频会消耗你自己的火山方舟额度；流水线测试使用本地假 Ark，不会发起真实收费调用。
- 尚未实现批量导入第三方素材库、图片反推提示词、多用户权限、垃圾回收与自动备份。
- 演示用 20 张图是 Pillow 程序化生成的海报式占位，不是真实摄影，也不代表 Seedream 的实际质量。
- **「无法连接火山方舟接口」多半是本机代理**：Windows 上 Python 的 `urllib` 会继承 IE/系统代理（Clash、V2Ray 常见是 `127.0.0.1:7890`）。代理没启动时，请求会在连接阶段被本机拒绝（`WinError 10061`），报出来就像方舟连不上。工坊现在默认**直连**，不读系统代理；确实需要走代理时在设置 → `网络代理 / NETWORK PROXY` 填 `http://127.0.0.1:7890`，或直接写 `vault/settings.json` 的 `network_proxy`，保存即生效、不用重启。生成失败的原因会留在场景卡上（红色提示 + 按钮变「重试生成」），不会只闪一条 toast。

---

## License

本项目原创代码与内置示例提示词以 **MIT License** 发布，见 [LICENSE](LICENSE)。内置占位图由程序生成。第三方依赖 Pillow 遵循其自己的 HPND/PIL 许可；火山方舟接口与模型只在本机按你的账号调用。


