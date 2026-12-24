# 镜头契约（Shot Contract）与连续性账本

> 代码：`darkroom/shot_contract.py`　集成：`pipeline.py` / `routes/drama.py` /
> `drama/{storyboard,render,qa}.py` / `quality.py` / `golden.py`
> 测试：`tests/test_shot_contract.py`（另有 `tests/test_golden.py` 钉住黄金集指标）
> 质量门：第 5 道「镜头契约 / SHOT CONTRACT」，问题按 `kind=continuity` 并入「连续性 / CONTINUITY」

镜头契约把「这一镜到底怎么拍、画面里有什么、和上一镜怎么接」从散文提示词里抽成可校验、
可锁定的结构化字段。它解决三个具体问题：

1. **提示词漂移**：分镜、关键帧提示词、视频提示词、剧本化四处的景别/机位/服化道容易各写各的；
   契约一旦声明（显式手填或拆镜生成），所有提示词都注入同一段「必须遵守」的锁定块。
2. **跨镜连续性**：换装、时段跳变、道具易手/消失、轴线翻转、场景锚点漂移会在生成前/后被
   连续性账本发现，而不是等成片里穿帮。
3. **生成前后校验**：非法枚举在保存时就被拦住（400/ValueError）；已绑定图片不存在、首尾帧
   差异大、显式 staging 与景别矛盾、提示词运镜与契约相反会在质量门里变成可见警告。

**旧项目不需要迁移**：没有 `scene.contract` 的镜头照常从现有 `shotSize / prompt / setting /
castRefs / props / dialogue / entryState / exitState` 推导出 `source=inferred` 的契约，只是
不注入锁定块、也不参与参数漂移检查；账本仍然会算出来。

---

## 1. 数据结构

```json
{
  "schemaVersion": 1,
  "source": "explicit",
  "inferredFields": ["cameraAngle", "focalLengthMm", "axis", "durationSec"],
  "shotSize": "中景",
  "cameraAngle": "over_shoulder",
  "focalLengthMm": 35,
  "cameraMove": "push_in",
  "axis": {
    "line": ["织雪"],
    "screenDirection": "left_to_right",
    "eyeline": "screen_left"
  },
  "lighting": {
    "timeOfDay": "night",
    "sources": ["暖灯"],
    "direction": "back"
  },
  "location": {
    "sceneAssetId": "SCN-0001",
    "name": "面包店",
    "anchors": ["玻璃窗", "柜台"]
  },
  "cast": [
    {
      "name": "织雪",
      "wardrobe": "新雨衣",
      "lookId": "i0001",
      "screenSide": "left",
      "facing": "right",
      "props": []
    }
  ],
  "props": [
    {"name": "黑面包", "state": "held", "holder": "织雪"}
  ],
  "action": {
    "entry": "站在柜台前",
    "exit": "转身离开",
    "main": "把黑面包递出去"
  },
  "dialogue": [
    {"speaker": "织雪", "delivery": "急切地喊", "emotion": "急切"}
  ],
  "durationSec": 4.0
}
```

字段与枚举：

| 字段 | 取值 |
| --- | --- |
| `shotSize` | 大远景 / 远景 / 全景 / 中全景 / 中景 / 中近景 / 近景 / 特写（可带括号注释或「镜头」后缀；不做子串猜词） |
| `cameraAngle` | `eye_level / high_angle / low_angle / over_shoulder / pov / side / back / top_down` |
| `focalLengthMm` | 12–300；按景别默认：大远景 20 / 远景 24 / 全景 28 / 中全景 32 / 中景 35 / 中近景 50 / 近景 50 / 特写 85 |
| `cameraMove` | `fixed / push_in / pull_out / pan_left / pan_right / tilt_up / tilt_down / track / handheld` |
| `axis.screenDirection` | `left_to_right / right_to_left / toward_camera / away_from_camera / static / unknown` |
| `axis.eyeline` | `screen_left / screen_right / center / left / right / unknown` |
| `lighting.timeOfDay` | `dawn / morning / noon / afternoon / dusk / night / unknown` |
| `lighting.direction` | `front / side / back / top / bottom / left / right / unknown` |
| `props[].state` | `held / on_table / worn / carried / present / missing / unknown` |
| `cast[].screenSide` | `left / right / center / unknown` |
| `cast[].facing` | `left / right / toward / away / three_quarter / unknown` |
| `source` | `inferred`（旧镜头推导）/ `generated`（拆镜模型给出）/ `explicit`（人工或 API 显式保存） |
| `inferredFields` | 未显式提供、仍沿用推导值的字段名，方便 UI/审阅知道哪些是猜的 |

