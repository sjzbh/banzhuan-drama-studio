# HTTP API

所有接口只监听本机，默认地址为 `http://127.0.0.1:8765`。请求与响应均为 UTF-8 JSON，除了媒体文件和图片上传的 base64 数据。

## 索引

> 此表由 `python tools/check_api_docs.py --write` 生成；CI 会检查与路由声明一致。

<!-- ROUTES:START -->
| 方法 | 路径 |
| --- | --- |
| GET | `/api` |
| GET/POST | `/api/assets` |
| GET/PUT/DELETE | `/api/assets/{id}` |
| POST | `/api/assets/{id}/generate` |
| POST | `/api/automation/run` |
| GET | `/api/bootstrap` |
| GET/POST | `/api/calibration` |
| GET/POST | `/api/characters` |
| GET/PUT/DELETE | `/api/characters/{id}` |
| GET | `/api/characters/{id}/bible` |
| POST | `/api/characters/{id}/bible/canonical` |
| POST | `/api/characters/{id}/bible/export` |
| POST | `/api/characters/{id}/bible/generate` |
| POST | `/api/characters/{id}/clean-style-words` |
| POST | `/api/characters/{id}/looks` |
| POST | `/api/characters/{id}/looks/design` |
| POST/PUT/DELETE | `/api/characters/{id}/lora` |
| POST | `/api/characters/{id}/lora/dataset` |
| POST | `/api/characters/{id}/lora/train` |
| GET | `/api/comfy/health` |
| POST | `/api/comfy/launch` |
| GET | `/api/costs` |
| GET | `/api/director-kb` |
| GET | `/api/director-styles` |
| POST | `/api/documents/extract` |
| GET | `/api/episodes` |
| POST | `/api/episodes/analyze` |
| GET/PUT | `/api/episodes/{id}` |
| GET/POST | `/api/episodes/{id}/animatic` |
| POST | `/api/episodes/{id}/animatic/comments` |
| DELETE | `/api/episodes/{id}/animatic/comments/{id}` |
| POST/DELETE | `/api/episodes/{id}/animatic/confirm` |
| POST | `/api/episodes/{id}/animatic/export` |
| POST | `/api/episodes/{id}/animatic/review` |
| POST/PUT | `/api/episodes/{id}/animatic/timeline` |
| GET | `/api/episodes/{id}/assets` |
| PUT | `/api/episodes/{id}/beats/{index}` |
| GET | `/api/episodes/{id}/beats/{index}/action-plan` |
| POST | `/api/episodes/{id}/beats/{index}/breakdown` |
| POST | `/api/episodes/{id}/beats/{index}/direct` |
| POST | `/api/episodes/{id}/beats/{index}/triage` |
| POST | `/api/episodes/{id}/cast` |
| DELETE | `/api/episodes/{id}/cast/{index}` |
| POST | `/api/episodes/{id}/cast/{index}/character` |
| POST | `/api/episodes/{id}/cast/{index}/prepare` |
| POST | `/api/episodes/{id}/cast/{index}/reference` |
| POST | `/api/episodes/{id}/chains/{chainId}/generate` |
| GET | `/api/episodes/{id}/chapter` |
| POST | `/api/episodes/{id}/compose` |
| GET | `/api/episodes/{id}/contracts` |
| POST | `/api/episodes/{id}/contracts/validate` |
| GET | `/api/episodes/{id}/costs` |
| POST | `/api/episodes/{id}/delivery` |
| GET | `/api/episodes/{id}/keyframes` |
| POST | `/api/episodes/{id}/keyframes/generate` |
| PUT/DELETE | `/api/episodes/{id}/keyframes/{keyframeId}` |
| POST | `/api/episodes/{id}/keyframes/{keyframeId}/generate` |
| GET/POST/PUT | `/api/episodes/{id}/ledger` |
| DELETE | `/api/episodes/{id}/ledger/{id}` |
| POST | `/api/episodes/{id}/locations/{index}/scene-image` |
| POST | `/api/episodes/{id}/narrative-apply` |
| POST | `/api/episodes/{id}/narrative-auto` |
| POST | `/api/episodes/{id}/narrative-plan` |
| GET/POST | `/api/episodes/{id}/previs` |
| POST | `/api/episodes/{id}/previs/rebuild` |
| POST | `/api/episodes/{id}/previs/stop` |
| POST | `/api/episodes/{id}/previs/world` |
| POST | `/api/episodes/{id}/previs/world/rebuild` |
| POST | `/api/episodes/{id}/previs/world/stop` |
| GET/POST | `/api/episodes/{id}/previs/world/video` |
| POST | `/api/episodes/{id}/previs/world/video/stop` |
| GET/POST | `/api/episodes/{id}/quality` |
| POST | `/api/episodes/{id}/replan` |
| POST | `/api/episodes/{id}/replan-in-place` |
| POST | `/api/episodes/{id}/restyle` |
| GET | `/api/episodes/{id}/restyle-impact` |
| POST | `/api/episodes/{id}/scan-sources` |
| POST | `/api/episodes/{id}/scenes/generate` |
| POST | `/api/episodes/{id}/scenes/poll` |
| POST | `/api/episodes/{id}/scenes/reorder` |
| POST | `/api/episodes/{id}/scenes/validate` |
| POST/PUT/DELETE | `/api/episodes/{id}/scenes/{sceneId}/contract` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/first-frame/from-prev-last` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/frame-candidates/clear` |
| DELETE | `/api/episodes/{id}/scenes/{sceneId}/frame-candidates/{role}/{imageId}` |
| GET | `/api/episodes/{id}/scenes/{sceneId}/frame-consistency` |
| GET/POST/DELETE | `/api/episodes/{id}/scenes/{sceneId}/graphic` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/keyframe` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/keyframes` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/keyframes/reorder` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/pose` |
| GET/POST/PUT/DELETE | `/api/episodes/{id}/scenes/{sceneId}/previs` |
| GET/POST/PUT | `/api/episodes/{id}/scenes/{sceneId}/reference-pack` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/reference-pack/reroll` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/reference-pack/review` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/restore` |
| GET/POST/PUT | `/api/episodes/{id}/scenes/{sceneId}/segments` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/segments/generate` |
| DELETE | `/api/episodes/{id}/scenes/{sceneId}/segments/{id}` |
| POST | `/api/episodes/{id}/scenes/{sceneId}/trash` |
| POST/PUT/DELETE | `/api/episodes/{id}/scenes/{sceneId}/window` |
| POST | `/api/episodes/{id}/scriptify` |
| POST | `/api/episodes/{id}/split` |
| POST | `/api/episodes/{id}/stems` |
| POST | `/api/episodes/{id}/takes/{takeId}/map` |
| POST | `/api/episodes/{id}/takes/{takeId}/primary` |
| POST | `/api/episodes/{id}/takes/{takeId}/restore` |
| POST | `/api/episodes/{id}/takes/{takeId}/trash` |
| GET | `/api/episodes/{id}/voice/audio` |
| POST | `/api/episodes/{id}/voice/cast` |
| POST | `/api/episodes/{id}/voice/design` |
| POST | `/api/episodes/{id}/voice/fit` |
| POST | `/api/episodes/{id}/voice/infer` |
| POST | `/api/episodes/{id}/voice/lock` |
| POST | `/api/episodes/{id}/voice/mode` |
| POST | `/api/episodes/{id}/voice/pacing` |
| POST | `/api/episodes/{id}/voice/performance` |
| POST | `/api/episodes/{id}/voice/plan` |
| POST | `/api/episodes/{id}/voice/preset` |
| POST | `/api/episodes/{id}/voice/preview` |
| GET | `/api/episodes/{id}/voice/status` |
| POST | `/api/episodes/{id}/voice/stop` |
| POST | `/api/episodes/{id}/voice/synthesize` |
| POST | `/api/feedback` |
| GET | `/api/gallery/search` |
| GET | `/api/gallery/stats` |
| POST | `/api/generate/character-video` |
| POST | `/api/generate/image` |
| POST | `/api/generate/video` |
| GET | `/api/health` |
| GET | `/api/images` |
| POST | `/api/images/best` |
| POST | `/api/images/upload` |
| GET/PUT/PATCH/DELETE | `/api/images/{id}` |
| POST | `/api/images/{id}/describe-look` |
| POST | `/api/images/{id}/regenerate` |
| POST | `/api/images/{id}/vary` |
| GET | `/api/jobs` |
| GET | `/api/jobs/{id}` |
| POST | `/api/jobs/{id}/cancel` |
| POST | `/api/lab/generate` |
| GET | `/api/lab/parameters` |
| POST | `/api/lab/preview` |
| GET | `/api/library-search` |
| GET | `/api/loras` |
| POST | `/api/loras/import` |
| GET | `/api/loras/jobs` |
| POST | `/api/loras/scan` |
| GET/POST/PUT | `/api/loras/settings` |
| GET/PUT/PATCH/DELETE | `/api/loras/{id}` |
| GET | `/api/narrative-kb` |
| GET/POST | `/api/onboarding` |
| GET | `/api/packs` |
| GET | `/api/packs/{id}` |
| GET | `/api/packs/{id}/items` |
| GET/POST | `/api/poses` |
| POST | `/api/poses/generate` |
| POST | `/api/poses/generate2stage` |
| GET | `/api/poses/models` |
| POST | `/api/poses/score` |
| GET | `/api/poses/status` |
| GET/DELETE | `/api/poses/{id}` |
| GET | `/api/profile` |
| GET/POST | `/api/prompts` |
| GET/PUT/DELETE | `/api/prompts/{id}` |
| GET | `/api/prompts/{id}/related` |
| POST | `/api/publish/bilibili/login/poll` |
| POST | `/api/publish/bilibili/login/start` |
| POST | `/api/publish/bilibili/logout` |
| PUT | `/api/publish/douyin` |
| POST | `/api/publish/douyin/logout` |
| POST | `/api/publish/open-page` |
| GET | `/api/publish/status` |
| GET | `/api/rag` |
| GET | `/api/registry/assets` |
| GET | `/api/registry/assets/{id}` |
| GET | `/api/registry/export` |
| POST | `/api/registry/import` |
| GET | `/api/registry/stats` |
| POST | `/api/reindex` |
| GET/POST | `/api/seasons` |
| GET/PUT/PATCH/DELETE | `/api/seasons/{id}` |
| POST | `/api/seasons/{id}/build` |
| POST | `/api/seasons/{id}/cancel` |
| GET | `/api/seasons/{id}/chapters/{chapterId}` |
| GET/PUT | `/api/settings` |
| GET/POST | `/api/shorts` |
| GET | `/api/shorts/meta` |
| GET | `/api/shorts/music` |
| GET/PUT/DELETE | `/api/shorts/{id}` |
| POST | `/api/shorts/{id}/cast` |
| DELETE | `/api/shorts/{id}/cast/{castId}` |
| POST | `/api/shorts/{id}/cast/{castId}/candidates` |
| POST | `/api/shorts/{id}/cast/{castId}/references` |
| POST | `/api/shorts/{id}/cast/{castId}/select` |
| POST | `/api/shorts/{id}/check` |
| POST | `/api/shorts/{id}/compose` |
| GET | `/api/shorts/{id}/costs` |
| POST | `/api/shorts/{id}/poll` |
| POST | `/api/shorts/{id}/publish/bilibili` |
| POST | `/api/shorts/{id}/publish/douyin` |
| POST | `/api/shorts/{id}/publish/open-folder` |
| POST | `/api/shorts/{id}/publish/prepare` |
| POST | `/api/shorts/{id}/script` |
| POST | `/api/shorts/{id}/shots/{shotId}/image` |
| POST | `/api/shorts/{id}/shots/{shotId}/review` |
| POST | `/api/shorts/{id}/shots/{shotId}/review/approve` |
| POST | `/api/shorts/{id}/shots/{shotId}/select-image` |
| POST | `/api/shorts/{id}/shots/{shotId}/takes/{action}` |
| POST | `/api/shorts/{id}/shots/{shotId}/video` |
| GET | `/api/sources` |
| POST | `/api/sources/import` |
| GET | `/api/stats` |
| GET/PUT | `/api/style-bible` |
| POST | `/api/style-bible/upload-lut` |
| GET | `/api/tasks` |
| GET/POST | `/api/taste` |
| GET | `/api/taxonomy` |
| POST | `/api/taxonomy/dimensions` |
| POST | `/api/taxonomy/values` |
| GET | `/api/tones` |
| GET | `/api/video/tasks/{id}` |
| GET | `/api/videos` |
| GET | `/api/voice-presets` |
| GET | `/api/voice/local-engines` |
| POST | `/api/voice/local-engines/{engineId}/install` |
| GET | `/api/voice/local-engines/{engineId}/job` |
| GET/POST | `/api/voice/local-engines/{engineId}/probe` |
| GET | `/api/voices` |
| GET/POST/PUT/PATCH | `/api/voices/{id}` |
| GET | `/api/voices/{id}/ref` |
| GET | `/api/wardrobe/scenes` |
| GET | `/api/workbench` |
<!-- ROUTES:END -->

