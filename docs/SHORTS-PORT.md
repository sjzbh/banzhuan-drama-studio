# 短视频工坊：漫剧流水线的成熟环节复刻清单

> 2026-12-13。对应代码：`darkroom/shorts_check.py`、`darkroom/shorts.py`、
> `web/assets/shorts.js`、`web/assets/shorts.css`。测试：`tests/test_shorts_check.py`、
> `tests/test_shorts.py`、`tests/test_shorts_api.py`。

这份文档先回答「漫剧流水线里哪些东西是真的成熟、值得搬」，再回答「哪些搬得过来、
哪些搬过来会把短视频做死」，最后列出这次实际落地的接口、数据字段和验证方法。

---

## 1. 结论先行

漫剧流水线的成熟度不在「步骤多」，而在**每个花钱动作前面都有一道检查**：

| 层 | 漫剧里的做法 | 成熟点 |
| --- | --- | --- |
| 时长 | `speech.py` 按中文语速量台词；`timing.shot_floor` 取台词/运镜/动作/读图的最大值 | 镜头秒数有出处，不是模型随手给的整数 |
| 拆镜 | 逐节拍 1–4 镜 + Critic 回修 + 时长预算归一 | 镜头数、秒数、内容三者对得上 |
| 生成前 | `validate_scenes` 检查首帧、参考图、画风、时长、角色数、提示词冲突 | 错误在花钱前拦住 |
| 选帧 | 关键帧候选 1–4 张 + 色板接近度评分 | 候选可比较，选中的才进视频 |
| 成片 | Take 多版本 + 回收站 + 主成片映射 | 重做不丢旧片，可以换回来 |
| 合成 | 字幕按语速切句、BGM sidechain ducking、母带响度、LUT | 声音不是「拼起来能响」 |
| 交付 | 11 道质量门 + 交付包 manifest + 成本账本 | 能证明「这版可以发」 |

短视频不需要的，也恰恰是漫剧最重的那几层：**角色身份码、角色 Bible、场景卡/道具卡、
导演 coverage、连续性门禁、分集/季项目**。短视频的前提就是「每一镜可以有自己的脸和景」，
把这套身份锁搬过来，等于把 30 秒的活做成 5 分钟的活。

所以这次复刻的原则是：**搬检查，不搬身份；搬预算，不搬长片结构。**

---

## 2. 漫剧流水线拆解与判定

### 2.1 八张卡

| 卡 | 漫剧做什么 | 对短视频的判定 |
| --- | --- | --- |
| 00 原文 | 一章小说，逐句编号 | 不需要。短视频输入是一句选题 |
| 01 拆节拍 | 连续句范围 → 节拍，台词/场景/意图 | 不复刻。短视频由文本模型直接拆镜头 |
| 02 导演计划 | coverage、建立空间、reveal 顺序、镜头语言 | 不复刻。短视频没有跨镜空间连续性要求 |
| 03 角色资产 | 身份码、画风锁、定妆、Bible、变装 | **不复刻**。可选复用人物卡参考图，但不锁身份 |
| 04 世界资产 | 场景卡、道具卡、资产 ID 快照 | 不复刻。短视频每镜可以换景 |
| 05 分镜 | 1–4 镜、场记审核、重拆 | **部分复刻**：时长下限、脚本体检、候选首帧 |
| 06 视频 | `validate_scenes`、关键帧候选、首尾帧、Take、轮询 | **重点复刻**：生成前体检、候选首帧、Take 回收站 |
| 07 成片 | ffmpeg 合成、字幕、BGM、LUT、质量门、交付包 | **重点复刻**：BGM/ducking/响度、字幕切句、交付体检、manifest |

### 2.2 横切能力