景别与焦段参考区间 `SHOT_FOCAL_RANGES`：大远景 14–35、远景 18–40、全景 20–45、中全景
24–50、中景 28–58、中近景 35–70、近景 40–85、特写 50–135mm。超出区间 0.7×–1.5× 只给
`contract_lens_mismatch` 警告，不阻断。

### 三种来源与规整

- `infer_contract(scene, episode)`：纯规则推导。景别依次看 `scene.shotSize`、显式 staging、
  提示词/设定文本；机位角度看 staging.angle 与文本关键词（过肩/俯拍/仰拍/主观/侧拍/背面等）；
  运镜看 `camera/prompt/videoPrompt/action`；时段、光源、光向、场景锚点、角色站位/朝向、
  服装（有 `lookId` 时记 `固定造型 · <lookId>`，否则「固定服装」）、道具状态/持有者、对白情绪
  也从文本与字段里推。兼容只有 `castRefs` 没有 `characters` 的旧镜头。
- `build_contract(scene, episode, shot=...)`：拆镜时优先用模型 `shot.contract`，归整为
  `source=generated`，未提供的字段回落到推导值。
- `normalize_contract(raw, scene, episode, source=...)`：以推导结果为底合并显式字段；
  保留已存契约的 `inferredFields`，否则按实际提供的字段算补集；显式改了 `shotSize` 却没给
  合法焦段时，默认焦段跟着景别走（例如改特写 → 85mm），不留下旧景别的 35mm。
- `contract_of(scene, episode)`：服务/生成路径统一入口；已存 `explicit/generated` 契约按存储
  来源规整，否则调用 `infer_contract`。

---

## 2. 提示词锁定块（prompt_block）

`prompt_block(contract, force=False)` 默认只对 `source in {explicit, generated}` 输出；`force=True`
可强制包含推导契约（用于调试/预览）。段落顺序固定：

```text
镜头契约（必须遵守）：镜头：中景 / 过肩 / 35mm / 推近；方向：轴线 织雪，由左向右；
光线：夜晚 / 暖灯 / 逆光/背光；场景锚点：玻璃窗、门；角色：织雪（画面左侧，朝右，雨衣）；
道具：黑面包（手持·织雪）；动作：起幅：起；落幅：落；对白情绪：织雪=急切。
```

接入点：

- `drama/storyboard.py`：`_keyframe_prompt` 在 framing_lock 之后注入；`scriptify` 的
  `scene_payload` 带 `contract` 块并在指令里写明「硬约束」；`breakdown_beat` 的指令提示模型
  可写可选 `contract`，建镜后 `scene.contract = build_contract(...)` 并刷新账本。
- `drama/render.py`：`_scene_prompt` 与 `_scene_prompt_lean` 都注入契约块（视频提示词与实际
  请求一致）。
- `drama/common.py`：拆镜/剧本化系统提示词同步加入契约字段与硬约束说明。

---

## 3. 生成前校验（preflight）

`preflight_scene(scene, episode, include_staging=False)` 返回
`{ok, issues, errors, warnings, contract}`；`validate_scenes`（QA）与质量门都走它。
只有 `scene.contract` 存在时才检查原始字段（旧镜头无契约不报任何问题）。

**错误（阻断保存 / 关键帧 / 分段视频 / 视频，HTTP 400）**：

| code | 说明 |
| --- | --- |
| `contract_not_object` | 契约不是对象 |
| `contract_invalid_shot_size` | 景别无法识别（严格匹配，`空中景` 不会被当成中景） |
| `contract_invalid_camera_angle` | 机位角度无法识别 |
| `contract_bad_focal_length` | 焦段不是 12–300mm 的数字 |
| `contract_invalid_camera_move` | 运镜无法识别 |
| `contract_invalid_axis` | axis 不是对象/方向字符串，或方向无法识别 |
| `contract_invalid_lighting` / `contract_invalid_time_of_day` | lighting 不是对象，或时段无法识别 |
| `contract_invalid_location` | location 不是对象或锚点列表 |
| `contract_invalid_cast` / `contract_unknown_cast` | cast 结构不对、缺角色名，或出现本镜 `characters/castRefs` 之外的角色 |
| `contract_invalid_prop` | props 不是数组、条目结构不对或缺道具名 |
| `contract_invalid_action` | action 不是对象或字符串 |
| `contract_invalid_dialogue` | dialogue 不是数组或条目不是对象 |