## 提示词

### 列表 / 检索

```http
GET /api/prompts?q=雨夜+霓虹&f=人群:女性青年&f=情绪:孤独&sort=relevance&limit=80&offset=0
```

Query 参数：

| 参数 | 说明 |
| --- | --- |
| `q` | 自然中文/英文检索词；留空则按当前排序浏览 |
| `f` | 可重复，格式 `维度:值`，例如 `f=画风:漫画风`；同维度 OR，跨维度 AND |
| `sort` | `relevance`（默认）/ `newest` / `oldest` / `updated` |
| `limit` | 1–300，默认 80 |
| `offset` | 分页偏移 |
| `favorite` | `1` 只看收藏 |
| `hasImage` | `1` 只看已有影像的提示词 |

响应：

```json
{
  "kind": "prompt",
  "query": "雨夜 霓虹",
  "mode": "hybrid",
  "total": 13,
  "tookMs": 2.11,
  "items": [
    {
      "id": "p0012",
      "seq": 12,
      "title": "霓虹雨里的一秒",
      "categories": {"人群": ["女性青年"], "画风": ["真人风"]},
      "tags": ["便利店", "雨夜", "霓虹"],
      "favorite": true,
      "imageCount": 1,
      "primaryImage": {"id": "i0007", "thumbUrl": "/media/thumbs/..."},
      "excerpt": "电影感夜景人像……",
      "score": 43.43,
      "matches": ["女性青年", "霓虹", "雨夜"]
    }
  ],
  "facets": [
    {
      "id": "people",
      "name": "人群",
      "values": [{"value": "女性青年", "count": 3}]
    }
  ],
  "index": {"docs": 32, "buildMs": 8.0}
}
```

### 读取单条

```http
GET /api/prompts/p0012
```

响应包含正文、反向提示词、备注和关联影像列表：

```json
{"prompt": {"id": "p0012", "prompt": "……", "negative": "……", "notes": "……", "images": []}}
```

### 新建

```http
POST /api/prompts
Content-Type: application/json

{
  "title": "新的提示词",
  "prompt": "画面正文…",
  "negative": "低清晰度, 文字",
  "notes": "备注",
  "categories": {"人群": ["少女"], "画风": ["漫画风"]},
  "tags": ["测试"],
  "favorite": false
}
```

### 修改

```http
PUT /api/prompts/p0012
Content-Type: application/json

{"title": "新标题", "prompt": "修改后的正文", "favorite": true}
```

支持部分字段：`title, prompt, negative, notes, categories, tags, favorite, source`。修改标题会安全重命名 `.md` 文件，序号保持不变。

### 删除

```http
DELETE /api/prompts/p0012
```

会移除提示词文件；关联影像保留，但 `promptId` 置空。

### 人物关联

当提示词被人物卡的 `关联提示词` 引用时，提示词详情里会额外返回：

```json
{
  "prompt": {
    "id": "p0001",
    "title": "放学后的窗边",
    "characters": [
      {
        "id": "c0001",
        "name": "林见夏",
        "people": ["少女"],
        "coverImage": {"id": "i0001", "thumbUrl": "/media/thumbs/..."}
      }
    ]
  }
}
```

用于在检索台里双向跳转到人物卡。

### RAG 邻近参考

```http
GET /api/prompts/p0012/related?limit=5
```

返回最多 5 条邻近提示词的摘要，用于编辑器里的 RAG 参考抽屉。

## 人物卡

人物卡按名字、标签、人群、外观、服装、性格、背景全文匹配。`people` 参数可重复，同人群按 OR 处理。

```http
GET /api/characters?q=短发&people=少女&limit=300
```

响应：

```json
{
  "total": 1,
  "items": [
    {
      "id": "c0001",
      "seq": 1,
      "name": "林见夏",
      "people": ["少女"],
      "tags": ["十七岁", "青灰短发"],
      "oneLiner": "把心事折进纸船，放进雨后的排水沟。",
      "imageCount": 1,
      "promptCount": 2,
      "coverImage": {"id": "i0001", "imageUrl": "/media/images/...", "thumbUrl": "/media/thumbs/..."},
      "primaryPrompt": {"id": "p0001", "title": "放学后的窗边"}
    }
  ],
  "people": [{"value": "少女", "count": 1}],
  "query": "短发",
  "selectedPeople": ["少女"]
}
```

### 详情

```http
GET /api/characters/c0001
```

```json
{
  "character": {
    "id": "c0001",
    "name": "林见夏",
    "identityCode": "CHR-9256340E",
    "people": ["少女"],
    "oneLiner": "……",
    "face": "脸型/五官/肤色/年龄感",
    "hair": "发色/长度/发型",
    "body": "身高/体型/体态",
    "outfitTop": "上装",
    "outfitBottom": "下装",
    "socks": "袜子",
    "shoes": "鞋子",
    "accessories": "配饰",
    "outfit": "由服装细项拼成的兼容摘要",
    "appearance": "原文描述：只核对，不进图像提示词；旧卡没有原文时由拆项拼成兼容摘要",
    "styleKey": "semi",
    "styleWords": [],
    "personality": "……",
    "background": "……",
    "notes": "……",
    "images": [{"id": "i0001", "imageUrl": "/media/images/...", "thumbUrl": "/media/thumbs/..."}],
    "prompts": [{"id": "p0001", "title": "放学后的窗边"}],
    "videos": [
      {
        "id": "v0003",
        "mode": "character_reference",
        "characterId": "c0001",
        "referenceImageIds": ["i0001"],
        "videoUrl": "/media/videos/..."
      }
    ],
    "videoCount": 1
  }
}
```

`videos` 只包含通过人物卡身份参考生成的场景视频；从某张影像首帧生成的视频仍挂在那个影像的 `videos` 列表里。

`identityCode` 由姓名、人群、`face`、`body` 推导，不包含发型、服装与参考图；换发型/换装不会改变它。`appearance` 是**原文描述**（卡内「原文描述 / SOURCE」），只供人工核对，不进入定妆/图生图提示词；旧卡没有单独原文时才由四项拼成兼容摘要。生成提示词以 `face / hair / body / outfit` 为准。读取时 `face` / `body` 会先做一次归一化：旧卡写进脸部的身高/身材句子会显示在身材栏，保存时迁回文件。图生图（参数工坊 + 参考图）改用参考图模板，不再拼接「半身像 / 中性灰背景 / 柔和棚拍光」；画风选 `original`（原图画风）时完全跟随参考图，且必须有参考图。

### 同角色变装

```http
POST /api/characters/c0001/looks
Content-Type: application/json

{
  "name": "雨夜风衣",
  "outfit": "深灰长风衣，黑色高领，旧牛皮书包，深色长裤",
  "accessories": "银色发夹",
  "styleKey": "cel",
  "referenceImageIds": ["i0021"],
  "model": "doubao-seedream-5-5-261028",
  "size": "1728x2304"
}
```

服务端会用人物卡的 `face / hair / body / outfit`（剥离画风词、去掉表演/背景）作为身份核心，把 `referenceImageIds` 里**同一画风**的图片以 Seedream 5.5 的 `image` 数组发送（不是首帧），提示词明确要求只保留脸、年龄感、体型、发型与固定服装，替换服装/配饰，并带上该画风的反向词。生成图自动加入同一人物卡，额外带 `造型:<name>` 和 `画风:<label>` 标签；返回的 `character` 里有更新后的参考图和身份码。`styleKey` 省略时取人物卡主画风；拿别的画风当身份参考会直接 400。

> 同一画风的参考图按人物卡顺序排列，第一张有效图就是该画风的主参考。想把某个造型用于下一部同画风漫剧，在“管理参考图”里把它排到第一位即可。

变装图的构图是**全身 / 七分身**（从头顶到膝盖以下完整入画，成年人约 7–7.5 头身、肩宽约 2 个头宽）。风格预设里的「半身像（腰部以上）」只用于定妆，变装时由 `styles.strip_composition()` 移除——不移除的话这句会压过构图要求，出图会只画到腰、头部被放大。「生成角色图」仍然是半身定妆，想看清脸用那一步。

### 按场景设计造型（不消耗额度）

小说经常不写人物穿什么。这个接口按「场景」给出这一场的服装、发型、发饰和画面状态；它只填表单、给人看，不写人物卡、不出图。

```http
POST /api/characters/c0001/looks/design
Content-Type: application/json

{"sceneKey": "bath", "era": "auto"}
```

`sceneKey` 可省略，改用 `sceneText` 自由描述这一场（例如 `"刚从浴室出来"`）；两者都给时 `sceneKey` 优先。`era` 取 `auto / modern / classical / republic / scifi`，省略等于 `auto`（依据人物卡的人群、外观与背景推断）。`option` 选择场景的第几套造型（0 起，默认 0，越界回退第一套）。

```json
{
  "design": {
    "sceneKey": "bath",
    "sceneLabel": "出浴 · 刚洗完澡",
    "sceneGroup": "居家",
    "matchedBy": "指定场景",
    "era": "modern",
    "requestedEra": "classical",
    "eraLabel": "现代",
    "requestedEraLabel": "古风",
    "gender": "female",
    "genderLabel": "女",
    "usedGender": "female",
    "hairLabel": "长发",
    "child": false,
    "lookName": "出浴",
    "optionIndex": 0,
    "optionLabel": "白色浴巾从腋下裹到腿根",
    "optionCount": 3,
    "options": [
      {"index": 0, "label": "白色浴巾从腋下裹到腿根", "outfit": "白色浴巾从腋下裹到腿根，肩颈露在外面，赤脚", "hair": "湿透的长发，水珠顺着发尾往下滴，用一只鲨鱼夹松松夹在脑后", "accessories": "鲨鱼夹，手腕上套着一枚备用发圈", "state": "肩颈泛红，皮肤上有水光，脚边留着湿脚印", "promptLine": "……"},
      {"index": 1, "label": "浅灰浴袍裹到膝上", "outfit": "浅灰浴袍裹到膝上，腰带松松系着，赤脚", "hair": "湿发用干发帽包住，鬓角几缕碎发贴着脸", "accessories": "干发帽，手里攥着一条毛巾", "state": "脸被热气蒸得泛红，脚背上有水痕", "promptLine": "……"},
      {"index": 2, "label": "白色浴衣", "outfit": "白色浴衣，衣襟交叠到锁骨，腰带系紧，赤脚", "hair": "湿发全部挽起，用木质发夹固定在脑后", "accessories": "木质发夹，搭在肩上的干毛巾", "state": "肩头挂着水珠，脚边放着拖鞋", "promptLine": "……"}
    ],
    "outfit": "白色浴巾从腋下裹到腿根，肩颈露在外面，赤脚",
    "hair": "湿透的长发，水珠顺着发尾往下滴，用一只鲨鱼夹松松夹在脑后",
    "accessories": "鲨鱼夹，手腕上套着一枚备用发圈",
    "state": "肩颈泛红，皮肤上有水光，脚边留着湿脚印",
    "promptLine": "白色浴巾从腋下裹到腿根……；湿透的长发……；鲨鱼夹……",
    "notes": ["这个场景还没有古风版，先按现代装给", "浴巾或中衣只写裹法，不写身体细节"]
  }
}
```