| 能力 | 文件 | 判定 | 说明 |
| --- | --- | --- | --- |
| 中文语速量台词 | `darkroom/speech.py` | ✅ 复刻 | `line_seconds` 直接复用 |
| 镜头时长下限 | `darkroom/timing.py` | ✅ 适配后复刻 | 短视频没有 `shotSize/camera/action` 字段，改为从 `videoPrompt` 推断运镜/动作/读图 |
| 时长预算归一 | `darkroom/pipeline.py::reconcile_durations` | ✅ 适配后复刻 | 漫剧两头都对预算；短视频**只往下压，不往上拉**（见 §4.1） |
| 生成前体检 | `validate_scenes` | ✅ 适配后复刻 | 去掉身份/场景/道具/连续性，留下首帧、画风、时长、角色数、提示词冲突 |
| 交付质量门 | `darkroom/quality.py` | ✅ 适配后复刻 | 9 道门 → 短视频 1 道「发布前体检」 |
| 关键帧候选 + 色板评分 | `generate_keyframes` / `_keyframe_color_score` | ✅ 复刻 | 每镜 1–4 张，按项目画风色板打分 |
| Take + 回收站 | `trash_take` / `restore_take` / `map_take` | ✅ 复刻 | 短视频按「每镜多 Take」简化 |
| 字幕按语速切句 | `build_subtitles` | ✅ 复刻 | 短视频旁白按句号/问号切句，不再一镜一条长字幕 |
| BGM ducking / 母带响度 | `compose` / `MIX_MASTER_CHAIN` | ✅ 复刻 | sidechaincompress + loudnorm -16 LUFS |
| 交付包 manifest | `quality.py` / `manifest` | ✅ 复刻 | `publish/manifest.json` + 体检结果 |
| 成本账本 | `darkroom/cost.py` | ✅ 复刻 | 只记调用次数/视频秒数，不记价格 |
| 基调 TONE | `darkroom/tone.py` | ❌ 暂不复刻 | 短视频已有「类型 + 画风 + 钩子」，基调层会和脚本类型重复；后续需要再单开 |
| 风格圣经 / LUT | `darkroom/style_bible.py` | ❌ 不复刻 | 短视频是单条项目，画风预设 + 色板评分够用 |
| 配音 / TTS | `darkroom/voice.py` | ❌ 不复刻 | 短视频默认 Seedance 原生声；严格口播后续接独立 TTS，不把长片配音层塞进来 |
| 资产注册表 | `darkroom/registry.py` | ❌ 不复刻 | 短视频项目级交付，不需要跨集资产图 |
| 导演知识库 / 镜头几何 | `director.py` / `staging.py` | ❌ 不复刻 | 短视频没有「两人 2.5 米同框」这类跨镜空间约束 |
| 运动曲线 / 评分重跑 | `tools/motion_curve.py` / `retry.py` | ❌ 暂不复刻 | 需要逐帧测量，成本和短视频收益不匹配 |

---

## 3. 这次实际落地了什么

### 3.1 时长预算与镜头下限

新增 `darkroom/shorts_check.py`：

- `speech_seconds(text)`：直接调用 `speech.line_seconds`，按中文 4.9 字/秒 + 标点停顿。
- `motion_seconds(shot)`：从 `videoPrompt/imagePrompt` 推断运镜、动作段、读图时间。
- `shot_floor(shot)`：取 `max(4, 台词/运镜/动作/读图 + 留白)`，返回 `floor/driver/reason`。
- `reconcile_durations(...)`：把模型给的秒数归一，**单镜 4–12 秒**，旁白念不完的镜头有硬下限。

写脚本时（`_normalize_script`）会跑一次归一，并把每一镜的 `speechSeconds / floorSeconds /
durationNote` 显示在分镜卡上。超预算才往下压；内容太少只给提醒，不把 12 秒的内容拖成 30 秒。

### 3.2 三级体检

`ShortVideoService.check(project_id, stage)`：

