# 镜头级参考包（ReferencePack）与多候选评审闭环

> 代码：`darkroom/reference_pack.py`、`darkroom/vision.py`（`VisualAuditor.review_shot` /
> `normalize_shot_review` / `judge_shot_review`）
> 集成：`darkroom/drama/storyboard.py`、`darkroom/routes/drama.py`、`web/assets/modules/{voice,film}.js`
> 测试：`tests/test_reference_pack.py`

参考包是「这一镜出图到底绑定了哪些资产版本」的单一事实来源；它和镜头契约分工明确：

- **镜头契约**（[SHOT_CONTRACT.md](SHOT_CONTRACT.md)）管「这一镜怎么拍」：景别、机位、焦段、运镜、
  轴线、光线、动作起止与站位。
- **参考包**管「画的是谁、哪套衣服、哪个场景、哪些道具、什么画风、不要出现什么」：
  六个槽位各自记录资产 ID、内容摘要与版本摘要，参考图按顺序标注用途。
- 出图前两者一起注入提示词（参考包块排在镜头契约块之后、基调锁之前）；
  出图后用现有 `scoring.py` 评分 + 可选 VLM 复查给出排序与建议；
  定向重抽只追加候选与追溯记录，**不覆盖人工已点选的首帧/尾帧**。

**旧项目不需要迁移**：没有 `referencePacks` 的镜头照常从现有 cast / locations / props /
`scene.contract` / 画风 / 基调现场构建参考包（读取接口返回 `stored: null`、`stale: false`、
`changes: [{slot: "pack", change: "added"}]`）；显式点「刷新绑定」或生成/评审/重抽时才落盘。

---

## 1. 六个槽位

固定顺序 `SLOT_KEYS = ("identity", "outfit", "location", "prop", "style", "negative")`。

| 槽位 | 数据来源 | 缺失/警告条件 |
| --- | --- | --- |
| `identity` | 本镜绑定角色（`scene.characters` 合并 `scene.castRefs` 姓名）；优先按 `characterId` 查人物卡（`library.get_character`），无卡回退成员/`castRefs` 字段 | 既无外形描述又无参考图 → `missing`；只有描述无图 → `warnings`「缺少角色参考图，仅靠文字锁身份」；只有图无描述 →「缺少外形描述，仅靠参考图锁身份」 |
| `outfit` | 镜头契约 `cast[].wardrobe`（非通用占位时，`source=contract`）；否则人物卡/成员/`castRefs` 的造型字段（`source=cast`） | 都为空或只是「固定服装 / 固定造型 · xxx」→ `source=missing` + warning |
| `location` | 场景卡：`sceneAssetId` → `assetRefs.scene.id` → 契约 `location.sceneAssetId` → 按 `contract.location.name` 找卡片 → `setting` 文本最长匹配 | 无场景卡/名称/设定 → `missing`；有场景但无场景卡参考图 → warning「场景「…」缺少场景卡参考图」 |
| `prop` | `scene.propAssetIds` 查 `episode.props` 卡片，并用 `contract.props` 同名条目补 `state`/`holder`；再补契约里未建卡的道具（`assetId="PROP:<name>"`，`source=contract`） | 不产生 missing |
| `style` | `resolve_style` / `style_revision` / `style_visual_line` / 色板 / LUT（路径、启用、就绪）/ 风格圣经负面词与后缀 | 不产生 missing |
| `negative` | 按来源顺序合并：`style`（画风预设）/ `bible`（风格圣经负面库）/ `taste`（口味禁用）/ `prop`（道具卡 `forbidden` →「X不要画成：…」）/ `tone`（基调负向），文本用「；」连接并计算 `digest` | 不产生 missing |