`lookName / outfit / hair / accessories` 直接填进「同角色变装」表单；`state` 是画面状态（给分镜与提示词参考）；`options` 是这一场的全部 2–3 套（每套带 `label`），前端可直接切换；`notes` 说明为什么这么选。人物卡没写性别、年龄或时代时会推断；儿童角色走全包裹的保守写法。

同一个接口也支撑人物卡编辑区的「整套服装 / 场景造型 → 补一套」：把 `outfit / hair / accessories` 填进人物卡编辑区，保存后即可生成第一张定妆图（还没有参考图的人物卡也能先用）。

`/api/characters/{id}/looks` 额外接受两个字段：

- `hair`：这一场的发型（盘起/夹起/散开/被水打湿等整理方式），提示词会要求发色与基础发长不变；
- `sceneKey` / `sceneLabel`：写进变体卡，便于按场次取用。

场景表本身：

```http
GET /api/wardrobe/scenes
```

```json
{
  "scenes": [
    {
      "key": "bath",
      "label": "出浴 · 刚洗完澡",
      "group": "居家",
      "triggers": ["洗澡", "出浴", "沐浴", "淋浴", "泡澡", "浴室", "刚洗完", "洗完澡"],
      "eras": ["modern", "classical"]
    }
  ],
  "eras": [{"key": "auto", "label": "跟随角色"}]
}
```

场景清单、部件写法与扩展方式见 [WARDROBE.md](WARDROBE.md)。

### 清理外观里的旧画风词

```http
POST /api/characters/c0001/clean-style-words
Content-Type: application/json

{}
```

从 `face` / `hair` / `body` / `appearance` / `outfit` 里移除 `写实`、`写实电影感`、`二次元`、`水墨`、`赛璐璐` 等画风词，返回更新后的 `character` 和 `removed` 列表。人物卡详情里的 `styleWords` 会列出命中的词；生成提示词时服务端也会自动剥离，但清理后身份码和描述不会长期带着旧画风。

### 新建 / 修改 / 删除

```http
POST /api/characters
Content-Type: application/json

{
  "name": "林见夏",
  "people": ["少女"],
  "tags": ["十七岁", "青灰短发"],
  "oneLiner": "把心事折进纸船。",
  "face": "清秀，眼睛细长，右眉尾有浅疤",
  "hair": "青灰色齐肩短发，左侧旧银色发卡",
  "body": "身高162cm，身形清瘦",
  "outfitTop": "藏青校服外套",
  "outfitBottom": "深色百褶裙",
  "socks": "白色短袜",
  "shoes": "黑色皮鞋",
  "accessories": "旧帆布书包",
  "outfit": "藏青校服与帆布书包。",
  "personality": "话不多，紧张时摩挲书包背带。",
  "background": "城南高中二年级。",
  "notes": "生成时锁定发型与校服。",
  "imageIds": ["i0001"],
  "promptIds": ["p0001"],
  "favorite": false
}
```

```http
PUT /api/characters/c0001
Content-Type: application/json

{"face": "清秀，眼睛细长", "hair": "青灰色齐肩短发", "body": "身高162cm", "favorite": true}
```

支持部分字段更新：`name, people, tags, imageIds, promptIds, favorite, oneLiner, face, hair, body, outfitTop, outfitBottom, socks, shoes, accessories, outfit, appearance, personality, background, notes, styleKey`。传拆项字段时服务端会重算 `outfit` 与 `appearance` 兼容摘要；只传 `appearance`（旧客户端）时保持旧行为。修改名字会安全重命名 `.md` 文件，序号不变。

```http
DELETE /api/characters/c0001
```

只删除人物卡文件，不删除关联影像或提示词。

## 影像

### 检索

```http
GET /api/images?q=海边+水彩&f=画风:水彩绘本&sort=relevance&hasVideo=0
```

参数与提示词检索类似，支持 `hasVideo=1`、`favorite=1`。返回图片的 `imageUrl`、`thumbUrl`、分类、关联提示词、视频列表等。

### 单张详情

```http
GET /api/images/i0004
```

当图片关联了提示词时，响应里包含：

```json
{
  "image": {
    "id": "i0004",
    "imageUrl": "/media/images/...",
    "prompt": {"id": "p0006", "title": "捡贝壳的小小探险家", "text": "……"},
    "videos": []
  }
}
```

### 上传

```http
POST /api/images/upload
Content-Type: application/json

{
  "dataUrl": "data:image/png;base64,...",
  "filename": "my-image.png",
  "title": "我的影像",
  "promptId": "p0006",
  "tags": ["额外标签"]
}
```

- 支持 PNG / JPEG / WebP。单图最大 24 MB。
- 不传 `categories` 且 `promptId` 存在时，自动继承关联提示词的分类与标签。
- 服务端会规范化图片、生成缩略图，并写入 `vault/images/*.json`。
- 也接受不带 `data:` 前缀的裸 base64 字段名 `data`。

### 解析参考图外形（图生图建卡辅助）

```http
POST /api/images/i0004/describe-look
Content-Type: application/json

{}
```

用视觉模型从参考图提取 `face / hair / body / outfitTop / outfitBottom / socks / shoes / accessories` 八个字段，给「图生图建卡」的「分析参考图补全留空项」用。只补空字段，不覆盖用户已填内容；需要配置 DeepSeek Key。返回：

```json
{"imageId": "i0004", "look": {"face": "清秀，眼睛细长", "hair": "黑色短发", "body": "身形偏瘦，身高约 162cm", "outfitTop": "藏青校服", "outfitBottom": "深色百褶裙", "socks": "白色短袜", "shoes": "黑色皮鞋", "accessories": "银色发夹"}}
```

看不清的字段返回空字符串；这是辅助解析，生成前仍需人工核对。

### 修改元数据

```http
PATCH /api/images/i0004
Content-Type: application/json

{"title": "新标题", "promptId": "p0012", "favorite": true, "categories": {"情绪": ["安静"]}}
```

### 删除

```http
DELETE /api/images/i0004
```

同时移除原图、缩略图、元数据与关联视频。

## Seedream 出图

```http
POST /api/generate/image
Content-Type: application/json

{
  "characterId": "c0001",
  "prompt": "角色参考图，少女角色「林见夏」…",
  "styleKey": "cel",
  "setDefault": true,
  "model": "doubao-seedream-5-5-261028",
  "size": "1728x2304",
  "watermark": false,
  "referenceImageIds": ["i0028"]
}
```

- `referenceImageIds` 可选；把库里的图片作为 **Seedream 的 `image` 参考图**发送（最多 10 张）。
  用于「以现有定妆/场景图为基准，换个机位或姿态重新构图」——**身份与画风由参考图锁死，提示词只写场景与姿态**。
  与 `characterId` 互不影响：前者锁画面，后者决定图片归属哪张人物卡。

- `referenceMode` 可选；为 `true` 时走图生图角色卡模板：必须同时带 `referenceImageIds`，提示词只锁身份、体型、发型和画风，**不写**「半身像 / 中性灰背景 / 柔和棚拍光 / 人体比例」，也不会再追加文生图画风锁定。人物卡没有对应参考图时返回 400。
- `styleKey` 可为 `original`（原图画风）：完全跟随参考图，不追加预设画风词；它只是一次图生图模式，不会把人物卡主画风锁成 `original`。没有参考图时返回 400。

- `promptId` 可选；省略时生成结果不关联提示词。
- `characterId` 可选；传入后图片会自动加入该人物卡的参考图，并返回更新后的 `character`。`prompt` 留空时会根据人物卡字段 + 画风预设自动拼接。
- `styleKey` 可选；默认取人物卡的 `styleKey`，再退回默认预设。生成结果会记录图片自己的 `styleKey`，人物卡可以同时保存多种画风的定妆；旧画风里没有 `styleKey` 的参考图会在换画风时自动补标。
- `setDefault` 可选；为 `true` 时把这次生成的画风设为主画风，并把新图设为基础图（封面）。不传时只在人物卡还没有主画风时写入。
- `prompt` 为正文；留空时读取 `promptId` 的已保存正文，或根据 `characterId` 拼人物提示词。手改过的提示词如果缺少该画风预设，服务端会补一段画风锁定与反向词，避免手改绕过画风。
- `model` 默认使用设置里的模型（默认 `doubao-seedream-5-5-261028`，Seedream 5.5）。
- `size` 支持 `1K/2K/4K` 或 `宽x高`（512–8192）。
- 同步请求，可能需要 30–90 秒。

响应：

```json
{
  "provider": "seedream",
  "model": "doubao-seedream-5-5-261028",
  "styleKey": "cel",
  "styleLabel": "日漫赛璐璐",
  "count": 1,
  "images": [{"id": "i0021", "imageUrl": "/media/images/...", "source": "seedream", "styleKey": "cel"}],
  "character": {"id": "c0001", "imageCount": 3, "images": ["…"]},
  "stats": {"images": 21}
}
```

图片下载成功后才会出现在 `images` 中；上游临时 URL 不会直接返回给前端。上游错误返回 HTTP 4xx/5xx 和 `{"error": "...", "detail": "..."}`。

## Seedance 视频

### 创建任务

```http
POST /api/generate/video
Content-Type: application/json

{
  "imageId": "i0021",
  "lastFrameImageId": "i0022",
  "prompt": "以首帧为准，镜头缓慢推近，人物自然呼吸，雨丝落下。",
  "model": "doubao-seedance-2-5-260628",
  "resolution": "720p",
  "duration": 5,
  "ratio": "adaptive",
  "generateAudio": false
}
```

- `lastFrameImageId` 可选；给定时服务端追加一张 `role: "last_frame"` 的图，**首尾帧同时约束这一镜的起止画面**。
  适合「过程不可控但两端必须对得上」的镜头（破门、倒地、转身），也用于把上一镜的尾帧接成下一镜的首帧。
- 只给 `imageId` 时行为不变（单首帧）。

响应 `202`：

```json
{"task": {"id": "vt_xxx", "status": "queued", "imageId": "i0021", "providerTaskId": "cgt-..."}}
```

`duration` 支持 4–15 秒（Seedance 2.5 官方上限 30 秒，产品侧收在 15 秒），`resolution` 支持 480p / 720p / 1080p，`ratio` 支持 `adaptive / 16:9 / 9:16 / 1:1 / 4:3`。

首帧图片由服务端转成 base64 data URL 发送给方舟，`role` 为 `first_frame`，输出会锁定开场构图。这条路线适合“让这一张图动起来”，不用于人物卡的跨场景一致性。

### 人物卡身份参考：新场景视频

```http
POST /api/generate/character-video
Content-Type: application/json

{
  "characterId": "c0001",
  "referenceImageIds": ["i0021", "i0022"],
  "prompt": "素材绑定：图片1、图片2 是同一个角色「林见夏」的身份参考，只用于保持面部结构、五官、肤色、发型与发色、体型与固定服装一致。参考图不是视频首帧，不要求复刻参考图的姿势、构图、背景或光线。新场景与动作：傍晚的旧走廊，她向前走，听见身后有人叫她，回头看向镜头。……",
  "model": "doubao-seedance-2-5-260628",
  "resolution": "720p",
  "duration": 5,
  "ratio": "16:9",
  "generateAudio": false
}
```

