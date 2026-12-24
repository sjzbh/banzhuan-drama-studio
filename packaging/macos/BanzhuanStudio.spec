# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec：macOS 版（one-folder，无控制台窗口）。

入口用 server.py：启动本地服务并打开默认浏览器。
arm64 与 x86_64 各出一份，分别在对应的 GitHub Actions runner 上构建
（PyInstaller 不能交叉编译）。

    python -m PyInstaller --noconfirm --distpath dist --workpath work \
      packaging/macos/BanzhuanStudio.spec
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()      # packaging/macos
PKG_ROOT = SPEC_DIR.parent               # packaging
ROOT = PKG_ROOT.parent                   # 仓库根

datas = [(str(ROOT / "web"), "web")]
kunpeng_dir = ROOT / "vendor" / "kunpeng-director"
if kunpeng_dir.is_dir():
    datas.append((str(kunpeng_dir), "vendor/kunpeng-director"))
hiddenimports = collect_submodules("darkroom") + ["server"]

excludes = [
    "numpy", "lxml", "cryptography", "tkinter", "unittest", "pydoc", "test",
    "pywebview", "readline", "clr", "clr_loader", "pythonnet", "Crypto",
    "fontTools", "PIL.ImageTk", "PIL.ImageQt", "PIL.AvifImagePlugin", "PIL._avif",
]

a = Analysis(
    [str(ROOT / "server.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="BanzhuanStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="板砖漫剧工坊-macOS",
)
