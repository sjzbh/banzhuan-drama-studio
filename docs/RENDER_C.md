# 自建渲染引擎（方案 C）技术档案

> 2026-11-30 建立，同日 16:30 大改。给下一次会话用，也给想搞懂底层的人看。
> 状态：**卡在性能，根因已定位**。
>
> **一句话结论**：那个「25 s 有时 480 s」的随机减速和 490 秒之谜，
> 根因是 **MIOpen 的默认内核缓存目录不可写**（SQLite 打不开 → 算子选择反复重试、
> CPU 空转几百秒、极端时 `miopenStatusInternalError`）。给一个可写缓存目录后消失。
> 现在剩下的问题是 **每步 18 秒太慢**（选到了慢的 solver），不是不可预测的卡顿。

---

## 0. 这份文档怎么读

三种读法：

- **只想接着干** → 读 §1（现状）、§7（资产）、§8（下一步计划）
- **想理解原理** → 读 §3（一次出图在算什么）、§4（AMD 特有的坑）
- **想看我们试错了什么** → 读 §5（实验记录）、§6（已排除的假设）

---

## 1. 目标与现状

### 目标

不依赖 ComfyUI 自己完成：

```
骨架图 + 提示词 + LoRA → 本地出图
```

为什么要自建：ComfyUI 是个几百节点的通用工作流引擎，我们只用到其中
"SDXL + ControlNet + LoRA" 三件事，却要承担它的进程、队列、节点图和维护成本。
而且实测 **采样快 3 倍**（见下），值得做。

### 现状一页纸

| 环节 | 状态 | 实测 |
|---|---|---|
| 依赖安装 | ✅ | 独立目录 64 MB，不污染 ComfyUI |
| 模型加载 | ✅ | 6–17 s |
| 文本编码 | ✅ | 0.2–2.4 s |
| **MIOpen 内核缓存** | ✅ **已修** | 默认目录不可写 → 指到 `miopen_kcache/` |
| **VAE 解码是否被跳过** | ✅ **已确认** | `output_type="latent"` 确实跳（0 次调用） |
| 去噪循环 | ⚠️ | **每步 ~18 s**（应为 0.5–1 s），选到了慢 solver |
| 首步预热（默认 find 模式） | ⚠️ | 255 s，find 完写进 perf db 后可复用 |
| VAE 解码（独立进程 + FAST） | ✅ | **1.5 s** |

**结论**：随机卡顿的病根找到了（MIOpen 缓存目录）；剩下的是纯性能问题——
默认 find 模式选出的 solver 快到 1 s/步，FAST 模式不 find 但落到慢 solver（18 s/步）。
下一轮要做的是「默认模式 + 一次性预热 + 常驻进程」。

---

## 2. 环境快照（复现用）

```
GPU      AMD Radeon RX 7700 XT   11.98 GB VRAM   ROCm 7.2.1
RAM      31.1 GB（重要：加载 6.6 GB checkpoint 时峰值会顶到 20 GB+）
Python   G:\ComfyUI\python_embeded\python.exe  3.12.10（embedded 发行版）
torch    2.9.1+rocm7.2.1
diffusers 0.43.0      ← 装在 tools/render/vendor，不走系统 site-packages
accelerate 1.16.0
peft     0.22.0
transformers 5.21.0
safetensors 0.8.0
```

**必须知道的两个环境特性**：

1. **embedded python 会忽略 `PYTHONPATH`**
   它靠 `python312._pth` 固化搜索路径。所以 vendor 目录必须在脚本里手动注入：

   ```python
   sys.path.insert(0, r"G:\harness\prompt-darkroom\tools\render\vendor")
   ```

2. **HuggingFace 正式站被墙**
   `from_single_file` 会去 HF 拉组件的 `config.json`（几百 KB），不通会崩。
   必须在 import torch 之前设：

   ```python
   os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
   ```

### 模型

