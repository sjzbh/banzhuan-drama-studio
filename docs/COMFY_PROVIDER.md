# 出图通道：云端方舟 / 本地 ComfyUI

一句话：把「出图」这件事从云端抽成一层，`ImageGenerationService` 不再关心背后是谁。
默认仍然是方舟，所以**不配置就完全等于以前**。

## 分层

```
ImageGenerationService            ← 只认 provider_base.ImageProvider
        │
        ├── providers.ArkClient  云端 Seedream：认中文、按张计费
        └── comfy.ComfyClient    本机 SDXL：只认英文、免费、慢
```

`build_image_provider(config)` 读 `settings.image_provider`（`ark` / `comfy`）决定挂在哪个实现上。

## 怎么翻开关

```http
PUT /api/settings
{"imageProvider": "comfy"}
```

或者直接改 `vault/settings.json` 里的 `image_provider`。视频通道同理（`videoProvider`），
但目前只有 `ark` 能用——`comfy` 的 LTX 工作流还没做，调用会明确报 501。

## 可控性参数（只有本地通道认）

调用 `ImageGenerationService.generate(..., controls={...})`：

| 参数 | 类型 | 说明 |
|---|---|---|
| `seed` | int | 锁种子。**同一句话改一个词，脸不变**，这是最便宜的一致性手段 |
| `control_pose` | dict | `poses.py` 的姿势点集，自动渲成骨架图喂 OpenPose ControlNet |
| `control_image` | Path | 已经渲好的骨架图 / 线稿，直接当 ControlNet 输入 |
| `control_strength` | float | ControlNet 权重，默认 1.0 |
| `lora_name` | str | ComfyUI `models/loras/` 下的文件名 |
| `lora_weight` | float | LoRA 权重 |
| `steps` / `cfg` | int/float | 采样预算，默认 28 / 6.5 |
| `negative` | str | 负向提示词 |

方舟通道收到这些参数**会忽略**（它没有对应能力），只在 debug 日志里记一条，不会假装生效。

## 工作流怎么改

图是代码拼的，节点编号集中在 `comfy.py` 顶部（`N_CKPT` / `N_POS` / …），
语义参数到节点的映射是 `INJECT` 这张表：

```python
INJECT = {
    "seed":  (N_SAMPLER, "seed"),
    "width": (N_LATENT, "width"),
    "lora":  (N_LORA, "lora_name"),
    ...
}
```

要加 IPAdapter、换采样器、上 inpaint，只改 `build_sdxl_graph()` 和这张表，**调用方一行不用动**。
表里指向的节点不存在时自动跳过，所以同一张表能同时服务带/不带 ControlNet 的图。

## 三个必须知道的坑

1. **中文会被静默忽略。** SDXL 的 CLIP 只认英文。`ComfyClient` 检测到中文会走
   `poses.to_english_prompt()`（调 DeepSeek 翻译），meta 里 `translated=True` 标记。
   翻译要花一次文本 API 调用；批量跑之前最好把提示词先在库里转成英文。
2. **尺寸会被夹到 1536。** 12GB 卡上再高就是超时/爆显存。`2048x2048` 会变成 `1536x1536`，
   漫剧竖屏建议直接传 `768x1344`。
3. **参考图目前不参与生成。** SDXL base 没有视觉，`reference_image_paths` 传进来也用不上。
   这种情况 meta 里会带 `warnings`，日志也会 warning——**别以为人物被锁住了**。
   要真锁人物，走两条路：角色 LoRA（`lora_name`），或者种子 + 姿势锁死构图。

## 同种子重画（只改一句话）

本地通道每张图都会把 `seed` / `steps` / `cfg` / `lora` / `controlStrength`
写进图片的 `provider_meta`，所以任何一张本地出的图都能原样复现。

```http
POST /api/images/{imageId}/regenerate
{"prompt": "a girl in a WHITE hanfu under the city wall"}
```

行为：

1. 从原图的 `provider_meta` 捞回种子和采样参数（`controls_from_image()`）
2. 用新提示词 + 原参数重跑一遍
3. 可选的覆盖项：`seed` / `steps` / `cfg` / `control_strength` / `lora_name` /
   `lora_weight` / `negative` / `model` / `size`
4. 返回体带 `sourceImageId` 和实际用的 `controls`

**云端图会被明确拒绝**：方舟不出种子，`controls_from_image()` 返回空，
接口给你一句"这张图是云端出的，没有记种子"——而不是瞎编一个种子假装复现。
想对云端图做变化，用 `/api/images/{id}/vary`（参考图路线）。

两个顺带修掉的坑：

- 重画时 `model` 可能还是云端 ID（`doubao-seedream-…`），`ComfyClient`
  认不出 `.safetensors` 后缀会自动退回设置里的底模，不会把云端 ID 当 checkpoint 发过去。
- 云端出图时如果传了 `controls`，方舟会忽略并记一条 debug 日志，不假装生效。

## 自己拉起 ComfyUI

本地通道没起来时会自动拉起，不用手动点 bat。

```http
POST /api/comfy/launch          # 探活，没跑就拉起并等就绪
{"launch": false}               # 只探活，不拉进程
GET  /api/comfy/health          # 纯探活
```

相关设置：

