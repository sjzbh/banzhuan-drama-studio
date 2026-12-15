# 配音（DUBBING）· 流水线里的独立 TTS 层

> 2026-12-05 · 从「数字人语音层」接回漫剧流水线，做成 06 视频卡里的一步。
>
> 一句话：**画面管画面，声音管声音。** 台词交给 TTS，Seedance 只负责环境和动作。

---

## 1. 为什么

视频模型的语音是「一次性混在画面里」的：

| 问题 | 后果 |
|---|---|
| 逐字不准 | 改词、漏词、念错名字，没法修 |
| 音色漂移 | 同一角色每镜像不同的人 |
| 不能单句重录 | 改一句要重生成整条视频，脸和表演都变 |
| 没有分轨 | 对白 / 环境 / BGM 混死，后期没法压音乐 |
| 情绪不可控 | 只能写提示词，不能给 `emo_vector`、不能调语速 |

所以对白走独立 TTS，视频只留画面（环境声可以保留在 `native` 模式里当底噪）。

---

## 2. 数据流

```text
声音卡（每角色：engine / refAudio / home 情绪 / range）
  → 逐句 voice plan（情绪向量 + alpha + rate + 气口/抢话/表演提示）
  → 常驻 TTS worker（IndexTTS-2.5 / GPT-SoVITS / CosyVoice3 / fake）
  → 逐句 WAV（24k 单声道）+ 实测时长
  → 时长适配：装不进镜头就 atempo（≤1.18×），装得进就不动
  → 配音轨（按成片里镜头的**实际**时长铺）→ ffmpeg 混音 → final.mp4
```

---

## 3. 开工

### 3.1 配置

`vault/settings.json`（设置接口同名字段）：

```json
{
  "voiceRoot": "<VOICE_ROOT>",
  "voiceEngine": "index-tts",
  "voicePythons": {
    "index-tts": "...\\envs\\indextts\\Scripts\\python.exe",
    "cosyvoice": "...\\envs\\cosyvoice\\Scripts\\python.exe",
    "gpt-sovits": "...\\envs\\gptsovits\\Scripts\\python.exe"
  },
  "voiceTakes": 1,
  "voiceServer": true,
  "voiceServerTimeout": 900
}
```

- `voiceServer=true`：走常驻 worker，模型只加载一次。旧 worker 不认 `--serve` 时自动退回一句一进程。
- 引擎目录约定见 [`大肥鱼数字形象/voice/docs/VOICE.md`](../../大肥鱼数字形象/voice/docs/VOICE.md)。

### 3.2 声音卡

`vault/voices/<characterId>.json`：

```json
{
  "characterId": "c0006",
  "name": "陈凡",
  "engine": "index-tts",
  "refAudio": "voices/refs/c0006.wav",
  "refText": "",
  "home": {"calm": 0.45, "sad": 0.15},
  "range": {"rate": [0.9, 1.12], "alpha": [0.3, 0.8]},
  "notes": "少年；正式使用请换成演员干声"
}
```

- `refAudio` 必须是 **vault 内**的 3–10 秒干净干声（路径越界会被拒绝）。
- **只有克隆型引擎需要它**：IndexTTS / CosyVoice / GPT-SoVITS 缺干声会停在 `missing_voice`；
  豆包音频（`doubao-api`）靠 `doubaoVoice`（`speaker://<ID>`，卡上没填就用设置里的默认音色），
  不需要参考音频，缺的是音色 ID。
- `home` 是这个角色的情绪底色，和场景 `tone` 混（角色 35% / 场景 65%）。
- 2026-12-11 起：take 带 `provider`（引擎名）和 `stamp`（音色/参考/文本/表演/rate/emotion 的哈希）。
  卡片或表演改过之后，`build_plan` 会把旧行标成 `stale`（UI「需重配」），整集配音会重录；
  `fake` 引擎产出的正弦波会被标成 `placeholder`（旧 take 用 fake 时长公式反推），同样会被重录。

### 3.3 流程

1. 漫剧页 → **06 声音卡 →「配音 / 试听 ↗」**（07 视频卡上的「配音 / VOICE」是同一个入口）。
2. 设置页先建 **音色库**（ID + 性别 + 年龄）：这是「按角色类型选音色」和性别校验的依据。
3. 面板顶部状态条先看四件事：已配/待配/占位音、**合成模式**（`native` 时黄条警告「这套配音不会进片」）、适配结果、默认引擎。
4. 「角色声音卡」页：每个角色一行 —— 用在哪几句、有没有试听过、引擎可不可用；填音色 ID（豆包）或参考音频（本地克隆），展开「声线细节」填性别/音高/质感/能量/口音/语速基线/口头禅/默认情绪，保存。
5. 「生成 / 更新计划」（免费）：先自动让文本模型补全「不在 cast / 没性别」的角色（写声音卡，可关），再重建逐句计划。行状态：未配 / 已配 / **需重配**（卡片或表演改过）/ 缺声音 / 失败。
   音色性别和角色不符会直接进 `missing_voice`（例如男角色挂了女声 ID）。