身份槽位字段：`name / asset / assetId / characterId / lookId / identityCode / styleKey /
imageIds / look / version`。`asset` 为 `character`（有角色卡）、`cast`（仅有演员成员/`castRefs`）
或 `scene`（仅出现在 `characters` 名单里）；`assetId` 依次取成员 `assetId`、`castRefs[].assetId`、
人物卡 `identity_code`、`CAST-0001`。`imageIds` 合并 `referenceImageId`、`referenceImageIds`
与 `castRefs[].lookId`。

参考图 `refs` 最多 4 张（`_MAX_REF_IMAGES`），每项 `{imageId, role, slot, label, version}`。
推导顺序（`_derive_ref_ids`）：

1. 尾帧（`role=last`）且本镜已有首帧 → 只推首帧作为 `anchor`「本镜首帧锚点」。
2. 角色参考图（`identity`）；单角色时追加 `referenceImageIds` 其余图。
3. 场景卡图置首（`scene`「场景卡（名称）」）。
4. 逐镜空间白模（`blockout`）插在场景卡之后、人物参考之前。
5. 首帧角色（`role=first`）且上一镜存在尾帧（或 `firstFrameSource=generated_from_prev`）时，
   把上一镜尾帧放到末尾（`prev`「上一镜尾帧（连续性）」）。
6. 显式传入 `refs` 时按传入顺序标注（未识别的图标 `other`）。

其中 `role` 取值：`anchor`（首帧锚点）/ `scene`（场景卡）/ `blockout`（白模）/ `identity`（角色参考）/
`prev`（上一镜尾帧）/ `other`。

---

## 2. 包结构与版本血缘

```json
{
  "schemaVersion": 1,
  "id": "RB-1A2B3C4D",
  "episodeId": "ep0001",
  "sceneId": "s1",
  "role": "first",
  "source": "service",
  "builtAt": "2026-12-24T10:00:00+08:00",
  "contractSource": "explicit",
  "contractFingerprint": "9f1c...",
  "fingerprint": "1a2b3c4d5e6f7788",
  "slots": {
    "identity": [{"name": "织雪", "asset": "character", "assetId": "CAST-0001", "lookId": "i0001", "imageIds": ["i0001"], "look": "...", "version": "..."}],
    "outfit": [{"name": "织雪", "outfit": "米色雨衣", "source": "contract", "lookId": "i0001", "version": "..."}],
    "location": {"asset": "location", "assetId": "SCN-0001", "name": "面包店", "imageId": "i-loc", "anchors": ["柜台", "玻璃窗"], "version": "..."},
    "prop": [{"name": "黑面包", "assetId": "p1", "worldAssetId": "PROP-1", "state": "held", "holder": "织雪", "visualLock": "...", "forbidden": ["金黄法棍"], "source": "card", "version": "..."}],
    "style": {"assetId": "semi", "styleKey": "semi", "label": "2.5D 漫剧半写实", "revision": 8, "palette": ["#..."], "promptSuffix": "...", "negativeTerms": ["..."], "lut": {"path": "", "enabled": false, "ready": false}, "version": "..."},
    "negative": {"items": [{"source": "style", "text": "..."}], "text": "...", "digest": "..."}
  },
  "refs": [{"imageId": "i0001", "role": "identity", "slot": "identity", "label": "织雪角色参考", "version": "..."}],
  "lineage": [{"slot": "identity", "name": "织雪", "asset": "character", "assetId": "CAST-0001", "lookId": "i0001", "version": "..."}],
  "negative": "...",
  "warnings": [{"slot": "...", "name": "...", "message": "..."}],
  "missing": [{"slot": "...", "name": "...", "message": "..."}],
  "counts": {"identity": 1, "outfit": 1, "location": 1, "prop": 1, "style": 1, "negative": 5, "refs": 1, "missing": 0, "warnings": 0},
  "prompt": "参考包 RB-1A2B3C4D（只作一致性核对，不替代镜头契约）：……"
}
```

- **指纹**：`fingerprint` 对 `role`、六个槽位、`refs` 的 `(imageId, role)` 做 sha256 取前 16 位；
  `builtAt` 不参与，所以同一绑定重复构建指纹不变。`id = "RB-" + fingerprint[:8].upper()`。