服务端会：

- 校验每张参考图都属于该人物卡；
- 将图片以 `role: "reference_image"` 放入 Seedance 任务，**不使用 `first_frame`**；
- 视频成功后写入 `characterId`、`referenceImageIds`、`mode: "character_reference"`；
- 结果归入人物卡的 `videos`，不绑定任何一张参考图作为首帧。

响应 `202`：

```json
{
  "task": {
    "id": "vt_xxx",
    "mode": "character_reference",
    "status": "queued",
    "characterId": "c0001",
    "referenceImageIds": ["i0021", "i0022"],
    "imageId": null,
    "providerTaskId": "cgt-..."
  }
}
```

`ratio` 为 `16:9 / 9:16 / 1:1 / 4:3 / 3:4`；角色参考模式没有首帧，因此不传 `adaptive`。

### 查询任务

```http
GET /api/video/tasks/vt_xxx
```

每次查询会同步上游状态。到 `succeeded` 时，服务端自动下载 MP4、落盘并创建影像关联，然后返回：

```json
{
  "task": {
    "id": "vt_xxx",
    "mode": "character_reference",
    "characterId": "c0001",
    "status": "succeeded",
    "video": {
      "id": "v0001",
      "mode": "character_reference",
      "characterId": "c0001",
      "imageId": null,
      "referenceImageIds": ["i0021", "i0022"],
      "videoUrl": "/media/videos/...",
      "duration": 5
    }
  }
}
```

状态：`queued` / `running` / `succeeded` / `failed` / `expired`。

### 任务列表

```http
GET /api/tasks
```

返回本地保存的最近 20 个视频任务，用于调试或自己实现恢复逻辑。注意：当前版本只有页面轮询时才会收片，不会在服务端继续轮询。

## 文档抽取

拖入文件时，浏览器把文件读成 base64，服务端在内存中抽成纯文本，不写盘。

```http
POST /api/documents/extract
Content-Type: application/json

{
  "filename": "第一章.docx",
  "data": "data:application/vnd.openxmlformats-officedocument.wordprocessingml.document;base64,UEsDB..."
}
```

响应：

```json
{
  "filename": "第一章.docx",
  "title": "第一章",
  "format": "docx",
  "text": "第一章 雨夜\n\n顾青站在站台边。",
  "charCount": 20,
  "warnings": []
}
```

- 支持：`.txt` / `.text` / `.md` / `.markdown` / `.docx` / `.docm` / `.odt` / `.rtf` / `.html` / `.htm` / `.pdf`。
- 文件上限 **20 MB**，抽取正文上限 **400,000 字符**；超限会截断并在 `warnings` 里说明。
- DOCX/ODT 只取正文段落；PDF 依赖 `pypdf`，只读文字层，不 OCR；RTF 只支持基础文本。
- 旧版二进制 `.doc` 返回 400，并提示另存为 `.docx` 或 `.txt`。
- 解析不写入 `vault`，也不会自动调用文本模型。

## 原文仓库

原文仓库路径保存在 `vault/settings.json` 的 `chapter_source_dir`，不依赖安装目录；留空表示 `vault/chapters`。

```http
GET /api/sources?path=子目录
```

列出仓库根目录/子目录下的文件夹和支持的章节文件：

```json
{
  "root": "G:\\小说\\原文",
  "current": "",
  "parent": "",
  "entries": [
    {"name": "第01章.md", "path": "第01章.md", "type": "file", "size": 7864, "modified": "2026-11-24 23:16", "supported": true}
  ]
}
```

```http
POST /api/sources/import
Content-Type: application/json

{"paths": ["第01章.md", "第02章.docx"]}
```

服务端在原文仓库内读取文件、内存抽取纯文本，返回与 `/api/documents/extract` 相同的 `documents` 数组（额外带 `path`）。路径会被限制在仓库根目录内；一次最多 20 个文件，单个 20 MB。

## 自动流水线（P6）

```http
POST /api/automation/run
```

```json
{
  "episodeId": "ep0001",
  "stages": ["narrative", "director", "breakdown", "quality"],
  "allowPaid": false,
  "maxPaidActions": 0,
  "delivery": false
}
```

- `narrative`：AI 自动决定是否乱序并应用，不需要人工确认；mixed 节拍自动保留原顺序。
- `director` / `breakdown`：逐节拍生成导演计划与镜头。
- `quality`：preflight 门禁；`delivery=true` 时改为 delivery 门禁并尝试交付包。
- 付费阶段：`prepare_cast / keyframes / video / compose`，必须 `allowPaid=true`。
- `video` 只提交任务，不等待远程完成。
- 返回 `stages / errors / quality / paidActions`；有错误时 HTTP 422。

CLI：

```bash
python -m darkroom.automation --vault <vault> --episode ep0001 \
  --stages narrative,director,breakdown,quality --json
```

## 叙事重构（P6）

```http
GET  /api/narrative-kb
POST /api/episodes/{id}/narrative-plan   {"strategy":"auto"}
POST /api/episodes/{id}/narrative-apply  {"strategy":"auto","order":[1,3,2]}
```

- `strategy`：`auto / keep / cold_open / group_flashback / intercut / heuristic`
- `plan` 返回 `recommendation / order / beatNotes / flashbacks / treatments / warnings`。
- `apply` 只重排节拍和已有场景，不改台词、不重生成视频；`order` 必须覆盖全部节拍。
- 混合节拍（同一节拍里现在+回忆）推荐 `split_beat`，先拆再排。
- AI 失败自动退回规则分析，`source=heuristic`。

## 导演知识库 / 动作拆解（P6）

```http
GET /api/director-kb?mode=action&q=&limit=8
GET /api/episodes/{id}/beats/{index}/action-plan
```

- `director-kb` 返回当前注入导演节点的规则节选，支持按 mode/关键词筛选。
- `action-plan` 返回该节拍识别出的动作模式、最低 coverage、完整模板和规则。
- 识别的模式：`breach_grab_carry`（破门抢人）、`pursuit`（追逐）、`fight`（冲突）。
- 导演计划会注入规则和模板；如果 LLM coverage 少于最低数量，程序用模板补足或重建。
- 拆镜头时会再次注入模板；旧项目对受影响节拍点「重拆」即可获得新结构。
- 镜头生成阶段还会追加第一帧角色存在、空间/家具锁定、一镜一主动作、物理机位、自然表演约束。

### 导演风格库（按工序切片）

```http
GET /api/director-styles
PUT /api/episodes/{id}   {"directorStyle": "ang-lee"}
```

- `GET /api/director-styles` 返回 `提示词包/导演风格库/`（以及 `vault/director_styles/` 覆盖层）的条目，
  每条带 `stages.director / image / video / grade` 四段现成切片；坏文件在 `errors` 里列出，不影响其他条目。
- `directorStyle` 存在 `episode.settings.directorStyle`，空字符串表示不启用。
- 导演计划 / 拆镜头：只注入 `stages.director`（核心风格一句），并且不再拼画风预设的长描述。
- 关键帧 / 视频：才注入 `stages.image` / `stages.video`（视觉、调色、镜头参考、英文后缀）。
- 调色 / 其他脚本：`python -m darkroom.director_styles compose <key> --stage grade`。
- 详见 `docs/DIRECTOR_STYLES.md`。

## 镜头契约 / 连续性账本

```http
GET    /api/episodes/{id}/contracts?stage=preflight|postflight|both
POST   /api/episodes/{id}/contracts/validate
PUT    /api/episodes/{id}/scenes/{sceneId}/contract
POST   /api/episodes/{id}/scenes/{sceneId}/contract
DELETE /api/episodes/{id}/scenes/{sceneId}/contract
```

- `GET /contracts` 返回只读审计 `{"state": ...}`：`summary`（sceneCount / declaredContracts /
  explicitContracts / generatedContracts / inferredContracts / contractErrors / contractWarnings /
  continuityErrors / continuityWarnings / timeJumps / wardrobeChanges / propChanges / axisFlips /
  locationJumps / anchorDrifts / frameDrifts 等）、`scenes[]`、`ledger[]`、`issues[]`、
  `preflight`、`postflight`（`stage=both` 时）与 `savedLedgerUpdatedAt`。
- `POST /contracts/validate` body `{"stage": "preflight"|"postflight"|"both", "refreshLedger": true}`：
  `refreshLedger=true` 把账本写回 `episode.continuityLedger`；`summary.errors == 0` 返回 200，
  否则 422（响应体仍含完整 state）。
- `PUT/POST .../contract` body 直接是契约对象，或包一层 `{"contract": {...}}`；保存前校验原始契约，
  非法枚举/结构返回 400（含「镜头契约校验未通过」），成功后规整为 `source=explicit` 并刷新账本，
  返回 `{"episode": ...}`。
- `DELETE .../contract` 清除契约，回到从镜头字段自动推导（`source=inferred`）。
- 契约字段、连续性规则、preflight/postflight 问题码与豁免条件详见
  [SHOT_CONTRACT.md](SHOT_CONTRACT.md)。

## 质量门禁 / 交付 / 成本（P5）

```http
GET  /api/episodes/{id}/quality
POST /api/episodes/{id}/quality
POST /api/episodes/{id}/delivery
GET  /api/costs?episodeId=
GET  /api/episodes/{id}/costs
```

体检：

```json
{"mode": "preflight"}
```

- `preflight`：生成前的身份/资产/画风/镜头契约/许可/连续性/时长检查；错误阻断，警告可见。
- `delivery`：额外要求每个分镜已有视频、最终成片存在、无未知许可、无 `profile=private`。
- 返回 `ready`、`errors`、`warnings`、`gates[]`、`issues[]`，以及 `shotContractChecks`
  （契约检查摘要/问题）与 `continuityChecks`（连续性账本/各类跳变计数/问题）。有错误时 HTTP 422
  （报告仍在响应体）。
- `gag3d` 剧集在 **开启喜剧变形能力**（`settings.gagEnabled=true`）后，preflight 时多跑一道
  **表情软检查**（门禁 `expression`）：挑有梗、有关键帧的镜头让视觉模型读一遍，只出 warning；
  最多 4 镜、按 `(imageId, mtime)` 缓存、需要 `vision_audit=true` 和 DeepSeek Key。
  报告多一个 `expressionChecks`（`checked / cap / items[] / skipped`），详见 [COMEDY.md](COMEDY.md)。
- 报告保存到 `vault/quality/<episodeId>.json`；`GET` 返回最近一份。

项目 profile：

```json
{"profile": "private"}
```

- 通过 `PUT /api/episodes/{id}` 设置；`private/internal/私用` 项目不能生成交付包。
- 角色卡带 `private / 私用 / 个人 / 不交付` 标签时，项目门禁报错。

交付：

```http
POST /api/episodes/{id}/delivery
```

- 先跑 delivery 门禁；未通过直接 400。
- 通过后只复制 `final.mp4`、`subtitles.srt` 和 `manifest.json` 到 `vault/delivery/<id>/`，再打 zip。
- 成片/字幕许可记为 `own`；私用项目、未知许可、缺失视频不会进入交付包。
- 这是内容交付包，不是软件安装包；软件安装包仍是独立的 `板砖漫剧工坊-安装程序`。

成本：

```json
{
  "episodeId": "ep0001",
  "events": 12,
  "totals": {"image": 10, "video": 2},
  "byProvider": {"ark": 12},
  "spend": {"currency": "CNY", "totalYuan": 15.75, "byKind": {"image": 0.75, "video": 15.0}},
  "billable": {"videoSeconds": 10.0},
  "pricing": {"image": 0.25, "video": 1.5, "audio": 0.09, "text": 0.0},
  "estimatedEvents": 0,
  "recent": []
}
```

