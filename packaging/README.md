# 打包说明

这个目录放**分发版**的构建材料。源码本身不需要这些文件就能跑。

## 产出什么

| 平台 | 产物 | 说明 |
| --- | --- | --- |
| Windows x64 | `banzhuan-studio-<版本>-Windows-x64.zip` | 便携版，解压双击 exe。**内置 ffmpeg** |
| macOS arm64 | `banzhuan-studio-<版本>-macOS-arm64.zip` | 苹果芯片；需要 `brew install ffmpeg` 才能合成漫剧 |
| macOS x64 | `banzhuan-studio-<版本>-macOS-x64.zip` | Intel 芯片，同上 |
| Android | 暂无 | 见文末说明 |

## 怎么构建

**Windows**（在 Windows 上）：

```powershell
# 1) 准备 ffmpeg（CI 会自动下载；本机把任意 win64 版放到这个位置）
#    packaging\windows\bin\ffmpeg.exe

# 2) 构建
python -m pip install pyinstaller pillow pypdf
python -m PyInstaller --noconfirm --distpath out --workpath work packaging\windows\BanzhuanStudio.spec

# 3) 补说明并打包
Copy-Item packaging\windows\使用说明.txt out\板砖漫剧工坊\
Copy-Item LICENSE out\板砖漫剧工坊\LICENSE.txt
Copy-Item packaging\FFMPEG-NOTICE.txt out\板砖漫剧工坊\FFMPEG-NOTICE.txt
Copy-Item packaging\FFMPEG-GPLv3.txt out\板砖漫剧工坊\FFMPEG-GPLv3.txt
Compress-Archive -Path out\板砖漫剧工坊 -DestinationPath banzhuan-studio-0.3.0-Windows-x64.zip
```

**macOS**（必须在 macOS 上，PyInstaller 不能交叉编译）：

```bash
python3 -m pip install pyinstaller pillow pypdf
python3 -m PyInstaller --noconfirm --distpath out --workpath work packaging/macos/BanzhuanStudio.spec
cp packaging/macos/使用说明.txt "out/板砖漫剧工坊-macOS/使用说明.txt"
cp LICENSE "out/板砖漫剧工坊-macOS/LICENSE.txt"
chmod +x "out/板砖漫剧工坊-macOS/BanzhuanStudio"
ditto -c -k --sequesterRsrc --keepParent "out/板砖漫剧工坊-macOS" banzhuan-studio-0.3.0-macOS-arm64.zip
```

**走 GitHub Actions**（推荐，两个平台一次出）：

`.github/workflows/build-desktop.yml` 支持手动触发（Actions → build-desktop → Run workflow）或 push `v*` 标签；填了 `release_tag` 就直接传到对应 release。

## 注意

- **没有代码签名**：Windows 首次运行会有 SmartScreen「未知发布者」，macOS 会被 Gatekeeper 拦一次（右键→打开，或 `xattr -dr com.apple.quarantine`）。说明文件里都写了。
- **ffmpeg 是 GPL 构建**（BtbN），只放在 Windows 包里；README/使用说明里注明了来源。
- 发布包必须带上 `FFMPEG-NOTICE.txt` 与 `FFMPEG-GPLv3.txt`；CI 还会把
  `ffmpeg -version` 写进包里的 `ffmpeg-version.txt`，便于核对对应源码版本。
- **数据目录**：Windows 便携版在 exe 旁边的 `vault\`；macOS 在程序旁边的 `vault/`。
- **内置 3D 白模片场**：三份 PyInstaller spec 自动把 `vendor/kunpeng-director/` 放进资源目录
  （`web/` 旁的 `vendor/kunpeng-director/`，即 `_internal/vendor/kunpeng-director/`），
  包含 `dist/mcp-server.js`、`dist/web/`、MIT `LICENSE`、`THIRD_PARTY_NOTICES.md` 与
  `licenses/`。再分发便携包时请保留这些许可证文件。
- **Node.js 环境**：便携包不内置 Node 二进制；「06 预演」的 3D 白模片场需要用户机器安装
  Node.js 20+（其余流程不需要）。舞台 sidecar 只监听 `127.0.0.1`；舞台内导出 MP4 还需要 ffmpeg
  （macOS 未装 ffmpeg 时仍可查看/操作白模）。

## 为什么没有 Android

这个应用是**本地 Python HTTP 服务 + 浏览器界面**：`server.py` 起一个服务，浏览器连 `127.0.0.1:8765`；合成漫剧还要调用 ffmpeg 命令行。打包器只是把「Python + 依赖 + web 静态文件」塞进一个可执行文件，它并不能把服务端模型换掉。

要出真正的 APK，需要的是移植而不是打包：

1. **Chaquopy**（Gradle 里跑 Python）或 **BeeWare / Kivy** 重写入口；
2. ffmpeg 换成 Android 版（mobile-ffmpeg / ffmpeg-kit）；
3. 文件选择、后台服务、通知、存储权限都要重做；
4. UI 在手机上是另一套交互（现在的界面是给 1440+ 宽的桌面用的）。

**现在能马上用的两条路**：

- **手机浏览器连电脑**：电脑上 `python server.py --host 0.0.0.0`，手机同一 Wi-Fi 打开 `http://<电脑IP>:8765/`。注意：服务没有登录系统，只在可信局域网里这么干。
- **Termux**：在 Android 上装 Python，`pip install -r requirements.txt` 后跑 `python server.py`，用手机浏览器开 `127.0.0.1:8765`。能跑检索/人物卡/出图，ffmpeg 走 `pkg install ffmpeg`。

真要做原生 Android 版，方案、架构与排期已经写好：[技术选型](../docs/ANDROID.md) · [架构设计](../docs/ANDROID-DESIGN.md) · [实施计划](../docs/ANDROID-PLAN.md)（推荐 Chaquopy + WebView + FFmpegKit，约 10 周）。