**警告（可见但不阻断）**：

| code | 说明 |
| --- | --- |
| `contract_lens_mismatch` | 焦段超出该景别常用区间 0.7×–1.5× |
| `contract_invalid_light_direction` | 光线方向无法识别 |
| `contract_invalid_prop_state` | 道具状态不在枚举里 |
| `contract_action_mismatch` | 契约起幅/落幅与镜头 `entryState/exitState` 互相不包含 |
| `contract_dialogue_speaker_unknown` | 对白说话人不在本镜角色或台词里（标 `uncast: true` 可豁免） |

`raw_contract_errors(scene, raw, episode)` 在规整前检查提交的原始对象，只返回 error，
供 `EpisodeService.update_scene_contract` 与 `pipeline.update` 的 `contract` 补丁在保存前拦截
非法枚举，避免被 `normalize_contract` 静默回落到推导值。`blocking_message(issues, action)`
生成统一文案：`<动作>前镜头契约校验未通过：...`。

`include_staging=True`（质量门）会把 `staging.py` 的空间几何检查也包成 `kind=contract`：
显式空间参数推导不出任何可行景别时（如中近景 + 远距 + 长桌双人）报 `staging_no_two_shot` 等错误。

**入口阻断**：

- `generate_keyframes`：规划循环首镜 preflight 有 error → 抛 ValueError（不创建任务）；
  warning 收集进结果。
- `generate_scene_segments` / `_start_scene_task`（`generate_scenes` 等）：生成前 preflight
  有 error → 抛 ValueError（「生成视频前/生成分段视频前镜头契约校验未通过」）。
- 保存契约：`PUT/POST /api/episodes/{id}/scenes/{sceneId}/contract` 与
  `PUT /api/episodes/{id}` 带 `contract` 补丁时先跑 `raw_contract_errors`，失败 400 / ValueError。
- `EpisodeService._public` 给每个镜头写 `contractIssues`（preflight 问题列表，无问题则不写）。

---

## 4. 生成后校验（postflight）

`postflight_scene(scene, episode, config, library)` 返回 `{ok, issues, errors, warnings, contract}`。
参数漂移只对 `source in {explicit, generated}` 检查；帧存在性/首尾帧比对对所有镜头检查
（需要传入 `config` 与 `library`，两者都缺时跳过）。

| code | kind | 级别 | 说明 |
| --- | --- | --- | --- |
| `contract_shot_size_drift` | contract | warning | 快照 `scene.shotSize` 与契约景别不一致 |
| `contract_staging_drift` | contract | warning | 镜头有显式 `staging`，但 `staging_derive(staging).feasible` 不包含契约景别 |
| `contract_move_conflict` | contract | warning | 契约运镜与 `videoPrompt / prompt / camera` 任一字段推断出的相反运镜冲突（逐字段看，避免先出现的词盖掉冲突） |
| `contract_frame_missing` | continuity | warning | 已绑定 `firstFrameImageId / lastFrameImageId / keyframeImageId` 的图片不存在 |
| `contract_frame_drift` | continuity | warning | 首尾帧都存在且 `frame_check.compare` 分数 < 0.62 或结论「差异大」 |

首帧派生尾帧 / 首尾同图不会报漂移。`set_keyframe` 会把最近一次 postflight 结果写到
`scene.contractCheck = {checkedAt, ok, source, issues}`，方便前端在分镜卡上提示。

`episode_state(episode, stage, config, library)` 支持 `preflight | postflight | both`
（非法值回落 preflight）；postflight 问题并入统一 `issues`，但汇总时单独记在
`summary.postflightErrors / postflightWarnings`，不重复加到 `errors / warnings` 总数。
`audit_episode(episode, include_staging=False, postflight=None)` 完全只读，不写回 episode。

---

## 5. 连续性账本

### 账本行

`ledger_payload(episode)` 生成（并可由 `refresh_continuity_ledger` 写回
`episode.continuityLedger`）：