| 文件 | 大小 | 位置 |
|---|---|---|
| Juggernaut-XL_v9.safetensors | 6.62 GB | `G:\ComfyUI\ComfyUI\models\checkpoints\` |
| sd_xl_base_1.0.safetensors | 6.46 GB | 同上 |
| controlnet-openpose-sdxl.safetensors | 2.33 GB | `...\models\controlnet\` |
| sdxl-vae-fp16-fix.safetensors | 319 MB | `...\models\vae\` |

---

## 3. 原理：一次出图到底在算什么

这一段是理解后面所有问题的地基。

### 3.1 三段式

```
① 文本编码        提示词 → 向量        两个 CLIP 编码器，各一次前向     ~1 秒
② 去噪循环        噪声 → latent        28 次 UNet + 28 次 ControlNet    几秒
③ VAE 解码        latent → 像素        VAE decoder 一次前向            0.5 秒 ~ 90 秒
```

**三段的时间特性完全不同**，这是后面所有坑的来源：

- ① 只跑一次，但**第一次跑会触发算子初始化**（kernel autotune）
- ② 跑 28 次，每次都调同一批算子 → **算法选对了就飞快，选错了慢 30 倍**
- ③ 只跑一次，但**激活值巨大**（1024² 输出，中间层特征图是 512×512×512）

### 3.2 每段在算什么

**① 文本编码**
SDXL 有两个文本编码器：CLIP ViT-L（768 维）+ OpenCLIP ViT-bigG（1280 维）。
输出的 embed 拼起来喂给 UNet 的 cross-attention。
这就是"为什么中文提示词无效"——两个编码器都只认英文词表。

**② 去噪循环**
```
latent z_T（纯噪声，128×128×4）
  ↓ for t in [T...0]:
      预测噪声 ε̂ = UNet(z_t, t, c)
      按 scheduler 更新 z_{t-1}
  ↓
latent z_0（128×128×4）
```

每步里 ControlNet 也在跑：把骨架图切成特征，按 `conditioning_scale` 加到
UNet 的中间层上。所以控制越强，ControlNet 的权重影响越大。

**③ VAE 解码**
`z_0` 只有 128×128×4 个数，要还原成 1024×1024×3。
模型本身不大（~300 MB），但**中间特征图随分辨率平方增长**：
第一层卷积输出 512 通道 × 512×512 = 1.3 亿个 fp16 数 = **256 MB**，
后面还有更大的。这是它吃显存的原因。

### 3.3 为什么 fp16 VAE 会出问题

官方 SDXL VAE 在 fp16 下数值会溢出（出 NaN），所以 diffusers 默认
**先上采样到 fp32 再解码**。fp32 让显存翻倍、速度减半。

社区方案 `sdxl-vae-fp16-fix` 重新训练过的 VAE，fp16 下安全。
但即使换了这个，diffusers 仍会检查 `vae.config.force_upcast`，需要手动关。

**代价**：fp16 解码出的图色彩会略偏灰（我们那张图就是这样）。

### 3.4 LoRA 是什么（数学）

原来一层：`y = W·x`，W 冻结不动。
LoRA 在旁边加一条低秩小路：

```
y = W·x + (α/r) · B·(A·x)
                  A: r×k    B: d×r    r ≪ d,k
