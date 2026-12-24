# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec：Windows 便携版（one-folder，无控制台窗口）。

在本机构建：

    python -m PyInstaller --noconfirm ^
      --distpath out ^
      --workpath work ^
      packaging\\windows\\BanzhuanStudio.spec

需要 packaging/windows/bin/ffmpeg.exe（CI 会现下，本机可直接放一份）。
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()      # packaging/windows
PKG_ROOT = SPEC_DIR.parent               # packaging
ROOT = PKG_ROOT.parent                   # 仓库根

datas = [(str(ROOT / "web"), "web")]
kunpeng_dir = ROOT / "vendor" / "kunpeng-director"
if kunpeng_dir.is_dir():
    datas.append((str(kunpeng_dir), "vendor/kunpeng-director"))
director_dir = ROOT / "提示词包" / "导演风格库"
if director_dir.is_dir():
    datas.append((str(director_dir), "提示词包/导演风格库"))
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

# 本地可选的重依赖：姿态识别（rtmlib/onnxruntime）、人脸评分（cv2）、
# LoRA 训练与本地渲染（torch/transformers/diffusers/peft…）。
# darkroom 里全是函数内惰性 import，打进去会把便携版从 ~160MB 撑到 1.2GB，
# 所以统一排除；没装这些库时对应功能会在用到时提示不可用，不影响检索、出图与流水线。
excludes += [
    "torch", "torchvision", "torchaudio", "torchtext", "torch._inductor",
    "accelerate", "transformers", "diffusers", "peft", "bitsandbytes",
    "datasets", "safetensors", "tokenizers", "huggingface_hub",
    "scipy", "sklearn", "pandas", "pyarrow", "llvmlite", "numba",
    "matplotlib", "mpl_toolkits", "nltk", "librosa", "soundfile",
    "rtmlib", "onnxruntime", "cv2", "insightface", "ultralytics",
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
    name="板砖漫剧工坊-debug",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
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
    name="板砖漫剧工坊-debug",
)
