# 引擎替换指南（把 mock 换成真模型）

产线骨架已跑通。**换引擎只动 adapter，不动主控。** 这份文档写清每个工位的契约，以及 H3 怎么接。

---

## 一、工位契约

每个工位就是一个函数：`f(ctx) -> {"files": [...], "info": "..."}`。产物必须落在 `work/pipeline_out/artifacts/<stage>/`。

| 工位 | 产物 | 硬性规格 | 换引擎时改哪里 |
|---|---|---|---|
| s2_asset | `<角色>.png` | 1080×1920 | `s2_asset()` 里的 PIL 段 |
| s3_keyframe | `<镜号>.png` | 1080×1920 | `s3_keyframe()` 里的 PIL 段 |
| s4_motion | `<镜号>.mp4` | 1080×1920 / 24fps / h264 / **无音轨** / 时长 = `shot.dur` | `s4_motion()` 里的 zoompan 命令 |
| s5_voice | `<V号>.wav` | 24kHz 单声道 | `s5_voice()` 里的 sine 命令 |
| s6_compose | `final_sub.mp4` | — | 一般不用改 |

**s4 的两个硬约束**（踩了会炸）：
1. **不能有音轨** —— concat 时会错位。H3 生成的带音频片要先 `-an` 剥掉。
2. **参数必须一致** —— 分辨率/帧率/像素格式任何一个不同，concat 直接失败或花屏。

---

## 二、H3 接法 A：API（推荐先走这条）

H3 官方 API 异步返回，模型名 `MiniMax-H3`，按秒计费（768P $0.08/s，2K $0.13/s）。

**接进 s4_motion 的思路**：

```python
# 伪代码 —— 替换 s4_motion 里的 zoompan 调用
def gen_shot(shot, char_refs):
    task = post("https://api.minimax.chat/v1/video_generation", {
        "model": "MiniMax-H3",
        "prompt": shot["prompt"],
        "resolution": "768P",
        "duration": min(shot["dur"], 15),      # H3 上限 15 秒
        "reference_images": char_refs[:9],     # 最多 9 图
    })
    url = poll(task["task_id"])                 # 轮询到 success
    download(url, tmp)               
    # 关键：剥音轨 + 统一规格
    run([FF, "-i", tmp, "-an", "-r", "24", "-s", "1080x1920",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", out])
```

**参考图怎么给**：每镜取 `shot["chars"]` 里的角色，从 `artifacts/s2_asset/` 拿定妆图。
**别多给** —— H3 的坑是「两张不同的脸会让它摇摆，出来的两边都不像」。一个角色一张，最多两个角色。

---

## 三、H3 接法 B：本地 ComfyUI

- 权重 42.5GB（最小）/ 123.6GB（全精度），330 亿参数
- ComfyUI 0.30.0+，官方给了三套工作流模板
- 显存：12G 可跑（+offload）；社区有 8G Int8 整合包
- 调用方式：ComfyUI 的 `/prompt` HTTP API，传工作流 JSON

**这条路对你这台机器有两个硬门槛**：
1. 卡是 AMD RX 7700 XT（12GB）。Windows 上跑 ComfyUI 走 DirectML（慢）或 ZLUDA（不稳），ROCm 主要在 Linux。
2. 8G 整合包基本是 N 卡教程，AMD 上要自己改环境。

**结论**：能跑，但不是「下载就完事」。要跑就租云 N 卡（8-12G），比本地折腾划算。

---

## 四、H3 带来的两个结构变化

如果确定用 H3，产线要改两处：

**1. s5_voice 可以合并掉。**
H3 一次出带双声道音频的视频，口型是对的。台词直接写进 prompt 的「声音」段，不用再单独 TTS。
→ 把 `s5_voice` 的 mode 改成 `skip`，s4 输出带音轨但 s6 要改成不做 amix（用原声轨）。

**2. s4 从「每镜 18 元」变成「零边际成本」。**
本地跑没有按秒计费，只有电费。原先 500 元预算里 81 元的图生视频预算，可以变成「跑 50 遍选一条」。

**代价**：本地跑 = 抽卡，不能稳定复现。同 prompt 两次结果不同，选片成为必需的工作，所以 s4 的 `human` 模式会比现在有用得多。

---

## 五、许可证（别踩）

- H3 权重是 **MiniMax H3 Community License**：非商用免费；年营收 < 2000 万美元可商用
- **排除地域：美国、欧盟、英国、韩国** —— 这些地方本地跑和分发都不被授权
- 国内不在排除名单，本地跑没问题
- 走 API / 网页版走的是服务条款，与权重许可证是两回事

---

## 六、换引擎后的验收

改完 adapter，跑一遍：

```bash
python pipeline.py --from s4_motion
```

三个检查点：
1. `final_sub.mp4` 能完整播放，没有花屏/音画错位
2. 抽 5 帧看角色一致（S03/S05/S17/S19/S20 的沈砚）
3. 总时长仍是 71 秒左右（时长变了说明某镜 dur 算错）