- **合同指纹**：`contractFingerprint` 取规整后契约摘要；`contractSource` 标 `explicit/generated/inferred`。
- **版本摘要**：每个槽位/资产/参考图都有 16 位 `version` 摘要；LUT、参考图文件、人物卡造型、
  服装、道具卡字段变化都会改变版本。
- **血统**：`lineage` 从槽位与参考图摊平成 `[{slot, name, asset, assetId, lookId, version}]`，
  用于对比「这版包绑定的是哪一版资产」。`lineage(pack)` 可对已存包重新计算。

### 提示词块（`prompt_block`）

输出单段文本，格式固定：

```text
参考包 RB-1A2B3C4D（只作一致性核对，不替代镜头契约）：身份：织雪（CAST-0001/i0001）……；服装：织雪：米色雨衣；场景：面包店（SCN-0001），已有场景卡参考图，锚点：柜台、玻璃窗；道具：黑面包[held]（……）；画风：…；反向：…；参考图：第1张=织雪角色参考。
```

空包返回 `""`。`_keyframe_prompt(..., reference_pack=pack)` 仅在传入非空包时，把该块插在
`contract_block` 之后、`tone_lock` 之前；不传或传 `{}` 时提示词**字节级不变**（旧提示词与测试不受影响）。

### 评审简报（`review_brief`）

给 VLM 复查用的多行文本（不是出图提示词）：包含参考包 ID/指纹/契约来源、身份槽位、服装槽位、
场景槽位、道具槽位、画风槽位、反向槽位、参考图顺序（标注 role/slot/label/imageId）、缺失与警告；
空包返回「（没有参考包）」。

### 差异（`diff_packs`）

`diff_packs(stored, fresh)` 返回变化列表 `[{slot, key, name, change, from, to}]`：

- stored 为空、fresh 有包 → `[{slot: "pack", ... change: "added"}]`；反之 `removed`；
- 指纹相同 → `[]`；
- 逐槽位比较：`identity/outfit/prop` 按 `assetId` / `key` 比较 added/changed/removed；
  `location/style` 整体比较；`negative` 比较 `digest`；`refs` 按 `imageId` 比较 `role/version`；
- 若槽位无差异但包指纹变了（例如 `role` 变化）→ 兜底一条 `slot=pack, key=fingerprint, change=changed`。

服务层 `scene_reference_pack` 用 `diff_packs(stored, fresh)` 给出 `stale` 与 `changes`；
**读取不会覆盖已存包**，只有 `refresh=true`（HTTP `PUT/POST`）才把 fresh 存回并清空 `changes`。

---

## 3. 候选评审（复用 scoring + 可选 VLM）

`review_scene_candidates(episode_id, scene_id, role="first", ...)` 走三段式
（锁内读 → 锁外评分/调 VLM → 锁内落盘）：

1. 现场构建 fresh 参考包，并取场景自己的 `contract`；读入首/尾帧候选。
2. 对每个候选：
   - 定位图片文件；文件缺失 → 记 `material=missing`、合成 F 级并跳过评分与 VLM；
   - 复用 `ShotScorer.score_image`（与自动选帧同一套身份/景别/在场/色板评分）与
     `shot_contract.grade_shot` 得到 `grade`（A/B/C/F）、`composite`、`gates`、`failed`、
     `dimensions`；候选已有完整 `grade` 字段时直接采用；评分抛错 → `material=error`、
     合成 F 级并记 `scoreError`（不因单个候选评分异常打断整轮）；
   - 可选调用 `VisualAuditor.review_shot(path, contract=..., reference_pack=..., cast=...)`
     得到 `{verdict, ok, checks, issues, corrections, summary}`。
3. 汇总排序、写回 scene。

**VLM 缓存与降级**：