```json
{
  "schemaVersion": 1,
  "updated": "2026-12-24T00:00:00Z",
  "entries": [
    {
      "sceneId": "s1",
      "order": 1,
      "beatId": "b1",
      "title": "递面包",
      "locationId": "SCN-0001",
      "locationName": "面包店",
      "timeOfDay": "night",
      "lightingSources": ["暖灯"],
      "cast": [
        {"name": "织雪", "wardrobe": "新雨衣", "lookId": "i0001", "screenSide": "left", "facing": "right"}
      ],
      "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
      "axis": {"line": ["织雪"], "screenDirection": "unknown", "eyeline": "screen_left"},
      "anchors": ["玻璃窗", "柜台"],
      "action": {"entry": "站在柜台前", "exit": "转身离开"},
      "source": "explicit"
    }
  ]
}
```

排序按 `index > 0` 的 `index` 排，无 `index` 保持原顺序；`trashed` 镜头不进入账本和审计。
`audit_episode` 返回的场景里只输出账本子集字段，质量门报告用 `continuityChecks` 展示
entries / errors / warnings 以及各类跳变计数与完整 ledger。

### 跨镜规则（全部是 warning，`kind=continuity`）

上下文判定：`same_context` = `continuityFromSceneId` 指向前镜 / 同 `chainId` / 同 `beatId`；
`same_location` = 同 `sceneAssetId`（非空）或都无 id 时同名。

| code | 触发条件 | 豁免/说明 |
| --- | --- | --- |
| `continuity_location_jump` | `same_context` 且双方 `sceneAssetId` 非空且不同 | 镜头显式声明跨镜引用/同链/同拍时仍换地点 |
| `continuity_time_jump` | `(same_context or same_location)` 且已知时段不同 | 本镜 `timeJump` 标记，或 prompt/action 等含 `次日/翌日/入夜/天亮/数日后/转场/闪回/回忆/梦/多年后/片刻后` |
| `continuity_wardrobe_change` | 同角色、同上下文或同地点，服装不同 | 本镜 `wardrobeChange` 标记，或文本含 `换上/换装/换了一身/披上/脱下/脱掉/穿上外套/套上/裹上/围上/摘下/戴好/摘掉/改变装束` |
| `continuity_axis_flip` | `same_context` 且 `same_location`，角色屏幕侧 left↔right | 契约运镜是 `pan_left / pan_right / track`，或本镜 `axisCross` 标记/文本含 `反打/越轴/换轴/绕到/环绕/横移/摇过` |
| `continuity_prop_disappeared` | 同上下文，前镜道具非 missing，本镜缺失 | 当前契约是声明的（explicit/generated），且本镜文本无转移动词（递/接/给/夺/还/放/拿/收/扔/丢/消失/藏） |
| `continuity_prop_holder_change` | 双方 holder 非空且不同 | 同上转移动词豁免 |
| `continuity_prop_state_jump` | 道具从 held 变成 on_table/present | 同上转移动词豁免 |
| `continuity_anchor_drift` | 同地点双方 anchors 非空且无交集 | 双方 location 字段都是推导值（`inferredFields` 含 `location`）时跳过，避免文本锚点噪音误报 |

`summary` 同时给出计数：`timeJumps / wardrobeChanges / propChanges / axisFlips /
locationJumps / anchorDrifts / frameDrifts`，以及 `sceneCount / declaredContracts /
explicitContracts / generatedContracts / inferredContracts / contractErrors /
contractWarnings / continuityErrors / continuityWarnings / errors / warnings`。

---

## 6. 服务方法与 HTTP API

`EpisodeService` 通过 `ShotContractMixin` 提供：

| 方法 | 说明 |
| --- | --- |
| `shot_contract_state(episode_id, stage="preflight")` | 只读返回 `episode_state`，另加 `savedLedgerUpdatedAt`（已落盘账本的 `updated`，无则空串） |
| `validate_shot_contracts(episode_id, *, stage="preflight", refresh_ledger=False)` | 校验；`refresh_ledger=True` 时把当前账本写回 `episode.continuityLedger` 并返回新时间戳 |
| `refresh_continuity_ledger(episode_id)` | 等价 `validate_shot_contracts(..., refresh_ledger=True)` 的便捷入口 |
| `update_scene_contract(episode_id, scene_id, raw)` | 手改契约；支持 `{"contract": {...}}` 单键包装；`None / "" / {}` 清除契约回到推导模式；非法原始契约抛 `ValueError`，未知分镜抛 `KeyError`；成功后规整为 `source=explicit` 并刷新 `continuityLedger` 保存 |
| `update(episode_id, {"scenes": [{"id", "contract": ...}]})` | 同样的校验/清除逻辑，并在契约被触碰后刷新账本 |

