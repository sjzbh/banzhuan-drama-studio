# 声音卡 UI · 配音流程 现状审计

> 2026-12-11 · 只审 `darkroom/voice.py`、`voice` 路由、`openFilmVoice()` 与设置页声音段。
> 不改画面 / 分镜 / 视频生成。
> 现场截图：`docs/screenshots/voice-audit-{lines,cards,settings}-20261211.png`

---

## 0. 一句话结论

配音的功能层其实齐了（计划 → 逐句 → 适配 → 质检 → 混音），但**面板没有把"这句话的声音现在是什么、从哪来的、算不算数"讲清楚**；更糟的是有六处坑会让用户**以为配好了，其实没配 / 配的是正弦波 / 听的是旧文件**。

---

## 1. 链路地图

```text
scene.dialogue[]（台词 + speaker + performance）
   │  build_plan()            voice.py:773     ← 读声音卡、基调、气口
   ▼
episode.voicePlan.lines[]     {status, wav, takes[], duration, fitWav, ...}
   │  synthesize_plan()       voice.py:1085    ← 逐句 TTS，写 vault/episodes/<id>/audio/*.wav
   ▼
fit_plan()                    voice.py:1367    ← 按镜头实测时长 atempo（≤1.18×）写 _fit.wav
   │  apply_timing()          voice.py:1238    ← audio-first 场次把 scene.duration 回填成整数秒
   ▼
qc()                          voice.py:1482    ← 静音 / 削波 / 变速上限 / 超过镜头
   │
   ▼ compose：audioMode ∈ {native, tts_post, tts_post_keep_bed}   pipeline.py:10201

UI：06 声音卡 →「配音 / 试听 ↗」→ openFilmVoice()  app.js:8739
    ├ 逐句试听（N）：试配、试听、前停/后停/抢话/表演提示、take 下拉
    └ 角色声音卡（N）：姓名、引擎、参考音频、转写、豆包音色 ID、保存
设置：声音模型（默认引擎 / VOICE ROOT / 三个 venv）+ 豆包音频 + 本地模型检测下载
```

接口一览（全部保留，不改名）：
`POST /voice/plan`、`POST /voice/preview`、`POST /voice/synthesize`、`GET /voice/status`、
`GET /voice/audio?line=`、`POST /voice/fit`、`POST /voice/mode`、`POST /voice/performance`、
`GET|PUT /api/voices/{id}`、`GET /api/voice/local-engines`。

---

## 2. 阻断级问题（P0：会让用户做出错误判断）

### P0-1 doubao-api 被判定成"缺少参考音频"，整集配音会整段跳过

`build_plan` 里缺参考音频的判定没有排除 API 引擎：

```python
# voice.py:824
if engine not in {"fake", "command"} and not ref_audio:
    missing.append("缺少参考音频")
```

豆包音频靠的是 `speaker://<音色ID>`（`voice.py:331`），**根本不需要参考音频**。实测 `ep0010`：

| 句 | 说话人 | 声音卡 | 计划状态 |
|---|---|---|---|
| v002/v003 | 张角 | c0066 · doubao-api · `zh_female_vv_uranus_bigtts` | `ready`（历史 take，被保留） |
| **v004** | 张角 | 同一张卡 | **`missing_voice` · 缺少参考音频** |

后果：只要用户点「生成计划」把旧 take 丢掉，再点「开始配音」，`synthesize_plan` 会：

```python
# voice.py:1142
if line.get("status") == "missing_voice":
    errors.append(...); continue        # 一句都不合成
```

→ 25 句全跳过，只回一堆"缺少参考音频"。**这是当前默认引擎（doubao-api）下的必踩坑。**

### P0-2 fake 的正弦波被当成"已配音"，UI 看不出来

`ep0010` 磁盘上的 `v003.wav`：峰值 9000、主频 220 Hz（`FakeEngine` 的固定正弦），但计划里它是
`ready · 4.73s · take t1`，面板显示「已配 2 句」。
fake 的输出既不会被 `qc` 判静音（峰值 0.27），也不会判削波，**没有任何标记能区分它和真 TTS**。
同一目录里 `v002.wav`（峰值 21361、1.7s）是真豆包音频——两句并排显示，长得一模一样。

### P0-3 改了声音卡，旧的 take 仍然算"已配"

`build_plan` 保留旧 take 的条件只看"台词没变 + 状态 ready + 文件在"：

```python
# voice.py:830
if preserved and str(preserved.get("text")) == text and preserved.get("status") == "ready":
```

完全不比较 engine / 音色 ID / 参考音频 / 表演提示。而 `synthesize_plan(only_missing=True)`
又按 `line.status == "ready"` 跳过（`voice.py:1134`）。

→ **换引擎、换豆包音色、改表演提示之后点「开始配音」= 什么都不发生**，用户以为配好了，
听到的还是上一个声音。这正是上面 v003（fake）和 v002（豆包）并存的成因。

### P0-4 试听听的是浏览器缓存，最多旧一小时

```python
# http_api.py:613
self.send_header("Cache-Control", "public, max-age=3600")
```

而「试听」用的 URL 是固定串（`app.js:8998`，没有时间戳）；只有「试配」才加了 `&t=`（`app.js:9022`）。
→ 重配之后点「试听」，播放的仍是旧 WAV。页面不刷新就一直是旧的。

### P0-5 从面板保存声音卡，会清掉卡上其它字段

`normalize_card` 只复制请求里出现的键，其余回落默认值（`voice.py:151`）；而面板 PUT 只发五个字段：

```js
// app.js:9043
body: { characterId, name, engine, refAudio, refText, doubaoVoice }
```

→ 每次「保存」，`notes`、`home`（情绪底色）、`range`（语速/强度上下限）、`emotionRefs`、`never`
全部被重置。这些字段目前没有 UI，但 `build_plan` 用 `home`/`range` 算情绪和语速
（`voice.py:805-814`），属静默数据丢失。