- 已存候选 `review` / `candidateReviews[role]` 里同一 `packFingerprint` 的成功结果会被复用；
  `force=true` 强制重新调 VLM；`runVlm=false` 时若有同指纹缓存则复用，否则记 `status="skipped"`
  （`reason="未启用视觉评审"`），不调用模型。
- 没配 DeepSeek Key（`auditor.available() == False`）时同样跳过并记原因「未配置 DeepSeek Key」。
- VLM 抛错（超时/解析失败/网络）记 `vision.status="error"`、`available=true`、`reason="TypeName: msg"`，
  **不淘汰候选**，回退到评分结果，整轮评审仍然成功。

**候选行（public row）**：`imageId / grade / composite / adjustedComposite / failed / gates /
dimensions / wantSize / sizeDistance / material(ready|missing|error) / vision / score / scoreNote /
source / rerollRound / selected / problems / corrections / scoreError`。

- `problems`：失败 gates 的说明 + `scoreError` + VLM issues 的 message，去重最多 12 条；
- `corrections`：VLM 的 `corrections`；没有时按 `problems` 生成兜底修正句（景别/身份/画面里/色板/服装/道具/图片）；
- `selected`：标记当前已选首帧/尾帧。

**排序与建议**：`ranked` 按 `GRADE_ORDER`（A > B > C > F），同级按调整后综合分；
`best` 仅从「等级 A/B/C **且** VLM 非 fail」里取第一；`usable = best 存在`。

`review` 结构：

```json
{
  "schemaVersion": 1,
  "episodeId": "ep0001",
  "sceneId": "s1",
  "role": "first",
  "packId": "RB-...",
  "packFingerprint": "...",
  "reviewedAt": "...",
  "candidates": [{"imageId": "i0002", "grade": "A", "vision": {"status": "ok", "verdict": "pass"}, "problems": [], "corrections": [], "selected": true}],
  "ranked": ["i0002", "i0001"],
  "best": {"imageId": "i0002", "grade": "A", "problems": [], "corrections": []},
  "counts": {"total": 2, "A": 1, "B": 0, "C": 1, "F": 0, "other": 0, "vlm": {}},
  "vlm": {"enabled": true, "available": true, "ran": 2, "passed": 1, "warned": 1, "failed": 0, "errors": 0, "skipped": 0, "reason": ""},
  "summary": {"hasUsable": true, "needsReroll": false, "bestImageId": "i0002", "problems": [], "corrections": []},
  "recommendation": {"action": "use", "imageId": "i0002", "reasons": ["综合排序第一"]},
  "weights": {}
}
```

- `summary.problems/corrections`：有可用最佳候选时只反映该最佳候选的遗留问题；
  没有可用候选时才汇总全部候选的问题，供重抽参考。
- `recommendation.action`：
  - `generate`：还没有候选，`reasons=["还没有候选图，先生成候选"]`；
  - `use`：有可用最佳候选；等级非 A 追加「当前最优等级 X，建议人工复核」，VLM warn 追加
    「视觉复查有警告，可定向重抽」，都没有则 `reasons=["综合排序第一"]`；
  - `reroll`：没有可用候选且预算允许重抽，`reasons=["没有合格候选，建议按评审问题定向重抽"]`；
  - `manual`：没有可用候选且重抽预算/次数已用尽或已关闭，首条 reason 说明原因并附 `budget.exhaustedReasons`。

**落盘**（`save=true` 默认）：写 `scene.referencePacks[role]`、`referencePackUpdatedAt`、
候选对象的 `review` 字段、`scene.candidateReviews[role]`、兼容字段 `scene.candidateReview`
（`first` 或旧字段不存在时）、`episode.updated`。评审本身**不消耗出图预算**；
`save=false` 只返回结果不落盘。

---

## 4. VLM 复查输出规范（`vision.py`）

`VisualAuditor.review_shot(path, *, contract=None, reference_pack=None, cast=None, max_side=1024, attempts=2)`：

- 提示词包含镜头契约 `prompt_block(contract, force=True)`（缺失时写占位「镜头契约缺失：按画面人物、
  服装、场景与道具本身核对一致性」）、参考包 `review_brief(pack)`、角色简报；