| 键 | 默认 | 说明 |
|---|---|---|
| `comfyAutostart` | `true` | 关掉就只探活、不拉进程 |
| `comfyLaunchBat` | `G:\ComfyUI\启动ComfyUI.bat` | **别换成 `run_amd_gpu_enable_dynamic_vram.bat`** |
| `comfyLaunchTimeout` | `120` | 拉起后等多久算就绪（秒） |

为什么必须是 `启动ComfyUI.bat`：它自己注释写了「Dynamic VRAM is intentionally
OFF on this machine (it silently produces corrupted images/videos here)」。
换成开启动态显存的版本，画面会静默损坏——不报错，只是难看，最难查。

实现上的两个要点：

- **进程是 detached 的**，输出重定向到 `vault/logs/comfy-launch.log`，主程序不会被它拖住。
- **启动脚本秒退不会干等 120 秒**。`wait_ready()` 会 `poll()` 这个进程，
  一旦退出立刻返回退出码 + 日志尾巴，报错长这样：
  `启动脚本已退出（exit 1）。日志末尾：ComfyUI exited. Exit code: 1`
- 拉起有 30 秒冷却，并发调用不会连开好几个 ComfyUI。

## 本机实测（RX 7700 XT 12GB / ROCm 7.2 / torch 2.9.1）

2026-12-01 实测，SDXL base，`dpmpp_2m` + `karras`，28 步：

| 场景 | 尺寸 | 耗时 |
|---|---|---|
| 纯文生图，seed 固定 | 768×1344 | **32 s** |
| 带 OpenPose ControlNet（含首次加载模型） | 768×1344 | 109 s |
| 同种子重画（换一句提示词） | 768×1344 | **23 s** |

结论：12GB 的 A 卡做漫剧关键帧是够用的。1080p 竖屏目标 `768x1344` → 本地超分到
`1080x1920`；按 23–32 秒一张算，一小时约 110–150 张，抽卡成本只有电费。

## 本地免费抽卡（渲到达标为止）

云端时代是「生成一条看行不行」，本地反过来：**渲 N 条、打分、取最好的**。
废片不再花钱，只花时间——所以策略从「省调用」变成「省时间」。

```http
POST /api/images/best
{
  "prompt": "a girl in a red hanfu on a cliff, wind",
  "poseId": "pose-0007",        // 给了就用 OpenPose 并拿姿态分打分
  "rounds": 8,                  // 最多渲几张
  "threshold": 0.85,            // 分数到这儿就停
  "maxSeconds": 300,            // 总时限，超时带最好的那条收工
  "size": "768x1344"
}
```

返回里带完整决策依据：

```json
{"stopped": "threshold", "rounds": 2, "requestedRounds": 6,
 "chosen": {"imageId": "i0002", "seed": 501, "score": 0.97},
 "candidates": [{"imageId": "i0001", "seed": 500, "score": 0.3},
                {"imageId": "i0002", "seed": 501, "score": 0.97}],
 "metThreshold": true, "elapsedSeconds": 53.2, "localFree": true}
```

`stopped` 的取值：`threshold`（达标）/ `rounds`（跑满）/ `timeout`（超时）/
`scorer-error`（打分链路坏了，不再硬渲）/ `no-scorer`（没给打分函数，只渲 1 张）/
`generate-error`（中途出图失败，保留已有候选）。

三个设计决定：

1. **云端有省钱闸**。通道是 `ark` 时 `rounds` 会被强制压成 1，
   除非调用方显式传 `allowPaidRounds: true`。rounds=8 落云端就是 8 倍账单，
   这条不能靠自觉。
2. **打分挂了不硬跑**。第一次打分就抛异常说明链路本身有问题，继续渲 8 张纯属浪费。
3. **早停是刚需**。一张 26 秒，8 张 3.5 分钟；第一条就过的话没必要渲后七条。

核心编排在 `reroll.run_gate()`，纯函数、不碰文件；出图和打分都是传进去的函数，
所以以后想换成 `ShotScorer` 的人脸相似度打分，只换 `score_fn`，闸门逻辑不动。

### 真机实测

```json
{"stopped": "threshold", "rounds": 2, "requestedRounds": 6,
 "metThreshold": true, "chosen": {"seed": 501, "score": 0.97},
 "elapsedSeconds": 53.2}
```

6 轮里第 2 轮达标即停，53 秒；seed 500→501 递增，落库正确。

## 自检

```bash
python tests/test_comfy_provider.py     # 13 个用例，自带假方舟/假 ComfyUI，不需要真服务
```

覆盖：默认走方舟、切到 comfy、姿势+LoRA 进图、离线报错可读、同种子重画、
云端图无种子、已在跑不重复拉起、关掉自动启动只探活、启动脚本缺失可读、秒退要秒报。

## 下一步

1. **UI 开关**：设置页加「出图通道」单选 + ComfyUI 探活灯（后端 `/api/poses/comfy` 已有探活）。
2. **UI 上的「重画」按钮**：接口已经好了，前端还差一个入口。
3. **免费抽卡闭环**：`retry.py` + `autopick.py` + `scoring.py` 合并成闸门——
   本地渲 8 张、按人脸相似度/姿态打分、不达标继续渲。这是 API 时代做不到的事。
4. **LTX 视频通道**：`ComfyClient.create_video_task` 现在是占位，
   接 `ltx-video-2b-v0.9.5` 做草稿抽卡，终稿再走 Seedance。