### P0-6 07 视频卡上的「配音 / VOICE ↗」是死按钮

`web/index.html` 里 `id="film-voice-btn"` 出现了两次：

* `index.html:762` 顶栏按钮（`hidden`，`renderFilm` 里写死 `hidden = true` + 文案「配音已迁出」）
* `index.html:963` 07 视频卡里的按钮（可见）

事件只绑到第一个（`app.js:13000` 的 `$("#film-voice-btn")` 取文档序第一个），CDP 实测：
点 07 卡那个按钮 **不弹面板、不发任何请求**。另外 `renderFilm` 每次把顶栏那个写成「配音已迁出」，
而 06 卡的「量台词 / 生成计划」和 docs 里写的入口（06 卡）已经不一致。

### P0-7 中文说话人 → 声音卡 id 全塌成 `voice`

```python
# voice.py:63
text = re.sub(r"[^A-Za-z0-9_-]", "", str(value or ""))[:limit]
```

`旁白`、`南华老仙`、`皇甫嵩` 这些不在 cast 里的说话人，`characterId` 直接用名字，
`_safe_id` 后全是 `""` → `"voice"`。→ **所有未入 cast 的角色共用同一张 `voices/voice.json`**。
`ep0010` 实测有 7 句落在这一类（含旁白）。这在"多人对话"里是硬伤：旁白和南华老仙会变成同一个声音。

---

## 3. 次要但真实的问题（P1）

| # | 问题 | 证据 |
|---|---|---|
| P1-1 | 状态是英文枚举：`missing_voice` / `draft` 直接显示在行内 | 截图 lines-20261211，`app.js:8796` |
| P1-2 | QC 严重过期：面板写「检查 1/1 句」，实际计划 25 句 | `voice_plan()` 只重建 plan 不重算 qc（`pipeline.py:9648`），qc 停在 15:57 |
| P1-3 | take 下拉形同虚设：`voiceTakes` 默认 1，没有 UI 能改成 2–3；`GET /voice/audio` 只能取"当前选中的"，没有按 take 取音频的入口 → **无法对比两个 take** | `voice.py:1109`、`pipeline.py:9888` |
| P1-4 | 「试配」会覆盖正式 take（`voiceTakes=1` 时写同一个 `v001.wav`，`voice.py:1166`），失败时还会把 `line.status` 打成 failed，但旧 `wav` 字段不清理 | `voice.py:1177-1222` |
| P1-5 | 「试听」播的是适配后（`line_wav(fitted=True)`，`pipeline.py:9898`）的音频，听音色时其实是变速版，且没有"原速"开关 | `voice.py:1294` |
| P1-6 | 时长适配的结果只在 toast 里：改了哪些镜、压了多少倍、哪镜塞不进，面板里看不到；`apply_timing` 静默改 `scene.duration`（audio-first）也没有任何提示 | `app.js:8975`、`voice.py:1276` |
| P1-7 | `audioMode` 默认 `native`，配音做好也**不会进成片**；面板只有卡片页里一个不起眼的下拉，逐句页完全没有提示 | `app.js:8762`、`pipeline.py:10201` |
| P1-8 | 逐句列表把 25 行塞进 260px 内嵌滚动区（实测 scrollHeight 1555 / client 258，一次只见 4 行），不按场景分组、不按说话人着色、无筛选 | 截图 lines-20261211、`styles.css:6689` |
| P1-9 | 卡片页布局错位：底部 `合成音频` 选择器被第一行卡片压住；每行 9 列网格在 930px 弹窗里横向溢出，take 下拉被挤到下一行 | 截图 cards-20261211 |
| P1-10 | 卡片页没有任何"这个角色配过几张、试听过没有、缺什么"的信息；每行只有 4 个输入框 + 保存 | 截图 cards-20261211 |
| P1-11 | 本地模型"可跑"结论不可信：`verdict` 只看内存和磁盘（`voice.py:1967`），三项全报"可跑"，但实际 IndexTTS 报 1455、CosyVoice 原生崩溃、GPT-SoVITS 加载超 5 分钟；**没有任何地方记录"试过、失败了"** | `/api/voice/local-engines` 实测；设置页截图 |
| P1-12 | 设置页引擎下拉把"装了 = 可用"混为一谈：`available_engines` 只验 worker 文件 + python 存在（`voice.py:412`），所以三套本地引擎都显示「（已安装）」 | 截图 settings-20261211 |
| P1-13 | 整集配音没有 ETA、没有"停在这一句之后"的取消；进度只有 `配音中 12/25`，且 60 s/句时用户会怀疑卡死 | `app.js:8954`、`pipeline.py:9785` |
| P1-14 | TTS 的花费不进成本台账（图片/视频/分轨都记，只有配音漏了） | `costs.record` 调用点无 voice 合成 |
| P1-15 | 计划生成后没有"无主音频"清理：`ep0010/audio` 有 23 个 wav 不在计划里，还有一份 `v001.request.json`（index-tts 试跑的残留） | 磁盘实测 |

---

## 4. 五个设计问题的回答

### 4.1 声音卡怎么让人一眼看懂"现在是什么声音、有没有试听过"

一行三段式，左中右固定语义：

```text
┌──────────────────────────────┬────────────────────────────┬──────────────┐
│ 张角                          │ doubao-api · 音色 vv_uranus │ [▶ 念一句]    │
│ 已有 3 句 · 其中 1 句是旧引擎 │ Key 已配置                  │ 未试听        │
│ 的占位（fake），建议重配       │ 上次试听：今天 16:21 · 1.7s  │ [配置 ▾]      │
└──────────────────────────────┴────────────────────────────┴──────────────┘
```

* **左边**：谁 + 影响面（这个声音用在几句上，其中几句"不是现在这张卡产出的"）。
* **中间**：声音是什么（引擎 + 音色 ID 或参考音频文件名）+ 可用性徽章（Key 已配置 / 缺 Key / 本机加载失败）。
* **右边**：试没试过（`未试听` / `已试听 1.7s` / `试听失败：1455`）+ 一个动作。

