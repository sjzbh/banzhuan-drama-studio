# 打包说明（Windows 分发版）

这套打包产出一个「安装版」和一个「便携版」，两者共用同一份 PyInstaller 构建产物。
分发文件在 `dist\板砖漫剧工坊-0.1.0\`：

| 文件 | 说明 |
| --- | --- |
| `板砖漫剧工坊-0.1.0-安装程序.exe` | 单文件安装包（Inno Setup，按用户安装到 `%LOCALAPPDATA%\Programs\板砖漫剧工坊`） |
| `板砖漫剧工坊-0.1.0-便携版.zip` | 解压即用，数据保存在 exe 同目录的 `vault\` |
| `使用说明.txt` | 给接收者的说明 |
| `SHA256SUMS.txt` | 校验值 |

## 组成

- 入口：`launcher.py`（无控制台窗口；单实例互斥；复用已在运行的实例；出错弹系统对话框）
- 服务：`server.py` + `darkroom/` + `web/`
- 运行时：Python 3.10（PyInstaller 打包）、Pillow、pypdf
- 外部工具：`bin\ffmpeg.exe`（用于合成漫剧；随包分发，另外放在 PATH 里暴露给应用）
- 图标 / 版本信息：`build/package/app.ico`、`build/package/version_info.txt`

## 重新打包

```powershell
cd G:\harness\banzhuan-drama-studio

# 1) 构建（无控制台窗口、one-folder）
python -m PyInstaller --noconfirm ^
  --distpath dist_pack --workpath build\pyinstaller-package ^
  build\package\PromptDarkroom.spec

# 2) 追加说明文件
Copy-Item build\package\使用说明.txt dist_pack\板砖漫剧工坊\
Copy-Item LICENSE dist_pack\板砖漫剧工坊\LICENSE.txt

# 3) 安装包（Inno Setup 6）
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" /Q build\package\setup.iss
# 产物：dist_pack\installer\板砖漫剧工坊-安装程序-0.1.0.exe

# 4) 便携版 zip
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory(
  (Resolve-Path dist_pack\板砖漫剧工坊),
  (Join-Path (Resolve-Path dist) '板砖漫剧工坊-0.1.0\板砖漫剧工坊-0.1.0-便携版.zip'),
  [System.IO.Compression.CompressionLevel]::Optimal, $true)
```

## 说明

- PyInstaller 的 one-folder 产物用 `_internal` 目录；`sys._MEIPASS` 指向它，
  因此 `web/` 和 `bin/ffmpeg.exe` 的查找逻辑（`darkroom/config.py`、`server.py`）不需要改。
- 安装版快捷方式带 `--vault "%LOCALAPPDATA%\PromptDarkroom\vault"`，
  这样数据与程序目录分离，卸载/重装不会丢数据；便携版不带该参数，数据落在 exe 旁边。
- 不做代码签名：首次运行可能出现 SmartScreen「未知发布者」，属正常现象。
- 构建机需要：Python 3.10 + `pip install pyinstaller pillow pypdf`、Inno Setup 6、`build/package/bin/ffmpeg.exe`。
