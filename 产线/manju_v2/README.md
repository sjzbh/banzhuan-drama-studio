# manju_v2 · 关键帧驱动流程

> 与工坊原流程**并存**，不修改旧流程。默认走本流程，可切回旧流程。

## 目录

```
manju_v2/
  config.json            配置（默认流程、模型、路径）
  assets/entities.json   实体源定义：人物 / 场景 / 物品（含身份号）
  shots/*.json           镜头定义：关键帧 + 分段 + 字幕
  lib/ark.py             Ark 直连（图生图、首尾帧视频）
  lib/darkroom.py        工坊封装（启动、入库、取图）
  lib/media.py           ffmpeg 剪辑（裁切拼接、字幕、抽帧）
  run_pipeline.py        总入口
  work/<shot>/           中间产物（关键帧、片段、manifest）
  out/                   成片
```

## 用法

```bash
python run_pipeline.py --shot ep0001_s01_breakin --stage keyframes
python run_pipeline.py --shot ep0001_s01_breakin --stage video
python run_pipeline.py --shot ep0001_s01_breakin --stage edit
python run_pipeline.py --shot ep0001_s01_breakin --stage all

# 只看 edit 会怎么裁，不写盘
python run_pipeline.py --shot ep0001_s01_breakin --stage edit --dry-run

# 保留旧行为：不量运动，直接用 shot JSON 里的 use
python run_pipeline.py --shot ep0001_s01_breakin --stage edit --manual-use
```

断点续跑：已存在的产物自动跳过，`--force` 重做。

## 流程

```
entities.json          人物卡 / 场景卡 / 物品卡（身份号）
      ↓
F0 空镜（图生图，无参考）       ← 本场所有机位的母版，生成后自动入库
      ↓
FA 首帧（参考 F0 + 人物卡）
      ↓
FB 关键帧（参考 FA）            ← 只改环境，人物不动 = 反射延迟
      ↓
FC 尾帧（参考 FB + 新增人物卡）
      ↓
SEG1 FA→FB（首尾帧）  +  SEG2 FB→FC（首尾帧）
      ↓
自动量运动曲线 → 按有效段裁切拼接 → 字幕 → 成片
```

## edit：不再手填 use

`--stage edit` 会先对每段跑一次运动曲线（8fps 抽帧算灰度差），再决定裁哪里：

| 情况 | 行为 |
|---|---|
| 量到动作（第一条） | `[onset−0.1, 强动作结束+0.05]`，先建立空间 |
| 量到动作（中间镜头） | `[onset+0.2, 强动作结束+0.05]`，切进来第一帧就在动 |
| 量到动作（最后一条） | `[onset+0.2, 含落定+0.05]`，让反应收完 |
| 整段静止 | 退回 shot JSON 的 `use`；没有就保留整段 |
| 没有 ffmpeg / 抽帧失败 | 同上，并在日志里说原因 |
| `--manual-use` | 完全不量，直接用 JSON 的 `use` |
| `--pre-roll` / `--post-roll` | 覆盖前后摇；负的 pre-roll = 切进动作里 |

每个窗口和来源写进 `work/<shot>/manifest.json`：

```json
"edit": {
  "SEG1": {"use": [3.4, 4.05], "source": "auto", "duration": 5.06,
           "onset": 3.5, "motionEnd": 4.38, "usableRatio": 0.21, "notes": ["前 3.5s 几乎没动…"]}
},
"editSummary": {"segments": 3, "autoWindows": 3, "generatedSeconds": 15.17,
                "usedSeconds": 1.92, "ratio": 0.13, "actualSeconds": 1.88}
```

`shot JSON` 里的 `use` 从此只是兜底；想回看工具单独量一次，用
`python tools\motion_curve.py --shot shots\<镜头>.json --spark`。

### 字幕：写在源片段时间里

自动窗口会改变成片总时长（本场 4.7s → 3.46s），所以字幕不再写「成片第几秒」，改成写在源片段里：

```json
"subtitles": [
  {"seg": "SEG3", "at": "onset", "text": "星瑕？"},
  {"seg": "SEG2", "at": 0.4, "to": 1.2, "text": "都别动"}
]
```

| 字段 | 含义 |
|---|---|
| `seg` | 哪一段（和 `segments[].id` 对应） |
| `at` | 源片段里的秒数；写 `"onset"` 就锚到这一段的动作起点 |
| `to` | 可选，源片段里的结束时间；不写就按字数估（0.22 秒/字，夹 0.9–4 秒） |
| `text` | 字幕正文 |

裁切方案定下来后，`edit` 会自动把它们映射到成片时间；落在窗口外的会被丢弃，并在日志和 manifest 里写明原因。
拼接后实际时长和计划差零点几秒时，整条字幕轴再等比缩一次（本场 ×0.966）。
旧格式（只有绝对 `start/end`）按新旧总时长比例缩放，仍然可用。

`manifest.json` 的 `subtitles` 会留下最终 cues（含 `plannedTotal` / `actualTotal`），方便回查。

## 三条设计规则