- 首轮 `max_tokens=5200`，解析失败/空返回/网络异常重试第二次 `7200`；仍失败抛
  `RuntimeError("镜头审查失败：<类型>: <原因>")`；
- 文件不存在 `FileNotFoundError`，未配置 DeepSeek Key `RuntimeError("没有配置 DeepSeek Key，无法做镜头审查")`。

`normalize_shot_review(data)` 幂等，输出：

```json
{
  "verdict": "pass|warn|fail",
  "ok": true,
  "checks": [{"slot": "identity", "ok": true, "note": "..."}],
  "issues": [{"code": "shot_outfit_color", "slot": "outfit", "level": "warning", "message": "...", "correction": "..."}],
  "corrections": ["..."],
  "summary": "..."
}
```

- `checks` 兼容 dict（`{slot: true|{ok,note}}`）、list of dict、字符串；
- `issues` 兼容字符串或 dict（`correction` 缺失时回退 `fix` 再回退 `message`）；
- `slot` 映射：`people/characters/identity` → `identity`、`camera_angle/axis` → `camera`、
  `location_anchors` → `location` 等（未知保持原值或 `other`）；
- `code` 统一 `shot_` 前缀（如 `outfit color` → `shot_outfit_color`，缺省 `shot_<slot>`）；
- `verdict` 缺失时按 issues 推断：有 error → fail，有 issue → warn，否则 pass；
  显式 `fail` 但只有 warning 时把首条升为 error，没有 issue 时合成一条 error；
  显式 `warn` 无 issue 时合成一条 warning；
- `corrections` 顺序：error 级 issue 的 correction 优先 → 其余 issue → 外层 `corrections`，
  去重，最多 8 条；
- `ok = verdict != "fail"`。

`judge_shot_review(review)` 压成 `{ok, verdict, problems, corrections}`；`problems` 为所有 issue 的
`message`。

---

## 5. 预算与上限

每镜一份权威账 `scene.candidateUsage = {images, rerolls, costYuan, updated}`。旧项目没有该字段时
从既有候选/选中帧/`retryRound` / `rerollRound` / `keyframeRetry` / `lastReroll` / `rerollHistory`
推导（retry 与 reroll 轮次命名空间分开去重）。带快照 `base` 记账可避免锁外出图期间把其它写入覆盖。

全局设置（`DEFAULT_SETTINGS`，`GET/PUT /api/settings` 可改）：

| 设置键 | 默认 | 语义 |
| --- | --- | --- |
| `reference_max_images` | `8` | 单镜累计候选图上限（**0 表示不限图数**）；读取时 clamp 0–64 |
| `reference_max_rerolls` | `2` | 单镜定向/自动重抽轮次上限（**0 表示关闭重抽，不是无限**）；clamp 0–16 |
| `reference_budget_yuan` | `0.0` | 单镜累计花费上限（元；**0 表示不按金额限制**）；clamp 0–1,000,000 |

图片单价取成本卡 `costs.price_for("image")`（默认 0.25 元/张，可在 `settings.costPrices` 覆盖）。

`budget_state(scene, *, max_images, max_rerolls, limit_yuan, unit_price)` 返回：

```json
{
  "usage": {"images": 1, "rerolls": 0, "costYuan": 0.25, "updated": ""},
  "limits": {"maxImages": 8, "maxRerolls": 2, "limitYuan": 0.0, "unitPrice": 0.25},
  "remainingImages": 7,
  "remainingRerolls": 2,
  "remainingYuan": null,
  "allowedImages": 7,
  "canGenerate": true,
  "canReroll": true,
  "exhaustedReasons": []
}
```