实现上要落两个持久字段（都是加字段，不改结构）：

* `card.lastTrial = {at, seconds, ok, engine, error}` —— 由"念一句"或该角色任一行的试配/整集合成成功时写入；
* `vault/voices/engine-health.json` —— 按引擎记最后一次真实加载结果，供卡片和设置页共用。

### 4.2 试配 / 试听 / 整集配音 / 时长适配 四个动作的关系

现在四个动作在 UI 上平级，用户不知道谁花钱、谁改数据。应改成**两档：花钱的在前、免费的在后，每个按钮写明影响面**。

| 动作 | 花钱 | 耗时 | 改什么 | 可以被打断？ |
|---|---|---|---|---|
| 生成 / 更新计划 | 否 | < 1s | 重建 `voicePlan.lines`（保留仍然有效的 take） | — |
| **试配**（单句） | 1 次 TTS | ≈ 60 s | 给这一句**新增一个 take**，不动已选中的 take | 可（等这一句） |
| **整集配音** | 待配句数 × 1 次 | N × 60 s | 只补 `draft / failed / stale / missing_voice 已修好` 的句子 | 建议支持"跑完当前句停" |
| **时长适配** | 否（本地 ffmpeg） | 1–3 s | 写 `_fit.wav`、`fitDuration`；audio-first 场次回填 `scene.duration` | — |

单句状态机（UI 上只用中文 + 颜色）：

```text
未配 ──试配/整集──> 已配 ──改卡/改表演/换音色──> 需重配 ──整集──> 已配
  └──缺声音卡 / 缺音色 ID / 缺参考音频──> 待补卡
  └──引擎报错──> 失败（显示可复制的错误码）
```

「需重配」靠 take 上的签名：合成时把 `engine|音色ID|refAudio|表演提示|rate|emotion` 的哈希写进
`take.stamp`，`build_plan` 时比对；对旧 take 没有 stamp 的情况，用"卡片 updated 时间晚于 wav mtime"兜底。

`fake` 的产物必须单独一个标记（`take.provider = "fake"`）→ 行内徽章「占位音」，整集配音默认把它当"未配"。

### 4.3 多人对话怎么试听一组、怎么对比两个 take

**试听一组（不需要新接口）**：逐句页按场景分组，每组头一行是：

```text
▸ s03 · 镜头 12.0s（已生成） · 需 8.3s · 3 句          [▶ 连听这一场]  [⟳ 重配这一场]
```

前端用现有 `GET /voice/audio?line=` 排队播放，句间按 `pauseBefore/pauseAfter` 近似留白（GAP 0.12 s），
播放中的行高亮、把滚动条带过去。切到下一场时停掉上一场。

**对比两个 take**：行内展开一个 take 条（不是现在的下拉）：

```text
张角 至难得者，民心也…   need 4.73s  [t1 原始 4.73s ▶] [t1 适配 4.01s ×1.18 ▶] [p 16:21 4.52s ▶] ✓使用中
```

需要给 `GET /voice/audio` 加两个**可选**查询参数（不改路由名、不影响现有调用）：

* `&take=t1` —— 取指定 take 的原始音频；
* `&raw=1` —— 绕过 `_fit` 副本。

A/B 播放器：同一行里两个 take 并排 ▶，点第二个时停第一个；两边都显示 α/rate/时长，方便判断"是不是只是快了"。

### 4.4 时长适配改了镜头时长，UI 怎么告知

三层，缺一不可：

1. **行内**：`4.73s → 4.01s（×1.18）`，塞不进则红字 `仍超 0.2s · 建议重生成 5s 镜`，并给「原速 / 适配后」两个播放键。
2. **场次头**：`s03 · 镜 3.8s · 需 4.6s → 压到 4.0s · 仍超 0.2s`（`voiceFit.scenes[]` 里已有 play/usable/need/speed/fitted/overflow，直接渲染）。
3. **面板顶部状态条**：`适配：12 镜变速（最大 ×1.18）· 1 镜塞不进` + 一个「看差异」入口，列出被改动过的 `scene.duration`（audio-first 回填）和变速句。

并把「适配没有花钱、但会改 `scene.duration`」写在按钮 title 里——现在这句只写在面板底部的小字里，而且
只提到了 atempo，没提"镜头时长会被回填"。

### 4.5 本地模型加载失败时，UI 怎么明确说"这台机器跑不动"

三件事：

1. **别只比内存和磁盘**。`OS error 1455` 是提交内存/page file 不够，不是物理内存不够。
   `_total_ram_gb()` 已经拿到 `MEMORYSTATUSEX`，顺手把 `ullTotalPageFile`（commit limit）也返回，
   `verdict` 加一条"commit 余量 < 模型常驻 + 1.5 GB → 不可跑"。
2. **记住失败**，而不是每次重新猜。新增 `engine-health.json`，`POST /api/voice/local-engines/{name}/probe`
   在后台用该引擎的 venv 跑一句 5 秒样本（超时 180 s），把 `ok / errorCode / elapsedMs / 出错行` 写进去。
   设置页每行显示：`可跑 / 勉强 / 跑不动（上次 1455 · 页面文件不足，建议把虚拟内存调到 ≥ 32GB 或改用 doubao-api）`。
3. **给结论句**。设置页声音段底部一行：「这台机器：doubao-api 可用 · IndexTTS 加载失败（1455）· CosyVoice 崩溃（0xC0000005）· GPT-SoVITS 超时 → 建议用 doubao-api」。
   同一句也要出现在配音面板的「声音卡」页顶部，因为用户不会为了看结论去翻设置。

---

## 5. 改版方案（分阶段，每阶段独立可验证）

> 约束：接口只增不改名；只动声音相关文件；每阶段用 fake 引擎 + 无头 Chrome CDP 验证，不跑真 TTS。

### 阶段 A · 先把"假成功"堵住（后端小改 + 前端小改）