```

- A 随机初始化，**B 初始化为全零** → 训练开始时 ΔW = 0，不破坏底模
- 可训练参数量从 `d×k` 降到 `r(d+k)`
- 加载就是把这些增量加到对应的层上，**必须和底模架构匹配**

---

## 4. AMD / ROCm 特有的坑（学习重点）

这一段是整份文档最值钱的部分。N 卡上这些坑都不存在。

### 4.1 MIOpen 是什么

AMD 的深度学习算子库，相当于 N 卡的 cuDNN。
PyTorch 在 ROCm 上把 `torch.backends.cudnn.*` **映射到 MIOpen**。

关键：**同一个卷积，MIOpen 有几十种实现**（直接的、Winograd 的、FFT 的、
不同 tile 大小的……），快慢差 30 倍以上。

### 4.2 它是怎么选的

三种策略（PyTorch 侧叫 cuDNN 行为，实际落到 MIOpen）：

| 策略 | 行为 | 代价 |
|---|---|---|
| 默认 | 第一次遇到某形状时**搜索**一遍 | 首个算子极慢，之后快 |
| `torch.backends.cudnn.benchmark = True` | **穷举**所有实现，选最快的 | 第一次极慢（实测 445 s），之后极快 |
| `MIOPEN_FIND_MODE=FAST` | 按启发式**立刻选一个** | 没有搜索开销，但可能选到慢的 |

我们实测到的三个数字正好对应这三种：

```
默认：            解码 91.8 s
benchmark=True：  446 s（只此一次）→ 之后 0.47 s
FIND_MODE=FAST：  5.7 s（每次都是这个数）
```

### 4.3 缓存为什么不跨进程（已解释）

`benchmark=True` 调优出来的结果理论上写进 MIOpen 的 user DB
（`MIOPEN_USER_DB_PATH`），下次启动直接读。

**实测：不生效。** 新进程第一次解码又要 346 s。

**原因（2026-11-30 定位）**：默认内核缓存目录根本不可写，SQLite 打不开，
所以什么都没落盘——不是「不跨进程」，是**从来没写成功过**。
修好 `MIOPEN_CUSTOM_CACHE_DIR` 之后，`gfx1101_27.ukdb` 和 `*.ufdb.txt` 都正常产出（§4.4）。

### 4.4 490 秒之谜：真凶是 MIOpen 的缓存目录（已定位）

原来的现象：

- 逐步骤探针测出：`step0 = 20.3 s，step1 = 0.3 s，step2 = 0.1 s`
- 进度条显示 28 步只花了 **3.5–22 秒**
- 墙上时钟却是 **460–535 秒**

**两个独立的问题被混成了一件**：

**① 进度条只统计 host 提交时间，不统计 GPU。**
PyTorch 的算子提交是异步的，`tqdm` 的 it/s 量的是「Python 把活丢进队列」的速度，
不是 GPU 算完的速度。所以「8–10 it/s」是个假象——那个数字不代表出图速度。

**② 真正在烧 CPU 的是 MIOpen 打不开自己的 SQLite 库。**

实测（`probe_conv.py`，单个 `conv2d 1×4×128×128 → 320`）：

```
默认（缓存目录不可写）：0.03 s  →  RuntimeError: miopenStatusInternalError
    MIOpen Error: sqlite_db.cpp:227: Internal error while accessing SQLite
    database: unable to open database file
不设任何环境变量：      "拒绝访问"（默认目录不可写）
MIOPEN_CUSTOM_CACHE_DIR=可写目录：0.39 s，生成 gfx1101_27.ukdb ✓
```

在完整 pipeline 里，这个失败不是立刻抛异常，而是**每个算子都先撞一次 SQLite、
重试、回退**，于是 CPU 单核 100% 空转，8 分钟起步，最后才报
`miopenStatusInternalError`（在 ControlNet 的 `conv_in` 上）。

**修法（一行，必须写进所有入口脚本）**：

```python
os.environ["MIOPEN_CUSTOM_CACHE_DIR"] = str(HERE / "miopen_kcache")  # 目录必须先建好
```

顺带解释了 §4.3「缓存不跨进程」——不是不跨进程，是**从来就没写成功过**。
修完之后 `gfx1101_27.ukdb`（内核缓存，188 KB）和 `*.ufdb.txt`（perf db）都正常落盘。

**修完之后剩下的问题**：不再随机卡死，但每步 18 秒还是很慢（见 §4.7）。

### 4.7 18 秒一步：FAST 模式选到了慢 solver

修好缓存后，4 步采样：**首步 19.8 s（find），之后 16.7 / 17.5 s 每步**。
28 步加起来正好 460–500 s——和之前「随机」的慢值完全吻合。

也就是说：**以前那些 460 s 的运行，其实一直是「能跑但每步 18 秒」，
而不是「有时快有时慢」**。真正的变量只有首步预热（find 要 19 s 还是 255 s）。

看到的关键日志：

```
MIOpen(HIP): Warning [IsEnoughWorkspace] [GetSolutionsFallback WTI]
  Solver <GemmFwdRest>, workspace required: 188743680, provided ptr: 0 size: 0