1. **先场景后人物**：空镜必须先出，后面所有机位从它派生，背景才不会漂。
2. **反射延迟 = FA 与 FB 之间人物不动、环境剧变**。"没动"最容易生成，"愣住"最难。
3. **共用帧不能重做**：FB 同时是 SEG1 的尾帧和 SEG2 的首帧，所以拼接处必然无缝。

## 第四条规则（跑完第一场才发现的）

> **全景里演反应等于没演。**

「破门而入」初版只有一个全景，让星瑕"被吓得后仰"——他人在画面里只有几十个像素，10cm 的后仰就是 3 个像素，观众根本看不见。

改成三段结构后成立：

| 段 | 景别 | 职责 |
|---|---|---|
| SEG1 | 全景 | 房间平静 → 门被轰开（人物不动 = 反射延迟） |
| SEG2 | 全景 | 尘土扩散、老师夹着织雪入画 |
| **SEG3** | **中近景** | **星瑕的反应（转头、睁眼、张嘴）** |

**反应必须单独给一个够得着的景别。** 这同时也验证了"同一空镜派生多机位"：
SEG3 的两个关键帧从 FA 派生，背景（窗、书架、台灯、床）与全景一致。

## 第五条规则（这次卡顿查出来的）

> **反应镜的第一帧不能是「还没反应」。**

SEG3 原来的 FD1 是「平静、低头看报名表」，FD2 是「后仰受惊」。切进这个中近景时，
观众先看到 0.3 秒的平静脸，然后才被吓——而上一镜（全景）里破门已经发生过了。
**这等于把时间线倒回去重播一次**，读起来就是「停顿，然后惊吓」。

正确做法：反应镜的首帧应该是**反应中段**（身体已经后仰、嘴已经张开），
平静状态只属于事件发生之前的镜头。实在没有中间帧时，剪辑上切进动作 0.2 秒
（`edit` 现在默认这么做），代价是丢掉起手的预备动作。

另一条相关：**全景不要承担小幅度反应**。10cm 的后仰在全景里只有几个像素，
观众看不见；反应必须给到中近景。

## 第六条规则：关键帧是动作姿态，不是结果状态

FB 原来写的是「门已经被轰开」——这是结果。首尾帧插值只能补两帧之间的位移，
不会自己发明「踢」这个动作；两帧都是「摆好」的状态，过渡就只剩淡入淡出。
观众看到的是门自己炸开、老师凭空站好，而不是一脚踹开。

正确写法是把**接触帧**放进关键帧：

- 右腿踢入、大腿抬起、小腿绷直、鞋底压在门板上（腿还没收回）；
- 门板以靴底接触点为原点向内爆裂，木屑呈放射状；
- 下一帧才是收腿、跨过门槛站定。

碎屑同理：要写「从接触点放射状飞溅」，不是「已经在飞」。

## 第七条规则：手要写清楚哪只手、抓谁、在衣服里还是外

「腋下夹着」会让模型自由发挥：FC 里老师在织雪胸前多长出一只手，而且找不到手臂。
写法要落到可检查的层面：

- 「右手从**布料外侧**抓住后领，手指在衣服外面」；
- 「左手垂在身侧、被斗篷挡住，不扶门框」；
- 「画面里只允许老师右手和织雪两只手这三只手部」；
- 反向词写「多余的手、第三只手、手穿过衣服或身体、六指、左右手错误、镜像」。

小幅度错误肉眼要放大才看得见，用 `tools/audit_keyframes.py` 两遍扫：
先整图找人，再按人物框放大逐个数「手掌 / 手臂」，对不上的手掌就是穿模或多余的手。

```powershell
python tools\audit_keyframes.py --shot 产线\manju_v2\shots\ep0001_s01_breakin.json
python tools\audit_keyframes.py --image ...\FC.png --expect "老师右手抓着织雪后领，左手垂在身侧"
```

## 踩过的坑

| 坑 | 现象 | 对策 |
|---|---|---|
| 视频模型通道 | `/api/v3` 报 `ModelNotOpen` | 视频走 `/api/plan/v3` + `agentPlanApiKey` |
| duration 格式 | `--duration 5s` 报参数无效 | 写 `--duration 5`，**不带单位** |
| 响应结构 | `content` 有时是对象不是数组 | 两种都兼容 |
| ffprobe | 工坊目录里只有 ffmpeg，没有 ffprobe | 用 WinGet 的 ffprobe |
| **首尾帧节奏** | 变化被推到段尾，前段静止 | **已自动化**：`--stage edit` 量运动曲线后自动裁；单独看用 `tools/motion_curve.py` |
| manifest 旧路径 | 项目搬过目录，manifest 里还是旧绝对路径 | `manifest_path()` 会按当前 `work/<shot>/` 自动回填，不必重跑生成 |

## 切换新旧流程

```bash
python switch.py --show                 # 看当前默认流程
python switch.py --set v2_keyframe      # 默认走新流程（关键帧驱动）
python switch.py --set v1_linear        # 默认走旧流程（工坊原流程）
```

- `config.json` 的 `flow.default` 是唯一开关。
- 默认流程不是 v2 时，`run_pipeline.py` 会**拒绝运行并提示**，避免误用。
- 需要临时强跑：`--ignore-flow`。

旧流程（v1）是「首帧 + 文字描述」，仍在工坊里跑，未做任何改动。