1. `build_plan`：doubao-api 不要求参考音频；缺什么就报什么（缺声音卡 / 缺音色 ID / 缺参考音频）。
2. 试配与整集合成给 take 打 `provider`（fake/doubao-api/…）与 `stamp`；`build_plan` 比对 stamp → 新增 `stale` 状态。
3. `GET /voice/audio` 加 `&take=` / `&raw=`（可选参数，老调用不变）；把音频响应改成 `no-store`（或按文件 mtime 生成 ETag）。
4. `PUT /api/voices/{id}` 改成"读-改-写"：只覆盖 UI 管理的五个字段，其余原样保留。
5. 中文 id 兜底：`_safe_id` 保留 Unicode（或改成 `sha1(name)[:8]` 的稳定 id），修掉"所有路人共用一个声音卡"。
6. 修 `index.html` 重复 `id`，07 卡入口恢复可用；顶栏那个直接删掉（避免自相矛盾）。
7. `voice_plan` 顺手重算 `qc`，前端状态条读同一份数据。

验证：`ep0010` 重新生成计划后，「张角」的行应该是 `待配/需重配` 而不是 `missing_voice`；
`fake` 的旧 take 标成「占位音」；同一句重配后点「试听」应立即听到新文件（比对响应头与波形峰值）。

### 阶段 B · 面板结构（页面骨架）

```text
配音 · <剧名>
┌ 状态条 ────────────────────────────────────────────────────────────┐
│ 25 句 · 已配 2（1 句占位音）· 待配 23                             │
│ 待补卡 4 句 · 失败 0 · 需重配 0      适配：0 镜变速 / 0 镜塞不进   │
│ 合成模式：保留视频原声 ⚠ 成片不会使用这套配音      [改成「替换原声」] │
└────────────────────────────────────────────────────────────────────┘
[ 逐句试听 25 ] [ 角色声音卡 14 ] [ 质检与适配 ]
...（对应页签）
底部： [生成/更新计划] [试配选中句 ≈60s] [整集配音 23 句 ≈23 分钟] [时长适配]
```

* 逐句页：按场景分组（可折叠），组头带「连听这一场」，行内 take 条 + 原速/适配播放。
* 卡片页：三段式卡片（见 4.1），`合成音频` 选择器移到状态条，不再压在列表底下。
* 质检页：把 `qc.issues` 和 `voiceFit.scenes` 渲染成可点击跳行的列表。

### 阶段 C · 状态与等待

* 整集配音：进度写"第 12/25 句 · 张角 · 预计还剩 13 分钟"，可「跑完这句就停」；
* 所有报错给"可复制的错误码 + 人话解释 + 下一步动作"；
* `audioMode` 与成片结果绑定提示（native 时状态条一直有黄条）。

### 阶段 D · 本地引擎体检

* `local-engines` 增加 commit 余量、`lastFailure`；
* 新增 `POST /api/voice/local-engines/{name}/probe`（后台、180 s 超时、结果落 `engine-health.json`）；
* 设置页与卡片页共用结论句。

---

## 6. 需要你拍板的 6 件事（已于 2026-12-11 拍板，见第 7 节）

> 拍板结果：全做（阶段 A+B+C+D）；试配保持「覆盖当前 take」；本地引擎「记录失败 + 手动试跑」两个都做。

1. **试配语义**：改成"新增一个 take，不覆盖已选中的"（推荐，才有 A/B），还是保持"覆盖当前 take"？
2. **声音卡的"念一句"**：要不要做（需要新接口 + 每点一次约 60 s、计费一次）？还是先只允许在逐句页试配？
3. **逐句页按场景分组 + 折叠**：工作量大一点，但 25 句以上是刚需。做还是先平铺？
4. **take A/B**：接受给 `GET /voice/audio` 加 `&take=` / `&raw=` 两个可选参数吗？
5. **本地引擎"试跑"**：可能真的让本机崩一次（CosyVoice 0xC0000005），要不要做？还是只把"上次失败"记录展示出来？
6. **阶段 A 是否现在就可以动手**（7 项都是小改、不动接口；其中"doubao 不要求参考音频"属于修 bug，会改变现有判定）。

---

## 7. 实施记录（2026-12-11 · 已落地）

> 现场截图（改版后）：`docs/screenshots/voice-panel-20261211-{lines,cards,qc,settings}.png`
> 改版前对照：`docs/screenshots/voice-audit-*-20261211.png`

### 7.1 已修（对应第 2 节 P0）

| # | 修法 | 验证 |
|---|---|---|
| P0-1 | `build_plan` 改用 `missing_voice_reasons()`：doubao-api 只要音色 ID（卡上或设置里的默认），不再要求参考音频；缺什么就写什么（缺音色 ID / 缺参考音频 / 缺转写） | `ep0010` 重新生成计划：张角不再是 `missing_voice`，变成 `draft` 可配 |
| P0-2 | take 记录 `provider`；旧 take 用「fake 时长公式」反推（`_looks_like_fake`）。计划给行打 `placeholder`，UI 显示红标签「占位音」；整集配音会把占位音重录（跳过条件加了 `not placeholder`） | `v003`（峰值 9000/220Hz）被识别为占位音 |
| P0-3 | take 记录 `stamp`（引擎/音色/参考/文本/表演/rate/emotion 的哈希），`build_plan` 比对后给行 `stale` 状态，UI 显示「需重配」并计入待配 | 新增 take 后改音色 → 下一次生成计划变 `stale` |
| P0-4 | 音频响应改 `Cache-Control: no-store`；试听 URL 也带时间戳 | 响应头实测 `no-store, max-age=0` |
| P0-5 | 新增 `voice.patch_card()`，`PUT /api/voices/{id}` 读-改-写，只覆盖界面管理的字段 | `notes/home/range` 在部分更新后保留（实测） |
| P0-6 | 删掉 `index.html` 里重复的 `#film-voice-btn`（顶栏那个），`renderFilm` 改成给 07 卡按钮写进度文案 | 无头 Chrome 实测 07 卡按钮能打开面板，文案 `配音 / VOICE · 1/25 ↗` |
| P0-7 | `_safe_id` 保留 Unicode 字符（仍去掉路径分隔符） | `旁白`/`南华老仙` 各自拿到独立卡片 id |