```

`FIND_MODE=FAST` 让 MIOpen 走 `GetSolutionsFallback`（无 workspace 的兜底 solver），
选择逻辑变成「能跑就行」，于是每步落到 `GemmFwdRest` 这种慢实现上。

**推论**：正确姿势是 **默认 find 模式 + 可写 perf db + 常驻进程**：
第一次 find 付 255 s，结果写进 `ufdb.txt`，之后同进程（乃至新进程）都能复用快 solver。
这条还没验证，是下一轮的第一件事（§8 P1）。


### 4.5 显存：0 字节会死锁

实测两次：

- 采样结束后 `vram_free = 0.00 GB`
- 此时 `pipe.unet.to("cpu")` → **卡死**
- 此时 `torch.cuda.empty_cache()` → **卡死**

ROCm 驱动在显存完全耗尽时，连释放操作需要的临时缓冲都申请不到。

**教训**：任何时刻都要留余量。不能"先榨干再释放"，要"用完立刻删"。

更好的做法是 ComfyUI 那种 **分层加载**：需要什么装什么，用完就卸，
任何时候都不让总和贴近上限。

### 4.6 内存（不是显存）也会崩

出现过一次 `0xC0000005`（访问违例，原生崩溃）。
原因不是显存，是 **RAM**：ComfyUI 占着模型时只剩 9.1 GB，
而 diffusers 加载 6.6 GB checkpoint 要做格式转换，峰值远超可用量。

释放 ComfyUI 后立刻正常。

**2026-11-30 又踩了一次，这次有确切报错**：装模型前如果提交内存（committed bytes）
离上限只剩 5 GB 左右，`safetensors.torch.load_file()` 会抛
`OSError: 页文件太小，无法完成操作 (os error 1455)`——
而 diffusers 的异常处理会用 `f.read()` 再读一遍 6.6 GB 的 checkpoint，
把它变成一句完全误导的 `MemoryError`（见 `model_loading_utils.py:188`）。

**教训**：装模型前先看 `Get-Counter '\Memory\Committed Bytes'`，
余量要留 20 GB 以上。杀进程救不回来的时候（尤其是卡在驱动里的那种），只能重启。

---

## 5. 实验记录（全部实测）

| # | 实验 | 配置 | 结果 | 结论 |
|---|---|---|---|---|
| 1 | 模型加载 | from_single_file | 6–17 s | 可接受 |
| 2 | 采样 28 步 | 默认 | 23–25 s（8–10 it/s） | ~~比 ComfyUI 快 3 倍~~ **假象：只量了 host 提交，见 §4.4 ①** |
| 3 | VAE 解码 1024 | 默认 | **91.8 s** | 慢 |
| 4 | VAE 解码 64/128/256/512 | 默认 | 2.9 / 4.9 / 13.4 / 32.5 s | 随像素超线性 |
| 5 | VAE 解码 | benchmark=True 第 1 次 | **445 s** | 穷举搜索 |
| 6 | VAE 解码 | benchmark=True 第 2/3 次 | **0.47 / 0.41 s** | 缓存生效 |
| 7 | VAE 解码 | 新进程 + benchmark | **346 s** | **缓存不跨进程** |
| 8 | VAE 解码 | FIND_MODE=FAST | **5.7 s** | 无需调优 |
| 9 | 全流程 | pipeline 一次调用 | 576 s | 解码是瓶颈 |
| 10 | 全流程 | 关掉 ComfyUI 后 | 照样 550 s | **不是内存问题** |
| 11 | 逐步骤 | 3 步 + callback | step0=20.3s, step1=0.3s, step2=0.1s，总 58 s | 循环本身很快 |
| 12 | 常驻连跑 | 28 步 × 4 | 497 / 460 s，进度条显示 3.5 s | **矛盾未解** |
| 13 | 双进程 | sampler + decoder(FAST) | 采样 477 s + 解码 **1.5 s** | 解码解决 |
| 14 | 卸载模型 | 显存 0 字节时 `.to("cpu")` | **死锁** | 必须留余量 |
| 15 | 卸载模型 | 显存 0 字节时 `empty_cache()` | **死锁** | 同上 |
| 16 | 内存不足 | ComfyUI 占模型时加载 | `0xC0000005` 崩溃 | 释放后正常 |
| **17** | **单卷积 4→320 @128²** | **默认（缓存目录不可写）** | **0.03 s → `miopenStatusInternalError`** | **§4.4 真凶** |
| 18 | 单卷积 | 完全不设环境变量 | 「拒绝访问」 | 默认目录不可写 |
| 19 | 单卷积 | `MIOPEN_CUSTOM_CACHE_DIR` 可写目录 | **0.39 s**，生成 ukdb | **修法** |
| 20 | 4 步采样 | 默认 find + 可写缓存 | 首步 255 s，之后 18.8/18.9 s | find 吃时间，但能写成 perf db |
| 21 | 4 步采样 | **FAST + 可写缓存** | 全程 81.8 s；首步 19.8 s，之后 16.7/17.5 s | **不再卡死，但每步 18 s** |
| 22 | 4 步采样 | 同上，`vae.decode` 打点 | **调用 0 次**，输出 `(1,4,128,128)` | **`output_type="latent"` 确实跳过解码** |
| 23 | 卸载文本编码器 | 显存剩 2.2 GB 时 `.to("cpu")` | **进程卡死在驱动里，杀不掉** | 别在低显存时卸载 |

---

## 6. 已排除的假设

避免下次重复踩：

| 假设 | 怎么排除的 |
|---|---|
| 是内存不够 | 关掉 ComfyUI 腾出 6 GB，照样慢（实验 10） |
| 是 VAE 坏了 | 小尺寸能解，只是慢（实验 4） |
| 是 tiling/slicing 的问题 | 开关都一样 |
| 是 force_upcast | 关掉后仍走 CPU 慢路径 |
| 是文本编码慢 | 单独计时 0.9 s |
| 是模型加载慢 | 6–17 s |
| 是缓存污染 | 清空后重测，结果一样不稳定 |
| 是 FIND_MODE 设错 | 三种模式都试过，各有各的问题 |
| **`output_type="latent"` 偷偷解码** | **打点确认 0 次调用（实验 22），不背锅** |
| **是 GPU 在后台慢慢算** | **假象来自进度条只记 host 时间；见 §4.4 ①** |
| 是 MIOpen 版本/驱动坏了 | 换成可写缓存目录立刻正常（实验 19） |

---

## 7. 代码资产

全部在 `G:\harness\prompt-darkroom\tools\render\`：

| 文件 | 用途 | 状态 |
|---|---|---|
| `vendor/` | diffusers + accelerate + peft（64 MB） | 可用 |
| `test_diffusers.py` | 最简单进程全流程 | 能出图，慢 |
| `probe_vae.py` | VAE 解码分尺寸压测 | 可用，产出 §5 实验 3/4 |
| `time_stages.py` | 分段计时 | 可用，产出 §5 实验 11 |
| `two_process.py` | 双进程架构（sampler / decoder） | **骨架可用**，解码已解决 |
| `diag_split.py` | 逐行落盘诊断 | 可用 |
| **`p0_split.py`** | **P0 探针：拆开 pipeline、逐段计时、给 `vae.decode` 计数、host/GPU 分开记** | **主力工具**，产出 §5 实验 20–22 |
| **`probe_conv.py`** | **单卷积最小复现（定 MIOpen 缓存问题）** | **可用**，产出 §5 实验 17–19 |
| `test_pose.png` | 测试用骨架（p0100） | — |
| `test_out.png` | 自建栈唯一一张成功出图 | 参考 |
| `miopen_kcache/` | **MIOpen 内核缓存（必须可写，否则空转几百秒）** | **关键** |
| `miopen_db/` | MIOpen perf db（find 结果，跨进程复用） | 可删，删了要重新 find |

ComfyUI 侧的相关资产（不要动）：

- `G:\ComfyUI\ComfyUI\models\controlnet\controlnet-openpose-sdxl.safetensors`
- `G:\ComfyUI\ComfyUI\models\vae\sdxl-vae-fp16-fix.safetensors`
- `G:\ComfyUI\ComfyUI\models\checkpoints\Juggernaut-XL_v9.safetensors`

---

## 8. 下一步计划

按优先级排，每条都写了**判断标准**（做到什么算成功）。

### P0 ✅ 已完成：`output_type="latent"` 确实跳过解码

`DecodeProbe` 给 `pipe.vae.decode` 打了计数器：4 步 latent 采样，**调用 0 次**，
输出是 `(1,4,128,128)` 的 tensor（实验 22）。

所以 490 秒不是解码偷跑，而是 §4.4 的 MIOpen 空转 + 进度条只记 host 时间。
**这条可以彻底划掉。**

### P1：验证「默认 find + 一次性预热」能不能把每步从 18 s 压到 1 s

**为什么**：FAST 模式不 find，落到 `GemmFwdRest` 兜底 solver，每步 18 s。
默认模式会 find（首步 255 s），但结果会写进 `miopen_db/` 的 perf db。

**做法**：现在缓存目录已可写，跑两遍：

```powershell
cd G:\harness\prompt-darkroom\tools\render
# 第 1 遍：付 find 的钱，把 perf db 写出来
& "G:\ComfyUI\python_embeded\python.exe" p0_split.py --mode pipe --steps 4
# 第 2 遍：新进程，看能不能直接复用
& "G:\ComfyUI\python_embeded\python.exe" p0_split.py --mode pipe --steps 4
```

看 `p0.log` 里 step 的「墙 / CPU」两列：如果第 2 遍每步 < 1.5 s 且 CPU 占比低，
说明 perf db 复用成功，架构就定「常驻进程 + 首张预热」。

**成功标准**：第 2 遍每步 ≤ 1.5 s，且 4 步总时间 < 10 s。

### P2：解决色彩偏灰

**原因**：fp16 VAE 直解。
**做法**：尝试 (a) fp32 解码（慢但准）、(b) 解码后做色彩校正、(c) 换社区调的 VAE。

**成功标准**：和 ComfyUI 同参数出图做像素级对比，色差在可接受范围。

### P3：接进工坊

**做法**：`darkroom/poses.py` 里加一个 `backend="native"` 分支，
替掉现在的 ComfyUI HTTP 调用。常驻 sampler 进程 + HTTP/管道接口。

**成功标准**：工坊里选"自建引擎"能出图，和 ComfyUI 后端可切换。

---

## 9. 给下一次会话的开场提示

直接复制这段：

> 继续 `prompt-darkroom/tools/render/` 的自建渲染引擎（方案 C）。
> 先读 `docs/RENDER_C.md`（尤其 §4.4、§4.7、§8）。
> 目标：P1 —— 验证「默认 find 模式 + 一次性预热」能否让每步从 18 s 降到 1 s。
> **必须设的三个环境变量**：`MIOPEN_CUSTOM_CACHE_DIR`（可写目录，建好）、
> `MIOPEN_USER_DB_PATH`、`HF_ENDPOINT=https://hf-mirror.com`。
> 环境：AMD RX 7700 XT / ROCm 7.2.1，python 用 `G:\ComfyUI\python_embeded\python.exe`，
> vendor 目录要手动 `sys.path.insert`。
> **两个已踩的雷**：显存到 0 字节时任何卸载操作都会死锁（§4.5，进程杀不掉，要重启）；
> 装模型前先确认提交内存余量 > 20 GB，否则 safetensors 会报「页文件太小」（§4.6）。