HTTP 路由（均映射到上述方法；错误映射 `KeyError → 404`、`ValueError → 400`）：

```http
GET    /api/episodes/{id}/contracts?stage=preflight|postflight|both
POST   /api/episodes/{id}/contracts/validate    {"stage": "preflight", "refreshLedger": true}
PUT    /api/episodes/{id}/scenes/{sceneId}/contract     { ...契约... } 或 {"contract": {...}}
POST   /api/episodes/{id}/scenes/{sceneId}/contract     （同 PUT）
DELETE /api/episodes/{id}/scenes/{sceneId}/contract     （清除契约）
```

- `GET /contracts` 返回 `{"state": ...}`。
- `POST /contracts/validate` 返回 `{"state": ...}`；`summary.errors == 0` 时 200，否则 422
  （响应体仍带完整 state）。
- `PUT/POST/DELETE .../contract` 返回 `{"episode": episode}`（`_public` 已带各镜
  `contractIssues` 与 `savedLedgerUpdatedAt` 对应的 `continuityLedger`）。

---

## 7. 质量门与黄金集

- `quality.py` 的 `GATE_LABELS` 共 11 道门，新增 `shot_contract: "镜头契约 / SHOT CONTRACT"`
  位于 `style` 与 `license` 之间。
- `QualityGateService.audit` 先对每个镜头跑 `postflight_scene`（传入 config/library），再把
  `audit_episode(..., include_staging=True, postflight=...)` 的问题按 `kind` 路由：
  `continuity` → 连续性门，其他 → 镜头契约门。只读计算，不写回 `episode.continuityLedger`
  （需要落盘调用 `refresh_continuity_ledger`）。
- 报告新增：
  - `shotContractChecks`：`checked / declared / explicit / generated / inferred / errors /
    warnings / items[] / issues[]`；`items[]` 每镜含 sceneId/title/source/shotSize/cameraAngle/
    focalLengthMm/cameraMove/timeOfDay/castCount/propCount/issues。
  - `continuityChecks`：`entries / errors / warnings / timeJumps / wardrobeChanges / propChanges /
    axisFlips / locationJumps / anchorDrifts / frameDrifts / ledger / issues`。
- 门状态：error → fail；只有 warning → warn；否则 pass。
- `golden.py` 回归报告新增 `contracts` 块（`shot_contract.golden_metrics`，无时间戳）：
  episodeId、summary、scenes、ledger、issues；`format_report` 增加 `[镜头契约]` 行。
  黄金集基线：2 镜推断契约、0 错 0 警、账本 2 行；`s1` 中景 35mm push_in night，
  `s2` 中近景 50mm unknown。

---

## 8. 测试与边界

- `tests/test_shot_contract.py`：推导、规整、preflight 错误/警告、prompt_block、连续性 8 类规则
  与豁免、postflight 漂移/首尾帧、服务方法（保存/清除/刷新账本/错误不落盘）、拆镜与剧本化
  集成、关键帧/分段视频阻断、质量门 11 门与只读性、HTTP API 全流程。
- `tests/test_golden.py`：黄金集 `contracts` 指标与 `[镜头契约]` CLI 输出。
- 已知边界：
  - 镜头契约与连续性账本基于规则与文本线索，不是视觉模型识别；服装颜色/道具外观的像素级
    一致性仍靠关键帧链与首尾帧比对。
  - 连续性规则只在相邻账本行（按排序相邻）之间检查，不做全片长程推理；闪回/多时间线建议用
    `beatId` 或 `timeJump` 标记上下文。
  - 首尾帧漂移只在绑定图片并可读时检查；`frame_check` 分数阈值 0.62，与既有首尾帧检查一致。
  - 推断契约不注入提示词；要让关键帧/视频真正锁参数，必须显式保存或由拆镜生成契约。
  - `scene.contractIssues / contractCheck` 是派生字段，旧客户端可忽略；契约本身存在
    `scene.contract`，账本存在 `episode.continuityLedger`。