### 7.2 已做（对应第 3 节 P1 与第 4 节设计）

- **状态条**：句数 / 已配 / 待配 / 占位音 / 需重配 / 缺声音 / 失败 + 默认引擎；`audioMode` 为 `native` 且有已配句时显示黄条「成片会保留视频原声，这套配音不会进片」+ 一键改「整条替换」；适配摘要（几镜变速 / 几镜塞不进）常驻。
- **页签**：`逐句试听 / 角色声音卡 / 质检与适配`，默认落在「逐句」；质检页把「还没配音」折叠成计数，只列需要动手的问题，点一条跳到对应行并展开。
- **逐句页**：按**节拍**分组（节拍里几镜几句），组头「连听这一组」按句排队播、句间按后停留白；行内 take 条（点 take 播放，`改用 tN` 直接切）；`试听 / 原速 / 试配 / 气口` 四个动作；气口与表演提示默认折叠，避免 25 句撑成一屏三行。
- **声音卡页**：一行三段式 —— 左「谁 + 用在几句上（已配/占位/待配）」，中「引擎 + 可用性徽章 + 上次试听时间」，右「引擎相关字段 + 保存」。引擎决定显示哪些字段（豆包=音色 ID；克隆引擎=参考音频；GPT-SoVITS 再加转写），换引擎即时重渲染。`保存` 只在有改动时可用。
- **试配语义**：保持「覆盖这句现有 take」（按拍板），按钮 title 写明「约 60 秒、1 次请求、会覆盖」。
- **整集配音**：显示 `配音中 5/24 · 张角 · 预计还剩约 4 分钟`（按已完成句的实测耗时估），`跑完这句就停` 走新增的 `POST /voice/stop`（服务端在下句开始前检查），结束后自动刷新面板 + 06 卡。
- **时长适配**：不再只 toast —— 行内 `4.7s · ×1.18`、组头「N 句超出镜头」、状态条「N 镜变速 / M 镜塞不进」、质检页逐镜表格（镜头/需要/可用/变速/结果）+ overflow 原文。
- **本地模型**：`local-engines` 增加 `commitGB`/`commitOK`/`lastRun`/`usable`；判定加提交上限（物理内存 + 页面文件，1455 的根因）；新增 `POST/GET /api/voice/local-engines/{name}/probe`，后台真加载一次 5 秒样本，结果写 `vault/voices/engine-health.json`；设置页每行显示「上次试跑通过 / 跑不动（1455）+ 怎么办」，顶部一句结论「这台机器：… → 建议用 doubao-api」。
- **给 composer 的提示**：06 卡摘要行写明「N 句是占位正弦波 / N 句需重配 / 合成模式是保留原声，这套配音不会进片」。

### 7.3 新增接口（只增不改名）

```text
POST /api/episodes/{id}/voice/stop                     跑完当前句就停（202 + {job}）
GET  /api/episodes/{id}/voice/audio?line=&take=&raw=   take=指定 take；raw=1 取变速前副本
POST /api/voice/local-engines/{name}/probe             试跑一次（202 + {job}）
GET  /api/voice/local-engines/{name}/probe             试跑进度/结果（含 errorCode / hint）
```

### 7.4 已知剩余

- 试配仍是「覆盖」语义：想在两个 take 间对比，需要先在设置里把 `voiceTakes` 调到 2–3，让整集配音产出多个 take（take 条的「点播 / 改用」已就绪）。
- 本地引擎「试跑」会真的加载模型（IndexTTS 可能要几分钟，CosyVoice 可能再崩一次）；它跑在子进程里，不影响主服务，但结论要等这次跑完才落盘。
- 质检/适配的时间戳可能不同（计划重算只刷新质检，不重跑适配），UI 分别显示各自时间。

---

## 8. 第二轮实施：选角 / 句内语速 / 定稿闸门（2026-12-11 晚）

### 8.1 选角（角色类型 → 音色）

- 声音卡新增：`voiceGender`（男/女/中性/未知）、`voiceProfile{pitch,texture,energy,accent,baseRate}`、`catchphrase`、`defaultEmotion`、`avoidReference`。
- 音色库（设置页 `voiceLibrary`）：`id + 性别 + 年龄 + 备注`。角色卡留空时，`build_plan` 按 cast 的 `people`（如「男性中年」）从库里挑；卡上写了但性别不符 → 该行 `missing_voice`，定稿被拦。
- 修复张角女声事故：`c0066` 卡写的是 `zh_female_vv_uranus_bigtts`，角色是「男性中年」，现在生成计划会直接标「音色性别不符」，整集配音被拦下，直到换成男声 ID。
- `voiceProfile` 里音高/质感/能量/口音会拼成 Seed-Audio 的「角色画像」；`baseRate` 乘在每句 rate 上。

### 8.2 句内语速（`dialogue[].segments` → 计划 → 合成）

- `build_plan` 现在读 `dialogue[].segments`（`speech.normalize_segments` 校验能拼回原句），给每行 `segments` + `estimate{seconds,cps,segments[]}`；改了分段会让签名字段变化 → 旧 take 变「需重配」。
- 逐句页展开气口时可改每段倍率；保存走 `voice_performance`（同时回写 `scene.dialogue[].segments`，`pacingSource=manual`）。
- 新增 `POST /voice/pacing`：调用已有的 `plan_line_pacing()`（文本模型分句+配速）后重建计划。
- 新增设置 `voiceSegmentMode`：`prompt`（默认，1 次/句）或 `split`（每段一次 + atempo 拼接，确定性）。

### 8.3 定稿闸门