- 账本：`vault/costs/ledger.jsonl`；新事件记录打包时的 `unitPrice / amountYuan / billableSeconds`，
  旧事件按当前 `settings.costPrices`（元）估算并计入 `estimatedEvents`。
- 图片来自手动/Bible/参数卡/角色定妆/关键帧；视频来自分镜任务（按请求秒数计费）。
- `GET /api/episodes/{id}/costs` 返回单集成本报告：`generatedSeconds`、`usableSeconds`
  （`finalDuration` 或 `useWindow`/分段帧距之和）、`yuanPerUsableSecond`、`yuanPerMinute`、
  `usableRatio`、`video.attempts / rerolls / reworkRate / usableClips / plannedClips`。
- CLI：`python tools/cost_report.py --vault <vault> --episode ep0001 [--json]`。
- 详见 [COSTS.md](COSTS.md)。

Headless CLI：

```bash
python -m darkroom.headless --vault <vault> --episode ep0001 --mode preflight --json
python -m darkroom.headless --vault <vault> --episode ep0001 --mode delivery --deliver
```

## 关键帧候选（P4）

```http
GET  /api/episodes/{id}/keyframes
POST /api/episodes/{id}/keyframes/generate
POST /api/episodes/{id}/scenes/{sceneId}/keyframe
```

生成候选：

```json
{"sceneIds": ["s1"], "count": 2, "size": "2048x1152", "model": ""}
```

- `count` 1–4；每张一次 Seedream 调用；受每镜参考包预算限制（`reference_max_images`，
  默认 8，0 不限），额度用完的镜头进 `budgetSkipped[]` 并附警告，不出图。
- 候选保存为普通图片资产，并写入 `scene.keyframeCandidates` / `keyframeImageIds`；
  带 `source="generate"` 与 `packFingerprint`。
- 每张候选带 `score`（色板接近度 0–1）和 `scoreNote`；**不是人脸相似度**。
- `size` 缺省按比例：16:9 → 2048x1152，9:16 → 1152x2048。
- 提示词在镜头契约块之后注入参考包块；出图后把参考包保存到 `scene.referencePacks.first`。
- 生成不会自动锁首帧，人工选择。

设为首帧/尾帧：

```json
{"imageId": "i0040", "role": "first", "source": "human"}
```

- `role=first/key` 写入 `firstFrameImageId`，`firstFrameKind=keyframe`。
- `role=last/key` 写入 `lastFrameImageId`。
- `source` 缺省 `human`，支持 `auto / reroll / review` 等短标识（正则 `^[a-z][a-z0-9_-]{0,23}$`，
  非法 400「source 只能是 …」）；每次改选追加一条 `scene.selectionHistory`
  （`previous / autoPicked / override / grade / reviewVerdict / packFingerprint`，保留最近 20 条）。
- 视频生成时 `firstFrameImageId` 会作为 Seedance 首帧图传入。
- 提示词区分 `firstFrameKind`：
  - `chain`：上一镜最后一帧，必须无缝继续；
  - `keyframe`：本镜已选关键帧，锁起始画面但不锁动作。

`GET /api/episodes/{id}/keyframes` 的每个 `scenes[]` 除候选外还会返回
`referencePack`（兼容首帧包）、`referencePacks`（`first` / `last`）、`referencePackUpdatedAt`、
`candidateReviews`、`candidateReview`、`selectionHistory` 与 `candidateUsage`（若有）。

## 参考包与候选评审（ReferencePack）

```http
GET  /api/episodes/{id}/scenes/{sceneId}/reference-pack?role=first|last
PUT  /api/episodes/{id}/scenes/{sceneId}/reference-pack   {"role": "first"}
POST /api/episodes/{id}/scenes/{sceneId}/reference-pack   （同 PUT，刷新保存）
POST /api/episodes/{id}/scenes/{sceneId}/reference-pack/review
POST /api/episodes/{id}/scenes/{sceneId}/reference-pack/reroll
```

- `GET` 只读：现场构建 fresh 参考包并与已存包比较，返回
  `{episodeId, sceneId, role, pack, stored, storedAt, stale, changes, budget, review, episode}`。
  首次读取 `stored=null`、`stale=false`、`changes=[{slot:"pack", change:"added"}]`；
  槽位/参考图/契约漂移时 `stale=true` 且 `changes` 列出逐项变化，**不覆盖已存包**。
  镜头不存在 404，回收站中镜头 400。
- `PUT` / `POST`：刷新并保存 fresh 包到 `scene.referencePacks[role]`（同时兼容写入
  `scene.referencePack` 与 `referencePackUpdatedAt`），返回 `stale=false, changes=[]`。
- `POST .../review` body：`{"role":"first","runVlm":true,"force":false,"maxImages":8,"maxRerolls":2,"limitYuan":0}`
  （字段均可选）。复用 `ShotScorer` + `contract.grade_shot` 评分，可选调
  `VisualAuditor.review_shot` 复查；同一 `packFingerprint` 的成功 VLM 结果会缓存复用，
  `force=true` 强制重跑，VLM 异常记 `vision.status="error"` 并回退评分（不淘汰候选）。
  返回 `{review, pack, budget, episode}`；`review` 含 `candidates[] / ranked[] / best /
  counts{A,B,C,F,...} / vlm{ran,passed,warned,failed,errors,skipped} / summary{hasUsable,
  needsReroll,bestImageId,problems,corrections} / recommendation{action:use|reroll|generate|manual,
  imageId, reasons} / weights`。落盘写 `referencePacks[role]`、候选 `review`、
  `candidateReviews[role]`、`candidateReview`；评审不消耗出图预算。离线/测试传 `runVlm:false`。
- `POST .../reroll` body：`{"role":"first","count":2,"problems":["服装颜色偏暗"],
  "corrections":["把雨衣改成米色"],"force":false,"runVlm":true,"maxImages":8,"maxRerolls":2,
  "limitYuan":0,"model":"","size":""}`。未显式给 `problems/corrections` 且非 `force` 时先评审；
  最佳候选为 A 且无问题/修正、VLM 非 warn/fail 时返回
  `{ok:true, generated:0, skipped:"review_passed", ...}` 不花钱。否则按剩余预算夹 `count`（1–4）
  与 `allowedImages`，在提示词末尾追加「定向重抽修正…问题：…；修正：…」，只追加候选
  （`source="reroll"`, `rerollRound`）、`rerollHistory`、`lastReroll`、成本账
  `label="keyframe-reroll"` 与决策日志 `kind="reference_reroll"`；**不覆盖已选首尾帧**。
  成功 201，返回 `{ok, generated, skipped, role, round, candidates, prompt, problems,
  corrections, pack, budget, review, lastReroll, episode}`；预算耗尽、重抽关闭、非法尺寸
  「图片尺寸格式应为 1K/2K/4K 或 宽x高」、契约预检失败、回收站/不存在均为 400/404/400。
- 每镜预算账 `scene.candidateUsage = {images, rerolls, costYuan, updated}`（旧项目从历史候选推导）；
  设置项 `reference_max_images`（默认 8，0 不限图）、`reference_max_rerolls`（默认 2，0 关闭重抽）、
  `reference_budget_yuan`（默认 0 不限金额），单价取成本卡 image 单价。
  `budget` 返回 `{usage, limits, remainingImages, remainingRerolls, remainingYuan, allowedImages,
  canGenerate, canReroll, exhaustedReasons}`。
- 槽位、指纹/血缘、提示词块、评审字段与限制详见 [REFERENCE_PACK.md](REFERENCE_PACK.md)。

## 资产 ID 分镜（P3）

拆镜头时，应用会把名字解析成稳定的卡片 ID，并在每个镜头里保存快照：

```http
GET /api/episodes/{id}/assets
```

返回：

```json
{
  "episodeId": "ep0001",
  "cast": [{"assetId": "CAST-0001", "name": "织雪", "characterId": "c0007", "lookId": "i0026", "referenceImageIds": ["i0026", "i0036"]}],
  "locations": [{"id": "SCN-0001", "name": "雨夜站台"}],
  "props": [{"id": "PRP-0001", "name": "书包"}],
  "style": {"id": "semi", "label": "2.5D 漫剧半写实"},
  "lut": {"id": "LUT-warm", "path": "luts/warm-xxxx.cube", "ready": true},
  "scenes": [{"id": "s1", "sceneAssetId": "SCN-0001", "propAssetIds": ["PRP-0001"], "castRefs": [{"name": "织雪", "characterId": "c0007", "lookId": "i0026"}], "styleId": "semi", "lutId": "LUT-warm"}]
}
```

- 旧项目没有快照时，`_public` / `validate_scenes` 会补 `SCN / PRP / CAST` ID。
- 拆镜头时写入 `assetRefs`、`sceneAssetId`、`propAssetIds`、`castRefs`、`styleId`、`lutId`。
- 生成前会检查场景/道具/角色资产是否存在；角色尚未 prepare 时是 warning，不阻断。
- 画风快照与当前剧集画风不一致时直接报 `style_asset_mismatch`。
- 镜头提示词会附加“镜头资产快照：…，只允许这些资产出现”，避免模型自行加人/加道具。

## 配音（VOICE）

配音已接回漫剧流水线，入口在 06 视频卡的「配音 / VOICE ↗」。完整接口见上方自动
索引：`POST /api/episodes/{id}/voice/{plan,pacing,lock,infer,cast,preset,design,fit,mode,performance,synthesize,stop,preview}`
与 `GET /api/episodes/{id}/voice/{status,audio}`，以及 `GET|POST|PUT|PATCH|DELETE /api/voices*`。

产品边界：整集配音固定走常规模式（一句一条 take）；`POST .../voice/preview` 的
`{"lineId": "...", "split": true}` 才是单句分段精修。配音保证逐字可控与音色一致，
不承诺口型同步，详见 [LIPSYNC.md](LIPSYNC.md)。

## 基调（TONE）

**可选层，默认关闭**：不选基调时，原有「生活化、收着演」行为不变。基调由项目持有，场景只能写偏移。

```http
PUT /api/episodes/{id}
{
  "tone": {"key": "intrigue", "home": {"bright": 0.28, "energy": 0.42, "control": 0.78, "warmth": 0.22, "weight": 0.78, "stylization": 0.22}},
  "scenes": [{"id": "s12", "tone": {"function": "喘息", "scale": 1.0}}],
  "musicFile": "music/intrigue-drone.wav",
  "musicGainDb": -18,
  "musicDucking": true
}
```

- 新建时 `POST /api/episodes/analyze` 可带 `"toneKey": "sweet"`，或带完整 `"tone": {...}`；
- 季项目 `POST /api/seasons` / `PUT /api/seasons/{id}` 可带 `"toneKey"` / `"tone"`，拆出的分集继承；
- `GET /api/bootstrap` 的 `tones` 与 `GET /api/tones` 返回 12 个预设；
- 场景 `tone.function` 只能是 `建立 / 升级 / 揭示 / 爆发 / 喘息 / 收束 / 钩子`；`scale` 0–1.6；
- 场景 `tone` 还可选 `ramp`（1–3 镜完成偏移）、`hinge`（承载转折的动作/物件）、`residual`（回岸残留）、`invariants`（偏移过程中不变的东西）；
- 偏移会被 `excursion / floor / ceiling` 夹住；`toneSummary.warnings` 给出跳变/预算提示；
- 没有 `tone` 或 `toneKey` 为空时，删除基调并回到旧行为。

预设、六轴、翻译表与边界见 [TONE.md](TONE.md)。

## 喜剧演出（gag3d / 随地大小变）

**软开关，默认关闭**：喜剧变形是剧集上的一项能力，不跟着画风自动开。

```http
PUT /api/episodes/{id}
{"gagEnabled": true}
```