| stage | 什么时候跑 | 查什么 |
| --- | --- | --- |
| `script` | 脚本生成后 / 打开「选题与脚本」 | 镜头数、时长、旁白念不完、钩子、大字长度、提示词写运镜/文字、切镜、角色引用、预算偏差、标题/文案/标签长度 |
| `generation` | 「分镜与生成」页 / 出视频前 | 首帧是否存在、首帧画风是否和项目一致、角色有没有参考图、时长下限、任务是否在跑、待生成秒数与预估费用 |
| `delivery` | 「合成成片」「发布」页 / 投稿前 | 成片、时长 5–180 秒、目标时长漂移、字幕、封面、标题/文案/标签、发布包 |

接口：

```text
POST /api/shorts/{id}/check   {"stage": "script" | "generation" | "delivery"}
→ {"stage","ok","issues":[{"level","code","message","shotId"}],"counts","stats"}
```

前端在脚本页、分镜页、成片页、发布页显示体检条和「体检单」弹窗；B 站投稿前如果
`delivery` 有 error，会先弹体检单并中止投稿。阻断项只拦「花钱/发布」，不拦编辑。

### 3.3 首帧候选

`POST /api/shorts/{id}/shots/{shotId}/image` 支持 `{"count": 1–4}`：

- 每张候选记录 `{imageId, score, scoreNote, created}`；
- 评分用项目画风的 `palette`（`styles.py`）和 PIL 平均色算「色板接近度」；
- `count=1` 是重出首帧：新图直接选中，旧图留在候选里可切回；
- `count≥2` 默认选分最高的一张；
- `POST /api/shorts/{id}/shots/{shotId}/select-image` 换选中帧；换帧时旧视频自动进 Take。

### 3.4 Take 与回收站

每个镜头多了一个 `takes[]`，主成片仍然是 `videoId/videoFile`：

- 重生成视频时，旧主成片先挪进 `takes`，新任务成功后接上；
- `POST /api/shorts/{id}/shots/{shotId}/takes/primary` 设为主片（和当前主片交换）；
- `POST .../takes/trash` / `.../takes/restore` 回收/还原；
- 合成本机只用主成片，换 Take 后需要重新合成。

### 3.5 合成：BGM、响度、字幕切句

项目新增 `audio` 字段：

```json
{
  "musicFile": "music/bed.mp3",
  "musicGainDb": -18,
  "musicDucking": true,
  "loudness": true
}
```

- 音乐只从 `vault/music/` 取，`GET /api/shorts/music` 列表；
- 合成时 `-stream_loop -1` 循环并按成片时长裁切；
- 对白轨做 sidechain（8:1）压低 BGM，再 `amix=normalize=0`；
- 末级 `loudnorm=I=-16:TP=-1.5:LRA=11` + `alimiter`，和漫剧母带口径一致；
- 旁白字幕按句号/问号/叹号切句，按语速分配时长；画面大字单独一条轨。

### 3.6 发布包与成本账

- `publish/` 里新增 `manifest.json`：文件清单、大小、音频配置、体检结果、镜头摘要。
- 项目级成本账：`GET /api/shorts/{id}/costs` 返回调用次数（text/image/video）和累计视频秒数；
  只记次数，不记价格。
- 前端在页头显示「调用 N 次」，成片页显示 CALLS / VIDEO 秒数。

---

## 4. 几个关键取舍

### 4.1 为什么时长只往下压

漫剧 `reconcile_durations` 是双向的，因为节拍预算来自规划层，是硬约束。短视频不一样：
模型给的镜头数和秒数本身就是内容判断，**把 2 镜 10 秒硬拉成 30 秒只会得到慢镜头**。
所以短视频的归一默认 `shrink_only=True`：

- 总和超预算 → 按比例压，但不低于台词/运镜下限；
- 总和少于目标 → 只报 `budget_under` 提醒，建议加镜头；
- 旁白念不完 → 抬到下限（最多 12 秒），抬不上就报 `too_short_for_content`。

### 4.2 为什么体检分三段

短视频的钱花在三个地方：文本模型、Seedream、Seedance。三段体检分别对应三次付费动作：

- `script` 在文本模型之后、出图之前；
- `generation` 在出视频之前；
- `delivery` 在投稿之前。