- `voicePlan.locked` + `lockedAt`；`GET /voice/status` 返回 `checks{blockers,notes}`。
- `POST /voice/lock {locked,force}`：硬拦项（缺声音/性别不符）未解决时拒绝；`voice_synthesize` 未定稿直接拒绝（单句试配不受限）。
- 任何计划重建、表演/分段保存都会自动解锁——改完要重新确认。
- UI 新增「定稿（N）」页：定稿状态、阻塞项、逐句总表（音色/性别/分段/预计/镜头/结论）、「重排语速」「确认定稿」。

### 8.4 实测结论（真 TTS，9 次调用）

- 温和分段提示词**不改变句内比例**（第一段占比 28.0%→28.0%）。
- 强措辞能改比例（28%→34%）但**把 4 个停顿压成 1 个**、总时长 −25%，不能配镜头。
- `speech_rate` 不单调（0.75/1.0/1.25× = 3.24/3.00/3.40s）。
- 结论：句内语速要确定性 → 用 `split`（分段合成 + atempo）。详见 [`VOICE-RATE-EXPERIMENT.md`](VOICE-RATE-EXPERIMENT.md)。

### 8.5 新增接口

```text
POST /api/episodes/{id}/voice/pacing   文本模型分句+配速，写 dialogue[].segments，重建计划
POST /api/episodes/{id}/voice/lock     定稿 / 解除定稿（{locked,force}）
```

### 8.6 截图

- 定稿页：`docs/screenshots/voice-panel-20261211-lock.png`
- 声音卡（声线细节 + 性别冲突）：`docs/screenshots/voice-panel-20261211-casting.png`
- 语速实验波形：`docs/screenshots/voice-rate-waveforms-20261211.png`

### 8.7 推理模型补全「没有的角色」（2026-12-11 追加）

不在 cast、也没有声音卡的角色（南华老仙 / 皇甫嵩 / 旁白这类）原来性别是空的，会静默落到全局默认女声。
现在改成：**性别未知就报缺声音**，并可以一键让文本模型（DeepSeek）推断：

- `POST /api/episodes/{id}/voice/infer`（body `{names?, force?}`）：把「名字 + 出场台词 + 题材/标题 + cast 里已有的标签」拼成一次
  JSON 请求，模型返回 `gender / ageBand / archetype / pitch / texture / energy / accent / voiceHint / confidence / reason`。
- 结果写进声音卡：`voiceGender`、`voiceAgeBand`、`voiceType`、`voiceProfile`，并记 `voiceInference{source:"ai", at, model, confidence, reason, voiceHint}`；
  人工随时可改。推断后自动重建计划。
- 只推断**声线设定**，不编造音色 ID：性别补齐后，如果音色库里有对应性别的条目，计划和定稿会自动用上；
  没有就报「缺男声音色」，提示去音色库加一条。
- UI：声音卡页每个角色一个「推断声线」按钮 + 「AI 推断」标签 + 一行推断说明；定稿页有阻塞时出现「让推理模型补全性别 / 声线」。
- 实测（ep0010，1.6 秒）：南华老仙 → 男 / 老年 / 道门长者（高置信，理由：名号「老仙」+ 授《太平要术》+ 文言）；
  皇甫嵩 → 男 / 中年 / 汉军统帅；张角仍是「音色性别不符」（卡上写死女声）。
- 截图：`docs/screenshots/voice-panel-20261211-inferred.png`

### 8.8 把推断内化进流程（2026-12-11 追加）

上一版还要人工点「推断声线」；现在改成**流程内自动**，不再需要人去找同类问题：

- `voice_plan`（生成/更新计划）、`voice_pacing`（重排语速）、`voice_lock`（确认定稿）都会在动作前调用
  `_auto_casting()`：把「不在 cast / 没有性别」的角色交给文本模型推断一次，写回声音卡，再建计划。
- 已经推断过（有卡、有性别）的角色自动跳过，不重复计费；`autoVoiceCasting=false` 可整体关闭。
- 没有文本模型 Key、或模型调用失败时**静默跳过 / 只挂 warning**，不阻塞计划生成。
- 结果会出现在响应的 `episode.autoInferred`，UI 在计划/定稿的 toast 里写「模型自动补全：皇甫嵩」。
- 实测：删掉 `皇甫嵩.json` 后点「生成 / 更新计划」，1.4 秒自动推断并重建卡片（男/中年/汉军统帅，source=ai），
  响应里 `autoInferred` 带名字，阻塞项从「缺性别」变成「缺男声音色」。
- 仍然只推断声线设定，不编造音色 ID；要真正出声，还得在设置 → 音色库里放一条对应性别的真实 speaker ID。

- **自动改配（同类的「卡上音色性别不对」也内化）**：卡上写死的音色性别和角色不符时，只要音色库里有同性别的声音，
  计划阶段就直接改用库里的（**不改卡**，只给行打 oiceAutoFixed + oiceNote，定稿表写「已按性别改配」）；
  库里没有对应性别才回到「音色性别不符」的阻塞。实测：临时塞一条男声进库 → 张角 3 句自动改配、阻塞清零、定稿通过；
  删掉这条假音色 → 回到「音色库里没有可替换的男声」。截图：docs/screenshots/voice-panel-20261211-autofix.png

### 8.9 从“补性别”扩成“补整卡空白”（2026-12-11 晚）

用户要的不是只补 gender，而是**当原文信息不足以填满声音卡时，由模型补全能补的字段，补不出的留空**：

- 推断目标 = 任何**有台词**、且声音卡存在可推断空白的角色：`voiceGender / voiceAgeBand / voiceType /
  voiceProfile.pitch|texture|energy|accent / defaultEmotion`；已填好的字段不覆盖。
- **不推断**：音色 ID、参考音频、参考音频转写、口头禅——这些要么是外部资源，要么编了会污染剧本。
- 提示词原则（V2）：身份影响**气质与语速**，不是音高——「老仙/仙人」要推的「不骄不躁、老成、气定神闲」；
  世界观/题材决定语域（古装偏文言、市井偏口语）；不要因为台词温柔判女性；不要给旁白编人格。
