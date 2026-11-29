# Android 版架构设计

> 配套：[ANDROID.md](ANDROID.md)（选型）、[ANDROID-PLAN.md](ANDROID-PLAN.md)（排期）
> 目标：**同一份 `darkroom/` 后端 + 同一份 `web/` 前端**，在 Android 上跑起来。

---

## 一、工程结构

新增一个独立的 Gradle 工程，和桌面端源码并列：

```
banzhuan-drama-studio/
├─ darkroom/                    ← 原样复用（后端）
├─ web/                         ← 原样复用（前端）
├─ server.py                    ← 复用，加 embedded 模式
├─ android/                     ← 新增
│  ├─ settings.gradle.kts
│  ├─ build.gradle.kts
│  └─ app/
│     ├─ build.gradle.kts       ← Chaquopy / FFmpegKit 配置
│     └─ src/main/
│        ├─ AndroidManifest.xml
│        ├─ kotlin/.../MainActivity.kt
│        ├─ kotlin/.../PyRuntime.kt
│        ├─ kotlin/.../MediaBridge.kt
│        ├─ kotlin/.../FileBridge.kt
│        ├─ python/android_entry.py   ← 只做启动与桥接
│        └─ res/xml/network_security_config.xml
```

**单一源码原则**：Gradle 里加一个 `SyncPythonSources` 任务，构建前把仓库根目录的 `darkroom/`、`web/` 同步到 `app/build/python-src/`，再由 `chaquopy.sourceSets` 指过去。这样桌面/Android 永远共用一份代码，不产生副本漂移。

```kotlin
// app/build.gradle.kts（关键片段）
plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python") version "17.2.0"
}

android {
    defaultConfig {
        minSdk = 24
        targetSdk = 35
        ndk { abiFilters += listOf("arm64-v8a") }   // 模拟器另开 productFlavor 加 x86_64
    }
}

chaquopy {
    defaultConfig {
        version = "3.12"
        pip {
            install("Pillow==11.0.0")     // 版本以 M0 验证的有轮子的为准
            install("pypdf>=5.0")
        }
    }
    sourceSets.getByName("main") {
        srcDir(layout.buildDirectory.dir("python-src"))
    }
}
```

---

## 二、启动时序

```
Application.onCreate()
  └─ Python.start(AndroidPlatform(this))          // Chaquopy 初始化，约 200–400ms

MainActivity.onCreate()
  ├─ PyRuntime.ensureStarted()                    // 进程内单例
  │    ├─ 计算 vault = filesDir/vault
  │    ├─ 选端口（8765 起，被占用则 +1，最多 20 个）
  │    └─ 在后台线程调 Python: android_entry.start(port, vault)
  │         └─ from server import start_embedded
  │              └─ ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()
  ├─ 等 /api/health 返回 ok（最长 30s）
  └─ WebView.loadUrl("http://127.0.0.1:$port/")
```

`start_embedded()` 是桌面 `main()` 的裁剪版：不发日志到控制台、不 `webbrowser.open`、不装 Edge 窗口；
其余 seed / library / http_api 初始化流程完全一致。

**退出**：Activity 退到后台不杀服务（前台服务保持）；用户划掉任务卡片 → `onTaskRemoved` 停服务并 `server.shutdown()`。

---

## 三、Python ↔ Kotlin 桥

Chaquopy 两个方向都通：

- **Kotlin → Python**：`Python.getInstance().getModule("android_entry").callAttr("start", port, vault)`
- **Python → Kotlin**：`from java import jclass; bridge = jclass("com.banzhuan.studio.MediaBridge")`

### 3.1 MediaBridge（ffmpeg）

把桌面版的 ffmpeg 调用收口成一个接口：

```python
# darkroom/media_engine.py（新增）
class MediaEngine:
    def run(self, args: list[str], timeout: int = 600) -> tuple[int, str]: ...

class SubprocessEngine(MediaEngine):      # 桌面：现状逻辑
    def run(self, args, timeout=600):
        proc = subprocess.run(args, capture_output=True, timeout=timeout)
        return proc.returncode, proc.stderr.decode("utf-8", "replace")

class AndroidEngine(MediaEngine):          # Android：调 FFmpegKit
    def run(self, args, timeout=600):
        from java import jclass
        bridge = jclass("com.banzhuan.studio.MediaBridge")
        return bridge.runFfmpegBlocking(args, timeout)
```

平台选择放在 `config.py`：`sys.platform == "android"` 或 `hasattr(sys, "getandroidapilevel")` 时用 `AndroidEngine`。

