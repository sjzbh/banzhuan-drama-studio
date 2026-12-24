# 短视频流水线（SHORTS）

> 2026-12-01 新增。入口：顶栏 `03 短视频工坊`，或直接访问 `http://127.0.0.1:8765/shorts`。

短视频流水线复用漫剧的生成通道，但不做角色身份锁定、导演 coverage 和连续性门禁。它解决的是另一类活：**一条 15–90 秒的 AI 短片，从选题到能发出去**。它和资产库共用图片/视频库、画风预设、API Key 和发布通道；**页面独立不等于数据独立**。

> 2026-12-13 起，从漫剧流水线复刻了一批**不需要身份锁**的成熟环节：时长预算、三级体检、
> 首帧候选、Take 回收站、BGM/响度/字幕切句、交付 manifest、成本账。逐项判定与取舍见
> [SHORTS-PORT.md](SHORTS-PORT.md)。

## 和漫剧流水线的区别

| | 漫剧 | 短视频 |
| --- | --- | --- |
| 输入 | 一章小说（3,000–30,000 字） | 一句选题 / 故事梗概 |
| 结构 | 节拍 → 导演 → 角色 → 世界 → 分镜 | 选题 → 脚本 → 每镜首帧 → 每镜视频 → 合成 |
| 一致性 | 角色身份码、画风锁、场景卡、道具卡 | **不锁**；每镜可以有不同的人、景、风格；可选挂人物卡参考图 |
| 人物卡 | 必须 | 可选复用：加角色时可从人物卡带出描述/参考图；抽卡可挂资产库参考图 |
| 时长 | 90–300 秒 | 15–90 秒，默认 30 秒；按台词/运镜下限归一 |
| 字幕 | 逐句对白 | 旁白 + 画面大字（两条字幕轨，旁白按句切分） |
| 检查 | 生成前体检 + 11 道质量门 | 三级体检（脚本 / 生成 / 交付） |
| 版本 | Take 映射 + 回收站 | 每镜 Take + 回收站（最近 8 条） |
| 发布 | 交付包 | B 站一键投稿、抖音发布包/开放平台；发布包含 manifest |

## 流程

1. **建项目**：选题、类型（**剧情短片** / 剧情反转 / 口播观点 / 知识科普 / 氛围情绪 / 种草展示）、画幅（9:16 / 16:9）、目标时长、画风。`剧情短片` 是默认类型：按时间顺序讲完整小故事，不强制反转；要强钩子/反转再选 `剧情反转`。
2. **加角色**：可以手写，也可以点 **「从人物卡选」** 从资产库带出角色名、人群、外形描述和参考图；每个角色还能单独 **「从资产库选参考」**（0–4 张）。抽卡时这些图会作为 Seedream 的参考图传入，提示词只锁脸型、发型、发色、体型和固定服装，不复制背景/姿势。
3. **生成脚本**：只调用文本模型（DeepSeek 或方舟文本）。输出标题、钩子、发布文案、标签和 2–14 个镜头；每镜有旁白、画面大字、首帧提示词、运动提示词、时长。生成后会按**中文语速 + 运镜/动作下限**重算每镜时长（单镜 4–12 秒，旁白念不完的镜头会被抬到下限）；总和超目标才往下压，内容太少只提示加镜头，不把短片拖成慢镜头。
4. **逐镜出首帧**：Seedream，按画幅自动选 `1440x2560` 或 `2560x1440`。每张图进入影像库，标签带 `短视频` 和项目/镜号。点「重出首帧」可以选 **1 张直接替换**或 **2–4 张候选**：候选按项目画风色板打分，默认选分最高的一张，其余留在候选条里随时切回。
5. **逐镜出视频**：Seedance，以首帧为第一帧，默认请求环境声音/对白（脚本页可以关，已有镜头不回溯）。旁白/台词会写进视频提示词，但 Seedance 的生成式语音逐字准确度不保证。任务可以在页面里轮询，失败的镜头单独重试。重新生成时，旧成片自动进入 **Take 历史**，可以「设为主片 / 回收 / 还原」，重做不丢旧片；换首帧时旧视频也会自动进 Take。
6. **合成**：本机 ffmpeg 统一画幅、拼接、烧两条字幕轨（旁白在底部、画面大字在顶部），并抽出竖版封面和 B 站 16:9 封面。旁白字幕按句号/问号切句、按语速分配时间，不再一镜一条长字幕。可以在成片页挂 **BGM**（`vault/music/`）：对白自动 sidechain 压低音乐，末级响度标准化到 -16 LUFS；改完重新合成生效。
7. **体检与发布**：脚本页、分镜页、成片页各有一次**体检**（`POST /api/shorts/{id}/check`）：脚本查钩子/时长/提示词，分镜查首帧/画风/参考图，交付查成片/字幕/封面/标题/文案/标签/发布包。B 站投稿前有阻断项会先弹体检单并中止。生成发布包时会写 `manifest.json`（文件清单、音频配置、体检结果），并生成 `publish/` 目录。

