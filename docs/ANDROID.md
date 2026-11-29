# Android 版技术选型

> 状态：**方案评审稿**（2026-11-29）
> 结论先说：走 **Chaquopy 内嵌 Python + 原生 WebView 壳 + FFmpegKit** 的混合路线；不重写后端。预计 **9–10 周**出可上架的第一版。

---

## 一、现状盘点

先把"要搬什么"量化，避免选型空谈：

| 项 | 现状 |
| --- | --- |
| 后端 | Python 3.10+，`darkroom/` 39 个模块、约 **24,400 行** |
| HTTP 服务 | 标准库 `http.server`（线程化），单进程，绑 `127.0.0.1` |
| 前端 | 单页 `web/`：`app.js` 约 **10,200 行** + `styles.css`，纯静态、无构建工具 |
| 数据 | 纯文件系统（Markdown / JSON / 图片），SQLite 只做资产索引 |
| 外部进程 | `subprocess` 共 21 处：ffmpeg / ffprobe 合成、浏览器唤起、Edge 应用窗口 |
| 依赖 | Pillow（缩略图、程序化占位图）、pypdf（PDF 解析）；opencv 可选（构图检查） |
| 网络 | 只调第三方 API（火山方舟、DeepSeek），都是 HTTPS，Key 存本机 `.secrets.json` |
| 测试 | 31 个测试文件、348 个用例，全部走 HTTP 端点 + 假服务 |

**能被直接复用的部分**：全部业务逻辑、HTTP 层、前端。**必须改的只有三块**：路径、子进程、启动方式。

---

## 二、候选方案对比

### 方案 A：Chaquopy 内嵌 Python + WebView 壳（推荐）

Kotlin 壳应用里跑真实的 CPython 解释器（Chaquopy 提供），`server.py` 以线程方式在应用进程内起 HTTP 服务，WebView 加载 `http://127.0.0.1:<port>/`，前端一行不改。

| 维度 | 评价 |
| --- | --- |
| 代码复用 | ★★★★★ 业务逻辑与前端 100% 复用，只改启动壳与三个平台相关模块 |
| 技术风险 | ★★★☆☆ Python 在 Android 上跑是成熟路线；难点集中在 ffmpeg 与 Pillow |
| 包体积 | ★★☆☆☆ 约 55–80 MB（arm64 单 ABI） |
| 维护成本 | ★★★★☆ 一份后端代码同时服务桌面与移动，不需要双写 |
| 许可 | Chaquopy 自 12.0.1 起**免费开源、发布在 Maven Central**，无授权限制 |

### 方案 B：BeeWare / Briefcase

Python 打包成 APK 的官方路子，但 UI 走 Toga，且服务端线程 + WebView 需要自己搭；我们这个项目是 Web 前端，用 Toga 等于把 10,200 行 JS 扔掉重写。

**结论：不选。** Web 资产复用为零，收益不成立。

### 方案 C：Kivy + python-for-android

图形框架路线，适合游戏类；不适合承载 Web UI（要么改写成 Kivy 控件，要么内嵌 WebView 还得自己接后端）。生态与维护活跃度都不如 A。

**结论：不选。**

### 方案 D：Kotlin 原生重写后端

体验最好、体积最小，但要把 24,400 行 Python 逻辑重写一遍，还得长期维护两套。

**结论：不选（除非将来要出 iOS）。** 如果哪天真要 iOS，Chaquopy 不支持 iOS，那时才需要评估 Kotlin Multiplatform 或 Dart 重写。

### 方案 E：把桌面服务放公网，手机用 PWA

一行代码都不用改。但"本地优先、Key 只在本机"是这个项目的前提，PWA 方案要求把服务和 Key 放服务器，直接违背定位，还要处理多用户与鉴权。

**结论：不选。**

### 方案 F：Termux 脚本

现状能用的过渡方案（已写进 `packaging/README.md`），但需要用户自己装环境，不是产品。

**结论：作为过渡保留，不作为 APK 方案。**

---

## 三、推荐方案的架构

```
┌──────────────────────────────────────────────────────┐
│ Android App（Kotlin）                                  │
│                                                       │
│  MainActivity ── WebView ──► http://127.0.0.1:8765/   │
│       │                                               │
│       │ (Application.onCreate)                        │
│       ▼                                               │
│  Python.start(AndroidPlatform)                        │
│       │                                               │
│       ▼                                               │
│  Python 线程：server.start_embedded(port, vault)       │
│       │                                               │
│       ├── darkroom/*（业务逻辑，原样复用）              │
│       ├── http_api/*（原样复用）                        │
│       └── MediaEngine（新抽象层）                       │
│                │                                      │
│                ▼                                      │
│       Java 反射桥 → FFmpegKit (LGPL)  → 本机硬件编码    │
└──────────────────────────────────────────────────────┘
```

关键点：

1. **单进程**：Chaquopy 的 Python 跑在 App 主进程里（官方文档明确"没有独立 Python 进程"），所以 HTTP server 必须是线程，退出应用即停止。
2. **端口**：固定 8765，被占用时向上探测（复用桌面版 `_choose_port` 逻辑）。
3. **数据目录**：`filesDir`（内部存储）下的 `vault/`，与桌面版结构完全一致，可直接拷贝互换。
4. **ffmpeg**：Chaquopy 不能 `subprocess` 执行外部二进制（Android 也不允许应用目录下 exec），必须换成 **FFmpegKit**（见下）。
5. **文件进出**：Android 10+ 分区存储，读文件走系统文件选择器（ACTION_OPEN_DOCUMENT），导出走 ACTION_CREATE_DOCUMENT / 分享。