- 新建时也可以 `POST /api/episodes/analyze` 带 `"gagEnabled": true`；
- **季项目**：`POST /api/seasons` 带 `"gagEnabled": true` 作为季级默认，之后拆出的分集自动继承；
  已有季项目用 `PUT /api/seasons/{id}` `{"gagEnabled": true}` 修改（只影响之后拆的集）；
- 兼容 `comedyEnabled / gag / comedy`，值接受 `true / "on" / "1" / "是" / "开启"`；
- **关闭时**：不注入变形提示词、不补能力锁定、体检不跑表情复核（零调用）。

开关打开后，pipeline 会在关键帧 / 视频 / lean 三处按场景里的「梗」注入变形提示词。
画风建议配 `gag3d`（3D 国漫喜剧），但画风本身不开梗。总说明见 [COMEDY.md](COMEDY.md)，
词表在 `darkroom/gag.py`。

### 场景字段 `gag`

优先级最高，写 `key` 或中文都行（中文按触发词匹配）：

```http
PUT /api/episodes/{id}
{
  "scenes": [
    {"id": "s1", "gag": "缩小,方块头"},
    {"id": "s2", "gag": ["white_eyes", "symbol"]}
  ]
}
```

规范化后存成 key 串：`"shrink,cube_head"`。合法 key（依据实拍截图，见
`style-lab/anchors/gag3d/catalog/`）：

`shrink` 缩小 / `grow` 变大 / `cube_head` 方块头（**样本未证实，用户设想**）/
`white_eyes` 2D 白眼 / `pancake` 压扁 / `stretch` 拉长 / `chibi` Q 版化 /
`spiral_eyes` 蚊香眼 / `money_eyes` 金钱眼·星星眼 / `tears` Q 版大哭 /
`paper_face` 纸片表情包 / `symbol` 漫画符号

不写 `gag` 时，从场景的 `prompt` / `videoPrompt` / `performance` / `action` / `script`
里按触发词自动识别（如「缩成」「正方体」「翻白眼」「二头身」）。

### 角色能力

人物卡 `tags` 或 `notes` 里写「随地大小变」（或 `大小变 / 大小随心 / 可大可小 / 缩骨`），
关键帧与视频提示词会自动补一行「能力锁定」。

### 行为

- 关键帧：喜剧镜头不再画「动作开始前」，而是直接画笑点定格（变形完成后的那一瞬）；
- 视频：追加带秒数的时间线，一个镜头最多两个梗（前半段 / 后半段）；
- 反向词：合入喜剧专属负向（换脸、恐怖谷、符号写成字幕），但**不会**排掉 Q 版；
- 非 `gag3d` 画风：以上函数全部返回空，正剧不受影响。


## 风格圣经（P2）

风格圣经把“全片统一”的东西从单张提示词里拿出来：风格板、色板、补充提示词、负面库、LUT。

```http
GET  /api/style-bible?projectId=
PUT  /api/style-bible
POST /api/style-bible/upload-lut
```

`PUT` 示例：

```json
{
  "projectId": "ep0001",
  "name": "雨夜暖调",
  "styleKey": "semi",
  "palette": ["#F4E9E4", "#D8A7B0"],
  "promptSuffix": "低饱和、柔和窗光、轻微胶片颗粒",
  "negativeTerms": ["高饱和", "糖果色"],
  "boardImageIds": ["i0029", "i0030"],
  "lutEnabled": true
}
```

- `projectId` 为空时写全局风格；填写时写项目覆盖，读取时项目覆盖合并全局。
- `promptSuffix` 会进入角色图、Bible、分镜提示词。
- `negativeTerms` 会追加到反向约束。
- `boardImageIds` 是风格参考图，只做记录/预览，不作为角色身份参考。
- `upload-lut` 接收 `filename` + `dataUrl`（base64 的 `.cube`），保存到 `vault/luts/`，返回 `lutPath` 和 `lutReady`。
- 合成时，`EpisodeService.compose` 会在每条分镜的 scale/pad 后加 `lut3d=file=...:interp=trilinear`，只影响成片，不改写原图。
- LUT 必须是 `LUT_3D_SIZE` 合法的 `.cube`，单文件上限 8 MB。

## 角色 Bible（P1）

把单张定妆升级为参考组。所有图片仍保存到人物卡；Bible 只记录视图/表情/服装的槽位、canonical 和参考组。

```http
GET  /api/characters/{id}/bible
POST /api/characters/{id}/bible/generate
POST /api/characters/{id}/bible/canonical
POST /api/characters/{id}/bible/export
```

`generate` 参数：

```json
{
  "kind": "view",
  "role": "front",
  "label": "正面",
  "outfit": "仅 outfit 类型需要",
  "referenceImageIds": ["i0026"],
  "size": "1728x2304",
  "dryRun": false
}
```

- `kind`：`view / expression / outfit`
- `role`：`front / side / three_quarter / back`；表情 `calm / smile / angry / sad / surprised`；服装 `default / alternate`
- `dryRun=true` 只返回 prompt 与参考组，不生成、不扣额度
- 生成结果自动保存进人物卡，并加入 Bible
- `canonical` 设置身份锚点，同时更新人物卡 `baseImageId`
- `export` 生成 `vault/exports/lora/<characterId>/` 与 `<characterId>-lora.zip`，包含 `metadata.jsonl`、`manifest.json`、README 和许可说明

## 资产注册表（P0）

注册表把现有 vault 里的角色、图片、视频、提示词、剧集、章节和资产卡索引成可追溯的资产，记录来源、许可、SHA-256、版本与关系。它**不移动、不改写原文件**；数据库在 `vault/registry.sqlite`，manifest 在 `vault/registry/manifests/`。

```http
GET  /api/registry/stats
GET  /api/registry/assets?type=character&q=星瑕&license=unknown&limit=50&offset=0
GET  /api/registry/assets/{assetId}
POST /api/registry/import
GET  /api/registry/export
```

`POST /api/registry/import` 是幂等的：重复导入不会重复建资产，只会更新索引。图片的 `source=seedream` 记为自有许可，`source=upload` 默认记为 `unknown`，交付门禁会拦未知许可。

资产详情示例：

```json
{
  "id": "CHAR-0007",
  "type": "character",
  "name": "织雪",
  "license": "own",
  "version": 1,
  "externalRefs": [{"namespace": "character", "externalId": "c0007"}],
  "files": [{"role": "card", "path": "characters/0007-织雪.md", "sha256": "…"}],
  "relations": [{"relation": "has_reference", "toId": "IMG-0026"}],
  "backlinks": [{"relation": "depicts", "fromId": "IMG-0026"}]
}
```

命令行（开发环境）：

```bash
python -m darkroom.registry --vault <vault> import
python -m darkroom.registry --vault <vault> stats
python -m darkroom.registry --vault <vault> list --type character
python -m darkroom.registry --vault <vault> export
```

## 漫剧流水线

章节分析默认调用 **DeepSeek 官方 API**：`POST https://api.deepseek.com/chat/completions`，默认模型 `deepseek-flash`。DeepSeek Key 与方舟图片/视频 Key 分开存储（`vault/.secrets.json` 的 `deepseekApiKey`），也接受环境变量 `DEEPSEEK_API_KEY` 覆盖。可以在设置里把 TEXT PROVIDER 切到 `ark`，改用方舟文本模型；此时模型需先在方舟控制台开通。两种 provider 都只返回“是否已配置”，不会泄露 Key。

### 分析章节

```http
POST /api/episodes/analyze
Content-Type: application/json

{
  "title": "雨夜末班车",
  "chapter": "一章小说正文……",
  "targetSeconds": 120,
  "duration": 5,
  "ratio": "16:9",
  "style": "低饱和，雨夜冷光（可选，叠加在预设上）",
  "styleKey": "semi",
  "notes": "主角会变身的设定写在这里（可选）",
  "generateAudio": true,
  "chapters": [
    {"title": "第一章", "text": "第一章正文……"},
    {"title": "第二章", "text": "第二章正文……"}
  ]
}
```

约束：`chapter` 80–30,000 字符；`targetSeconds` 30–300，建议 90/120/180（多章一集可用 240/300）；`duration` 4–15；`ratio` 为 `16:9 / 9:16 / 1:1 / 4:3 / 3:4`；`styleKey` 取 `semi / guoman / cel / korean / cg3d / gag3d / ink / retro / chibi / realistic / photo / cgcine`（缺省 `semi`，2.5D 漫剧半写实；`gag3d` 为 3D 国漫喜剧（画风，**不自动开梗**，喜剧能力要另开 `gagEnabled`），见「喜剧演出」一节；`cgcine` 目前只留选项、画风提示词待补），`style` 是叠加在预设上的补充词；`generateAudio` 默认 false，之后也可以 `PUT /api/episodes/{id}` 的 `{"audio": true}` 切换。`notes`（≤2,000 字）是可选的改编设定，用于交代原文没写到的设定——**性转/变身/易容这类形态变化写在这里**，否则模型不会凭空造出第二形态。分析这一步只调用文本模型，不生成图片或视频，也**不固定节拍数量**。

`chapters` 可选，用于**多章一集**：传了 2 个以上时，服务端按顺序拼成一份正文并保留章界（响应里 `chapters` 给出每章的句子区间，句子带 `chapter` 编号，节拍带 `chapter / chapterTitle`），规划时会要求不同章的句子不并入同一节拍。总字数上限仍是 30,000。

响应 `201` 的 `episode` 结构（此阶段 `scenes` 为空，等拆镜头）：

```json
{
  "id": "ep0001",
  "title": "雨夜末班车",
  "summary": "……",
  "ratio": "16:9",
  "targetSeconds": 120,
  "status": "plan",
  "sentences": [
    {"index": 1, "text": "雨下了一整晚，末班车的灯从道路尽头慢慢靠近。"}
  ],
  "cast": [
    {
      "name": "顾青",
      "formOf": null,
      "formLabel": null,
      "formChangeAt": 0,
      "people": ["少女"],
      "face": "清秀，眼睛细长，右眉尾浅疤",
      "hair": "青灰色齐肩短发",
      "body": "身高162cm，身形清瘦",
      "outfitTop": "藏青校服外套",
      "outfitBottom": "深色百褶裙",
      "socks": "白色短袜",
      "shoes": "黑色皮鞋",
      "accessories": "旧帆布书包",
      "outfit": "藏青校服与帆布书包",
      "appearance": "青灰色齐肩短发，藏青校服外套，深色百褶裙，白色短袜，黑色皮鞋，旧帆布书包，清秀，眼睛细长，右眉尾浅疤。身高162cm，身形清瘦",
      "personality": "紧张时摩挲书包背带",
      "background": "城南高中二年级",
      "evidence": [1, 2],
      "existingCharacterId": null,
      "characterId": null,
      "referenceImageId": null,
      "status": "draft"
    }
  ],
  "locations": [
    {
      "name": "雨夜站台",
      "time": "雨夜",
      "interiorExterior": "外景",
      "description": "公交站台、棚顶、湿漉漉的地面",
      "light": "冷蓝雨光与末班车灯",
      "setDressing": "站牌、长椅",
      "evidence": [1]
    }
  ],
  "props": [
    {
      "name": "书包",
      "description": "旧帆布书包",
      "material": "帆布",
      "color": "藏青",
      "state": "被顾青握紧肩带",
      "evidence": [2]
    }
  ],
  "beats": [
    {
      "id": "b1",
      "index": 1,
      "title": "站台尽头",
      "summary": "顾青在雨夜站台等末班车，听见有人叫她。",
      "intent": "她在等一个可能不会来的人；观众先感到雨夜的安静，再被人声打破。",
      "dialogue": [{"speaker": "陌生人", "line": "顾青？", "delivery": "隔着雨声"}],
      "characters": ["顾青"],
      "location": "雨夜站台",
      "props": ["书包"],
      "sentenceStart": 1,
      "sentenceEnd": 2,
      "sourceText": "雨下了一整晚，末班车的灯从道路尽头慢慢靠近。顾青站在站台边……",
      "setting": "外景·雨夜·公交站台，冷蓝雨光",
      "estimatedShots": 2,
      "targetDuration": 10,
      "status": "planned",
      "sceneIds": []
    }
  ],
  "scenes": []
}
```