所有付费动作都是**单次点击**才发生：生成脚本、生成某镜首帧、生成某镜视频。批量按钮会先显示镜头数和秒数，确认后才发请求。

视频任务创建后，页面会每隔几秒轮询并下载完成片段。**保持页面和本地服务开着**；关掉页面，上游任务可能已经完成，但本地不会自动收片。重开项目后仍可手动「刷新状态」继续收。

## 数据位置

```text
vault/
  shorts/
    sv0001.json                 项目、镜头、Take、候选首帧、音频、发布记录
    sv0001/
      final.mp4                 合成成片
      subtitles.srt             旁白字幕（按句切分）
      onscreen.srt              画面大字字幕
      cover.jpg                 竖版封面（1080×1920）
      cover_bili.jpg            B 站封面（1146×717）
      publish/
        video.mp4               发布用成片
        cover.jpg
        cover_bili.jpg
        title.txt / caption.txt / tags.txt
        metadata.json
        manifest.json           文件清单 + 音频配置 + 体检结果
  music/                        BGM（mp3/wav/m4a/aac/ogg/flac），成片页可选
  costs/
    ledger.jsonl                调用次数账本（只记次数与视频秒数，不记价格）
  images/                       首帧（和漫剧共用影像库）
  videos/                       镜头片段（和漫剧共用影像库）
```

删除短视频项目只会删 `vault/shorts/` 下的项目与成片，**不会删影像库里的首帧/片段**。

## HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/shorts/meta` | 类型、画幅、画风、平台和默认值 |
| GET | `/api/shorts/music` | `vault/music/` 下可用的 BGM 列表 |
| GET/POST | `/api/shorts` | 列表 / 新建 |
| GET/PUT/DELETE | `/api/shorts/{id}` | 读取 / 保存（含镜头文本、audio）/ 删除项目 |
| POST | `/api/shorts/{id}/script` | 生成脚本。已有素材时需 `force: true` |
| POST | `/api/shorts/{id}/check` | 三级体检：`{"stage": "script"\|"generation"\|"delivery"}` |
| GET | `/api/shorts/{id}/costs` | 调用次数（text/image/video）与视频秒数 |
| POST | `/api/shorts/{id}/shots/{shotId}/image` | 生成这一镜首帧；`{"count": 1–4}` 出候选 |
| POST | `/api/shorts/{id}/shots/{shotId}/select-image` | 换选中首帧 `{"imageId": "..."}` |
| POST | `/api/shorts/{id}/shots/{shotId}/video` | 创建这一镜视频任务（Seedance） |
| POST | `/api/shorts/{id}/shots/{shotId}/takes/primary` | 把某条 Take 设为主成片 |
| POST | `/api/shorts/{id}/shots/{shotId}/takes/trash` | 把某条 Take 放进回收站 |
| POST | `/api/shorts/{id}/shots/{shotId}/takes/restore` | 还原回收站里的 Take |
| POST | `/api/shorts/{id}/poll` | 刷新所有任务并下载完成的视频 |
| POST | `/api/shorts/{id}/compose` | 本机合成，`{"subtitles": true}`；读取项目 `audio` |
| POST | `/api/shorts/{id}/publish/prepare` | 生成发布包（含 manifest 与体检结果） |
| POST | `/api/shorts/{id}/publish/bilibili` | B 站投稿，需 `confirm: true` |
| POST | `/api/shorts/{id}/publish/douyin` | 抖音开放平台发布，需 `confirm: true` |
| POST | `/api/shorts/{id}/publish/open-folder` | 在文件管理器打开项目发布包 |
| GET | `/api/publish/status` | B 站登录状态 + 抖音凭证状态（不返回密钥） |
| POST | `/api/publish/bilibili/login/start` | 生成登录二维码 |
| POST | `/api/publish/bilibili/login/poll` | 轮询扫码结果（请求体 `{"key": "..."}`） |
| POST | `/api/publish/bilibili/logout` | 清除本机 Cookie |
| PUT | `/api/publish/douyin` | 保存 access_token / open_id |
| POST | `/api/publish/douyin/logout` | 清除抖音开放平台凭证 |
| POST | `/api/publish/open-page` | 用默认浏览器打开 B 站/抖音发布页 |

媒体文件：

```text
GET /shorts-media/{projectId}/final.mp4
GET /shorts-media/{projectId}/cover.jpg
GET /shorts-media/{projectId}/subtitles.srt
```

## 发布通道

### B 站：扫码登录 + 网页投稿

