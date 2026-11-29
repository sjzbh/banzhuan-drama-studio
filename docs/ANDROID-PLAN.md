# Android 版实施计划

> 配套：[ANDROID.md](ANDROID.md)（选型）、[ANDROID-DESIGN.md](ANDROID-DESIGN.md)（架构）
> 估算前提：1 名熟悉 Python + Android 的开发，AI 辅助；按 40 小时/周计。

---

## 一、里程碑

| 阶段 | 产出 | 工期 | 验收标准 |
| --- | --- | --- | --- |
| **M0 可行性验证** | 一个能跑通的空壳 APK | 1 周 | 真机上：Python 启动 → HTTP 服务起在 127.0.0.1 → WebView 加载出检索台 → 能生成一张占位图 → FFmpegKit 能跑通一条 `-version` 和一次转码 |
| **M1 壳与只读功能** | 可浏览、可检索的 App | 2 周 | 检索、分类筛选、提示词查看、人物卡查看、示例库、设置页、Key 配置、vault 导入导出 |
| **M2 出图与视频** | 能花钱也能看到结果的 App | 2 周 | 出图（Seedream）、任务轮询、落盘、影像档案、人物卡生成图、Seedance 视频 + 前台服务 |
| **M3 漫剧流水线** | 手机上能走完整条流水线 | 3 周 | 导入章节 → 拆节拍 → 导演 → 分镜 → 关键帧 → 镜头视频 → FFmpegKit 合成 → 导出 |
| **M4 适配与发布** | 可上架的安装包 | 2 周 | 手机/平板布局、性能与内存、崩溃率、签名包、商店素材、隐私政策 |
| **合计** | | **约 10 周** | |

> 如果砍掉 M3（手机只做"看 + 出图"，合成回桌面做），整体可以压到 **5–6 周**，这是最省的路。

---

## 二、任务拆解

### M0 · 可行性验证（1 周）

| # | 任务 | 涉及 | 估时 |
| --- | --- | --- | --- |
| 0.1 | Gradle 工程 + Chaquopy 17.2 + Python 3.12 起来 | `android/` | 4h |
| 0.2 | `SyncPythonSources` 任务：同步 `darkroom/` `web/` | `android/app/build.gradle.kts` | 2h |
| 0.3 | `android_entry.start()` + `server.start_embedded()` | `server.py`、`android_entry.py` | 6h |
| 0.4 | WebView 加载 + cleartext 白名单 + 健康检查 | `MainActivity.kt`、`network_security_config.xml` | 4h |
| 0.5 | **Pillow 轮子验证**（锁版本、生成占位图） | `seed.py` | 6h |
| 0.6 | **FFmpegKit 验证**（`-version`、一次 720p 转码） | `MediaBridge.kt` | 6h |
| 0.7 | 真机跑通 + 体积/内存摸底 | — | 4h |

**M0 的两个生死点**：Pillow 有没有对应 Python 版本的 Android wheel；FFmpegKit 能不能在 Python 线程里同步调用（要起子线程 + 回调，不能阻塞主线程）。任一不成立，立刻回到选型重新评估。

### M1 · 壳与只读（2 周）

- 路径适配：`config.py` 增加 android 分支，`HOME`/`filesDir` 映射（2 天）
- 启停生命周期：`PyRuntime` 单例、端口探测、健康等待、进程退出清理（2 天）
- 文件桥：SAF 导入章节/图片、导出 vault zip（3 天）
- 前端响应式：侧栏抽屉、出图台底部弹层、触屏拖拽替换（4 天）
- 设置页与 Key 存储、首启引导（1 天）
- 回归：把桌面现有的 348 个用例里能跑的（纯逻辑 + HTTP）打包成 App 内"自检"页面（1 天）

### M2 · 出图与视频（2 周）

- `providers.py` 在 Android 上的 https 与证书（Chaquopy 自带 CA bundle）（0.5 天）
- 图片下载落盘、缩略图、影像档案（2 天）
- Seedance 轮询 + 前台服务 + 通知进度（3 天）
- 人物卡出图、变装（2 天）
- 断点续跑（App 被杀后重开继续轮询）（1 天）
- 稳定性：弱网、超时、重试（1.5 天）

### M3 · 漫剧流水线（3 周）

- `MediaEngine` 抽象 + 桌面实现回归（1 天）
- `AndroidEngine`：ffmpeg/ffprobe 参数转换、进度回调、错误映射（4 天）
- 合成链：scale/pad → LUT(.cube) → concat → 烧字幕（3 天）
- 音频：AAC 对齐、静音轨补齐（2 天）
- 导出：SAF 保存成片 + 分享（1 天）
- 真机性能：720p 合成耗时、发热、内存峰值（3 天）