`sourceText` 只用于人工追溯和定位（找出问题视频对应哪段原文）；导演、拆镜头、剧本化和人物卡提示词都不读取它，而是读取 `summary / intent / dialogue / setting`。`intent` 写戏眼/潜台词/关系变化，`dialogue` 只放原文引号内逐字台词。

### 同一角色的多个形态

性转、变身、易容、年龄突变这类「同一个人、不同外形」的角色，分析时会为每个形态各出一条 `cast`：`name` 用「本名·形态」（如 `星瑕·变身后`），`formOf` 填本名，`formLabel` 填形态，`formChangeAt` 填该形态第一次出现的句子编号（变身前通常是 0）。节拍与分镜的 `characters` 用形态全名；模型只写本名时，服务端按节拍的 `sentenceStart / sentenceEnd` 与 `formChangeAt` 自动选对应形态（跨变化点的节拍算变化后的形态）。

`POST /api/episodes/{id}/cast/{index}/prepare` 会为每个形态各建一张人物卡，各自持有独立身份码和参考图，人物卡标签里带 `形态:<形态名>`。原文没写到变身后的外形时，用分析时的 `notes` 交代设定，模型会输出「原文尚未描写，待补：」的占位卡，等你在人物卡里补外形。

### 回填原文段落

```http
POST /api/episodes/ep0001/scan-sources
Content-Type: application/json

{}
```

用于旧节拍或没有 `sourceText` 的节拍：把章节句子重新对齐到现有节拍上，只补 `sentenceStart / sentenceEnd / sourceText / setting`，不改节拍数量、标题或镜头。只调用文本模型。

### 编辑节拍

```http
PUT /api/episodes/ep0001/beats/1
Content-Type: application/json

{
  "title": "山门夕照",
  "summary": "先建立空间，人物仍未入画。",
  "sourceText": "夕阳把破旧山门和缺角石碑染成橘红……",
  "setting": "外景·黄昏·逍遥宗山门，暖橘逆光",
  "estimatedShots": 2,
  "targetDuration": 10
}
```

随时可改。保存只改本地节拍数据，不调用模型；已经拆出的镜头不会自动变化，之后重新拆镜头或生成视频时才会使用新段落/场景设定。

`targetDuration` 是该节拍的**总秒数预算**，不是建议值：生成导演 coverage 和拆镜头后，服务端会把镜头时长按这个预算归一（每镜仍夹在 4–15 秒），并把差额写回节拍：

```json
{
  "targetDuration": 15,
  "actualSeconds": 15,
  "budgetDrift": 0,
  "budgetClamped": false
}
```

容量确实不够时（例如 5 秒预算却拆了 3 个镜头，下限 4 秒 × 3 = 12 秒），不会静默超时，而是按可执行的下限生成并置 `budgetClamped: true`、`budgetDrift: 7`，界面会把「实拆 12s（+7）」标红。

### 一章多集：按节拍切集

```http
POST /api/episodes/ep0001/split
Content-Type: application/json

{
  "episodes": 3,
  "seriesTitle": "长兄赠我余温"
}
```

或精确指定切点（节拍号，闭区间，互不重叠；没被覆盖的节拍只留在母版，不会丢）：

```json
{
  "beatRanges": [[1, 4], [5, 8], [9, 12]],
  "titles": ["第一集 山门", "第二集 归人", "第三集 血月"]
}
```

把已规划的节拍表按顺序切成多个项目：每集得到自己的 `chapter / sentences / beats / cast`（沿用母版的人物卡与参考图），节拍句子编号重映射到本集，镜头与成片从零开始。母版项目保留下来，标记 `seriesMaster: true`、`episodeNo: 0`；新集带 `seriesId / seriesTitle / episodeNo` 与 `slice: {sourceEpisodeId, beatStart, beatEnd}`。**不调用任何模型**，响应 `201`：

```json
{
  "seriesId": "se-ep0001",
  "seriesTitle": "长兄赠我余温",
  "episodes": [
    {"id": "ep0002", "title": "长兄赠我余温 · 第 1 集", "episodeNo": 1, "targetSeconds": 95, "slice": {"sourceEpisodeId": "ep0001", "beatStart": 1, "beatEnd": 4}}
  ],
  "source": {"id": "ep0001", "seriesMaster": true, "episodeNo": 0}
}
```

每集的 `targetSeconds` 取本集节拍 `targetDuration` 之和（夹在 30–300）。同一母版重复切集时，`episodeNo` 接着往后排。

### 原著季扫描（章卡 → 弧卡 → 季书 → 建剧集）

```http
POST /api/seasons
Content-Type: application/json

{
  "title": "仙路余烬·第一季",
  "model": "deepseek-chat",
  "styleKey": "semi",
  "chapters": [
    {"title": "第一章", "text": "第一章正文……"},
    {"title": "第二章", "text": "第二章正文……"}
  ]
}
```

后台任务：每章一次调用出章卡，按 8 章合成弧卡，再汇总季书。响应 `201` 的 `season` 带 `status / progress / styleKey`；用 `GET /api/seasons/{id}` 轮询（默认不返回章卡正文），`POST /api/seasons/{id}/cancel` 取消。

```http
POST /api/seasons/se0001/build
Content-Type: application/json

{"episodes": [1, 2]}
```

按季书分集表建剧集：每集把章范围拼成正文，调用一次正常的 `analyze`，并注入 `seasonContext`（人物造型锁、未定形角色的“不得露正脸”、贯穿道具、揭示节奏、风险）。`episodes` 省略则建全部分集；已经建过的集会跳过。建好的项目出现在 `GET /api/episodes`，带 `seasonId / seasonEpisodeNo / seasonContext`。

`styleKey` 与单章分析一致；`GET /api/bootstrap` 的 `styles` 返回全部预设（key / label / visual / note）。

### 生成导演 coverage

```http
POST /api/episodes/ep0001/beats/1/direct
Content-Type: application/json

{}
```

先决定这一节拍的叙事功能、信息顺序、视觉焦点和禁止动作；响应把 `beat.director` 写入项目。第一拍/新地点如果没有 establishing，服务端会补一个 establishing coverage。只调用文本模型。

默认是幂等的：这一拍已经有导演计划（`status` 为 `directed` / `expanded`）时直接原样返回，不重复调模型。传 `{"force": true}` 才会重做这一拍——流程卡里「重做这一拍 ↻」走的就是这条路径。重做只替换 `beat.director`，已拆出的镜头保留，但它们仍是按旧 coverage 拆的，检查完新计划后需要点「重拆」才落实到镜头。

### 手改导演计划

```http
PUT /api/episodes/ep0001/beats/1
Content-Type: application/json

{
  "director": {
    "purpose": "climax",
    "audienceTakeaway": "他终于明白自己错过了什么",
    "subtext": "不敢承认",
    "performanceNotes": "手指停在半空",
    "revealOrder": ["空镜", "他的手", "落榜通知"],
    "mustNotDo": ["不要提前给通知特写"],
    "coverage": [
      {"function": "establishing", "content": "书房全景，夜里，烛火压低", "actionKey": "b1_est"},
      {"function": "reaction", "content": "他把笔放下，指节收紧", "actionKey": "b1_react"}
    ]
  }
}
```

和编辑节拍同一个路由。`director` 只能改可读字段：`purpose` / `audienceTakeaway` / `subtext` / `performanceNotes` / `revealOrder` / `mustNotDo` / `coverage`；模型标记（`model`、`provider`、`knowledgeRules`）原样保留，并打上 `humanEdited: true`。`coverage` 每条只接 `function` / `content` / `actionKey` 与镜头语言细项，缺 `actionKey` 时由前端按序号补。手改不调用模型、不重拆镜头。

### 按导演 coverage 拆镜头

```http
POST /api/episodes/ep0001/beats/1/breakdown
Content-Type: application/json

{}
```

把单节拍拆成 1–4 个镜头；每场返回 `prompt`、`dialogue`、`function`、`actionKey`、`readableText`、`entryState`、`exitState`、`sound`、`transition`、`shotSize`、`staging`、`camera`、`action`、`characters`、`duration`，并写入 `scenes`，同时把 `beat.sceneIds` 填好。`staging` 是 `{distance, separation, between, angle}`：机位到两人中点的米数、两人间距米数、中间物（none/table/desk/coffee_table/counter/rail/glass/car/bed）、机位角度。服务端用它做生成前的几何检查（见 docs/STAGING.md），缺失时按镜头文字推断，只报警告。每镜的几何问题会随 episode 只读返回为 `scene.stagingIssues: [{level, code, message}]`，镜头卡右上角的「构图 N」徽标就是它；不落盘，也不参与保存。传 `{"force": true}` 会重拆已存在的镜头：旧镜头和其下成片进回收站，新镜头插回该节拍原来的位置。`readableText` 只放剧情内匾额/石碑等实景文字，字幕/水印仍不允许。`dialogue` 是 `{speaker, line, delivery}` 数组；进入 Seedance 提示词，但不会渲染成字幕。拆完会再调用 Critic 检查首镜、动作重复和衔接；Critic 只回修镜头，不重新做导演。拆镜头阶段只调用文本模型，不生成视频。节拍全部拆完后 `status` 变为 `storyboard`（若角色参考已全部就绪则可能是 `cast_ready`）。

### 剧本化（双层提示词）

```http
POST /api/episodes/ep0001/scriptify
Content-Type: application/json

{"sceneIds": ["s1", "s2"]}
```

用当前文本 provider（默认 DeepSeek）把分镜改写成双层内容，只调用文本模型，不生成图片或视频：

- `script`：场景、动作、台词、表演、镜头，给人读/配音/字幕用
- `videoPrompt`：从剧本提炼的纯视觉提示词，后续 Seedance 使用这一层
- 原 `prompt` 保留，另存到 `sourcePrompt`；可以回退
- 已成功的视频不会被自动删除或替换；需要重出时重新创建任务

响应返回更新后的 `episode`，每场带 `script`、`videoPrompt`、`sourcePrompt`、`scriptModel`、`scriptUpdated`。

### 保存分镜编辑

```http
PUT /api/episodes/ep0001
Content-Type: application/json

{"scenes": [{"id": "s1", "title": "站台尽头", "prompt": "……", "selected": true}]}
```

### 准备角色参考图

```http
POST /api/episodes/ep0001/cast/0/prepare
Content-Type: application/json

{"force": false}
```

会按姓名复用已有角色卡，并只回填**当前剧集画风**（`settings.styleKey`）的定妆图；没有该画风定妆的角色会调用 Seedream 5.5 按该画风生成 1 张，然后写回 `cast[index].referenceImageId`。旧画风定妆会保留，新画风图片带自己的 `styleKey`；旧卡里无标记的参考图会在换画风时补标为旧画风，避免被误当成新画风。`force: true` 会跳过复用、用当前画风已有定妆作为身份参考再生成一张候选（用于重做参考）。

切换画风后，`GET /api/episodes/{id}` 返回的 `cast[].styleStale` 为 `true`，`POST /api/episodes/{id}/scenes/validate` 会以 `style_mismatch` 阻断视频生成，直到角色参考图按当前画风准备好。

### 手动添加 / 移除角色

AI 分析漏掉角色（或整个形态）时，可以直接往 `cast` 里补，不必重跑整章分析：

```http
POST /api/episodes/ep0001/cast
Content-Type: application/json

{
  "name": "星瑕",
  "formOf": "星瑕",
  "formLabel": "变身后",
  "people": ["少女"],
  "face": "原文尚未描写，待补：",
  "hair": "",
  "body": "",
  "outfit": "魔女学院校服",
  "background": "喝下魔法药水后的形态"
}
```

