# 产线 · 实验流水线

这里是**在正式产品之前跑通的那一版流水线**，从一条真实漫剧产线上直接搬过来的，保留原样供参考。它不是必须安装的部分：只用工坊本体（检索、出图、人物卡）的话，整个目录都可以不看。

## 两个版本

```
manju/       v1 · 文档版：产线总表、预算、角色资产卡、分镜表、执行清单，
             加上一组打过钉的探针脚本（pipeline/），用来验证方舟接口到底怎么返回。
manju_v2/    v2 · 关键帧驱动：config.json + run_pipeline.py + lib/，
             空镜 → 首帧 → 关键帧 → 尾帧 → 逐段视频 → 运动曲线裁切 → 合成。
```

v1 的 `pipeline/` 是探索期的一次性脚本（`probe_*`、`test_*`），重点是里面的**接口调用方式与踩坑注释**；v2 才是可重复执行的流程，想跑就从它开始。

## 跑之前的准备

1. **ffmpeg / ffprobe 在 PATH 里**（`config.json` 的 `media.ffmpeg` 默认就是 `ffmpeg`）。
2. **工坊在跑**：`python server.py`（默认 `127.0.0.1:8765`）。`config.json` 的 `darkroom.exe` 留空时，`lib/darkroom.py` 会用仓库里的源码版 `server.py` 自己起一个。
3. **方舟 Key**：不写进这个目录，运行时从工坊 vault 的 `.secrets.json` 读；也可以先用环境变量 `ARK_API_KEY` 跑探针。
4. 数据目录：`config.json` 里的 `paths` 全是相对路径，按 `manju_v2/` 解析，换机器不用改。

```powershell
cd 产线\manju_v2
python run_pipeline.py --shot ep0001_s01_breakin --stage keyframes
python run_pipeline.py --shot ep0001_s01_breakin --stage video
python run_pipeline.py --shot ep0001_s01_breakin --stage edit
```

## 注意

- 脚本里引用的人物、镜头、产物文件名都来自那一次真实生产，**对应的素材不在仓库里**，直接跑会缺输入；把它当成流程说明 + 代码参考，而不是开箱即用的 demo。
- `manju/knowledge/` 是从公开资料整理的接口与产线笔记；`manju/.env.example` 是 Key 模板，**不要**把真的 `.env` 提交进来（已在 `.gitignore` 里）。