- `remainingImages`：`max_images=0` 时为 `null`（不限）；否则 `max(0, max_images - images)`。
- `remainingRerolls`：`max_rerolls=0` 时恒为 0。
- `remainingYuan`：`limit_yuan=0` 时为 `null`；否则 `max(0, limit_yuan - costYuan)`。
- `allowedImages`：余额与图片数约束取小（忽略 `null`）；单价为 0 时不按金额折算张数。
- `canGenerate = allowedImages is None or allowedImages > 0`；
  `canReroll = canGenerate and remainingRerolls > 0`。
- `exhaustedReasons` 可能包含「图片数已达上限（x/y 张）」「金额预算不足（剩余 ¥z，单价 ¥p）」
  「重抽次数已达上限（x/y 次）」。

接入点：

- `POST /api/episodes/{id}/keyframes/generate`：规划阶段按每镜剩余额度夹 `count`，
  `allowed <= 0` 时该镜不进生成计划、写 `budgetSkipped[{sceneId, title, reasons, budget}]` 并附警告；
  出图后按实际张数记 `images`，并把参考包写进提示词（契约块之后）与 `referencePacks.first`；
  候选带 `source="generate"`、`packFingerprint`。
- `_retry_keyframe_round`（自动重试）：预算不可生成/重抽直接返回 0；`requested` 受剩余额度限制；
  出图后 `images=generated, rerolls=1`（只有真的出图才计重抽）。
- `_auto_pick_frames`：重抽前检查预算，耗尽时写 `scene.keyframeError="自动重试预算已用完：…"` 并停止。
- `reroll_scene_candidates`（定向重抽）：见下节。
- 评审/自动选帧本身不记账；`candidateUsage` 只在真正调用付费出图后变化。

---

## 6. 定向重抽

`reroll_scene_candidates(episode_id, scene_id, *, role="first", count=2, problems=None,
corrections=None, force=False, run_vlm=True, auditor=None, scorer=None, max_images=None,
max_rerolls=None, limit_yuan=None, model="", size="")`

流程：

1. **锁内规划**：加载镜头 → `guard_animatic("生成关键帧")`（预演强制确认闸门同样生效）→
   校验 `scene.contract` 预检（非法契约抛 `ValueError("生成关键帧前镜头契约校验未通过：…")`）→
   检查预算（`canReroll` / `canGenerate`，否则 `ValueError("不能定向重抽：…")`）→ 构建/读取参考包。
   - 未显式传 `problems`/`corrections` 且 `force=false` 时先调 `review_scene_candidates(save=True)`
     做评审；若最优候选为 A 且无问题/无修正且 VLM 非 warn/fail → 返回
     `{ok: true, generated: 0, skipped: "review_passed", ...}`，**不花钱**、不修改 `candidateUsage`。
2. **锁外生成**：`requested = clamp(count, 1, 4)` 再受 `allowedImages` 限制；
   `size` 缺省按比例（16:9→`2048x1152`、9:16→`1152x2048`、1:1→`2048x2048`），显式 `size` 必须匹配
   `^(?:[1-4]K|\d{3,5}x\d{3,5})$`，否则 `ValueError("图片尺寸格式应为 1K/2K/4K 或 宽x高")`；
   参考图取 `pack.refs[:4]` 的 `imageId`。
   - 提示词：优先沿用已存 `keyframePrompt` / `lastFramePrompt`（若其中尚无参考包块则追加），
     否则用 `_keyframe_prompt(..., reference_pack=pack)` 现场拼（尾帧带「第 1 张是本镜首帧…」锚点说明，
     首帧在上一镜尾帧存在时带续接说明）；
   - 末尾追加定向修正段：
     「定向重抽修正（依据镜头契约与参考包 RB-xxx，上一轮评审问题必须逐条修正）：问题：…；修正：…；
     保持镜头契约、参考包槽位、参考图顺序与绑定角色数量不变；每个角色只出现一次，不要新增人物、道具或文字。」
   - 每次调用 `ImageGenerationService.generate`，`title_suffix="定向重抽·…"`，
     `extra_tags` 含 `关键帧/尾帧`、`定向重抽`、剧集与镜头 ID，`style_key` 取剧集画风。
