# 打包与分发

构建材料在 [`packaging/`](../packaging/README.md)，这里只写跟仓库发布相关的约定。

## 产物

| 平台 | 文件 | 备注 |
| --- | --- | --- |
| Windows x64 | `板砖漫剧工坊-<版本>-Windows-x64.zip` | 便携版，内置 ffmpeg |
| macOS arm64 / x64 | `板砖漫剧工坊-<版本>-macOS-<arch>.zip` | 需本机 `brew install ffmpeg` 才能合成漫剧 |
| Android | — | 架构不匹配，见 [packaging/README.md](../packaging/README.md#为什么没有-android) |

## 怎么出

**优先用 CI**：`.github/workflows/build-desktop.yml`

- Actions → build-desktop → Run workflow，`release_tag` 填 `v0.3.0` 就会把三个包传到对应 release；
- 或者 push 一个 `v*` 标签，自动构建并上传。

**本机构建**（Windows 只能出 Windows 版，macOS 版必须在 Mac 上构建）：

```powershell
python -m pip install pyinstaller pillow pypdf
python -m PyInstaller --noconfirm --distpath out --workpath work packaging\windows\BanzhuanStudio.spec
```

细节、说明文件、ffmpeg 版本与 Mac 打包命令见 [packaging/README.md](../packaging/README.md)。

## 代码签名

产物默认**未签名**，Windows 会提示「未知发布者」。个人也能签（不必有公司），
做法、证书选项与 CI 步骤见 [CODE_SIGNING.md](CODE_SIGNING.md)。

## 已知限制

- 全部产物**没有代码签名**：Windows 会有 SmartScreen 提示，macOS 会被 Gatekeeper 拦一次；两份 `使用说明.txt` 都写了放行方式。
- 内置的 ffmpeg 是 GPL 构建（[BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds)），只放在 Windows 包里。
- macOS 的 arm64 / x86_64 是两个独立包，由两个不同的 runner 分别构建。