### M4 · 适配与发布（2 周）

- 屏幕适配：5.5"–12.9"，横竖屏（3 天）
- 崩溃与 ANR 治理、启动时间优化到 < 3s（2 天）
- 签名、versionCode、CI 出包（2 天）
- 商店素材：截图、描述、隐私政策、数据安全表单（2 天）
- 灰度：内测分发（Firebase App Distribution / 蒲公英）（1 天）

---

## 三、风险清单

| # | 风险 | 概率 | 影响 | 应对 |
| --- | --- | --- | --- | --- |
| R1 | Pillow 没有对应 Python 的 Android wheel | 中 | 高（占位图/缩略图全废） | M0 先验证；退路：降 Python 版本、或用纯 Python 的图片库替代缩略图 |
| R2 | FFmpegKit 不能从 Python 线程同步调用 | 中 | 高（合成做不了） | M0 验证；退路：Kotlin 侧跑合成，Python 通过轮询状态文件解耦 |
| R3 | 包体超过 80 MB，国内分发/更新成本高 | 中 | 中 | 只发 arm64；ffmpeg 用 `-video` 变体（不带音频编解码）再评估；首版可接受 |
| R4 | 手机端内存不足以合成 1080p | 中 | 中 | 默认 720p；超限时明确报错，不静默降级 |
| R5 | 后台被杀导致视频任务中断 | 高 | 低 | 任务状态落盘 + 重开续跑（现有设计已支持） |
| R6 | Android 10+ 分区存储限制文件进出 | 低 | 中 | 全走 SAF，不申请 `MANAGE_EXTERNAL_STORAGE` |
| R7 | 国内商店个人开发者上架受限 | 中 | 中 | 先发 GitHub Release APK + 内测分发；商店上架单独排流程 |
| R8 | LGPL 合规（FFmpegKit） | 低 | 中 | 用 `-full`（LGPL），随包附第三方声明与源码链接，不使用 `-gpl` 变体 |
| R9 | 桌面端回归被移动端改造带崩 | 中 | 高 | `MediaEngine` 抽象后先跑完整桌面测试（348 条）再动 Android |
| R10 | 手机 UI 不是简单缩放能解决的 | 高 | 中 | 预留 4 天专门做折叠布局；不做"桌面缩小版" |

---

## 四、测试计划

| 层 | 内容 | 工具 |
| --- | --- | --- |
| 单元/逻辑 | 现有 348 个用例中平台无关的部分 | App 内自检页面跑 `unittest`，输出 JSON |
| HTTP 集成 | 端到端：建库 → 检索 → 出图（假服务）→ 合成 | 同上，用假 Ark 服务 |
| FFmpeg 一致性 | 同一条命令，桌面 ffmpeg vs FFmpegKit 输出对比（分辨率/时长/音轨） | 脚本 + 人工比对 |
| UI | 关键路径：检索、人物卡、出图、合成 | Espresso / 手工清单 |
| 兼容性 | Android 7 / 10 / 14；6" 手机 / 10" 平板；arm64 / x86_64 模拟器 | Firebase Test Lab 或真机 |
| 性能 | 冷启动 < 3s；合成 720p 30s 素材 < 2min；内存峰值 < 500MB | Android Studio Profiler |

---

## 五、发布

1. **签名**：单独生成 Android keystore，放 CI secrets；APK 包名建议 `com.banzhuan.studio`
2. **渠道**（按优先级）：
   - GitHub Releases 直接发 APK（与桌面版一致，零审核）
   - 内测分发平台（蒲公英 / Firebase App Distribution）
   - Google Play（AAB，targetSdk 35，数据安全表单）
   - 国内商店（需软著 + 隐私政策；个人开发者部分类目受限，建议放后面）
3. **版本节奏**：0.2.0 首个内测 → 0.3.0 公测（含合成）→ 1.0.0 上架

---

## 六、需要你拍板的事

1. **范围**：只做 M0–M2（看 + 出图，5–6 周），还是一次做到 M3（手机上能合成，10 周）？
2. **渠道**：先发 GitHub APK + 内测，还是直接冲商店（要准备软著/隐私政策/公司资质）？
3. **机型底线**：只支持 Android 7+ / arm64 够不够？（要支持 32 位老机器就得用 Python 3.11）
4. **iOS**：将来要不要？要的话现在就得考虑后端 Kotlin/Dart 化，不能全押 Chaquopy。
5. **体积**：55–75 MB 能接受吗？（决定 ffmpeg 用 `-full` 还是 `-video`）

拍板后我直接按 M0 开工：先建 Gradle 壳、验证 Pillow 与 FFmpegKit 这两个生死点，一周内给你一个能装上、能打开的 APK。