3. **锁内落盘**：重读镜头与预算快照 → 追加候选（`source="reroll"`、`rerollRound`、`packFingerprint`、
   `problems[:5]`、`corrections[:5]`，候选列表保留最近 16 条）→ 写 `keyframeImageIds/keyframePrompt/
   keyframeStatus`（尾帧写 `lastFrame*`）→ 保存参考包 → 记账 `consume_budget(images=generated, rerolls=1)`、
   保留最近 20 条 `rerollHistory`、写 `lastReroll` → `costs.record("image", label="keyframe-reroll")`
   → `log_decision(kind="reference_reroll", ...)`。
   - **不调用 `set_keyframe`**，不覆盖 `firstFrameImageId` / `lastFrameImageId` 与人工选择。
   - 若上游返回 0 张图：`ok=false, generated=0`，记一条 `generated=0` 的 `lastReroll` 历史，
     但 `rerolls` 不增加、不记成本、不写决策日志。

返回值：`{ok, generated, skipped, role, round, candidates, prompt, problems, corrections,
pack, budget, review, lastReroll, episode}`。

---

## 7. 人工改选与追溯

`set_keyframe(episode_id, scene_id, image_id, role, event="", source="human")` 每次改选追加一条
`scene.selectionHistory`（保留最近 20 条）：

```json
{
  "at": "2026-12-24T10:00:00+08:00",
  "role": "first",
  "imageId": "i0002",
  "previous": "i0001",
  "source": "human",
  "autoPicked": false,
  "override": true,
  "grade": "A",
  "reviewVerdict": "warn",
  "packFingerprint": "1a2b..."
}
```

- `source`：`human`（人工点选）/ `auto`（自动选帧）/ `review`（按候选评审建议点选）/ `reroll` 等；
  HTTP `POST .../keyframe` 用正则 `^[a-z][a-z0-9_-]{0,23}$` 校验，非法返回 400
  「source 只能是 human / auto / reroll / review 等短标识」。
- `autoPicked`：`source == "auto"`；`override`：本次选择覆盖了之前已选（且不是自动选帧）。
- `grade` / `reviewVerdict` 从候选的 `review` 字段读取；候选没有时回退到已存参考包（`packFingerprint`）。
- 改选本身**不改变候选预算**；`autoPickedFrame` 只在自动选帧时更新，人工改选不会抹掉它。
- 自动选帧（`_auto_pick_frames`）和定向重抽都不覆盖人工已点选的帧；候选删除/清空仍走原有接口。

---

## 8. HTTP API

```http
GET  /api/episodes/{id}/scenes/{sceneId}/reference-pack?role=first|last
PUT  /api/episodes/{id}/scenes/{sceneId}/reference-pack   {"role": "first"}
POST /api/episodes/{id}/scenes/{sceneId}/reference-pack   （同 PUT，刷新保存）
POST /api/episodes/{id}/scenes/{sceneId}/reference-pack/review
POST /api/episodes/{id}/scenes/{sceneId}/reference-pack/reroll
POST /api/episodes/{id}/scenes/{sceneId}/keyframe         {"imageId": "...", "role": "first", "source": "human"}
GET  /api/episodes/{id}/keyframes
```

- `GET .../reference-pack`：只读，返回 `{episodeId, sceneId, role, pack, stored, storedAt, stale,
  changes, budget, review, episode}`。现场构建 fresh 包 vs 已存包比较：`stale=true` 且 `changes`
  列出漂移项；`stored` 保持旧包不覆盖。镜头不存在 404「分镜不存在」，回收站中镜头 400「分镜已移入回收站」。
- `PUT/POST .../reference-pack`：刷新并保存 fresh 包，返回同样结构且 `stale=false, changes=[], stored=fresh`。
- `POST .../reference-pack/review`：body 支持 `role / runVlm(默认 true) / force / maxImages /
  maxRerolls / limitYuan`；返回 `{review, pack, budget, episode}`。HTTP 测试/离线用 `runVlm:false`。