- `name` 必填；同时给了 `formOf` + `formLabel` 时，服务端会自动拼成 `星瑕·变身后`。
- 同名（去空白、忽略大小写）已在 cast 里会返回 400，不会重复添加。
- 传 `characterId` 可关联人物卡库里已有的卡；不传则按姓名自动匹配，命中的身份码会写回该条目。
- 新条目带 `manual: true`，`status: "draft"`，之后照常走 `cast/{index}/prepare` 生成参考图。

```http
DELETE /api/episodes/ep0001/cast/2
```

从角色表移除一个条目，同时清掉节拍、分镜和台词里对它的引用（人物卡库里的卡不删，已生成的视频也不动）。

### 成片 Take 与镜头映射

每个镜头有 12 位数字 `serial`；每条成片 Take 有 12 位数字 `id`，通过 `sceneId` 最多映射到一个镜头。一个镜头可有多条 Take，`primaryTakeId` 是合成时使用的当前主成片。

```http
POST /api/episodes/ep0001/takes/166153539801/map
Content-Type: application/json

{"sceneId": "s2"}
```

移动成片到目标镜头时，目标原有主成片进入 `status: "trash"`，文件保留，可调用 `/takes/{id}/restore` 还原。成片文件不复制、不删除，映射变化只改 `sceneId / primaryTakeId`。

```http
POST /api/episodes/ep0001/scenes/reorder
{"sceneIds": ["s2", "s1", "s3"]}
```

镜头列表重排；镜头下的 Take 随镜头移动。拖动镜头到回收站会调用 `/scenes/{id}/trash`，其下 Take 全部进入回收站。

### 生成分镜视频

```http
POST /api/episodes/ep0001/scenes/generate
Content-Type: application/json

{"sceneIds": ["s1", "s2"], "force": false}
```

每个场景把出场角色的参考图作为 `role: "reference_image"` 送进 Seedance 2.5，不发送首帧。返回的 `scenes[].status` 为 `queued` / `failed`；画面参数固定使用 720p、24fps 目标、用户选择的时长与画幅。`force: true` 允许重新生成已成功的场次（旧文件保留在磁盘，但会从分镜状态中解除关联）。剧集 `audio` 为 true 时，新任务使用 `generate_audio: true`。

生成前会跑一遍检查（和下面的 `scenes/validate` 同一套规则），有错误直接返回 400，不会创建任何任务。

### 生成前检查

```http
POST /api/episodes/ep0001/scenes/validate
Content-Type: application/json

{"sceneIds": ["s1", "s2"]}
```

服务端不调用任何模型，只做静态检查，返回：

```json
{
  "ok": false,
  "issues": [
    {"level": "error", "sceneId": "s2", "code": "missing_reference", "message": "角色「星瑕」还没有参考图"},
    {"level": "warning", "sceneId": "", "code": "duration_mismatch", "message": "选中镜头合计 60 秒，与本章目标 120 秒差距较大"}
  ],
  "sceneCount": 2,
  "totalDuration": 60,
  "estimatedCostYuan": 90.0
}
```

错误项：`missing_reference`（角色没有参考图）、`unknown_character`（名字不在角色表）、`dialogue_without_cast`（有台词但没有绑定角色）、`visual_with_dialogue`（画面型镜头带台词）、`too_many_references`（单镜超过 4 个角色）、`bad_duration`（时长不在 4–15 秒）、`no_scenes`。警告项：`duration_mismatch`。不传 `sceneIds` 时检查所有选中且未完成的分镜。返回里的 `estimatedCostYuan` 按 720p 标准价约 1.5 元/秒粗估，只用于生成前提醒，不代表实际账单。

### 轮询并下载分镜

```http
POST /api/episodes/ep0001/scenes/poll
Content-Type: application/json

{}
```

会查询所有 `queued/running` 场景；成功后下载到 `vault/episodes/ep0001/scene-01.mp4` 等文件，并写回 `videoUrl`。全部完成后项目状态为 `scenes_ready`。

### 合成漫剧

```http
POST /api/episodes/ep0001/compose
Content-Type: application/json

{"onlyReady": false, "subtitles": true}
```

要求所有 `selected` 场景都已完成。服务端用本机 `ffmpeg` 统一画幅、帧率并拼接，输出 `vault/episodes/ep0001/final.mp4`；不调用外部 API。服务端会探测每段音轨：有音频时输出 AAC，无声音段补静音轨；全部无声则输出无声成片，并写 `finalHasAudio`。成功返回 `finalVideoUrl`，项目状态为 `composed`。

`subtitles` 默认取项目自身的 `subtitles`（默认 true）。开启时服务端把每个镜头的 `dialogue` 组装成 `subtitles.srt`（UTF-8 BOM），再用 `ffmpeg -vf subtitles=...` 烧进成片：字幕白色、2px 黑边、底部居中，按镜内字数比例分配时间（约 3 字/秒）。返回的 `episode` 里 `subtitled` 表示是否真的烧上了字幕；`subtitleError` 非空表示烧录失败、已回退成无字幕成片。这一步不产生 API 费用。

### 读取 / 列表

```http
GET /api/episodes
GET /api/episodes/ep0001
```

列表按项目编号倒序，含标题、状态、人物数、节拍数、镜头数、最终视频 URL。工作台每页 6 个镜头只是前端分批显示，API 返回整章全部镜头。编辑分镜不会触发重新生成；只有再次调用 `scenes/generate`（可带 `force`）才会创建新任务。

## 检索上下文（RAG）

```http
GET /api/rag?q=雨夜+霓虹+女性青年&limit=5
```

响应：

```json
{
  "query": "雨夜 霓虹 女性青年",
  "results": [
    {"id": "p0012", "title": "霓虹雨里的一秒", "categories": {}, "tags": [], "text": "…", "score": 43.43}
  ],
  "context": "[1] 霓虹雨里的一秒 (人群·女性青年 / 画风·真人风)\n……",
  "tookMs": 2.0
}
```

`context` 可直接插入外部 LLM 的提示词中作为参考资料。

## 设置

### 读取（密钥脱敏）

```http
GET /api/settings
```

```json
{
  "baseUrl": "https://ark.cn-beijing.volces.com/api/v3",
  "imageModel": "doubao-seedream-5-5-261028",
  "videoModel": "doubao-seedance-2-5-260628",
  "textProvider": "deepseek",
  "textModel": "deepseek-v4-1-flash-261017",
  "deepseekBaseUrl": "https://api.deepseek.com",
  "deepseekModel": "deepseek-flash",
  "activeTextModel": "deepseek-flash",
  "hasApiKey": true,
  "hasDeepseekKey": true,
  "keySource": "本机设置",
  "vaultPath": "G:\\...\\vault"
}
```

不会返回 Key 的内容或掩码片段。

### 修改

```http
PUT /api/settings
Content-Type: application/json

{
  "baseUrl": "https://ark.cn-beijing.volces.com/api/v3",
  "imageModel": "doubao-seedream-5-5-261028",
  "videoModel": "doubao-seedance-2-5-260628",
  "textProvider": "deepseek",
  "textModel": "deepseek-v4-1-flash-261017",
  "deepseekBaseUrl": "https://api.deepseek.com",
  "deepseekModel": "deepseek-flash",
  "apiKey": "ark-...",
  "deepseekApiKey": "sk-...",
  "clearApiKey": false,
  "requestTimeout": 300,
  "networkProxy": ""
}
```

`apiKey` / `deepseekApiKey` 留空表示不改；`clearApiKey` / `clearDeepseekApiKey` 分别清空方舟 Key 和 DeepSeek Key。环境变量 `ARK_API_KEY` / `VOLC_ARK_API_KEY` / `DEEPSEEK_API_KEY` 的优先级高于本机设置，页面会显示来源。两种 Key 互不覆盖。

`networkProxy` 默认空字符串 = **直连**：服务端显式禁用 Windows 的 IE/系统代理。方舟和 DeepSeek 都是国内接口，机器上开着 Clash/V2Ray（常见 `127.0.0.1:7890`）但代理没运行时，Python 的 `urllib` 仍会去连那个本地端口，结果是 `WinError 10061`，报出来是「无法连接火山方舟接口」。确实需要走代理时填 `http://127.0.0.1:7890`，保存后下一次请求就生效（不用重启）。

两把 Key 不能填成同一串：服务端会拒绝；`public_settings.credentialWarning` 会在检测到两把 Key 相同时给出提示。人物图/视频只认方舟 Key，DeepSeek Key 只用于章节分析。

## 分类

```http
GET /api/taxonomy

POST /api/taxonomy/dimensions
{"name": "材质", "hint": "布料、金属、陶瓷…"}

POST /api/taxonomy/values
{"dimension": "材质", "name": "亚麻", "aliases": ["linen", "麻布"]}
```

分类写入 `vault/taxonomy.json`，追加后即可用于检索筛选。别名会参与查询扩展。

## 短视频与发布

完整说明见 [SHORTS.md](SHORTS.md)。

```http
POST /api/shorts
{
  "topic": "一个社恐第一次在便利店开口说话",
  "kind": "story",
  "ratio": "9:16",
  "targetDuration": 30,
  "styleKey": "semi",
  "platforms": ["bilibili", "douyin"]
}

POST /api/shorts/sv0001/script
POST /api/shorts/sv0001/shots/s01/image
POST /api/shorts/sv0001/shots/s01/video
POST /api/shorts/sv0001/poll
POST /api/shorts/sv0001/compose   {"subtitles": true}
POST /api/shorts/sv0001/publish/prepare
```

项目结构（节选）：

```json
{
  "id": "sv0001",
  "title": "社恐的第一次开口",
  "kind": "story",
  "ratio": "9:16",
  "targetDuration": 30,
  "styleKey": "semi",
  "generateAudio": true,
  "status": "scripted",
  "caption": "今晚他终于说出口。",
  "hashtags": ["社恐", "AI短片"],
  "shots": [
    {
      "id": "s01",
      "duration": 5,
      "narration": "他在门口站了十分钟。",
      "onScreenText": "第 37 次练习",
      "imagePrompt": "便利店门口的少年，攥着零钱",
      "videoPrompt": "镜头从背后缓慢推近",
      "imageId": "i0032",
      "videoId": "v0011",
      "status": "succeeded"
    }
  ],
  "publish": {
    "bilibili": {"ok": true, "bvid": "BV...", "publishedAt": "..."}
  }
}
```

发布接口都会用 `confirm: true` 作为人工确认闸；缺少时返回 400。B 站 Cookie 与抖音 access_token 只写入 `vault/.secrets.json`，`/api/publish/status` 只返回是否已配置。

## 其他

```http
POST /api/reindex
```

强制重新扫描 `vault/prompts`、`vault/images`、`vault/videos` 并重建检索索引。

## 媒体

```text
GET /media/images/{filename}
GET /media/thumbs/{filename}
GET /media/videos/{filename}
GET /media/episodes/{episodeId}/{filename}
GET /shorts-media/{projectId}/{filename}
```

视频支持 HTTP Range，返回 `206 Partial Content`。`episodes` 下的文件是漫剧分镜和最终合成片；`shorts-media` 下是短视频成片、封面和字幕；所有路径都做了目录逃逸检查。

## 错误格式

```json
{"error": "人类可读的错误信息", "detail": "可选的调试信息"}
```

常见状态码：

| 状态 | 含义 |
| --- | --- |
| 400 | 参数或上传内容不合法 |
| 404 | 提示词/影像/任务/文件不存在 |
| 405 | HTTP 方法不支持 |
| 502 | 火山方舟请求或下载失败 |
| 504 | 上游超时 |

API Key 永不通过任何接口返回。