- 角色多时按 **6 个一批**调用，避免一次输出被截断；每批失败不影响其它批。
- `voiceInference.version=2`：旧版（只补性别）的记录会被视为过期并自动重跑一次；补齐后不再重复调用。
- 实测（ep0010，一次计划调用 4.2 秒）：`张飞 → 男/青年/低/洪亮粗犷/外放/普通话/性烈如火`、
  `关羽 → 男/青年/中低/沉实略厚/沉稳果决/文白夹杂/傲然沉稳`、`刘备 → 男/青年/…`、
  `张角 → 黄巾首领/男/中年/语速中等，重音落在“民心”“取天下”`；`南华老仙 → 道门长者/男/老年/不骄不躁，带告诫感`。
  口头禅（如「汝等」）仍然留空，等人工按剧本填。
- 再点「生成 / 更新计划」为 0.1 秒（没有空白可补就直接跳过，不重复计费）。
- 截图：`docs/screenshots/voice-panel-20261211-fieldfill.png`

### 8.10 自建音色资产：设计音色 → 参考音频复用（2026-12-11 晚）

用户问「方舟男声 ID 还要手输？不能提示词返回一个音色、再存成资产库？」——结论与做法：

- **方舟没有注册新 speaker ID 的接口**：`speaker://` 是官方固定音色表，文生语音（T2A）只返回音频。
- 但 T2A 能按「角色画像」生成一段声音；把这段 WAV 存进 vault，之后每句都用它做**参考音频**
  （`reference_audio`，`data:` 内联，`seed_audio.SeedAudioClient.generate` 已有能力），
  就不再依赖官方列表——这就是自建音色资产库。
- 新增 `POST /api/episodes/{id}/voice/design`（body `{characterId, sampleText?}`）：
  用声音卡的「性别/年龄/类型/音高·质感·能量·口音/默认情绪 + 世界观」拼成提示词，
  取该角色最长的一句台词当样音，生成一段参考 WAV，存到 `vault/voices/refs/designs/<角色>-<时间>.wav`；
  写回卡：`refAudio=该 WAV`、清空 `doubaoVoice`、`engine=doubao-api`、`voiceDesign{seconds,hint,sampleText,previousSpeaker}`。
- 合成路径：`DoubaoAudioEngine` 发现卡上有 `refAudio` 就走「模仿 @音频1 的音色和说话方式」的参考生成，
  不再需要 `speaker://`；`resolve_voice` / `missing_voice_reasons` 把「有参考音频」视为有效音色。
- `GET /api/voices/{characterId}/ref` 用于试听卡上的参考音频（no-store）。
- 成本：按输出音频时长计费（1 元/分钟），设计一段 10 秒样音约 0.17 元；每句合成的参考音频另计。
- 声音卡 UI：没有可用音色时出现「设计音色」；设计完显示「自建音色」标签、秒数与提示，
  可「试听音色 / 重新设计」。截图：`docs/screenshots/voice-panel-20261211-designed.png`
  可「试听音色 / 重新设计」。

### 8.11 台词念错/语速赶：提示词污染 + 定速（2026-12-11 晚）

现象：南华老仙 v001 的 6.2 秒成品，听感上「台词基本念错、语速偏快」。

定位（同一句、同一把参考音色，只改提示词）：

| 提示词 | 时长 | 结论 |
|---|---|---|
| 只有台词（无表演提示） | 11.0s | 正常 |
| 当前版本（含「此名太平要术。」1.05× 等分句片段） | 7.56s | 快 30%，赶着念 |

- 根因：`prompt_direction` 里塞了**带引号的台词片段、`0.95×` 倍率、分句说明**。Seed-Audio 会把它们当成台词内容一起处理，导致赶读/漏读。
- 注意：Seed-Audio 返回的逐字字幕是**按输入文本回显**的，不能用来查「念错」；三组对照字幕都 100% 匹配，但时长差 30%。

修复：

1. `sanitize_direction()`：去掉 `「…」/“…”/‘…’` 片段、`N×` 倍率、`语速按分句走…` 说明，只留 ≤90 字的情绪/音色描述。实测清洗后提示词：
   `苍老而威严，语速平缓，第二句放慢加重，最后一句声音压低，字字咬清，尾音短促`
2. 语速不再交给 `speech_rate`（实测 0.75/1.0/1.25× = 3.24/3.00/3.40s，非单调），改成**按预期时长做 atempo**：
   合成后按 `实测时长/预期时长` 定速（0.75–1.3，>6% 才动）。同一句多跑几次会落在同一时长。
3. 年龄段兜底语速：卡上没写 `baseRate` 时，老年 0.9、中年 0.96、青年 1.0（仙人默认慢 10%）。
4. 新增质检 `too_fast`：实测 < 预期 0.7 倍 → error「可能漏字/念错，建议重配」；>1.5 倍 → warning。
5. 试配/整集合成结束都刷新 QC（之前面板会挂着上一版时长）。

结果（南华老仙 v001，真实调用）：

- 修改前：6.202s，提示词一把分句片段；
- 修改后：**9.931s**（预期 9.92s），提示词一句话；
- 与镜头 7s 的关系：QC 报 warning「9.9s 比镜头还长」——这是台词长度问题，不是念错；要压进 7s 只能拆句/加快到 1.19×（已到 fit 上限附近）。

### 8.12 「仙风道骨」原型预设（2026-12-11 晚）

用户反馈：语速可以了，但**没有仙风道骨的感觉**。先查资料，再把结论做成可复用预设，不是只改一张卡。

资料结论（可执行的部分）：

- 音色：中低、偏厚、**气声虚化**、略带沙哑；但别压到发闷（低于 -15Hz 会像反派）。
- 语速：0.82–0.92 倍；一快就变世俗。
- 情感：calm/克制，style degree < 0.6；cheerful/excited 一出就成“热情客服”。
- 威严：靠**停顿 + 句尾收住 + 关键字重音**，不是靠吼。
- 念诵腔：道教声乐的「念唱式」起伏不大、似念似唱；「吟诵式」**音域窄、一字一音、句末落音规范**。
- 四件套：清虚音色（气声）、慢语速、淡语调、长尾音。
- 反面：播音腔、洪亮、上扬尾音、大侠豪迈、阴森反派。