### ffmpeg 方案

FFmpegKit 官方版已于 2025-01 停止维护、2025-04 从 Maven Central 下架，目前由社区 fork 继续维护：

```gradle
implementation 'dev.ffmpegkit-maintained:ffmpeg-kit-full:8.1.7'   // LGPL-3.0
```

- 支持 SDK 35、16 KB 内存页（Google Play 2025-11 起强制），arm64-v8a + x86_64
- `-full` 是 LGPL 变体；**不能用 `-full-gpl`**（x264/x265 会把整个 App 传染成 GPL，和本项目的 MIT 冲突）
- 我们的合成命令（scale/pad → LUT → concat → 烧字幕）是纯命令行参数，迁过去只需把 `subprocess.run(["ffmpeg", ...])` 换成 `FFmpegKit.execute(args)`

---

## 四、依赖可行性

| 依赖 | Android 可行性 | 说明 |
| --- | --- | --- |
| Python 3.10 / 3.12 | ✅ | Chaquopy 17.2 支持 3.10–3.15；**3.12+ 只支持 64 位 ABI** |
| Pillow | ⚠️ 需验证 | Chaquopy 有自己的 wheel 仓库，Pillow 主流版本有 Android 轮子；必须锁定一个确认有轮子的版本（M0 验证项） |
| pypdf | ✅ | 纯 Python |
| sqlite3 | ✅ | 标准库自带 |
| http.server / threading | ✅ | 标准库 |
| opencv（构图检查） | ⚠️ 可选 | 体积大、轮子不确定；第一版**不做**，桌面的 L1 检查在手机上降级为"跳过" |
| ffmpeg | ✅ 换 FFmpegKit | 见上 |
| 浏览器唤起 | ❌ 不需要 | WebView 直接加载，去掉 `webbrowser` / Edge 窗口逻辑 |

**已知需要改的代码点（预估）**：

| 位置 | 改法 |
| --- | --- |
| `darkroom/config.py` | 增加 `android_platform` 分支：`PROJECT_ROOT` 指向解包资源，`DEFAULT_VAULT` 指向 `filesDir/vault` |
| `server.py` | `start_embedded()`：不在主线程 `serve_forever`，不打开浏览器；新增 `--embedded` 模式 |
| `darkroom/pipeline.py`、`motion.py` | ffmpeg 调用抽成 `MediaEngine.run(args)`；桌面实现走 subprocess，Android 实现走 FFmpegKit 桥 |
| `server.py` 的 `open_app_window()` | Android 不使用，直接跳过 |
| `launcher.py` / `desktop.py` | 不进 APK |
| 文件选择、导出 | 新写 Kotlin ↔ Python 桥（SAF / FileProvider） |

---

## 五、体积与性能预算

| 组成 | 估算（arm64） |
| --- | --- |
| CPython 运行时 + 标准库 | 12–15 MB |
| Pillow | 5–7 MB |
| pypdf + 业务代码 | 2 MB |
| FFmpegKit full（LGPL） | 25–35 MB |
| 前端静态资源 | 1 MB |
| **APK 合计** | **约 55–75 MB** |

- 只发 `arm64-v8a` 一个 ABI 可以省一半；`x86_64` 只给模拟器用，可另出 debug 包
- 内存：Python 常驻约 40–60 MB；合成 1080p 视频时 ffmpeg 是独立 native 进程/线程，峰值主要看分辨率，建议手机上默认 720p

---

## 六、许可与合规

| 项 | 结论 |
| --- | --- |
| 本项目 | MIT，不变 |
| Chaquopy | 12.0.1 起开源免费（Apache-2.0 许可组件），Maven Central 分发 |
| FFmpegKit fork | LGPL-3.0（`-full` 变体）。动态使用需保留声明与源码获取途径；**不要**用 GPL 变体 |
| 上架国内商店 | 需要软著、隐私政策；个人开发者账号在部分商店受限（华为/小米/应用宝对个人开发者有类目限制），这是**流程风险不是技术风险** |
| 上架 Google Play | 需要 targetSdk 35、16 KB 页支持（FFmpegKit fork 已满足）、数据安全表单 |

---

## 七、结论

| 方案 | 复用 | 风险 | 工期 | 结论 |
| --- | --- | --- | --- | --- |
| A. Chaquopy + WebView | 100% 前端 + 后端 | 中 | 9–10 周 | ✅ **选它** |
| B. BeeWare | 低 | 中高 | 10 周+ | ✗ |
| C. Kivy | 低 | 中 | 8 周+ | ✗ |
| D. Kotlin 重写 | 0 | 高 | 12 周+ | ✗（除 iOS 需求） |
| E. PWA | 100% | 低 | 1 周 | ✗（违背本地优先） |
| F. Termux | — | 低 | 0 | 过渡方案 |

详细设计见 [ANDROID-DESIGN.md](ANDROID-DESIGN.md)，排期与风险见 [ANDROID-PLAN.md](ANDROID-PLAN.md)。