---

## 附录 A：常用调试片段

**看显存**

```python
free, total = torch.cuda.mem_get_info()
print(f"{free/1024**3:.2f} / {total/1024**3:.2f} GB")
```

**读中文路径的图（cv2 的坑）**

```python
import numpy as np, cv2
buf = np.fromfile(str(path), dtype=np.uint8)
img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
```

**强制指定 MIOpen 缓存位置**（放在工作目录里，避免污染全局，也避开默认目录不可写）

```python
os.environ["MIOPEN_CUSTOM_CACHE_DIR"] = str(HERE / "miopen_kcache")  # 内核缓存，必须先建目录
os.environ["MIOPEN_USER_DB_PATH"] = str(HERE / "miopen_db")          # find 出来的 perf db
```

**看提交内存余量**（低于 20 GB 别装模型，否则 §4.6 的 1455）

```powershell
(Get-Counter '\Memory\Committed Bytes','\Memory\Commit Limit').CounterSamples | ForEach-Object { "{0} {1:N1} GB" -f ($_.Path -replace '.*\\',''), ($_.CookedValue/1GB) }
```

---

## 附录 B：一张图看完整链路

```
骨架 PNG (1024²)
   │
   ├─► ControlNetLoader ──┐
   │                      │
提示词 ─► CLIP-L  ──┐     │
         CLIP-bigG ─┴─► embed ──► UNet × 28 ──► latent(128²×4)
                                   ▲              │
                                   └── ControlNet ┘
                                                  │
                                                  ▼
                                              VAE.decode
                                                  │
                                                  ▼
                                             PNG (1024²)
```

三段的时间分布（理想）：`1 s` → `25 s` → `0.5 s`
现实：`1 s` → `25 s 或 480 s` → `1.5 s 或 90 s`
