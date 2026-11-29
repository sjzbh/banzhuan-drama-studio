# 复用判断与镜头审核

## 1. 场景 / 物品的「复用」前置判断

**动机**：只有会重复出场的地点/道具才值得做一致性资产图。一次性走廊做一张场景卡，
钱花了、还可能在后续镜头上把画面往那张图拉。

- 字段：`location.reuse` / `prop.reuse`（布尔），由分镜规划阶段（`PLAN_SYSTEM_PROMPT`）判定。
- 判定规则：只出现一次的过场 → `false`；会反复出现的（主角家、常用教室、贯穿道具）→ `true`。
  规划层同时被告知：`reuse=false` 的条目只写一句能认出它的特征，视觉细节交给镜头语言临场生成。
- 落地：
  - `generate_location_scene()` 遇到 `reuse=false` 直接返回 `skipped`，不调用出图；
  - `_scene_prompt()` 不再为 `reuse=false` 的地点注入场景卡（避免用不存在的资产描述画面）；
  - 缺省值为 `true`（宁多勿漏，规划层写错时不会误删资产）。

## 2. 镜头审核 agent（AUDIT_V1）

**动机**：拆镜头是刻意不看原文的（只看 summary/intent），所以「镜头和原文是否一致」
没有任何环节在管。审核 agent 补这一环。

- 提示词：`AUDIT_SYSTEM_PROMPT`
- 方法：`EpisodeService.audit_beat(episode_id, beat_index)`
- CLI：`python tools/audit_beats.py ep0002 [节拍号]`
- 输入：该拍原文 `sourceText` + 节拍摘要/intent + 场景表 + 这一拍所有镜头（action / entryState /
  exitState / characters / setting / prompt / 台词）
- 输出：`beat["audit"] = {ok, issues[], summary, model, audited}`
  - `type`: `contradiction` / `scene` / `viewpoint` / `staging` / `dialogue` / `timeline`
  - 每条 issue 带 `detail`（引用原文依据）和 `fix`（一句话改法）
- 只调用文本模型，不生成图片/视频。

**实测（ep0002 第 2 拍）**：一次找出 5 条，包括——

- 星瑕的视线被改成「瞟向舱门」，原文是「扭头看窗外云海」；
- s2 多出原文没有的「食指轻敲杯壁」动作，且与 s3 的「推杯」重复；
- 星瑕背靠的舷窗与「光从右侧舷窗进」不是同一侧，空间关系自相矛盾；
- s3 的 action 写「手撑座椅靠背」，prompt 写「撑扶手」，同一拍前后不一；
- exitState 提前引入「闪回音效」，原文这一段没有闪回。

## 3. 自动选帧（等级优先，人工可覆盖）

- 代码：`darkroom/autopick.py`，挂载在 `generate_keyframes()` 末尾。
- 规则：按 (等级, 综合分) 排序，A 永远在 B 前；**F 级不自动上首帧**；
  只在「这一镜还没有首帧」时自动选——你在 UI 里点过任何一张，就不会被覆盖。
- 开关：设置项 `auto_pick_keyframe`（默认开）。
- 内存不足或评分失败时安静跳过，并在 `scene["keyframeError"]` 留一句提示，不阻塞出图。
