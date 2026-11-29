# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec：Windows 便携版（one-folder，无控制台窗口）。

在本机构建：

    python -m PyInstaller --noconfirm ^
      --distpath G:\\harness\\.tmp\\pkg-win ^
      --workpath G:\\harness\\.tmp\\pkg-win-work ^
      packaging\\windows\\BanzhuanStudio.spec

需要 packaging/windows/bin/ffmpeg.exe（CI 会现下，本机可直接放一份）。
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()      # packaging/windows
PKG_ROOT = SPEC_DIR.parent               # packaging
ROOT = PKG_ROOT.parent                   # 仓库根

datas = [(str(ROOT / "web"), "web")]
bin_dir = SPEC_DIR / "bin"
if bin_dir.is_dir():
    datas.append((str(bin_dir), "bin"))

hiddenimports = collect_submodules("darkroom") + ["server"]

# 这些不是应用本身依赖的模块，打进去只会让包变大。
excludes = [
    "numpy", "lxml", "cryptography", "tkinter", "unittest", "pydoc", "test",
    "pywebview", "pyreadline3", "readline", "clr", "clr_loader", "pythonnet",
    "Crypto", "fontTools", "PIL.ImageTk", "PIL.ImageQt",
    "PIL.AvifImagePlugin", "PIL._avif",
]

a = Analysis(
    [str(ROOT / "launcher.py")],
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
    name="板砖漫剧工坊",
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
    icon=[str(PKG_ROOT / "app.ico")],
    version=str(PKG_ROOT / "version_info.txt"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="板砖漫剧工坊",
)