6. 「定稿」页：「重排语速」让文本模型给台词分句+配速（写 `dialogue[].segments`），表格逐句列出 音色/性别/分段倍率/预计/镜头/结论；确认定稿后**才允许整集配音**。
7. 「整集配音（N 句）」：后台逐句合成，显示 `配音中 12/27 · 张角 · 预计还剩约 8 分钟`；可以「跑完这句就停」。
   只补没配 / 需重配 / 失败的句子；**占位音（fake 正弦波）也会被重录**。
8. 「逐句试听」页：按节拍分组，组头「连听这一组」；行内 `试听 / 原速 / 试配 / 气口`，展开可改每一段的语速倍率；take 条点开可切「改用 tN」。
9. 「时长适配」（免费）：把超长句压进镜头，塞不进的标红；质检页给出逐镜「镜头 / 需要 / 可用 / 变速 / 结果」。
10. 回成片卡把 `audioMode` 设成 `tts_post`（或 `tts_post_keep_bed`）再点「合成漫剧」。

### 3.4 句内语速：两种落地方式

整集配音固定走常规模式（`prompt` 提示词路线，1 句 1 次请求）；`split` 不再作为
全局设置，而是 06 视频/配音面板里单句的「精修」按钮（`voice/preview` 的
`split: true`）。旧字段 `voiceSegmentMode` 只为兼容旧 `settings.json` 保留。

| 值 | 做法 | 代价 | 实测 |
|---|---|---|---|
| `prompt`（整集默认） | 把分段倍率写进 Seed-Audio 的表演提示 | 每句 1 次请求 | 对「分句放慢」基本无效：第一段占比 28.0%→28.0% |
| `split`（仅单句精修） | 每段单独合成，再按倍率 atempo，按气口拼接 | 单句 = 段数 次请求 | 段时长可控；段间连读会弱一点 |

`speech_rate` 参数实测不单调（0.75/1.0/1.25× → 3.24/3.00/3.40s），只能当弱偏置。
完整实验与波形：`docs/VOICE-RATE-EXPERIMENT.md`、`docs/screenshots/voice-rate-waveforms-20261211.png`。

---

## 4. 时长：两条路

### 4.1 镜头已生成（画面锁死）

- 可用窗口 = 片段实测时长 − 0.12（头）− 0.25（尾）。
- 超出时按 `need/usable` 算速度，夹在 **0.86–1.18×**，用 `atempo` 写一份 `_fit.wav`（原 take 保留）。
- 压到 1.18× 仍超 → `voiceQc` 报 `scene_overflow`（error）：拆句，或按建议秒数重生成这一镜。
- **不会**为了塞下台词去改 `scene.duration` —— 改它不会让已经生成好的视频变长。

### 4.2 镜头还没生成（audio-first）

- `apply_timing` 把场景时长设为 `ceil(配音 + 气口)`，夹在 4–15 秒的**整数**。
- 生成视频时 Seedance 直接按这个秒数出片，事后不用硬对。

---

## 5. 混音

分两层，**动态处理只做一次，而且只做在对白上**——混音阶段再做压缩/响度归一，会把 BGM 的 ducking 直接抹平（实测：8:1 压缩把 11 dB 的 duck 压成 1–2 dB）。

**第一层：对白母带**（`voice.master_voice_track`，在生成配音轨时做）

```text
highpass=80 → acompressor(threshold=0.03, ratio=4, attack=5, release=150, makeup=8dB)
→ alimiter(limit=0.891)
→ 测一次 EBU R128，按静态增益归一到 -16 LUFS（±12 dB 以内）
```

增益是**静态**的：动态归一会让句与句之间忽大忽小，还会和后面的 ducking 打架。

**第二层：合成混音**（`compose`）

```text
对白: aresample=48000, aformat=stereo        （不再做任何动态处理）
BGM : volume=<musicGainDb> (默认 -18 dB), atrim=<总时长>
duck: [bgm][voice]sidechaincompress=threshold=0.01:ratio=8:attack=20:release=500
混合: amix=normalize=0                        （关掉 amix 的 /N，电平才可预测）
末级: alimiter=limit=0.891
```

实测（ep0002，30 秒）：

| 项 | 结果 |
|---|---|
| 对白轨 | -16.0 LUFS（母带前 -29.3） |
| 成片 | **-16.03 LUFS / -4.67 dBTP / LRA 11** |
| ducking | 有对白时音乐总线约 -6 dB；说话窗口整体比不 duck 低 **1.9 dB**（音乐床 RMS 3627 时） |

- 对白轨按**成片里每个镜头的实测时长**推进（`scene_play_seconds`），所以重剪过某镜也不会整体漂移。
- 字幕（`build_voice_subtitles`）用同一套时长，烧进画面后是同步的。
- 没有配音轨时保持原来的行为（用视频自带声音，或补静音轨）。

---

### 5.1 保留环境声（`audioMode = tts_post_keep_bed`）

纯 `tts_post` 会把整条音轨换掉，画面里的风声、碗筷、脚步全没了，场景会「死」。
这一档先用 Seed-Audio 1.5 把每一镜的原声拆成人声 / 音效 / 音乐三轨，只丢掉人声：