- `POST .../reference-pack/reroll`：body 支持 `role / count / problems / corrections / force /
  runVlm(默认 true) / maxImages / maxRerolls / limitYuan / model / size`；成功返回 201
  `{ok, generated, skipped, role, round, candidates, prompt, problems, corrections, pack, budget,
  review, lastReroll, episode}`。预算/次数耗尽、非法尺寸、契约预检失败、预演闸门未过均为 400
  （`error` 含具体原因），不触发出图。
- `POST .../keyframe`：`source` 缺省 `human`，写入 `selectionHistory` 并返回 `{"episode": ...}`。
- `GET /api/episodes/{id}/keyframes`：每个 `scenes[]` 额外返回 `referencePack`（兼容首帧）、
  `referencePacks`（first/last）、`referencePackUpdatedAt`、`candidateReviews`、`candidateReview`、
  `selectionHistory`；候选带 `source / packFingerprint / review / retryRound / rerollRound` 等。
- 详细路由索引见 [API.md](API.md) 与 `tools/check_api_docs.py --write`。

---

## 9. 前端入口

- **分镜列表**（`web/assets/modules/film.js`）：分镜卡标签区显示参考包徽标
  （`参考包 <id 后 8 位> · 最优等级`；评审基于旧绑定时标 `is-stale`）。
- **关键帧弹窗**（`web/assets/modules/voice.js` `openKeyframeModal`）：首帧/尾帧各一块参考包面板：
  - 六槽位摘要（身份/服装/场景/道具/画风/反向）、缺失与警告、漂移项（tooltip 列出 changes）；
  - 预算条：图 x/上限 · 重抽 x/上限 · 花费 ¥ / 限额，耗尽时提示「已用尽」；
  - 候选评审摘要：数量与 A/B/C/F 分布、VLM 过/警/否、建议 action 与最佳候选等级；
  - 按钮：「刷新绑定」（PUT 保存）、「评审候选」（POST review）、「按评审定向重抽」
    （confirm 后 POST reroll 2 张；`canReroll=false` 时禁用）；
  - 候选卡徽标：`G等级 · VLM verdict · 重抽#N / 自动重试#N`，并显示首条问题；
  - 最近 3 条改选追溯（source/grade/reviewVerdict/imageId/改选标记）。
- 自动选帧/人工点选都通过 `source` 写入追溯；重抽不会自动改选。

---

## 10. 限制与边界

- 参考包是本地 JSON 快照，不做跨项目资产哈希；图片文件/人物卡内容变化通过版本摘要体现，
  但不会自动回写旧候选图。
- VLM 复查只根据单张候选图 + 契约 + 参考包做一致性判断，不是像素级人脸/服装相似度，
  也不替代人工审美选择；未配置视觉 Key 或调用失败时自动回退到纯评分。
- 评审/重抽依赖 `ShotScorer` 的现有评分口径（身份参考图/景别/色板等）；没有参考图的镜头
  身份分可能偏低，候选可能被评 C/F，此时建议先补角色参考图再评审。
- 预算账是每镜级累计（不跨镜头汇总）；`reference_budget_yuan` 按配置单价折算可出图张数，
  实际费用以方舟账单为准。`reference_max_rerolls=0` 是关闭重抽而不是不限次数。
- 定向重抽只追加候选与历史，不删除旧候选（候选列表保留最近 16 条、`rerollHistory` 20 条、
  `selectionHistory` 20 条）；`lastFrame*` 与 `keyframe*` 的选帧仍由人工或自动选帧决定。
- 自动重试/关键帧批量生成共用同一份 `candidateUsage` 预算；旧项目首次读取会按历史候选推导
  用量，可能在升级后直接提示「图片数已达上限」，可在设置里调高上限或把 `reference_max_images`
  设为 0。
- 没有远程 API 鉴权；与全项目一致，只监听本机。