落地：

- `VOICE_PRESETS["xianfeng"]`（仙风道骨）：pitch 中低、texture 气声虚化略沙、energy 收着说不疾不徐、
  accent 文白夹杂字尾收住、defaultEmotion 超脱不骄不躁慈悲中带告诫、baseRate 0.88。
- 命中方式：角色名/类型/标签里出现「仙/道长/真人/老仙/道门/方士/天师/世外」等词；只覆盖 AI 推断补过的字段，
  人工填过的字段不冲掉；首次套用时把「低/气定神闲」这类泛值升成原型值。
- 设计提示词换成整段配方（气声、窄音域、句尾下沉、念白不唱、五个“不要”）；每句合成时追加短提示
  `气声、收着说、句尾下沉、停顿留白`（≤90 字，避免再次污染台词）。

实测（南华老仙，真实调用；design 16.1s，preview 24.4s）：

| 指标 | 旧 design | 新 design | 旧 v001 | 新 v001 |
|---|---|---|---|---|
| 时长 | 7.73s | **12.72s** | 9.93s | **10.41s** |
| 中位 F0 | 127.7 Hz | **106.7 Hz** | 134.1 Hz | **112.7 Hz** |
| F0 p90−p10 | 131.6 Hz | **95.3 Hz** | 152.2 Hz | **137.6 Hz** |
| 静音占比 | 0.336 | 0.343 | 0.387 | 0.332 |

解读：音更低、音域更窄（起伏小、不戏剧化）、整体更慢，方向对；但**停顿占比没有明显升高**，
“留白”目前主要来自慢速而不是长停顿——如果还觉得赶，下一步可以后处理插静音/加大句间停顿。
截图：`docs/screenshots/voice-panel-20261211-xianfeng.png`

### 8.13 音色卡库（15 张典型声线，2026-12-12）

用户要「多收集一些典型的声音特点，做成音色卡」。做成可套用的库，而不是文档清单：

- `darkroom/voice_presets.py`：15 张卡，每张含 label/category/gender/ageBand/keywords/
  fields（类型/音高/质感/能量/口音/情绪）/baseRate/designPrompt/styleHint/summary。
- 覆盖：帝王威压、军师谋士、武将猛将、书生文士、市井痞气、阴鸷反派、疯批病娇、大叔沧桑、
  仙风道骨、御姐气场、少女清亮、老妪慈声、少年阳光、正太稚气、旁白叙述。
- 每张卡的设计提示词都带反例（不要播音腔/不要吼/不要夹子音/不要甜腻…），styleHint ≤90 字且不含台词片段。
- 自动命中按关键词 + **性别过滤**（男声卡不会套到女角色）；只覆盖 AI 推断补的字段，人工填的不动。
- UI：角色卡新增「音色卡」下拉 + 套用按钮 + 一句话说明；套完出现标签（如「武将猛将」），
  已有自建音色的会提示「点重新设计才会换音质」。
- API：`GET /api/voice-presets`、`POST /api/episodes/{id}/voice/preset` {characterId, preset}。
- 实测：张飞套「武将猛将」→ 中低/胸腔厚略沙/外放/直白字头重/血性果决/语速 1.02，7 项生效；
  43 项测试通过。截图：`docs/screenshots/voice-panel-20261212-presets.png`
- 依据：FlowPix 道长两篇、道教文化中心声乐、B 站声线分类合集与万叶少年音教学（喉腔为主/胸腔少/少量气息）。
  整理见 `docs/VOICE-CARDS-LIBRARY.md`。

### 8.14 上千角色怎么区分：原型 + 个体差异 + 群演池（2026-12-12）

问题：三国出场几千人，不能全用一张音色卡。做成三层，不靠人工一人一卡：

1. **原型卡**（15 张）：帝王/军师/武将/书生/市井/反派/疯批/大叔/仙风道骨/御姐/少女/老妪/少年/正太/旁白。
2. **个体差异**：角色 id 做 MD5，稳定得到 音高半档 / 质感偏干润薄沙 / 能量收放 / 尾音习惯 / 语速 ±3%；
   单原型 3×4×3×3×3 = 324 种，15 张 ≈ 4860 种组合。偏移写进卡（音高描述、质感、能量、baseRate）
   和设计提示词（“音高比同类偏低半档”），所以 WAV 本身有差别。
3. **群演音色池**：台词 ≥ 8 句算主要角色（独立设计）；不足的先查同原型池，占用 <3 人就直接复用
   （0 生成 0 元），没有才生成并入池。池记录在 `vault/voices/pools.json`。

实测（ep0010，8 个说话角色，`POST /voice/cast`，0.12 秒、不花钱）：

- 主要 1 人（刘备 9 句，独立）；已有自建音色 1 人（南华老仙，独立）；待进池 6 人。
- 个体差异确实各不相同，例如：
  - 张飞：音高偏低半档 / 质感略沙 / 能量外放一分 / 句尾略拖 / 语速 -3%
  - 关羽：音高偏高半档 / 质感略沙 / 能量收三分 / 句尾收住 / 语速 -3%
  - 曹操：音高偏低半档 / 质感略沙 / 能量收三分 / 句尾收住（帝王威压）
- UI：配音面板「分配音色」弹窗，逐行显示 角色/台词数/层级/音色卡/个体差异/分配状态。
  截图：`docs/screenshots/voice-panel-20261212-cast.png`
- 成本估算：100 个有台词角色 ≈ 主要 20 次设计 + 次级 14 把池 ≈ 34 次 ≈ 5 元/集。
- 文件：`docs/VOICE-CASTING-SCALE.md`；单测覆盖 variant 稳定性、池占用上限、整集分配。