```text
镜头 mp4 → 抽 44.1k 立体声 → 分轨（speaker / sfx / bgm）
  → 把每镜的 sfx 与 bgm 各自拼成一条连续床（按镜头**实测**时长裁剪/补静音）
  → 对白轨（TTS，母带到 -16 LUFS）
  → 混音：[对白] + [sfx 0 dB] + [bgm -10 dB（被对白 sidechain 压）]
  → +1.2 dB 静态补偿 → 限幅
```

- 分轨走 `SeedAudioClient.separate()`，本地文件用 `data:` URL 内联，不需要先传 TOS。
- 计费：0.35 元/分钟，**返回几轨就按几倍时长算**（30 秒输入 → 90 秒用量），
  5 秒一镜约 **0.09 元**；ep0002 六镜实测 210 秒、约 0.5 元。
- 已分轨的镜头结果缓存在 `vault/episodes/<id>/stems/`，重合成不会再扣钱；
  `force=true` 才会重分。
- 默认增益：`sfxGainDb=0`、`bedMusicGainDb=-10`，都可以在 episode JSON 里按集调。

ep0002 实测：2.5 秒处的无对白窗口，纯 `tts_post` 是 **-91 dB**（数字静音），
`tts_post_keep_bed` 是 **-35.2 dB**——环境回来了；成片 -15.91 LUFS / -1.44 dBTP。

## 6. 接口

```text
POST /api/episodes/{id}/voice/plan          逐句计划（draft/ready/stale/missing_voice/placeholder）
POST /api/episodes/{id}/voice/synthesize    启动后台合成，202 + {job:{status,done,total,startedTs}}
POST /api/episodes/{id}/voice/stop          「跑完这句就停」：下句开始前收尾，202 + {job}
GET  /api/episodes/{id}/voice/status        进度（含 startedTs，前端据此估 ETA）+ plan 摘要 + qc
POST /api/episodes/{id}/voice/fit           重跑时长适配（ffprobe + atempo，不花钱）
GET  /api/episodes/{id}/voice/audio?line=v001[&take=t1][&raw=1]
                                            试听当前选中/Fit 后的 WAV；take 指定某个 take，
                                            raw=1 取变速前的副本；响应 no-store（重配后立刻能听到新的）
POST /api/episodes/{id}/voice/performance   改气口/抢话/表演提示/take
POST /api/episodes/{id}/stems               分轨（speaker/sfx/bgm），保留环境声时用
PUT  /api/voices/{characterId}              声音卡（读-改-写，只覆盖界面管理的字段）
POST /api/episodes/{id}/voice/design     提示词设计音色：生成一段参考 WAV 存成自建音色资产，写回卡
GET  /api/voices/{characterId}/ref       试听卡上的参考音频（自建音色）
POST /api/voice/local-engines/{name}/probe  本机试跑一次（真加载模型，202 + {job}）
GET  /api/voice/local-engines/{name}/probe  试跑结果（errorCode / hint 写进 vault/voices/engine-health.json）
POST /api/episodes/{id}/voice/infer     让文本模型推断缺性别/缺声线的角色（写声音卡，带来源标记）
```

---

## 7. 质检（`episode.voiceQc`）

| 项 | 含义 |
|---|---|
| `ready / lines` | 有可用音频的句数（含占位音，占位音另有计数） |
| `placeholder` | 还是 fake 正弦波的句子（整集配音会重录） |
| `stale` | 声音卡或表演改过、音频没跟上的句子 |
| `seconds` | 对白总时长 |
| `silent` | 90% 静音的句子（多半是空参考或 engine 挂了） |
| `clipped` | 接近满幅（0 dBFS）的句子 |
| `scene_overflow` | 压到 1.18× 仍放不进镜头的场次（error） |
| `max_tempo` | 已经压到上限的句子（warning） |

---

## 8. 实测（Windows / CPU-only，AMD RX 7700 XT 用不上）

| 场景 | 耗时 |
|---|---|
| 一次一进程（旧） | ~35–45 s/句（每次重载模型） |
| 常驻 worker（新） | 首句 ~40–45 s（含加载），之后 **~15–30 s/句** |
| 27 句一集 | 7–13 分钟（后台，不卡页面） |

> CPU 上 RTF ≈ 7–9。要快就上 NVIDIA 卡（CUDA 路径同一份代码）。

参考音色注意：本机现成的干净样本都是女声（F0 197–266 Hz），测试用的男声是用
`asetrate + atempo` 降调/移形做的**替身**（`vault/voices/refs/c000x.wav`），
正式制作必须换演员干声；克隆真人声音前先拿到授权。

---

## 9. 相关文件

- 数据层 / 引擎 / 时长 / 混音参数：`darkroom/voice.py`
- 后台任务与合成：`darkroom/pipeline.py`（`voice_*`、`compose`）
- 接口：`darkroom/http_api.py`
- worker（常驻协议 `--serve`）：`大肥鱼数字形象/voice/workers/index_tts_worker.py`
- 测试：`tests/test_voice.py`、`tests/test_voice_fit.py`