这样错误不会等到成片才发现，也不会在还没写脚本时用交付门去烦人。

### 4.3 为什么不做角色身份锁

漫剧的身份码、画风锁、Bible 是为了跨 20–60 个镜头保持同一张脸。短视频 15–90 秒、
2–14 镜，而且允许每镜换景换人。把身份锁搬过来，会得到一套「先建卡、再定妆、再检查
参考图画风」的重流程，收益远小于成本。短视频保留了「可选复用人物卡参考图」这条轻路径。

---

## 5. 数据与接口变更

### 5.1 项目字段

```text
budget        {targetSeconds, plannedSeconds, speechSeconds, floorSeconds,
               deviationSeconds, overBudget, underBudget}   （只读，服务端计算）
audio         {musicFile, musicGainDb, musicDucking, loudness}
musicApplied  bool（合成时是否混入 BGM）
```

### 5.2 镜头字段

```text
speechSeconds  旁白按语速需要的秒数
floorSeconds   这一镜的下限（台词/运镜/动作/读图取最大）
floorReason    下限是被什么撑住的
durationFits   当前 duration 是否 ≥ floor
durationNote   给人看的一行：「6s · 下限 6s（旁白 5.1s）」
imageCandidates [{imageId, imageUrl, thumbUrl, score, scoreNote, selected, created}]
takes           [{id, videoId, videoFile, videoUrl, duration, created, trashed}]
```

旧项目不需要迁移：打开时 `imageId` 会自动补成一条候选，`takes` 为空，`audio` 取默认值。

### 5.3 新增接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/shorts/music` | `vault/music/` 下的 BGM 列表 |
| POST | `/api/shorts/{id}/check` | 三级体检 |
| GET | `/api/shorts/{id}/costs` | 调用次数与视频秒数 |
| POST | `/api/shorts/{id}/shots/{shotId}/image` | 增加 `count`（1–4） |
| POST | `/api/shorts/{id}/shots/{shotId}/select-image` | 换选中首帧 |
| POST | `/api/shorts/{id}/shots/{shotId}/takes/primary` | 设为主片 |
| POST | `/api/shorts/{id}/shots/{shotId}/takes/trash` | 放入回收站 |
| POST | `/api/shorts/{id}/shots/{shotId}/takes/restore` | 还原 |

---

## 6. 验证

```powershell
cd <workspace>\prompt-darkroom
$env:PYTHONIOENCODING = "utf-8"
python -m unittest discover -s tests -p "test_shorts_check.py" -v
python -m unittest discover -s tests -p "test_shorts.py" -v
python -m unittest discover -s tests -p "test_shorts_api.py" -v
```

覆盖：

- `test_shorts_check.py`：语速下限、运镜/动作下限、超预算压缩、不拉伸、三级体检的各条 error/warning。
- `test_shorts.py`：长旁白自动抬时长、候选首帧评分与切换、Take 交换/回收/还原、BGM 合成、成本账。
- `test_shorts_api.py`：真实 HTTP 路由下的体检、2 张候选、换帧、二次生成 Take、成本汇总。

---

## 7. 还没做的

按收益排序，下一批候选：

1. **脚本 Critic**：现在体检是规则层（字数/语速/长度），还没有让文本模型做一次「钩子够不够、
   结尾有没有落点」的软审。漫剧的 `audit_beat` 可以裁成短视频版。
2. **爆款结构模板**：开场 3 秒钩子类型、反转节拍、结尾互动引导，做成可选的脚本骨架。
3. **字幕逐句时间轴**：目前按语速估算；接入独立 TTS 后应以实测音频驱动（漫剧 `voice_srt` 的做法）。
4. **批量生成的试跑闸**：漫剧的 `batch_large` 提醒（先跑 2–3 镜）可以移到短视频批量按钮里。
5. **BGM 自动匹配**：按类型/基调从 `vault/music/` 推荐，而不是手选。