**注意参数差异**：桌面传的是 `["ffmpeg", "-y", "-i", ...]`，FFmpegKit 只要 `"-y -i ..."` 一个字符串。`AndroidEngine` 负责剥掉首个 `ffmpeg/ffprobe` 并拼成命令行，ffprobe 走 `FFprobeKit`。

### 3.2 FileBridge（选文件 / 存文件）

Web 前端的 `<input type="file">` 在 WebView 里需要宿主接：

```kotlin
webView.webChromeClient = object : WebChromeClient() {
    override fun onShowFileChooser(v, cb, params) = FileBridge.launchPicker(this@MainActivity, cb, params)
}
```

用户选完的文件由 Kotlin 读成字节流，写到 `vault/chapters/` 或 `vault/images/`，再回给前端一个本地路径。
导出（成片、Lora 包）走 `FileProvider` + `ACTION_CREATE_DOCUMENT`，Python 只负责把文件准备好。

### 3.3 其他桥

| 能力 | Android 实现 |
| --- | --- |
| 打开外部链接 | `Intent(ACTION_VIEW)` |
| 分享文件 | `FileProvider` + `ACTION_SEND` |
| 震动/提示 | 不需要（第一版） |
| 剪贴板 | WebView 原生支持 |

---

## 四、数据与路径

```
/data/data/com.banzhuan.studio/files/        ← os.environ["HOME"]
└─ vault/
   ├─ prompts/ characters/ images/ videos/ episodes/
   ├─ taxonomy.json  settings.json  .secrets.json
   └─ logs/
```

- 全部落在**应用私有存储**：不需要任何存储权限，卸载即清除
- 大文件（成片）如果用户嫌占空间，第二版可以加"存到外部私有目录"开关（`getExternalFilesDir`）
- 备份/迁移：设置页提供"导出整个 vault"→ 打包 zip → SAF 存到用户指定位置；桌面端可反向导入
- **与桌面版完全同构**，用户把桌面的 `vault/` 拷进手机就能继续干活

---

## 五、后台与任务

| 场景 | 方案 |
| --- | --- |
| 出图、章节分析（几十秒） | 前台在 WebView 里跑，Python 线程即可 |
| Seedance 视频任务（几分钟） | **前台服务**（`foregroundServiceType="dataSync"`）+ 常驻通知显示进度 |
| 合成漫剧（可能十几分钟） | 前台服务 + WakeLock；屏幕熄灭不中断 |
| 用户划掉 App | 询问"任务还在跑，要后台继续吗"；后台继续则保留通知 |

进程被杀导致任务丢失时：任务状态本来就落盘在 `vault/tasks/`，重开 App 会继续轮询——这是现有设计的天然优势，不需要额外做断点续传。

---

## 六、WebView 与前端适配

- **明文 HTTP**：Android 9+ 默认禁止 cleartext，需要 `network_security_config.xml` 放行 `127.0.0.1` / `localhost`（不要全局放开）
- **视口**：现在 UI 按 1440+ 宽设计，手机竖屏需要一套折叠布局（侧栏变抽屉、出图台变底部弹层）；`tools/responsive_check.mjs` 已能出多尺寸截图，可直接复用做回归
- **交互**：桌面用的拖拽（镜头排序、Take 映射）在触屏上要换成"长按拖动"，`app.js` 里用统一的 `pointerdown` 封装即可
- **字体**：字号最小 12sp，按钮点击区 ≥ 44dp

---

## 七、安全

- Key 仍只存 `vault/.secrets.json`（应用私有目录，其他 App 读不到）；第二版可以换成 `EncryptedSharedPreferences` / Keystore
- 服务只绑 `127.0.0.1`，不监听局域网，手机上没有"局域网访问"开关
- WebView 关闭 `setAllowFileAccess`、`setJavaScriptCanOpenWindowsAutomatically(false)`；加载前校验 URL 前缀是本机端口
- 不做账号体系（与桌面版一致）

---

## 八、与桌面端的行为差异（要写进用户说明）

| 项 | 桌面 | Android |
| --- | --- | --- |
| 浏览器 | 独立应用窗口（Edge/Chrome app mode） | 应用内 WebView |
| ffmpeg | 内置 exe / PATH | FFmpegKit（LGPL），不支持任意自定义参数 |
| opencv 构图检查 | 装了就有 | 第一版不做（降级为跳过） |
| 多窗口 | 可以开多个浏览器标签 | 单 WebView |
| 数据目录 | exe 旁边 / `%LOCALAPPDATA%` | 应用私有 `files/vault` |
| 卸载 | 数据保留（可手删） | 数据随应用清除（先导出！） |