- 点「扫码登录」，用 B 站 App 扫描页面上的二维码（`qrcode-generator` 1.4.4，MIT，本地 `web/assets/qrcode.js` 渲染，不把登录链接发给第三方）。
- 登录成功后 Cookie 写入 `vault/.secrets.json`，页面只显示昵称和 mid，不返回 Cookie。
- 投稿流程：预上传 → 分片上传 → 结束上传 → 上传封面 → 投稿。分区（`tid`）先调 B 站「预测稿件类型」，失败时退回「生活 / 日常」。
- **这不是官方开放平台接口**，而是创作中心网页使用的接口。B 站可能随时改版、加短信验证或风控；失败时先试「只生成发布包」，再用浏览器手动投稿。不要在公开仓库里提交 `vault/.secrets.json`。
- 标题 ≤ 80 字、简介 ≤ 2000 字、标签最多 10 个。封面优先用 16:9 的 `cover_bili.jpg`。

### 抖音：发布包（默认）/ 开放平台 API（可选）

抖音开放平台的 `video.create.bind`「代替用户发布内容到抖音」能力，2024 年起只对**党政机关或事业单位的网站应用**开放；个人和普通企业拿不到。因此默认通道是：

1. 生成发布包；
2. 把文案复制到剪贴板；
3. 用默认浏览器打开抖音创作者中心的上传页；
4. 把 `publish/video.mp4` 拖进去，粘贴文案，发布。

如果账号确实有开放平台权限，可以在「开放平台 API」折叠区填 `access_token` 和 `open_id`，直接调用：

```text
POST https://open.douyin.com/api/douyin/v1/video/upload_video/?open_id=...
POST https://open.douyin.com/api/douyin/v1/video/create_video/?open_id=...
```

凭证同样只存本机 `.secrets.json`。单次上传上限 300 MB；更大的文件需要分片上传（当前未实现）。

## 配置与开关

- 文本模型：沿用「设置 → TEXT」里的 DeepSeek / 方舟文本配置。
- 出图：沿用 `image_provider`（`ark` 默认，或本机 ComfyUI）。
- 出视频：沿用 `video_provider`（目前 `ark`）。
- 画幅：9:16（默认）或 16:9。
- 合成：需要本机 `ffmpeg` / `ffprobe` 在 PATH 中；字幕字体用系统 `Microsoft YaHei`。
- BGM：把音频放进 `vault/music/`，成片页选；音量 -40–0 dB，默认 -18 dB。
  对白 ducking 默认开；响度标准化默认 -16 LUFS / -1.5 dBTP，可关闭。
- 体检：不需要额外配置；规则见 `darkroom/shorts_check.py`。

## 测试

```powershell
cd <workspace>\prompt-darkroom
$env:PYTHONIOENCODING = "utf-8"
python -m unittest discover -s tests -p "test_shorts*.py" -v
python -m unittest discover -s tests -p "test_publish.py" -v
```

- `test_shorts_check.py`：语速/运镜/动作下限、超预算压缩、不拉伸、三级体检的 error/warning。
- `test_shorts.py`：脚本归一化、长旁白抬时长、候选首帧评分与切换、Take 交换/回收/还原、
  BGM 合成、成本账、首帧/视频状态机、ffmpeg 合成、字幕、发布包。
- `test_shorts_api.py`：用本地假 Ark/DeepSeek 跑完整 HTTP 流程（建项目 → 脚本 → 首帧 → 视频
  → 合成 → 发布包），并覆盖体检、2 张候选、换帧、二次生成 Take、成本汇总。
- `test_publish.py`：本地假 B 站（扫码 / 预上传 / 分片 / 投稿）与假抖音开放平台（上传 / 创建）。

## 限制

- 短视频默认不锁角色身份；现在可以从人物卡或资产库给角色挂 0–4 张参考图，抽卡会带上，跨镜仍不保证完全一致。要全片严格稳定，用漫剧流水线或先出人物卡。
- Seedance 生成式语音的逐字准确度不保证；需要严格口播时，后续应接独立 TTS 声轨。当前字幕时间轴按语速估算，不是从实测音频反推的。
- BGM 只从 `vault/music/` 取，必须自备可商用授权；合成端做 ducking 和响度，但不替你判断音乐版权。
- 首帧候选的色板评分只衡量「和项目画风色板接近」，不是人脸相似度，也不保证叙事上更合适；最终仍要人眼挑。
- Take 只保留最近 8 条；更早的会从项目 JSON 里滚掉（影像库里的视频文件不会删）。
- 体检是规则层，能拦住「念不完 / 缺首帧 / 标题超长」这类硬问题；「钩子够不够、结尾有没有落点」仍需要人看。
- B 站网页投稿接口不是公开承诺的稳定 API；请把它当成「省几步手动操作」的工具，而不是无人值守的发稿机。
- 抖音自动发布仅限有开放平台权限的机构账号；个人号请走发布包。
- 发布 AI 生成内容时，请按平台当期规则勾选/标注 AI 生成，并确认音乐、字体、素材与肖像授权；工具不替你判断合规。
