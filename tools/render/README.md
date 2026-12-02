# tools/render —— 自建渲染引擎（方案 C）

不依赖 ComfyUI，用 diffusers 直接跑 SDXL + ControlNet + LoRA。

**状态：能跑，但慢。** 随机卡死的根因已定位并修好（MIOpen 缓存目录不可写），
剩下的是每步 18 秒的性能问题（选到了慢 solver），下一步见文档 §8 P1。

**先读技术档案：** [`../../docs/RENDER_C.md`](../../docs/RENDER_C.md)

---

## 四条硬规矩（不看文档也必须知道）

1. **python 必须用 ComfyUI 自带的**
   `G:\ComfyUI\python_embeded\python.exe` —— 只有它带 ROCm 版 torch。

2. **vendor 目录要手动注入**
   embedded python 忽略 `PYTHONPATH`，脚本里必须写：
   ```python
   sys.path.insert(0, r"G:\harness\prompt-darkroom\tools\render\vendor")
   ```

3. **import torch 之前要设三个环境变量（第三个是 2026-11-30 新发现的病根）**
   ```python
   os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"        # 正式站被墙
   os.environ["MIOPEN_CUSTOM_CACHE_DIR"] = str(HERE / "miopen_kcache")  # 必须可写！
   os.environ["MIOPEN_USER_DB_PATH"] = str(HERE / "miopen_db")
   Path(os.environ["MIOPEN_CUSTOM_CACHE_DIR"]).mkdir(exist_ok=True)
   ```
   不设第一个 → HF 拉配置失败；
   不设第二个 → MIOpen 的 SQLite 打不开，每个算子重试空转，**8 分钟起步**，最后
   `RuntimeError: miopenStatusInternalError`。

4. **装模型前看提交内存余量**
   `(Get-Counter '\Memory\Committed Bytes','\Memory\Commit Limit')`，
   余量 < 20 GB 时 `safetensors` 会报「页文件太小 (os error 1455)」，
   被 diffusers 包成一句误导的 `MemoryError`。

---

## 文件

| 文件 | 用途 |
|---|---|
| `p0_split.py` | **主力探针**：拆开 pipeline 逐段计时、给 `vae.decode` 计数、host/CPU 分开记 |
| `probe_conv.py` | 单卷积最小复现（当初就是靠它抓到 MIOpen 缓存问题） |
| `two_process.py` | 双进程架构骨架（采样器 / 解码器），解码侧已解决 |
| `time_stages.py` | 分段计时，定位慢在哪一段 |
| `probe_vae.py` | VAE 解码分尺寸压测 |
| `diag_split.py` | 逐行落盘诊断（进程卡死时用） |
| `test_diffusers.py` | 最小全流程（能出图，慢） |
| `test_out.png` | 自建栈唯一一张成功出图 |

---

## 运行

```powershell
cd G:\harness\prompt-darkroom\tools\render
& "G:\ComfyUI\python_embeded\python.exe" p0_split.py --mode pipe --steps 4 --find FAST
```

看 `p0.log`：每步的「墙 / CPU」两列能分清是 GPU 慢还是 CPU 空转。

---

## 已知的坑

- **显存到 0 字节**时 `empty_cache()` 和 `.to("cpu")` 都会**死锁**，
  而且进程会卡在驱动里**杀不掉**（要重启）。别在低显存时卸载。
- MIOpen 默认缓存目录不可写（`%LOCALAPPDATA%\miopen` 那类），必须自己指。
- `FIND_MODE=FAST` 不卡了但每步 18 s（落到 `GemmFwdRest` 兜底 solver）；
  默认 find 首步 255 s，但 perf db 能落盘，理论上可复用 —— 待验证。
- fp16 VAE 解码出的图偏灰。
- `output_type="latent"` **确实跳过解码**（已用计数器确认），不用再怀疑。
