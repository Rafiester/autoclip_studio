from pathlib import Path
import sys
import tomllib

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

packaging_dir = Path(SPECPATH)
root = packaging_dir.parent
assets_dir = root / "autoclip_studio" / "assets"
version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
macos = sys.platform == "darwin"
data = [
    (str(assets_dir), "autoclip_studio/assets"),
    (str(root / "docs" / "THIRD_PARTY_NOTICES.md"), "."),
    (str(root / "requirements.txt"), "."),
    (str(root / "scripts" / "dependencies.json"), "scripts"),
    (str(root / "scripts" / "toolchain.json"), "scripts"),
]
for package in ("faster_whisper", "cv2"):
    data += collect_data_files(package)
for line in (root / "requirements.txt").read_text(encoding="utf-8").splitlines():
    name = line.split(";")[0].split("==")[0].split(">=")[0].strip()
    if name and name not in {"pytest", "yt-dlp"}:
        if (name != "mlx-whisper" or macos) and (name != "pywin32" or not macos):
            data += copy_metadata(name)
data += copy_metadata("huggingface-hub")

hidden = ["keyring.backends.macOS" if macos else "keyring.backends.Windows"]
if macos:
    data += collect_data_files("mlx_whisper")
    hidden += ["mlx_whisper.transcribe", "mlx.core"]
else:
    hidden += ["ctypes.wintypes"]

a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    datas=data,
    hiddenimports=hidden,
    excludes=["pytest", "yt_dlp"],
)
pyz = PYZ(a.pure)
exe_options = dict(exclude_binaries=True, upx=False)
if macos:
    exe = EXE(pyz, a.scripts, name="AutoClipStudio", console=False, target_arch="arm64", **exe_options)
    coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="AutoClipStudio")
    app = BUNDLE(
        coll,
        name="AutoClip Studio.app",
        icon=str(assets_dir / "autoclip.icns"),
        bundle_identifier="com.autoclip.studio",
        version=version,
        info_plist={
            "CFBundleDisplayName": "AutoClip Studio",
            "CFBundleVersion": version,
            "LSMinimumSystemVersion": "13.0",
            "LSArchitecturePriority": ["arm64"],
            "NSHighResolutionCapable": True,
        },
    )
else:
    exe = EXE(
        pyz, a.scripts,
        name="AutoClipStudio",
        console=False,
        icon=str(assets_dir / "autoclip.ico"),
        version=str(packaging_dir / "version_info.txt"),
        **exe_options,
    )
    setup = EXE(pyz, a.scripts, name="AutoClipSetupWorker", console=True, **exe_options)
    coll = COLLECT(exe, setup, a.binaries, a.datas, upx=False, name="AutoClipStudio")
